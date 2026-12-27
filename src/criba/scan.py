"""Goes through every place, reads only what it needs and hands the result to the page."""

import contextlib
import hashlib
import json
import sqlite3
import tempfile
import threading
import time
import zlib
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
from pathlib import Path

from criba import film, photos, rclone, reader, works
from criba.find import MIN_SIZE, Group, review
from criba.hashes import SPOKEN, of_stream, read, sample
from criba.sources import Entry, Source, walk
from criba.workers import Readers, hands

# Next to a photo with the same name, these are part of it: its video, its edits or its negative.
PART = {".mov", ".mp4", ".aae", ".xmp", ".dng", ".cr2", ".cr3", ".nef", ".arw", ".raf", ".orf", ".rw2"}
FETCH = 100 << 20
# Seconds. If the computer goes off, this is all the work that is done again.
SAVE_EVERY = 3
SMALL = 200_000


class Memory:
    """Remembers fingerprints of files that did not change, so that the second time is quick."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.wrote = time.monotonic()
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
            if len(self.new) > 5000 or time.monotonic() - self.wrote > SAVE_EVERY:
                self._write()

    def page(self, path: str, e: Entry) -> dict | None:
        with self.lock:
            row = self.db.execute("select value from pages where path = ? and size = ? and mtime = ? and version = ?", (path, e.size, e.mtime, reader.VERSION)).fetchone()
        return json.loads(zlib.decompress(row[0])) if row else None

    def keep_page(self, path: str, e: Entry, value: dict) -> None:
        with self.lock:
            self.fresh.append((path, e.size, e.mtime, reader.VERSION, zlib.compress(json.dumps(value).encode())))
            if len(self.fresh) > 500 or time.monotonic() - self.wrote > SAVE_EVERY:
                self._write()

    def _write(self) -> None:
        with self.db:
            self.db.executemany("insert or replace into prints values(?, ?, ?, ?, ?)", self.new)
            self.db.executemany("insert or replace into pages values(?, ?, ?, ?, ?)", self.fresh)
        self.new, self.fresh = [], []
        self.wrote = time.monotonic()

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
        # The person does not want to wait: what is known so far is shown.
        self.enough = threading.Event()
        self.hands = hands(s.root for s in sources if s.local)
        self.error = ""
        self.found = {"copies": 0, "size": 0}
        # The closer look, which goes on while the results are already on the page.
        self.extra: dict = {}
        self.changing = threading.Lock()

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
        same = [g for g in self.groups if g.kind in ("twins", "folders")]
        self.found = {"copies": len(same), "size": sum(g.size for g in same)}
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
        kinds = {"sha256"}.union(*(SPOKEN.get(s.service, ()) for s in self.sources.values() if not s.local))

        def one(e: Entry) -> None:
            if self.stopped.is_set():
                return
            path = self.sources[e.source].file(e.path)
            e.hashes = memory.get(str(path), e)
            if not kinds <= e.hashes.keys():
                with contextlib.suppress(OSError):
                    e.hashes = of_stream(read(path), kinds)
                    memory.put(str(path), e, e.hashes)
            self.done += e.size

        with ThreadPoolExecutor(self.hands) as pool:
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
        memory, readers = Memory(), Readers(self.hands)

        def some(batch: list[Entry]) -> None:
            if self.stopped.is_set() or self.enough.is_set():
                return
            asks: list[tuple[Entry, str, bool]] = []
            for e in batch:
                source = self.sources[e.source]
                see = self.see_photos and e.size >= 8 * MIN_SIZE and "/." not in f"/{e.path}"
                key = str(source.file(e.path)) if source.local else f"{source.root}:{e.path}"
                found = memory.page(key, e)
                if not found or see and found["kind"] == "picture" and "look" not in found:
                    asks.append((e, key, see))
                    continue
                self.seen[e.id] = found
                self.done += 1
            if len(asks) > 1:
                answers = readers.many([{"path": str(self.sources[e.source].file(e.path)), "ext": e.ext, "do": "study", "see": see} for e, _, see in asks])
            else:
                answers = [self._ask(readers, e, do="study", see=see) for e, _, see in asks]
            for (e, key, _), found in zip(asks, answers, strict=True):
                if found.get("why") not in ("slow", "crash", "FileNotFoundError", "PermissionError", "OSError", "cloud"):
                    memory.keep_page(key, e, found)
                self.seen[e.id] = found
                self.done += 1

        small = [e for e in ours if e.size < SMALL and e.ext not in reader.PICTURES and self.sources[e.source].local]
        batches = [small[i : i + 24] for i in range(0, len(small), 24)]
        batches += [[e] for e in ours if e.size >= SMALL or e.ext in reader.PICTURES or not self.sources[e.source].local]
        try:
            with ThreadPoolExecutor(readers.count) as pool:
                list(pool.map(some, batches))
            if self.stopped.is_set():
                return
            self.step, self.done, self.total = "think", 0, 0
            self._damaged(twins)
            self._inside(readers)
            self.info["left"] = len(ours) - len(self.seen)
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

    # The closer look

    @staticmethod
    def key(g: Group, entries: dict[int, Entry]) -> str:
        """The same for the same files, review after review."""
        names = sorted(f"{entries[i].source}/{entries[i].path}" for i in g.entries) or sorted(f"{a}/{b}" for a, b in g.folders)
        return hashlib.sha256(json.dumps([g.kind, names]).encode()).hexdigest()[:24]

    def later(self) -> dict[str, list[int]]:
        """What takes long to look at and has not been looked at yet."""
        here = {i: x for i, x in self.seen.items() if i in self.entries and self.readable(self.entries[i])}
        bursts = {i for g in self.groups if g.kind == "photos" and any(n[0] == "burst" for n in g.notes.values()) for i in g.entries}
        ask: dict[str, tuple[str, Callable[[int, dict], bool]]] = {
            "scans": ("legible", lambda i, x: bool(x.get("scan")) and "text" not in x),
            "films": ("av", lambda i, x: self.entries[i].ext in film.KINDS and "film" not in x and x["state"] != "damaged"),
            "eyes": ("onnxruntime", lambda i, x: i in bursts and "eyes" not in x),
            "locked": ("msoffcrypto", lambda i, x: x["state"] == "locked" and self.entries[i].ext != ".zip"),
        }
        out = {k: [i for i, x in here.items() if fits(i, x)] for k, (needs, fits) in ask.items() if find_spec(needs)}
        return {k: v for k, v in out.items() if len(v) > (k == "films")}

    def deeper(self, keys: list[str]) -> None:
        """Reads the scans and looks at the videos and the eyes, or opens what has one of these passwords."""
        todo = self.later()
        jobs = [(k, i) for k in (("locked",) if keys else ("eyes", "films", "scans")) for i in todo.get(k, ())]
        self.extra = {"step": keys and "locked" or "", "done": 0, "total": len(jobs), "read": 0, "opened": 0}
        memory, readers = Memory(), Readers(max(1, min(4, self.hands // 2)))
        lengths: dict[int, float] = {}

        def one(job: tuple[str, int]) -> None:
            kind, i = job
            if self.stopped.is_set() or i not in self.entries:
                return
            e = self.entries[i]
            self.extra["step"] = kind
            if kind == "locked":
                found = self._ask(readers, e, do="unlock", keys=keys)
                if found["state"] == "ok":
                    # What was behind a password is not written on the disk, not even its fingerprints.
                    self.seen[i] = found
                    self.extra["opened"] += 1
            else:
                key = f"{self.sources[e.source].file(e.path)}|{kind}"
                found = memory.page(key, e)
                if not found:
                    found = self._ask(readers, e, do={"scans": "written", "films": "film", "eyes": "eyes"}[kind], timeout=900 if kind == "scans" else 120)
                    if "state" not in found:
                        # The words themselves are never written on the disk, only the numbers made from them.
                        memory.keep_page(key, e, {k: v for k, v in found.items() if k != "text"})
                name = {"scans": "text", "films": "film", "eyes": "eyes"}[kind]
                self.seen[i] = {**self.seen[i], name: [], **{k: v for k, v in found.items() if k not in ("state", "kind", "why")}}
                self.extra["read"] += bool(found.get("words"))
            self.extra["done"] += 1

        try:
            if films := [i for k, i in jobs if k == "films"]:
                # Two videos that last differently are not the same one, and knowing how long they last is quick.
                self.extra["step"] = "films"
                with ThreadPoolExecutor(readers.count) as pool:
                    lengths = dict(zip(films, pool.map(lambda i: self._ask(readers, self.entries[i], do="film", quick=True).get("length") or 0, films), strict=True))
                order = sorted((n, i) for i, n in lengths.items() if n >= 1)
                pairs = {i for (a, x), (b, y) in zip(order, order[1:], strict=False) if film.near(a, b) for i in (x, y)}
                for i in films:
                    if i not in pairs:
                        self.seen[i] = {**self.seen[i], "film": {}}
                jobs = [(k, i) for k, i in jobs if k != "films" or i in pairs]
                self.extra["total"] = len(jobs)
            with ThreadPoolExecutor(readers.count) as pool:
                list(pool.map(one, jobs))
        finally:
            readers.close()
            memory.close()
        if self.stopped.is_set():
            self.stopped.clear()
        with self.changing:
            self._again()
        self.extra = {**self.extra, "end": True}

    def _again(self) -> None:
        """Groups with what is known now. What was already on the page keeps its number."""
        here = {i: x for i, x in self.seen.items() if i in self.entries}
        apart = {i for g in self.groups if g.kind in ("twins", "folders") for i in g.entries[1:]} | {i for g in self.groups for some in g.sets[1:] for i in some}
        new = works.group(self.entries, {i: x for i, x in here.items() if i not in apart})
        new += self._films({i: x["film"] for i, x in here.items() if x.get("film") and i not in apart})
        old = {self.key(g, self.entries): g for g in self.groups if g.kind in ("versions", "films")}
        rest = [g for g in self.groups if g.kind not in ("versions", "films")]
        last = max((g.id for g in self.groups), default=-1)
        for g in new:
            before = old.get(self.key(g, self.entries))
            if before:
                g.id = before.id
            elif self.skip(g):
                continue
            else:
                last += 1
                g.id = last
            rest.append(g)
        for g in rest:
            if g.kind == "photos":
                self._eyes(g)
        self.groups = rest

    def _films(self, looks: dict[int, dict]) -> list[Group]:
        left = sorted((i for i, x in looks.items() if film.moves(x)), key=lambda i: (-looks[i]["pixels"], -self.entries[i].size))
        out = []
        # The ones with the same bytes of video are already in "same inside".
        inside = {i for g in self.groups if g.kind == "inside" for i in g.entries if i != g.keep}
        left = [i for i in left if i not in inside]
        while left:
            keep = left.pop(0)
            same = [i for i in left if film.same(looks[i], looks[keep])]
            if same:
                left = [i for i in left if i not in same]
                notes = {i: ["smaller_film", max(1, round(100 * looks[i]["pixels"] / looks[keep]["pixels"]))] if looks[i]["pixels"] < 0.98 * looks[keep]["pixels"] else ["same_film"] for i in same}
                out.append(Group("films", [keep, *same], keep=keep, sure=False, title=self.entries[keep].name, size=sum(self.entries[i].size for i in same), why="quality", notes=notes, careful=same))
        return out

    def _eyes(self, g: Group) -> None:
        """In a burst, the shot where everybody has their eyes open is the one to keep."""
        look = {i: self.seen[i]["eyes"] for i in g.entries if self.seen.get(i, {}).get("eyes")}
        shut = {i: n for i, x in look.items() if (n := self._shut(i, look))}
        if not shut:
            return
        if g.keep in shut and (better := [i for i in g.entries if i in look and i not in shut and g.notes.get(i, [""])[0] == "burst"]):
            old, g.keep = g.keep, better[0]
            g.entries = [better[0], *(i for i in g.entries if i != better[0])]
            g.notes.pop(better[0], None)
            g.careful = [i for i in g.careful if i != better[0]] + [old]
            g.why, g.size = "eyes", sum(self.entries[i].size for i in g.entries[1:])
        for i, n in shut.items():
            g.notes[i] = ["eyes", n]

    @staticmethod
    def _shut(i: int, look: dict[int, list]) -> int:
        from criba.eyes import closed

        return closed(look[i], [x for j, x in look.items() if j != i])
