"""Compares documents by what they say, whatever their name, folder or format."""

import base64
import zlib
from array import array
from collections import defaultdict
from dataclasses import dataclass

from criba.find import WRITTEN, Group
from criba.projects import base_name
from criba.reader import PLAIN
from criba.sources import Entry

ENOUGH = 12


@dataclass(slots=True)
class Page:
    entry: Entry
    runs: frozenset[int]
    level: int
    words: int
    when: float
    media: str
    scan: bool = False


def pages(entries: dict[int, Entry], seen: dict[int, dict]) -> list[Page]:
    out = []
    for i, x in seen.items():
        if x.get("kind") == "document" and x.get("runs"):
            runs = array("I")
            runs.frombytes(zlib.decompress(base64.b64decode(x["runs"])))
            if len(runs) >= ENOUGH:
                e = entries[i]
                out.append(Page(e, frozenset(runs), x["level"], x["words"], x["when"] or e.mtime, x["media"], "text" in x))
    return out


def _level(a: Page, b: Page) -> tuple[frozenset[int], frozenset[int]]:
    """Two very different lengths are sampled differently: the finer one goes down to the level of the other."""
    if a.level == b.level:
        return a.runs, b.runs
    top = 4 ** max(a.level, b.level)
    return tuple(frozenset(r for r in p.runs if zlib.crc32(r.to_bytes(4)) % top == 0) if p.level < max(a.level, b.level) else p.runs for p in (a, b))  # type: ignore[return-value]


def _name(e: Entry) -> str:
    return base_name(e.name[: -len(e.ext)] if e.ext else e.name)


def related(a: Page, b: Page) -> bool:
    x, y = _level(a, b)
    if not x or not y:
        return False
    both = len(x & y)
    most, least = max(both / len(x), both / len(y)), min(both / len(x), both / len(y))
    alike = _name(a.entry) == _name(b.entry)
    return most >= 0.9 and least >= 0.25 or both / (len(x) + len(y) - both) >= 0.6 or alike and most >= 0.4


def _near(all_pages: list[Page]) -> dict[int, set[int]]:
    """Pairs worth comparing whole, found through a few numbers of each one."""
    shelf: dict[int, list[int]] = defaultdict(list)
    names: dict[tuple[str, str], list[int]] = defaultdict(list)
    for k, p in enumerate(all_pages):
        for r in sorted(p.runs)[:64]:
            shelf[r].append(k)
        names[p.entry.source, _name(p.entry)].append(k)
    shared: dict[tuple[int, int], int] = defaultdict(int)
    for some in shelf.values():
        # What hundreds of documents say is a letterhead, not a copy.
        if 1 < len(some) <= 120:
            for i, a in enumerate(some):
                for b in some[i + 1 :]:
                    shared[a, b] += 1
    out: dict[int, set[int]] = defaultdict(set)
    for (a, b), n in shared.items():
        if n >= 5:
            out[a].add(b)
            out[b].add(a)
    for some in names.values():
        if len(some) <= 60:
            for a in some:
                out[a].update(b for b in some if b != a)
    return out


def note(other: Page, kept: Page) -> tuple[list, bool]:
    """What the page says about a copy, and whether a person has to look at it before it goes."""
    x, y = _level(other, kept)
    if other.scan and not kept.scan:
        # The paper can have a signature or a stamp that the document does not.
        return ["paper", max(1, round(100 * len(x & y) / max(1, len(x))))], True
    extra = len(x - y)
    pictures = bool(other.media) and other.media != kept.media
    if extra:
        return ["more", max(1, round(100 * extra / len(x)))], True
    if pictures:
        return ["pictures"], True
    if other.entry.ext != kept.entry.ext:
        return ["format", other.entry.ext[1:]], True
    if x == y and other.words == kept.words:
        return ["same_text"], False
    return ["inside", max(1, round(100 * len(x) / max(1, len(y))))], False


def group(entries: dict[int, Entry], seen: dict[int, dict]) -> list[Group]:
    all_pages = sorted(pages(entries, seen), key=lambda p: (p.scan, -p.when, p.entry.path))
    near = _near(all_pages)
    taken: set[int] = set()
    out: list[Group] = []
    for k, kept in enumerate(all_pages):
        if k in taken:
            continue
        some = [j for j in sorted(near.get(k, ())) if j not in taken and j != k and related(all_pages[j], kept)]
        if not some:
            continue
        others = [all_pages[j] for j in some]
        g = Group("versions", [kept.entry.id, *(p.entry.id for p in others)], keep=kept.entry.id, sure=False, title=kept.entry.name, size=sum(p.entry.size for p in others), why="newest")
        for p in others:
            g.notes[p.entry.id], look = note(p, kept)
            if look:
                g.careful.append(p.entry.id)
        if any(p.words > kept.words * 1.1 for p in others):
            g.notes[kept.entry.id] = ["shorter", max(p.words for p in others) - kept.words]
        out.append(g)
        taken |= {k, *some}
    done = {i for g in out for i in g.entries}
    out += _scans(entries, seen, done)
    done |= {i for g in out for i in g.entries}
    return out + _by_name(entries, seen, done)


def _scans(entries: dict[int, Entry], seen: dict[int, dict], done: set[int]) -> list[Group]:
    """Scanned PDFs have no text, so their pages are compared by how they look."""
    by_pages: dict[int, list[int]] = defaultdict(list)
    for i, x in seen.items():
        if x.get("scan") and i not in done and not x.get("words", 0) >= 20:
            by_pages[x["pages"]].append(i)
    out = []
    for some in by_pages.values():
        some.sort(key=lambda i: -entries[i].mtime)
        shown = {i: [base64.b64decode(p) for p in seen[i]["scan"]] for i in some}
        left = list(some)
        while left:
            a = left.pop(0)
            same = [b for b in left if all(sum(abs(x - y) for x, y in zip(p, q, strict=True)) / len(p) < 2.5 for p, q in zip(shown[a], shown[b], strict=True))]
            if same:
                left = [b for b in left if b not in same]
                out.append(Group("versions", [a, *same], keep=a, sure=False, title=entries[a].name, size=sum(entries[b].size for b in same),
                                 why="newest", notes={b: ["scan"] for b in same}, careful=same))
    return out


def _by_name(entries: dict[int, Entry], seen: dict[int, dict], done: set[int]) -> list[Group]:
    """For what could not be read, the name is all there is."""
    works: dict[tuple[str, str, str, str], list[Entry]] = defaultdict(list)
    for i, x in seen.items():
        e = entries[i]
        if i in done or e.ext not in WRITTEN | PLAIN or x.get("state") == "damaged" or x.get("words", 0) >= 20:
            continue
        if base := _name(e):
            works[e.source, e.folder, base, e.ext].append(e)
    out = []
    for some in works.values():
        # Without reading them, at least one name has to say that it is a version.
        if len(some) > 1 and len({e.name.lower() for e in some}) > 1:
            some.sort(key=lambda e: -e.mtime)
            others = [e.id for e in some[1:]]
            out.append(Group("versions", [e.id for e in some], keep=some[0].id, sure=False, title=some[0].name, size=sum(e.size for e in some[1:]),
                             why="newest", notes={i: ["by_name"] for i in others}, careful=others))
    return out
