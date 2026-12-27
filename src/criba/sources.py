"""Where files live: folders of this computer and accounts reached through rclone."""

import json
import os
import re
import stat
import string
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from criba import rclone

# Windows marks this way the files that are only in the cloud. Opening one would download it.
CLOUD_ONLY = 0x1000 | 0x40000 | 0x400000


@dataclass(slots=True)
class Entry:
    source: str
    path: str
    size: int
    mtime: float
    hashes: dict[str, str] = field(default_factory=dict)
    cloud_only: bool = False
    mine: bool = True
    ref: tuple[int, int] | None = None
    id: int = 0

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def folder(self) -> str:
        return self.path.rsplit("/", 1)[0] if "/" in self.path else ""

    @property
    def ext(self) -> str:
        return PurePosixPath(self.name).suffix.lower()


@dataclass
class Source:
    id: str
    name: str
    kind: str  # folder or account
    service: str  # drive, onedrive, dropbox, icloud or none
    root: str  # a path, or the name of the rclone remote
    look_only: bool = False

    @property
    def local(self) -> bool:
        return self.kind == "folder"

    def file(self, path: str) -> Path:
        full = Path(self.root, *PurePosixPath(path).parts)
        if ".." in PurePosixPath(path).parts or not full.is_relative_to(self.root):
            raise ValueError("path outside its folder")
        return long(full)

    @property
    def can_trash(self) -> bool:
        return (self.service == "drive" or fixed(self.root)) if self.local else self.service in rclone.TRASH


def long(path: Path) -> Path:
    """Windows refuses paths of more than 260 letters unless they are written this way."""
    text = str(path)
    if sys.platform != "win32" or len(text) < 240 or text.startswith("\\\\?\\"):
        return path
    return Path("\\\\?\\UNC\\" + text[2:] if text.startswith("\\\\") else "\\\\?\\" + text)


def fixed(root: str) -> bool:
    """USB sticks and network folders have no recycle bin: Windows would delete for good."""
    if sys.platform != "win32":
        return True
    import ctypes

    return ctypes.windll.kernel32.GetDriveTypeW(Path(root).anchor) == 3


def walk(source: Source, tick: Callable[[int], None], empty: list[str], closed: list[str] | None = None) -> Iterator[Entry]:
    """Every file of a place. `closed` gets the folders that could not be opened."""
    yield from (_folder(source, tick, empty, closed if closed is not None else []) if source.local else _account(source, tick))


def _folder(source: Source, tick: Callable[[int], None], empty: list[str], closed: list[str]) -> Iterator[Entry]:
    count = 0
    # Google's drive letter does not say which files are only in the cloud, so none is opened without asking.
    streamed = source.service == "drive" and sys.platform == "win32"

    def visit(folder: Path, rel: str) -> Iterator[Entry]:
        nonlocal count
        found = False
        try:
            items = sorted(os.scandir(long(folder)), key=lambda e: e.name)
        except OSError:
            # A disk that was unplugged halfway looks like an empty one: better to stop than to compare half.
            if not rel or not Path(source.root).is_dir():
                raise
            closed.append(rel[:-1])
            return
        for item in items:
            path = f"{rel}{item.name}"
            try:
                info = item.stat(follow_symlinks=False)
                attrs = getattr(info, "st_file_attributes", 0)
                # Links and junctions lead to files that are counted somewhere else.
                if item.is_symlink() or item.is_junction():
                    found = True
                    continue
                if item.is_dir(follow_symlinks=False):
                    before = count
                    yield from visit(folder / item.name, f"{path}/")
                    found = found or count > before or path not in empty
                    continue
                found = True
                if not stat.S_ISREG(info.st_mode):
                    continue
            except OSError:
                found = True
                continue
            count += 1
            if count % 500 == 0:
                tick(count)
            yield Entry(source.id, path, info.st_size, info.st_mtime, cloud_only=streamed or bool(attrs & CLOUD_ONLY), ref=(info.st_dev, info.st_ino) if info.st_ino else None)
        if not found and rel:
            empty.append(rel[:-1])

    yield from visit(Path(source.root), "")
    tick(count)


def _account(source: Source, tick: Callable[[int], None]) -> Iterator[Entry]:
    count = 0
    owner = rclone.owner(source.root) if source.service == "drive" else None
    for f in rclone.listing(source.root, source.service):
        count += 1
        if count % 200 == 0:
            tick(count)
        meta = f.get("Metadata") or {}
        yield Entry(
            source.id, f["Path"], f["Size"], rclone.when(f["ModTime"]), {k.lower(): v.lower() for k, v in (f.get("Hashes") or {}).items() if v},
            mine=not (owner and meta.get("owner") and meta["owner"].lower() != owner.lower()),
        )
    tick(count)


def service_of(path: Path) -> str:
    """Which cloud keeps this folder in sync, if any."""
    for found in suggestions():
        if path == Path(found["root"]) or path.is_relative_to(found["root"]):
            return found["service"]
    return "none"


def suggestions() -> list[dict[str, str]]:
    """Cloud folders that are already on this computer."""
    out: dict[str, dict[str, str]] = {}

    def add(root: str | Path | None, name: str, service: str) -> None:
        if root and Path(root).is_dir():
            out.setdefault(str(Path(root)).lower(), {"root": str(Path(root)), "name": name, "service": service})

    home = Path.home()
    for key in ("OneDriveConsumer", "OneDriveCommercial", "OneDrive"):
        if root := os.environ.get(key):
            add(root, Path(root).name, "onedrive")
    for folder in home.glob("OneDrive*"):
        add(folder, folder.name, "onedrive")
    names = ("My Drive", "Mi unidad")
    if sys.platform == "win32":
        for letter in string.ascii_uppercase[3:]:
            for name in names:
                add(f"{letter}:\\{name}", f"Google Drive ({letter}:)", "drive")
    for base in (home, home / "Google Drive", *home.glob("Library/CloudStorage/GoogleDrive-*")):
        for name in names:
            add(base / name, "Google Drive", "drive")
    for info in (Path(os.environ.get(k, "?")) / "Dropbox" / "info.json" for k in ("APPDATA", "LOCALAPPDATA")):
        if info.is_file():
            for account in json.loads(info.read_text("utf8")).values():
                add(account.get("path"), "Dropbox", "dropbox")
    add(home / "iCloudDrive", "iCloud Drive", "icloud")
    return list(out.values())


def clean_name(text: str) -> str:
    return re.sub(r"[^\w .@+-]", "", text).strip()[:60]
