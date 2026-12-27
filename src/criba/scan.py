"""Goes through every place, reads only what it needs and hands the result to the page."""

import contextlib
import sqlite3
import threading
from collections import defaultdict
from contextlib import suppress
from concurrent.futures import ThreadPoolExecutor

from criba import photos, rclone
from criba.find import MIN_SIZE, Group, review
from criba.hashes import of_stream, read, sample
from criba.sources import Entry, Source, walk


class Memory:
    """Remembers fingerprints of files that did not change, so that the second time is quick."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.new: list[tuple] = []
        self.db = sqlite3.connect(rclone.home() / "memory.db", check_same_thread=False)
        self.db.execute("create table if not exists prints(path text, size int, mtime real, kind text, value text, primary key(path, kind)) without rowid")

    def get(self, path: str, e: Entry) -> dict[str, str]:
        with self.lock:
            return dict(self.db.execute("select kind, value from prints where path = ? and size = ? and mtime = ?", (path, e.size, e.mtime)).fetchall())

    def put(self, path: str, e: Entry, hashes: dict[str, str]) -> None:
        with self.lock:
            self.new += [(path, e.size, e.mtime, k, v) for k, v in hashes.items()]
            if len(self.new) > 5000:
                self._write()

    def _write(self) -> None:
        with self.db:
            self.db.executemany("insert or replace into prints values(?, ?, ?, ?, ?)", self.new)
        self.new = []

    def close(self) -> None:
        with self.lock:
            self._write()
            self.db.close()


class Scan:
    def __init__(self, sources: list[Source], main: str | None = None, open_cloud: bool = False, see_photos: bool = True) -> None:
        self.sources = {s.id: s for s in sources}
        self.main = main
        self.open_cloud = open_cloud
        self.see_photos = see_photos
        self.entries: dict[int, Entry] = {}
        self.groups: list[Group] = []
        self.info: dict = {}
        self.about: dict[str, dict[str, int]] = {}
        self.errors: dict[str, str] = {}
        self.step = "list"
        self.done = 0
        self.total = 0
        self.stopped = threading.Event()
        self.error = ""

    def readable(self, e: Entry) -> bool:
        return self.sources[e.source].local and (self.open_cloud or not e.cloud_only)

    def run(self) -> None:
        try:
            self._run()
            self.step = "stopped" if self.stopped.is_set() else "ready"
        except Exception as e:
            self.error = str(e)[:300] or type(e).__name__
            self.step = "failed"
            raise

    def _run(self) -> None:
        empty: dict[str, list[str]] = defaultdict(list)
        counts: dict[str, int] = {}
        entries: list[Entry] = []

        def visit(source: Source) -> list[Entry]:
            def tick(n: int) -> None:
                counts[source.id] = n
                self.done = sum(counts.values())

            out = []
            try:
                for e in walk(source, tick, empty[source.id]):
                    out.append(e)
                    if self.stopped.is_set():
                        break
            except (OSError, rclone.CloudError) as e:
                # A half-read place could call unique what is repeated, or the other way around.
                self.errors[source.id] = str(e)[:200]
                return []
            if not source.local:
                self.about[source.id] = rclone.about(source.root)
            return out

        with ThreadPoolExecutor(4) as pool:
            for some in pool.map(visit, self.sources.values()):
                entries += some
        for i, e in enumerate(entries):
            e.id = i
        self.entries = {e.id: e for e in entries}
        if self.stopped.is_set():
            return
        self._read(entries)
        if self.stopped.is_set():
            return
        self.step, self.done, self.total = "think", 0, 0
        places = [s for s in self.sources.values() if s.id not in self.errors]
        self.groups, self.info = review(places, entries, empty, self.main)
        if self.see_photos:
            self._photos()
        for i, g in enumerate(self.groups):
            g.id = i

    def _read(self, entries: list[Entry]) -> None:
        """Only files that share their exact size with another one can be repeated."""
        by_size: dict[int, list[Entry]] = defaultdict(list)
        for e in entries:
            if e.size:
                by_size[e.size].append(e)
        todo: list[Entry] = []
        for size, same in by_size.items():
            for e in same if len(same) > 1 else ():
                # Windows does not say in the listing when two names are the same file: it has to be asked one by one.
                if not e.ref and self.sources[e.source].local:
                    with suppress(OSError):
                        info = self.sources[e.source].file(e.path).stat()
                        e.ref = (info.st_dev, info.st_ino) if info.st_ino else None
            if len(same) < 2:
                continue
            here = [e for e in same if self.readable(e)]
            if size > 1 << 20 and len(here) == len(same):
                ends: dict[bytes, list[Entry]] = defaultdict(list)
                for e in here:
                    with contextlib.suppress(OSError):
                        ends[sample(self.sources[e.source].file(e.path), size)].append(e)
                here = [e for some in ends.values() if len(some) > 1 for e in some]
            todo += here
        memory = Memory()
        self.step, self.done, self.total = "read", 0, sum(e.size for e in todo)

        def one(e: Entry) -> None:
            if self.stopped.is_set():
                return
            path = self.sources[e.source].file(e.path)
            e.hashes = memory.get(str(path), e)
            if not e.hashes:
                with contextlib.suppress(OSError):
                    e.hashes = of_stream(read(path))
                    memory.put(str(path), e, e.hashes)
            self.done += e.size

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(one, sorted(todo, key=lambda e: (e.source, e.path))))
        memory.close()

    def _photos(self) -> None:
        gone = {i for g in self.groups if g.kind in ("made", "temp", "zero", "unpacked", "installer") for i in g.entries}
        # Of what is already repeated, one is enough.
        for g in self.groups:
            if g.kind == "twins":
                gone.update(g.entries[1:])
            elif g.kind == "folders":
                gone.update(i for some in g.sets[1:] for i in some)
        pictures = [e for e in self.entries.values() if e.ext in photos.KINDS and e.size >= 8 * MIN_SIZE and e.id not in gone and self.readable(e) and "/." not in f"/{e.path}"]
        self.step, self.done, self.total = "photos", 0, len(pictures)

        def one(e: Entry) -> tuple[int, photos.Look | None]:
            self.done += 1
            return (e.id, None) if self.stopped.is_set() else (e.id, photos.look(self.sources[e.source].file(e.path)))

        with ThreadPoolExecutor(4) as pool:
            looks = {i: found for i, found in pool.map(one, pictures) if found}
        if self.stopped.is_set():
            return
        self.step = "think"
        sizes = {i: self.entries[i].size for i in looks}
        together: set[int] = set()
        for same in photos.group(looks, sizes):
            self.groups.append(Group("photos", same, keep=same[0], sure=False, title=self.entries[same[0]].name, size=sum(sizes[i] for i in same[1:])))
            together |= set(same)
        for i, one_look in looks.items():
            e = self.entries[i]
            if i not in together and one_look.sharp < photos.BLURRY and one_look.pixels > 500_000 and e.ext not in (".png", ".webp"):
                self.groups.append(Group("blurry", [i], sure=False, title=e.name, size=e.size))
