"""Goes through every place, reads only what it needs and hands the result to the page."""

import contextlib
import json
import sqlite3
import tempfile
import threading
import zlib
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from criba import photos, rclone, reader, works
from criba.find import MIN_SIZE, Group, review
from criba.hashes import of_stream, read, sample
from criba.sources import Entry, Source, walk
from criba.workers import Readers

# Next to a photo with the same name, these are part of it: its video, its edits or its negative.
PART = {".mov", ".mp4", ".aae", ".xmp", ".dng", ".cr2", ".cr3", ".nef", ".arw", ".raf", ".orf", ".rw2"}
FETCH = 100 << 20


class Memory:
    """Remembers fingerprints of files that did not change, so that the second time is quick."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.new: list[tuple] = []
        self.fresh: list[tuple] = []
        self.db = sqlite3.connect(rclone.home() / "memory.db", check_same_thread=False)
        self.db.execute("create table if not exists prints(path text, size int, mtime real, kind text, value text, primary key(path, kind)) without rowid")
        self.db.execute("create table if not exists pages(path text primary key, size int, mtime real, version int, value blob) without rowid")

    def get(self, path: str, e: Entry) -> dict[str, str]:
        with self.lock:
            return dict(self.db.execute("select kind, value from prints where path = ? and size = ? and mtime = ?", (path, e.size, e.mtime)).fetchall())

    def put(self, path: str, e: Entry, hashes: dict[str, str]) -> None:
        with self.lock:
            self.new += [(path, e.size, e.mtime, k, v) for k, v in hashes.items()]
            if len(self.new) > 5000:
                self._write()

    def page(self, path: str, e: Entry) -> dict | None:
        with self.lock:
            row = self.db.execute("select value from pages where path = ? and size = ? and mtime = ? and version = ?", (path, e.size, e.mtime, reader.VERSION)).fetchone()
        return json.loads(zlib.decompress(row[0])) if row else None

    def keep_page(self, path: str, e: Entry, value: dict) -> None:
        with self.lock:
            self.fresh.append((path, e.size, e.mtime, reader.VERSION, zlib.compress(json.dumps(value).encode())))
            if len(self.fresh) > 500:
                self._write()

    def _write(self) -> None:
        with self.db:
            self.db.executemany("insert or replace into prints values(?, ?, ?, ?, ?)", self.new)
            self.db.executemany("insert or replace into pages values(?, ?, ?, ?, ?)", self.fresh)
        self.new, self.fresh = [], []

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
        # What was inside each file that was opened.
        self.seen: dict[int, dict] = {}
        self.about: dict[str, dict[str, int]] = {}
        self.errors: dict[str, str] = {}
        self.closed: dict[str, list[str]] = defaultdict(list)
        self.skip: Callable[[Group], bool] = lambda _: False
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
                for e in walk(source, tick, empty[source.id], self.closed[source.id]):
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
        usable = self.info.pop("usable")
        self._open(usable)
        if self.stopped.is_set():
            return
        self.groups = [g for g in self.groups if not self.skip(g)]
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
                    with contextlib.suppress(OSError):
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

    def _open(self, usable: list[int]) -> None:
        """Opens every file that is not already known to be a copy, and compares what is inside."""
        gone: set[int] = set()
        twins: dict[int, Group] = {}
        # Of what is already repeated, one is enough.
        for g in self.groups:
            if g.kind == "twins":
                gone.update(g.entries[1:])
                twins[g.entries[0]] = g
            elif g.kind == "folders":
                gone.update(i for some in g.sets[1:] for i in some)
        todo = [e for i in usable if i not in gone and (e := self.entries[i]).size]
        ours = [e for e in todo if self.reachable(e)]
        self.step, self.done, self.total = "open", 0, len(ours)
        memory, readers = Memory(), Readers()

        def one(e: Entry) -> None:
            if self.stopped.is_set():
                return
            source = self.sources[e.source]
            see = self.see_photos and e.size >= 8 * MIN_SIZE and "/." not in f"/{e.path}"
            key = str(source.file(e.path)) if source.local else f"{source.root}:{e.path}"
            found = memory.page(key, e)
            if not found or see and found["kind"] == "picture" and "look" not in found:
                found = self._ask(readers, e, do="study", see=see)
                if found.get("why") not in ("slow", "crash", "FileNotFoundError", "PermissionError", "OSError", "cloud"):
                    memory.keep_page(key, e, found)
            self.seen[e.id] = found
            self.done += 1

        try:
            with ThreadPoolExecutor(readers.count) as pool:
                list(pool.map(one, ours))
            if self.stopped.is_set():
                return
            self.step, self.done, self.total = "think", 0, 0
            self._damaged(twins)
            self._inside(readers)
            for e in todo:
                self.seen.setdefault(e.id, {"state": "far", "kind": "other"})
            self.groups += works.group(self.entries, self.seen)
            if self.see_photos:
                self._photos()
        finally:
            readers.close()
            memory.close()
        self.seen = {i: x for i, x in self.seen.items() if x["state"] != "far"}
        states = [x["state"] for x in self.seen.values()]
        self.info["closed"] = sum(len(c) for c in self.closed.values())
        self.info["opened"] = {
            "all": len(states), "documents": sum(1 for x in self.seen.values() if x.get("words")), "photos": sum(1 for x in self.seen.values() if "look" in x), "locked": states.count("locked"),
            "unread": states.count("unread") + sum(1 for x in self.seen.values() if x.get("why") in ("unknown", "big")), "damaged": states.count("damaged"), "far": len(todo) - len(ours),
        }

    def reachable(self, e: Entry) -> bool:
        known = e.ext in reader.STARTS or e.ext in reader.PLAIN | reader.SOUND | reader.PICTURES | {".pdf"}
        return self.readable(e) or self.open_cloud and not self.sources[e.source].local and e.size <= FETCH and known

    def _ask(self, readers: Readers, e: Entry, **question: object) -> dict:
        source = self.sources[e.source]
        if source.local:
            return readers.ask(path=str(source.file(e.path)), ext=e.ext, **question)
        with tempfile.TemporaryDirectory(prefix="criba-") as folder:
            copy = Path(folder) / "file"
            try:
                with copy.open("wb") as f:
                    for part in rclone.content(source.root, e.path):
                        f.write(part)
            except rclone.CloudError:
                return {"state": "unread", "kind": "other", "why": "cloud"}
            return readers.ask(path=str(copy), ext=e.ext, **question)

    def _damaged(self, twins: dict[int, Group]) -> None:
        names: dict[str, list[int]] = defaultdict(list)
        for i, x in self.seen.items():
            if x["state"] == "ok":
                names[self.entries[i].name.lower()].append(i)
        for i, x in self.seen.items():
            if x["state"] != "damaged":
                continue
            e = self.entries[i]
            if i in twins:
                twins[i].notes[i] = ["damaged"]
                continue
            healthy = names.get(e.name.lower())
            note = ["healthy", self.sources[self.entries[healthy[0]].source].name, self.entries[healthy[0]].path] if healthy else ["blank" if x.get("why") == "blank" else "damaged"]
            self.groups.append(Group("damaged", [i], sure=False, title=e.name, size=e.size, notes={i: note}, careful=[] if healthy else [i]))

    def _inside(self, readers: Readers) -> None:
        """The same recording with another title or cover, and compressed files with the same things in them."""
        shelf: dict[tuple, list[int]] = defaultdict(list)
        for i, x in self.seen.items():
            if x.get("span"):
                shelf[tuple(x["span"])].append(i)
            elif x.get("essence"):
                shelf["zip", x["essence"]].append(i)
        for key, some in shelf.items():
            if len(some) < 2:
                continue
            same: dict[str, list[int]] = defaultdict(list)
            for i in some:
                if found := key[1] if key[0] == "zip" else self._ask(readers, self.entries[i], do="essence", timeout=900).get("essence"):
                    same[str(found)].append(i)
            for ids in same.values():
                if len(ids) > 1:
                    # With the sound equal, the bigger one has the cover and the labels.
                    ids.sort(key=lambda i: (-self.entries[i].size, self.entries[i].mtime))
                    why = "labels" if key[0] != "zip" else "contents"
                    self.groups.append(Group("inside", ids, keep=ids[0], sure=False, title=self.entries[ids[0]].name, size=sum(self.entries[i].size for i in ids[1:]), why=why))

    def _photos(self) -> None:
        looks = {i: photos.unpack(x["look"]) for i, x in self.seen.items() if "look" in x}
        sizes = {i: self.entries[i].size for i in looks}
        parts = {(e.source, e.path[: -len(e.ext)].lower()) for e in self.entries.values() if e.ext in PART}
        together: set[int] = set()
        for same in photos.group(looks, sizes):
            keep = same[0]
            g = Group("photos", same, keep=keep, sure=False, title=self.entries[keep].name, size=sum(sizes[i] for i in same[1:]), why="quality")
            for i in same[1:]:
                e = self.entries[i]
                why = photos.differs(looks[i], looks[keep])
                if not why and bool(photos.TOUCHED.search(e.name)) != bool(photos.TOUCHED.search(self.entries[keep].name)):
                    why = "edited"
                if not why and (e.source, e.path[: -len(e.ext)].lower()) in parts:
                    why = "pair"
                share = looks[i].pixels / looks[keep].pixels
                g.notes[i] = [why] if why else ["smaller", max(1, round(share * 100))] if share < 0.98 else ["same_photo"]
                if why:
                    g.careful.append(i)
            self.groups.append(g)
            together |= set(same)
        for i, one_look in looks.items():
            e = self.entries[i]
            if i not in together and one_look.sharp < photos.BLURRY and one_look.pixels > 500_000 and e.ext not in (".png", ".webp"):
                self.groups.append(Group("blurry", [i], sure=False, title=e.name, size=e.size))
