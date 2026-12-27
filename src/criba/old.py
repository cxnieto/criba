"""Word, Excel and PowerPoint files from before 2007, without needing Office."""

import io
import re
import struct
from pathlib import Path


class ProtectedError(Exception):
    pass


def text(path: Path, ext: str) -> list[str]:
    if ext == ".xls":
        return _excel(path)
    import olefile

    with olefile.OleFileIO(path) as ole:
        if ole.exists("EncryptedPackage") or ole.exists("EncryptedSummary"):
            raise ProtectedError
        if ext == ".doc":
            return _word(ole)
        return _slides(ole.openstream("PowerPoint Document").read())


def _word(ole) -> list[str]:
    """The text is in pieces, and a table says where each one is and how it is written."""
    main = ole.openstream("WordDocument").read()
    flags = struct.unpack_from("<H", main, 0x0A)[0]
    if flags & 0x100:
        raise ProtectedError
    table = ole.openstream("1Table" if flags & 0x200 else "0Table").read()
    length = sum(struct.unpack_from("<8i", main, 0x4C))
    start, size = struct.unpack_from("<2I", main, 0x01A2)
    clx, at = table[start : start + size], 0
    while at < len(clx) and clx[at] == 1:
        at += 3 + struct.unpack_from("<H", clx, at + 1)[0]
    if at >= len(clx) or clx[at] != 2:
        raise ValueError("pieces")
    body = clx[at + 5 : at + 5 + struct.unpack_from("<I", clx, at + 1)[0]]
    count = (len(body) - 4) // 12
    ends = struct.unpack_from(f"<{count + 1}I", body)
    out = []
    for i in range(count):
        spot = struct.unpack_from("<I", body, 4 * (count + 1) + 8 * i + 2)[0]
        letters = ends[i + 1] - ends[i]
        if spot & 0x40000000:
            spot = (spot & 0x3FFFFFFF) // 2
            out.append(main[spot : spot + letters].decode("cp1252", "replace"))
        else:
            out.append(main[spot : spot + 2 * letters].decode("utf-16-le", "replace"))
    whole = "".join(out)[: length or None]
    # A field has its instruction and then what it shows. Only the second is text.
    whole = re.sub(r"\x13[^\x13-\x15]*\x14([^\x13-\x15]*)\x15|\x13[^\x13-\x15]*\x15", r"\1", whole)
    return [re.sub(r"[\x00-\x08\x0e-\x1f]", "", p) for p in re.split(r"[\r\x07\x0b\x0c]", whole)]


def _slides(data: bytes) -> list[str]:
    out: list[str] = []
    todo = [(0, len(data))]
    while todo:
        at, end = todo.pop()
        while at + 8 <= end:
            kind, name, size = struct.unpack_from("<HHI", data, at)
            at += 8
            stop = min(end, at + size)
            # 1016 is the template, with its "click to add a title". 4000 and 4008 are text.
            if kind & 15 == 15 and name != 1016:
                todo.append((stop, end))
                end = stop
                continue
            if name in (4000, 4008):
                out += data[at:stop].decode("utf-16-le" if name == 4000 else "cp1252", "replace").replace("\x0b", "\r").split("\r")
            at = stop
    return [x for x in out if x != "*"]


def _excel(path: Path) -> list[str]:
    import xlrd

    try:
        book = xlrd.open_workbook(path, on_demand=True, logfile=io.StringIO())
    except xlrd.XLRDError as e:
        if "encrypted" in str(e).lower():
            raise ProtectedError from e
        raise ValueError(str(e)[:80]) from e
    out = []
    for sheet in book.sheets():
        for r in range(sheet.nrows):
            out.append(" | ".join(_cell(c.value) for c in sheet.row(r) if c.value != ""))
    book.release_resources()
    return out


def _cell(value: object) -> str:
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)
