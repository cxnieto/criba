"""Takes files back out of the trash of this computer."""

import os
import shutil
import sys
from pathlib import Path
from urllib.parse import unquote


class NotThereError(Exception):
    pass


def restore(path: Path, size: int) -> None:
    """Puts back what was at this path. It never writes on top of another file."""
    if path.exists():
        raise NotThereError("taken")
    if sys.platform == "win32":
        _windows(path, size)
    elif sys.platform == "darwin":
        raise NotThereError("by_hand")
    else:
        _linux(path, size)
    if not path.exists():
        raise NotThereError("not_in_trash")


def _linux(path: Path, size: int) -> None:
    from send2trash import plat_other as trash

    homes = [Path(os.fsdecode(trash.HOMETRASH_B))]
    top = path.parent
    while not top.exists():
        top = top.parent
    while not os.path.ismount(top):
        top = top.parent
    homes += [top / f".Trash-{os.getuid()}", top / ".Trash" / str(os.getuid())]
    for home in homes:
        for info in sorted((home / "info").glob("*.trashinfo"), key=lambda p: -p.stat().st_mtime) if (home / "info").is_dir() else ():
            line = next((x for x in info.read_text("utf8", "replace").splitlines() if x.startswith("Path=")), "")
            was = Path(unquote(line[5:]))
            was = was if was.is_absolute() else top / was
            file = home / "files" / info.name.removesuffix(".trashinfo")
            if was == path and file.is_file() and file.stat().st_size == size:
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(file, path)
                info.unlink()
                return


def _windows(path: Path, size: int) -> None:
    import time

    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    try:
        items = win32com.client.Dispatch("Shell.Application").NameSpace(10).Items()
        found = []
        for i in range(items.Count):
            item = items.Item(i)
            origin = str(item.ExtendedProperty("System.Recycle.DeletedFrom") or "")
            # Explorer may hide the ending of the name, so the real one is taken from the file in the bin.
            name = item.Name if item.Name.lower().endswith(path.suffix.lower()) else item.Name + Path(item.Path).suffix
            if os.path.normcase(os.path.join(origin, name)) == os.path.normcase(str(path)) and os.path.getsize(item.Path) == size:
                found.append((str(item.ExtendedProperty("System.Recycle.DateDeleted") or ""), i))
        if not found:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        items.Item(max(found)[1]).InvokeVerb("undelete")
        for _ in range(50):
            if path.exists():
                return
            time.sleep(0.1)
    finally:
        pythoncom.CoUninitialize()
