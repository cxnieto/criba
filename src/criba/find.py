"""Decides what is repeated, what is junk and what is worth a look. It deletes nothing."""

import hashlib
import re
import time
import zipfile
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from criba.projects import base_name, find
from criba.sources import Entry, Source

DAY = 86400
MIN_SIZE = 1024


@dataclass
class Group:
    kind: str
    entries: list[int]
    keep: int | None = None
    sure: bool = True
    title: str = ""
    size: int = 0
    why: str = ""
    folders: list[tuple[str, str]] = field(default_factory=list)
    sets: list[list[int]] = field(default_factory=list)
    # What to say about each file, and the ones that nobody should mark without looking.
    notes: dict[int, list] = field(default_factory=dict)
    careful: list[int] = field(default_factory=list)
    id: int = 0


def equal(a: Entry, b: Entry) -> bool | None:
    """True or False when both clouds publish the same kind of fingerprint, None when they do not."""
    if a.size != b.size:
        return False
    if a.ref and a.ref == b.ref and a.source == b.source:
        return None
    for kind in ("sha256", "sha1", "md5", "quickxor", "dropbox"):
        if (x := a.hashes.get(kind)) and (y := b.hashes.get(kind)):
            return x == y
    return None


def alike_name(name: str) -> str:
    stem, dot, ext = name.lower().rpartition(".")
    return base_name(stem or ext) + (dot + ext if stem else "")


def twins(entries: Iterable[Entry]) -> list[tuple[list[Entry], bool]]:
    """Files with the same content. The second value says whether it is proven or only looks so by name and size."""
    by_size: dict[int, list[Entry]] = defaultdict(list)
    for e in entries:
        by_size[e.size].append(e)
    out = []
    for same in by_size.values():
        if len(same) < 2:
            continue
        seen: set[tuple[int, int]] = set()
        # A fingerprint leads to its class. A local file has all of them, so it joins two clouds that do not speak alike.
        homes: dict[tuple[str, str], list[Entry]] = {}
        classes: list[list[Entry]] = []
        for e in sorted(same, key=lambda e: -len(e.hashes)):
            if e.ref:
                if e.ref in seen:
                    continue
                seen.add(e.ref)
            marks = [(kind, value) for kind, value in e.hashes.items() if value]
            home = next((homes[m] for m in marks if m in homes), None)
            if home is None:
                home = []
                classes.append(home)
            home.append(e)
            for m in marks:
                homes.setdefault(m, home)
        out += _by_name(classes)
    return out


def _by_name(classes: list[list[Entry]]) -> list[tuple[list[Entry], bool]]:
    """Two clouds with no fingerprint in common can still have the same file. The name says which ones to read later."""
    joined: list[tuple[list[Entry], bool]] = []
    # For each name, the groups by the kinds of fingerprint that they already have. Only the ones with none in common join.
    waiting: dict[str, dict[frozenset[str], list[int]]] = defaultdict(lambda: defaultdict(list))
    for c in classes:
        kinds, names = frozenset(k for e in c for k, v in e.hashes.items() if v), {alike_name(e.name) for e in c}
        spot = next((spots.pop() for n in names for k, spots in waiting[n].items() if spots and not k & kinds), None)
        if spot is None:
            spot = len(joined)
            joined.append((list(c), True))
        else:
            before = joined[spot][0]
            kinds |= {k for e in before for k, v in e.hashes.items() if v}
            names |= {alike_name(e.name) for e in before}
            for n in names:
                for spots in waiting[n].values():
                    if spot in spots:
                        spots.remove(spot)
            joined[spot] = ([*before, *c], False)
        for n in names:
            waiting[n][kinds].append(spot)
    return [(some, sure) for some, sure in joined if len(some) > 1]


COPY = re.compile(r"\(\d+\)|\bcopia\b|\bcopy\b|- copy|\bcopia de\b", re.I)
PASSING = re.compile(r"(^|/)(downloads|descargas|temp|tmp|whatsapp[^/]*|desktop|escritorio|backup[^/]*|respaldo[^/]*|old|viejo)(/|$)", re.I)


REASONS = ("others", "main", "name", "folder", "deep", "oldest", "short")


def _rank(e: Entry, main: str | None) -> tuple:
    return (not e.mine, e.source != main, bool(COPY.search(e.name)), bool(PASSING.search(e.path)), -min(e.path.count("/"), 3), e.mtime, len(e.path))


def best(entries: list[Entry], main: str | None) -> tuple[Entry, str]:
    """Which copy to keep, and why. Their content is the same, so what decides is where each one is."""
    order = sorted(entries, key=lambda e: _rank(e, main))
    first, second = _rank(order[0], main), _rank(order[1], main)
    return order[0], next((why for why, a, b in zip(REASONS, first, second, strict=True) if a != b), "short")


def mirrored(sources: list[Source], by_source: dict[str, list[Entry]]) -> list[tuple[str, str]]:
    """The same cloud added twice, as a folder and as an account. Deleting 'one copy' there would delete both."""
    out = []
    for i, a in enumerate(sources):
        for b in sources[i + 1 :]:
            if a.service != b.service or a.service == "none":
                continue
            x, y = ({(e.path, e.size) for e in by_source[s.id]} for s in (a, b))
            if x and y and len(x & y) >= 0.5 * min(len(x), len(y)):
                out.append((a.id, b.id))
    return out


TEMP = re.compile(r"(^~\$.*|^thumbs\.db$|^\.ds_store$|^\._.*|.*\.(tmp|temp|crdownload|part|partial|download))$", re.I)
INSTALLER = {".exe", ".msi", ".msix", ".msixbundle", ".dmg", ".pkg", ".iso", ".apk", ".deb", ".appimage"}
PACKED = {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz"}
WRITTEN = {".doc", ".docx", ".pdf", ".ppt", ".pptx", ".xls", ".xlsx", ".txt", ".md", ".psd", ".odt"}
SHOT = re.compile(r"(screenshot|screen shot|captura|screen_recording)", re.I)
KEEP_EMPTY = {".gitkeep", ".keep", "__init__.py", "py.typed", ".nojekyll", ".nomedia"}
FROM_CLOUD = re.compile(r"(^|/)(\.trash[^/]*|\$recycle\.bin|system volume information)/", re.I)


def unpacked(zip_path: Entry, source: Source, sizes: dict[str, int]) -> bool:
    """Whether everything a .zip has is already out, next to it, with the same size."""
    if not source.local or zip_path.cloud_only or zip_path.ext != ".zip":
        return False
    stem = zip_path.path[:-4]
    near = f"{zip_path.folder}/" if zip_path.folder else ""
    try:
        with zipfile.ZipFile(source.file(zip_path.path)) as z:
            inside = [(i.filename.replace("\\", "/"), i.file_size) for i in z.infolist() if not i.is_dir()]
    except (OSError, zipfile.BadZipFile, ValueError, NotImplementedError):
        return False
    return bool(inside) and any(all(sizes.get(f"{base}{name}") == size for name, size in inside) for base in (f"{stem}/", near))


def review(sources: list[Source], entries: list[Entry], empty: dict[str, list[str]], main: str | None, now: float | None = None) -> tuple[list[Group], dict]:
    now = now or time.time()
    by_id = {s.id: s for s in sources}
    by_source: dict[str, list[Entry]] = {s.id: [] for s in sources}
    entries = [e for e in entries if not FROM_CLOUD.search(e.path)]
    for e in entries:
        by_source[e.source].append(e)
    mirrors = mirrored(sources, by_source)
    hidden = {b for _, b in mirrors}

    groups: list[Group] = []
    busy: set[int] = set()
    in_project: set[int] = set()
    projects: list[tuple[str, str, list[Entry]]] = []
    for s in sources:
        if s.id in hidden:
            continue
        roots, made = find(by_source[s.id])
        spots: dict[str, list[Entry]] = {m: [] for m in made}
        homes: dict[str, list[Entry]] = {r: [] for r in roots}
        for e in by_source[s.id]:
            parts = e.path.split("/")
            above = ["/".join(parts[:i]) for i in range(1, len(parts))]
            if m := next((a for a in above if a in spots), None):
                spots[m].append(e)
                busy.add(e.id)
            elif r := next((a for a in above if a in homes), None):
                homes[r].append(e)
                in_project.add(e.id)
        for m, inside in spots.items():
            if inside:
                groups.append(Group("made", [e.id for e in inside], size=sum(e.size for e in inside), title=m, why=m.rsplit("/", 1)[-1].lower(), folders=[(s.id, m)]))
        projects += [(s.id, r, inside) for r, inside in homes.items() if inside]
        for folder in empty.get(s.id, []):
            above = folder.split("/")
            if any("/".join(above[:i]) in {*empty[s.id], *homes, *spots} for i in range(1, len(above) + (folder in homes))):
                continue
            groups.append(Group("empty", [], title=folder, folders=[(s.id, folder)]))

    # Whole projects that are twice, by names and sizes.
    copies: dict[str, list[tuple[str, str, list[Entry]]]] = defaultdict(list)
    for sid, root, inside in projects:
        listed = sorted((e.path[len(root) + 1 :], e.size) for e in inside if not e.path[len(root) + 1 :].startswith(".git/"))
        if len(listed) > 3:
            copies[hashlib.sha256(repr(listed).encode()).hexdigest()].append((sid, root, inside))
    for same in copies.values():
        if len(same) > 1:
            size = sum(e.size for _, _, inside in same[1:] for e in inside)
            groups.append(Group("project", [], sure=False, title=same[0][1], size=size, folders=[(a, b) for a, b, _ in same]))

    usable = [e for e in entries if e.source not in hidden and e.id not in busy and e.id not in in_project]
    sizes: dict[str, dict[str, int]] = {s.id: {e.path: e.size for e in by_source[s.id]} for s in sources}
    for e in usable:
        s = by_id[e.source]
        age = (now - e.mtime) / DAY if e.mtime else 0
        kind = None
        if TEMP.match(e.name):
            # A file that changed today may still be in use.
            kind = "temp" if age > 1 else None
        elif e.size == 0:
            kind = "zero" if e.name.lower() not in KEEP_EMPTY else None
        elif e.ext in PACKED and unpacked(e, s, sizes[s.id]):
            kind = "unpacked"
        elif e.ext in INSTALLER and e.size > 1 << 20 and age > 60 and PASSING.search(e.path):
            kind = "installer"
        if kind:
            groups.append(Group(kind, [e.id], size=e.size, title=e.name))
            busy.add(e.id)
    usable = [e for e in usable if e.id not in busy]

    found = [(g, sure) for g, sure in twins(e for e in usable if e.size)]
    whole = same_folders(usable, found)
    covered: set[int] = set()
    for folders in whole:
        sets = [[e.id for e in inside] for _, _, inside in folders]
        order = sorted(range(len(folders)), key=lambda i: folder_rank(folders[i], main))
        folders, sets = [folders[i] for i in order], [sets[i] for i in order]
        size = sum(e.size for e in folders[0][2])
        title, names = folders[0][1].rsplit("/", 1)[-1], [(a, b) for a, b, _ in folders]
        groups.append(Group("folders", [i for s in sets for i in s], keep=0, title=title, size=size * (len(folders) - 1), folders=names, sets=sets))
        covered |= {i for s in sets for i in s}
    for same, sure in found:
        if same[0].size < MIN_SIZE or all(e.id in covered for e in same):
            continue
        keep, why = best(same, main)
        order = [keep, *sorted((e for e in same if e is not keep), key=lambda e: (e.source, e.path))]
        groups.append(Group("twins", [e.id for e in order], keep=keep.id, sure=sure, title=keep.name, size=keep.size * (len(same) - 1), why=why))
        covered |= {e.id for e in same}

    lone = [e for e in usable if e.id not in covered]
    for e in lone:
        age = (now - e.mtime) / DAY if e.mtime else 0
        if SHOT.search(e.name) and age > 180:
            groups.append(Group("shots", [e.id], sure=False, title=e.name, size=e.size))
        elif e.size > 200 << 20 and age > 365:
            groups.append(Group("big", [e.id], sure=False, title=e.name, size=e.size))

    return groups, {"mirrors": mirrors, "projects": len(projects), "usable": [e.id for e in usable]}


def folder_rank(folder: tuple[str, str, list[Entry]], main: str | None) -> tuple:
    sid, path, inside = folder
    return (not all(e.mine for e in inside), sid != main, bool(COPY.search(path)), bool(PASSING.search(f"{path}/")), min(e.mtime for e in inside), len(path))


def same_folders(entries: list[Entry], found: list[tuple[list[Entry], bool]]) -> list[list[tuple[str, str, list[Entry]]]]:
    """Folders that are whole copies of each other, so nobody has to go through them file by file."""
    label = {e.id: i for i, (same, sure) in enumerate(found) if sure for e in same}
    tree: dict[tuple[str, str], list[Entry]] = defaultdict(list)
    for e in entries:
        parts = e.path.split("/")
        for i in range(1, len(parts)):
            tree[e.source, "/".join(parts[:i])].append(e)
    marks: dict[tuple, list[tuple[str, str, list[Entry]]]] = defaultdict(list)
    for (sid, folder), inside in tree.items():
        if len(inside) > 1 and all(e.id in label for e in inside):
            marks[tuple(sorted((e.path[len(folder) + 1 :].lower(), label[e.id]) for e in inside))].append((sid, folder, inside))
    out = []
    taken: set[tuple[str, str]] = set()
    for same in sorted(marks.values(), key=lambda g: min(f.count("/") for _, f, _ in g)):
        free = [f for f in same if not any((f[0], "/".join(f[1].split("/")[:i])) in taken for i in range(1, f[1].count("/") + 1))]
        if len(free) > 1:
            out.append(free)
            taken |= {(sid, folder) for sid, folder, _ in free}
    return out
