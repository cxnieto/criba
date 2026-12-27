"""Opens files and says what is inside. Runs apart from the rest: a file that hangs or breaks a decoder takes down only this process.

Each line of the input is a question in JSON, and each line of the output its answer.
"""

import base64
import contextlib
import hashlib
import html
import json
import re
import sys
import tempfile
import zipfile
import zlib
from array import array
from datetime import datetime
from pathlib import Path

VERSION = 3
MB = 1 << 20
MAX_TEXT = 3_000_000
MAX_PART = 60 * MB

ZIPPED = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".epub", ".zip", ".jar", ".apk", ".cbz"}
PLAIN = {".txt", ".md", ".csv", ".html", ".htm", ".srt", ".tex", ".log", ".json", ".xml"}
OLD_OFFICE = {".doc", ".xls", ".ppt"}
MOVIE = {".mp4", ".m4a", ".m4v", ".mov", ".3gp"}
SOUND = {".mp3", ".flac", ".wav"} | MOVIE
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# How a healthy file of each kind starts.
STARTS: dict[str, tuple[bytes, ...]] = {
    ".jpg": (b"\xff\xd8\xff",), ".png": (b"\x89PNG",), ".gif": (b"GIF8",), ".bmp": (b"BM",), ".tif": (b"II*\0", b"MM\0*"), ".psd": (b"8BPS",), ".webp": (b"RIFF",),
    ".zip": (b"PK\3\4", b"PK\5\6"), ".rar": (b"Rar!",), ".7z": (b"7z\xbc\xaf",), ".gz": (b"\x1f\x8b",), ".doc": (OLE, b"{\\rtf", b"PK\3\4", b"<"), ".flac": (b"fLaC", b"ID3"), ".wav": (b"RIFF", b"RF64"),
    ".ogg": (b"OggS",), ".avi": (b"RIFF",), ".mkv": (b"\x1aE\xdf\xa3",), ".exe": (b"MZ",), ".msi": (OLE,),
}
for new, like in {".jpeg": ".jpg", ".tiff": ".tif", ".xls": ".doc", ".ppt": ".doc", ".opus": ".ogg", ".webm": ".mkv", ".tgz": ".gz", ".dll": ".exe", **dict.fromkeys(ZIPPED - {".zip"}, ".zip")}.items():
    STARTS[new] = STARTS[like]
WORD = re.compile(r"\w+")


class Damaged(Exception):
    pass


class Locked(Exception):
    pass


def blank(path: Path, size: int) -> bool:
    """A file with a size but nothing written: what a crash or a cut copy leaves behind."""
    with path.open("rb") as f:
        for i in range(16):
            f.seek(size * i // 16)
            if f.read(4096).strip(b"\0"):
                return False
        f.seek(max(0, size - 4096))
        return not f.read(4096).strip(b"\0")


def _part(z: zipfile.ZipFile, name: str) -> str:
    # The size that a zip declares can lie, so the limit goes on what is really read.
    with z.open(name) as f:
        data = f.read(MAX_PART + 1)
    if len(data) > MAX_PART:
        raise ValueError("too big")
    return data.decode("utf8", "replace")


def _plain(xml: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", xml))


def _numbered(names: list[str], pattern: str) -> list[str]:
    return sorted((n for n in names if re.fullmatch(pattern, n)), key=lambda n: int(re.findall(r"\d+", n)[-1]))


def _office(z: zipfile.ZipFile, ext: str) -> list[str]:
    names = z.namelist()
    if ext == ".docx":
        parts = ["word/document.xml", *sorted(n for n in names if re.fullmatch(r"word/(header|footer|footnotes|endnotes|comments)\d*\.xml", n))]
        out = []
        for p in parts:
            xml = re.sub(r"<w:(tab|br)\b[^>]*/>", " ", _part(z, p))
            out += [_plain("".join(re.findall(r"<w:t(?:\s[^>]*)?>.*?</w:t>| ", block, re.S))) for block in xml.split("</w:p>")]
        return out
    if ext == ".pptx":
        return [_plain("".join(re.findall(r"<a:t(?:\s[^>]*)?>.*?</a:t>", block, re.S))) for n in _numbered(names, r"ppt/slides/slide\d+\.xml") for block in _part(z, n).split("</a:p>")]
    if ext == ".xlsx":
        shared = [_plain(s) for s in re.findall(r"<si>(.*?)</si>", _part(z, "xl/sharedStrings.xml"), re.S)] if "xl/sharedStrings.xml" in names else []
        out = []
        for n in _numbered(names, r"xl/worksheets/sheet\d+\.xml"):
            for row in re.findall(r"<row\b.*?</row>", _part(z, n), re.S):
                cells = []
                for kind, body in re.findall(r"<c\b([^>]*[^/])>(.*?)</c>", row, re.S):
                    formula = re.search(r"<f\b[^>]*>(.*?)</f>", body, re.S)
                    value = re.search(r"<v>(.*?)</v>", body, re.S)
                    if formula:
                        cells.append("=" + html.unescape(formula[1]))
                    if value and 't="s"' in kind and value[1].isdigit() and int(value[1]) < len(shared):
                        cells.append(shared[int(value[1])])
                    elif value:
                        cells.append(html.unescape(value[1]))
                    elif "<is>" in body:
                        cells.append(_plain(body))
                out.append(" | ".join(cells))
        return out
    if ext == ".epub":
        return [_plain(b) for n in sorted(names) if n.lower().endswith((".xhtml", ".html", ".htm")) for b in _part(z, n).split("</p>")]
    return [_plain(b) for b in re.split(r"</text:(?:p|h)>", _part(z, "content.xml"))]


def _date(text: str) -> float:
    digits = re.sub(r"\D", "", text)[:14]
    try:
        return datetime.strptime(digits, "%Y%m%d%H%M%S").timestamp()
    except ValueError:
        return 0.0


def _pdf(path: Path, key: str | None = None):
    import pypdfium2 as pdfium

    try:
        return pdfium.PdfDocument(path, password=key)
    except pdfium.PdfiumError as e:
        raise (Locked if "password" in str(e).lower() else Damaged)(str(e)) from e


def paragraphs(path: Path, ext: str, key: str | None = None) -> list[str]:
    """The text of a document, piece by piece."""
    if ext in PLAIN:
        raw = path.open("rb").read(MAX_TEXT * 2)
        text = raw.decode("utf-16", "replace") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else None
        if text is None:
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("cp1252", "replace")
        if ext in (".html", ".htm"):
            text = _plain(re.sub(r"(?is)<(script|style)\b.*?</\1>", "", text))
        found = text.splitlines()
    elif ext == ".pdf":
        pdf = _pdf(path, key)
        found = []
        size = 0
        for page in pdf:
            # A word cut at the end of a line is one word.
            text = re.sub(r"(?<=\w)[-\u00ad\ufffe\x02]\s*\n(?=\w)", "", page.get_textpage().get_text_bounded())
            page.close()
            size += len(text)
            found += text.splitlines()
            if size > MAX_TEXT:
                break
        pdf.close()
    elif ext in OLD_OFFICE:
        found = _old(path, ext)
    else:
        with zipfile.ZipFile(path) as z:
            found = _office(z, ext)
    return [p for x in found if (p := " ".join(x.split()))]


def _old(path: Path, ext: str) -> list[str]:
    from criba import old

    with path.open("rb") as f:
        head = f.read(8)
    if head[:4] == b"PK\3\4":
        # A new document with the ending of an old one.
        with zipfile.ZipFile(path) as z:
            return _office(z, ext + "x")
    if head != OLE:
        raise ValueError("other format")
    try:
        return old.text(path, ext)
    except old.ProtectedError as e:
        raise Locked("password") from e


def prints(text: list[str]) -> tuple[int, int, array]:
    """How many words, and a number for every five in a row. Two documents share as many numbers as text."""
    words = WORD.findall(" ".join(text)[:MAX_TEXT].lower())
    runs = {zlib.crc32(" ".join(words[i : i + 5]).encode()) for i in range(max(1, len(words) - 4))} if words else set()
    # In very long ones a part is enough, always the same part so that they can still be compared.
    level = 0
    while len(runs) > 20_000:
        runs = {r for r in runs if zlib.crc32(r.to_bytes(4)) % 4 ** (level + 1) == 0}
        level += 1
    return len(words), level, array("I", sorted(runs))


def span(path: Path, ext: str, size: int) -> tuple[str, list[tuple[int, int]]] | None:
    """Where the sound or the video is, without title, cover or any other label."""
    with path.open("rb") as f:
        head = f.read(12)
        if ext in MOVIE:
            at, found, moov = 0, [], False
            while at + 8 <= size:
                f.seek(at)
                box = f.read(16)
                length, name, start = int.from_bytes(box[:4], "big"), box[4:8], 8
                if length == 1:
                    length, start = int.from_bytes(box[8:16], "big"), 16
                elif length == 0:
                    length = size - at
                if length < start or not re.fullmatch(rb"[ -~\xa9]{4}", name):
                    break
                if at + length > size:
                    raise Damaged("cut")
                moov |= name in (b"moov", b"moof")
                if name == b"mdat":
                    found.append((at + start, at + length))
                at += length
            if found and not moov:
                raise Damaged("unfinished")
            return ("movie", found) if found else None
        if ext == ".wav" and head[:4] == b"RIFF":
            at = 12
            while at + 8 <= size:
                f.seek(at)
                box = f.read(8)
                length = int.from_bytes(box[4:], "little")
                if box[:4] == b"data":
                    return "wav", [(at + 8, min(size, at + 8 + length))]
                at += 8 + length + (length & 1)
            return None
        start, end = 0, size
        if head[:3] == b"ID3":
            f.seek(0)
            tag = f.read(10)
            start = 10 + sum((b & 127) << (7 * (3 - i)) for i, b in enumerate(tag[6:10])) + (10 if tag[5] & 16 else 0)
        if ext == ".flac":
            f.seek(start)
            if f.read(4) != b"fLaC":
                return None
            at = start + 4
            while True:
                f.seek(at)
                box = f.read(4)
                if len(box) < 4:
                    raise Damaged("cut")
                at += 4 + int.from_bytes(box[1:], "big")
                if box[0] & 128:
                    return ("flac", [(at, size)]) if at < size else None
        if ext == ".mp3":
            f.seek(max(0, size - 128))
            if f.read(3) == b"TAG":
                end -= 128
            f.seek(max(0, end - 32))
            foot = f.read(32)
            if foot[:8] == b"APETAGEX":
                end -= int.from_bytes(foot[12:16], "little") + (32 if foot[23] & 128 else 0)
            return ("mp3", [(start, end)]) if end > start else None
    return None


def essence(path: Path) -> str:
    """A fingerprint of what matters: the sound without its labels, or what a compressed file has inside."""
    ext, size = path.suffix.lower(), path.stat().st_size
    if ext in ZIPPED:
        with zipfile.ZipFile(path) as z:
            return "zip:" + _listing(z)
    found = span(path, ext, size)
    if not found:
        return ""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for start, end in found[1]:
            f.seek(start)
            while start < end and (part := f.read(min(MB, end - start))):
                h.update(part)
                start += len(part)
    return f"{found[0]}:{h.hexdigest()}"


def _listing(z: zipfile.ZipFile) -> str:
    return hashlib.sha256(repr(sorted((i.filename.replace("\\", "/"), i.CRC, i.file_size) for i in z.infolist() if not i.is_dir())).encode()).hexdigest()


def _document(path: Path, ext: str, key: str | None = None) -> dict:
    text = paragraphs(path, ext, key)
    count, level, runs = prints(text)
    out: dict = {"words": count, "level": level, "runs": base64.b64encode(zlib.compress(runs.tobytes())).decode() if count else "", "when": 0.0, "media": ""}
    if ext == ".pdf":
        pdf = _pdf(path, key)
        about = pdf.get_metadata_dict(skip_empty=True)
        out["when"] = _date(about.get("ModDate", "") or about.get("CreationDate", ""))
        if count < 15 * len(pdf):
            # Scanned: there is no text to compare, only how each page looks.
            out["scan"] = [_page(pdf[i]) for i in range(min(12, len(pdf)))]
            out["pages"] = len(pdf)
        if not len(pdf):
            raise Damaged("no pages")
        pdf.close()
    elif ext in ZIPPED:
        with zipfile.ZipFile(path) as z:
            if "docProps/core.xml" in z.namelist() and (m := re.search(r"<dcterms:modified[^>]*>([^<]+)", _part(z, "docProps/core.xml"))):
                out["when"] = _date(m[1])
            media = sorted((i.CRC, i.file_size) for i in z.infolist() if re.search(r"(^|/)(media|Pictures|images?)/", i.filename) and not i.is_dir())
            out["media"] = hashlib.sha256(repr(media).encode()).hexdigest()[:16] if media else ""
    return out


def _page(page) -> str:
    image = page.render(scale=160 / max(page.get_size())).to_pil().convert("L").resize((48, 64))
    page.close()
    return base64.b64encode(image.tobytes()).decode()


def study(path: Path, ext: str, see: bool, key: str | None = None) -> dict:
    """What a file is and whether it opens."""
    size = path.stat().st_size
    with path.open("rb") as f:
        head = f.read(1024)
    starts = STARTS.get(ext)
    known = bool(starts) or ext in MOVIE or ext == ".pdf" or ext in (".heic", ".heif", ".mp3")
    if known and not head.strip(b"\0") and blank(path, size):
        raise Damaged("blank")
    if ext in ZIPPED and head.startswith(OLE):
        raise Locked("password")
    if ext == ".pdf" and b"%PDF" not in head:
        raise Damaged("start")
    # A picture with the wrong ending still opens: the decoder decides, not the name.
    picture = ext in PICTURES
    if starts and not picture and not head.startswith(starts):
        raise Damaged("start")
    if picture:
        from criba import photos

        if not see:
            return {"kind": "picture"}
        found = photos.look(path)
        if not found:
            raise Damaged("picture")
        return {"kind": "picture", "look": photos.pack(found)}
    if ext in ZIPPED:
        try:
            with zipfile.ZipFile(path) as z:
                whole = sum(i.file_size for i in z.infolist())
                locked = any(i.flag_bits & 1 for i in z.infolist())
                if locked:
                    raise Locked("password")
                if whole < 400 * MB and whole < max(size, MB) * 200 and (bad := z.testzip()):
                    raise Damaged(f"part {bad}"[:80])
                if ext in (".zip", ".cbz", ".jar", ".apk"):
                    return {"kind": "archive", "essence": "zip:" + _listing(z)}
        except (zipfile.BadZipFile, zlib.error, EOFError) as e:
            raise Damaged("zip") from e
        try:
            return {"kind": "document", **_document(path, ext)}
        except KeyError as e:
            raise Damaged("parts") from e
    if ext == ".pdf" or ext in PLAIN:
        if size > (300 * MB if ext == ".pdf" else 30 * MB):
            return {"kind": "other", "why": "big"}
        return {"kind": "document", **_document(path, ext, key)}
    if ext in OLD_OFFICE:
        return {"kind": "document", **_document(path, ext)} if size < 100 * MB else {"kind": "other", "why": "big"}
    if ext in SOUND:
        found = span(path, ext, size)
        return {"kind": "sound", "span": [found[0], sum(b - a for a, b in found[1])]} if found else {"kind": "other"}
    return {"kind": "other", "why": "unknown"} if not known else {"kind": "other"}


def _unlock(path: Path, ext: str, keys: list[str]) -> dict:
    """Tries the passwords that the person gave. The open copy lives only while it is read."""
    import msoffcrypto

    for key in keys:
        with contextlib.suppress(Locked, Damaged, msoffcrypto.exceptions.FileFormatError, msoffcrypto.exceptions.DecryptionError, msoffcrypto.exceptions.InvalidKeyError, msoffcrypto.exceptions.ParseError):
            if ext == ".pdf":
                return study(path, ext, True, key)
            if ext in ZIPPED - {".zip", ".epub"} or ext in OLD_OFFICE:
                with path.open("rb") as f, tempfile.TemporaryDirectory(prefix="criba-") as folder:
                    office = msoffcrypto.OfficeFile(f)
                    office.load_key(password=key)
                    with (Path(folder) / "open").open("wb") as out:
                        office.decrypt(out)
                    return study(Path(folder) / "open", ext, True)
    raise Locked("password")


def _written(path: Path, ext: str) -> dict:
    """The text of a scan."""
    from legible import Reader, read

    global _eyes
    _eyes = _eyes or Reader(threads=2)
    found = read(path, _eyes, limit=60)
    text = found.text.splitlines() if found.sure > 0.6 else []
    count, level, runs = prints(text)
    return {"words": count, "level": level, "runs": base64.b64encode(zlib.compress(runs.tobytes())).decode() if count else "", "text": text[:20_000]}


_eyes = None
PICTURES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff"}


def answer(ask: dict) -> dict:
    if "many" in ask:
        return {"many": [answer(a) for a in ask["many"]]}
    path = Path(ask["path"])
    ext = ask.get("ext") or path.suffix.lower()
    try:
        if ask["do"] == "text":
            return {"text": paragraphs(path, ext)[:20_000]}
        if ask["do"] == "essence":
            return {"essence": essence(path)}
        if ask["do"] == "written":
            return _written(path, ext)
        if ask["do"] == "film":
            from criba import film

            return {"length": film.length(path)} if ask.get("quick") else {"film": film.look(path)}
        if ask["do"] == "eyes":
            from criba import eyes

            return {"eyes": eyes.look(path)}
        if ask["do"] == "unlock":
            return {"state": "ok", **_unlock(path, ext, ask["keys"])}
        return {"state": "ok", **study(path, ext, ask.get("see", True))}
    except Damaged as e:
        return {"state": "damaged", "kind": "other", "why": str(e)[:80]}
    except Locked:
        return {"state": "locked", "kind": "other"}
    except (OSError, ValueError, RuntimeError, NotImplementedError, MemoryError, RecursionError, SyntaxError, ArithmeticError, LookupError) as e:
        return {"state": "unread", "kind": "other", "why": type(e).__name__}


def main() -> None:
    for line in sys.stdin:
        sys.stdout.write(json.dumps(answer(json.loads(line))) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
