"""The only code that takes files away. It always checks again, always leaves one copy and always uses the trash."""

import contextlib
import json
import os
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from send2trash import send2trash

from criba import rclone, reader
from criba.find import Group, equal
from criba.hashes import of_stream, read
from criba.sources import Entry, Source


class RefusedError(Exception):
    """Why a file stays. The text is a key that the page translates."""


def check(groups: list[Group], chosen: set[int]) -> None:
    """Nobody can ask to lose every copy of something."""
    for g in groups:
        if g.kind == "twins" and chosen.issuperset(g.entries):
            raise RefusedError("all_copies")
        if g.kind in ("photos", "versions", "inside", "films") and chosen.issuperset(g.entries):
            raise RefusedError("all_copies")
        if g.kind == "folders" and all(chosen.issuperset(s) or not s for s in g.sets):
            raise RefusedError("all_copies")


def now(entry: Entry, source: Source) -> Entry | None:
    """The file as it is at this moment."""
    if source.local:
        path = source.file(entry.path)
        if not path.is_file() or path.is_symlink():
            return None
        info = path.stat()
        # Without its old fingerprint: before removing, the content is read again.
        return Entry(entry.source, entry.path, info.st_size, info.st_mtime, {}, entry.cloud_only, entry.mine)
    f = rclone.stat(source.root, entry.path)
    if not f or f.get("IsDir"):
        return None
    return Entry(entry.source, entry.path, f["Size"], rclone.when(f["ModTime"]), {k.lower(): v.lower() for k, v in (f.get("Hashes") or {}).items() if v}, mine=entry.mine)


def prints(entry: Entry, source: Source) -> dict[str, str]:
    return of_stream(read(source.file(entry.path)) if source.local else rclone.content(source.root, entry.path))


def proven(victim: Entry, kept: Entry, sources: dict[str, Source]) -> bool:
    """Same content, or no deletion. When two clouds publish different fingerprints, the files are read to compare them."""
    a, b = sources[victim.source], sources[kept.source]
    if a.local and b.local and os.path.samefile(a.file(victim.path), b.file(kept.path)):
        raise RefusedError("same_file")
    answer = equal(victim, kept)
    if answer is None:
        if victim.size != kept.size:
            return False
        victim.hashes = victim.hashes or prints(victim, a)
        if equal(victim, kept) is None:
            kept.hashes = {**kept.hashes, **prints(kept, b)}
        if equal(victim, kept) is None:
            victim.hashes = {**victim.hashes, **prints(victim, a)}
        answer = equal(victim, kept)
    return bool(answer)


def keepers(groups: list[Group], chosen: set[int]) -> dict[int, list[int]]:
    """For each file that goes because it is repeated, the copies that stay."""
    out: dict[int, list[int]] = {}
    for g in groups:
        if g.kind == "twins":
            stay = [i for i in g.entries if i not in chosen]
            out |= {i: stay for i in g.entries if i in chosen}
    return out


def take(
    chosen: list[int], groups: list[Group], entries: dict[int, Entry], sources: dict[str, Source], tick: Callable[[int, int], None], stop: Callable[[], bool]
) -> tuple[list[int], list[tuple[int, str]]]:
    asked = set(chosen)
    check(groups, asked)
    stay = keepers(groups, asked)
    stay |= folder_keepers(groups, asked, entries)
    # What only looks alike cannot be compared byte by byte, but what stays has to be there, untouched.
    alike = {i: (g.kind, [k for k in g.entries if k not in asked]) for g in groups if g.kind in ("photos", "versions", "inside", "films") for i in g.entries if i in asked}
    reasons = {i: g.kind for g in groups for i in g.entries if i in asked}
    done: list[int] = []
    kept: list[tuple[int, str]] = []
    log = (rclone.home() / "removed.jsonl").open("a", encoding="utf8")
    with log:
        for n, i in enumerate(chosen):
            tick(n, len(chosen))
            if stop():
                break
            entry = entries[i]
            source = sources[entry.source]
            try:
                if i in alike and i not in stay:
                    _stays(entry, alike[i][0], [entries[k] for k in alike[i][1]], sources)
                _one(entry, source, [entries[k] for k in stay.get(i, [])], i in stay, sources)
            except RefusedError as e:
                kept.append((i, str(e)))
                continue
            except (OSError, rclone.CloudError) as e:
                kept.append((i, f"error: {e}"[:200]))
                continue
            done.append(i)
            full = str(Path(source.root, entry.path)) if source.local else ""
            line = {"when": time.time(), "source": source.name, "path": entry.path, "size": entry.size, "why": reasons.get(i, ""), "full": full, "service": source.service}
            log.write(json.dumps(line, ensure_ascii=False) + "\n")
            log.flush()
    tick(len(chosen), len(chosen))
    return done, kept


def _stays(entry: Entry, kind: str, others: list[Entry], sources: dict[str, Source]) -> None:
    for other in others:
        here = now(other, sources[other.source])
        if not here or here.size != other.size or abs(here.mtime - other.mtime) > 2:
            continue
        a, b = sources[entry.source], sources[other.source]
        if kind != "inside" or not a.local or not b.local:
            return
        with contextlib.suppress(reader.Damaged, reader.Locked, ValueError):
            found = reader.essence(a.file(entry.path))
            if found and found == reader.essence(b.file(other.path)):
                return
    raise RefusedError("keeper_gone")


def folder_keepers(groups: list[Group], asked: set[int], entries: dict[int, Entry]) -> dict[int, list[int]]:
    """In a repeated folder, each file answers to the one that has its same place in the folder that stays."""
    out: dict[int, list[int]] = {}
    for g in groups:
        if g.kind != "folders":
            continue
        places = [{entries[i].path[len(f) + 1 :].lower(): i for i in s} for (_, f), s in zip(g.folders, g.sets, strict=True)]
        for place in places:
            for rel, i in place.items():
                if i in asked:
                    out[i] = [p[rel] for p in places if p[rel] not in asked]
    return out


def _one(entry: Entry, source: Source, others: Iterable[Entry], repeated: bool, sources: dict[str, Source]) -> None:
    if source.look_only:
        raise RefusedError("look_only")
    if not source.can_trash:
        raise RefusedError("no_trash")
    if not entry.mine:
        raise RefusedError("not_mine")
    fresh = now(entry, source)
    if fresh is None:
        raise RefusedError("gone")
    if fresh.size != entry.size or abs(fresh.mtime - entry.mtime) > 2:
        raise RefusedError("changed")
    if repeated:
        for other in others:
            same = now(other, sources[other.source])
            if same and proven(fresh, same, sources):
                break
        else:
            raise RefusedError("not_equal")
    if source.local:
        send2trash(str(Path(source.root, entry.path)))
    else:
        try:
            rclone.trash(source.root, source.service, entry.path)
        except rclone.CloudError:
            # The service may have done it and only its answer was lost.
            if now(entry, source) is not None:
                raise


def empty_folder(source: Source, folder: str) -> None:
    """Only if it is still empty. An empty folder has nothing to recover."""
    path = source.file(folder)
    for base, folders, files in os.walk(path, topdown=False):
        if files:
            raise RefusedError("changed")
        for f in folders:
            os.rmdir(os.path.join(base, f))
    path.rmdir()
