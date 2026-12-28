"""The page: a small server that only this computer can use."""

import argparse
import contextlib
import io
import json
import mimetypes
import os
import platform
import re
import secrets
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from collections import Counter
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PIL import Image, ImageOps

from criba import bin, changes, rclone, remove
from criba.find import Group
from criba.scan import Scan
from criba.sources import Source, clean_name, service_of, suggestions
from criba.workers import Readers

WEB = Path(__file__).parent / "web"


VERSION = "1.3.0"
STEPS = ("list", "read", "open", "think")
# What the map paints as surplus: copies and what programs make again. Large or old files are only a matter to look at.
LEFT_OVER = {"twins", "folders", "inside", "made", "unpacked", "installer", "temp", "zero"}
SHOWN = 48


class Bad(Exception):
    pass


class App:
    def __init__(self) -> None:
        self.file = rclone.home() / "places.json"
        saved = _load(self.file, {})
        self.sources = [Source(**s) for s in saved.get("sources", [])]
        self.quiet: set[str] = set(_load(rclone.home() / "quiet.json", []))
        self.pinged = 0
        self.failures: list[str] = []
        self.main: str | None = saved.get("main")
        self.scan: Scan | None = None
        self.work: dict = {}
        self.lock = threading.RLock()
        # It is there while a review runs. If it is there when the program opens, the last one was cut.
        self.halfway = rclone.home() / "halfway.json"

    def save(self) -> None:
        _store(self.file, {"sources": [asdict(s) for s in self.sources], "main": self.main})

    def find(self, sid: str) -> Source:
        return next((s for s in self.sources if s.id == sid), None) or _bad("source")

    # Places

    def state(self, _: dict) -> dict:
        used = {s.root.lower() for s in self.sources if s.local}
        free = [x for x in suggestions() if x["root"].lower() not in used]
        s = self.scan
        return {
            "sources": [{**asdict(x), "missing": x.local and not Path(x.root).is_dir()} for x in self.sources],
            "main": self.main, "suggested": free, "rclone": bool(rclone.program()), "version": VERSION, "quiet": len(self.quiet), "work": self.work, "folders": _folders(),
            "scan": s and {"step": s.step, "done": s.done, "total": s.total, "error": s.error, "errors": s.errors, "found": s.found, "extra": s.extra},
            "unfinished": not s and self.halfway.is_file(),
        }

    def add_folder(self, body: dict) -> dict:
        path = Path(str(body.get("path", "")).strip().strip('"')).expanduser()
        if not path.is_absolute() or not path.is_dir():
            _bad("no_folder")
        path = path.resolve()
        if path == Path(path.anchor) and sys.platform == "win32" and path.drive.lower() == "c:" or path in (Path("/"), Path(os.environ.get("SYSTEMROOT", "/usr"))):
            _bad("system_folder")
        for s in self.sources:
            if s.local and (path.is_relative_to(s.root) or Path(s.root).is_relative_to(path)):
                _bad("inside")
        name = clean_name(str(body.get("name") or path.name or str(path))) or "Carpeta"
        return self._add(Source(secrets.token_hex(4), name, "folder", service_of(path), str(path)))

    def _add(self, source: Source) -> dict:
        with self.lock:
            self.sources.append(source)
            self.main = self.main or source.id
            self.scan = None
            self.save()
        return {"id": source.id}

    def add_account(self, body: dict) -> dict:
        service = str(body.get("service"))
        if service not in rclone.TRASH:
            _bad("service")
        client = rclone.client_from(str(body.get("client", ""))) if service == "drive" else None
        name = clean_name(str(body.get("name", ""))) or service
        remote = f"{service}-{secrets.token_hex(3)}"
        self.work = {"kind": "connect", "name": name}

        def go() -> None:
            try:
                rclone.install()
                rclone.connect(remote, service, client)
                self._add(Source(secrets.token_hex(4), name, "account", service, remote))
                self.work = {}
            except (rclone.CloudError, OSError) as e:
                self.work = {"kind": "connect", "name": name, "error": str(e)[:200]}

        threading.Thread(target=go, daemon=True).start()
        return {}

    def drop(self, body: dict) -> dict:
        source = self.find(body["id"])
        with self.lock:
            if not source.local:
                with contextlib.suppress(rclone.CloudError):
                    rclone.forget(source.root)
            self.sources.remove(source)
            self.main = self.sources[0].id if self.main == source.id and self.sources else (None if not self.sources else self.main)
            self.scan = None
            self.save()
        return {}

    def set_main(self, body: dict) -> dict:
        self.main = self.find(body["id"]).id
        self.save()
        return {}

    def look_only(self, body: dict) -> dict:
        """A place that is compared with the others but never loses a file."""
        self.find(body["id"]).look_only = bool(body["on"])
        self.scan = None
        self.save()
        return {}

    def reconnect(self, body: dict) -> dict:
        source = self.find(body["id"])
        if source.local:
            _bad("only_cloud")
        self.work = {"kind": "connect", "name": source.name}

        def go() -> None:
            try:
                rclone.reconnect(source.root)
                self.work = {}
            except (rclone.CloudError, OSError) as e:
                self.work = {"kind": "connect", "name": source.name, "error": str(e)[:200]}

        threading.Thread(target=go, daemon=True).start()
        return {}

    def ping(self, _: dict) -> dict:
        self.pinged += 1
        return {}

    def busy(self) -> bool:
        s, w = self.scan, self.work
        looking = bool(s) and (s.step in STEPS or bool(s.extra) and not s.extra.get("end"))
        return looking or w.get("kind") == "take" and not w.get("end") or w.get("kind") == "connect" and not w.get("error")

    # Reviewing

    def start(self, body: dict) -> dict:
        if self.scan and self.scan.step in STEPS or self.work.get("kind") == "take" and not self.work.get("end"):
            _bad("busy")
        if body.get("resume"):
            body = _load(self.halfway, {})
        places = [s for s in self.sources if not s.local or Path(s.root).is_dir()]
        if not places:
            _bad("no_places")
        self.scan = Scan(places, self.main, bool(body.get("open_cloud")), bool(body.get("photos", True)))
        self.work = {}
        scan = self.scan
        scan.skip = lambda g: self._key(scan, g) in self.quiet

        def go() -> None:
            _store(self.halfway, {"open_cloud": scan.open_cloud, "photos": scan.see_photos})
            try:
                scan.run()
            except Exception as e:
                # For the report: the kind of error and the lines of this program, never the name of a file.
                self.failures.append(f"{type(e).__name__} at " + " < ".join(f"{Path(f.filename).name}:{f.lineno}" for f in reversed(traceback.extract_tb(e.__traceback__)) if "criba" in f.filename))
            finally:
                self.halfway.unlink(missing_ok=True)

        threading.Thread(target=go, daemon=True).start()
        return {}

    def stop(self, _: dict) -> dict:
        if self.scan:
            self.scan.stopped.set()
        return {}

    def enough(self, _: dict) -> dict:
        """Shows what is known so far instead of opening the rest."""
        if self.scan:
            self.scan.enough.set()
        return {}

    def deeper(self, body: dict) -> dict:
        s = self._ready()
        if s.extra and not s.extra.get("end") or self.work.get("kind") == "take" and not self.work.get("end"):
            _bad("busy")
        keys = [str(k)[:200] for k in body.get("keys", [])][:20]
        s.extra = {"step": "", "done": 0, "total": 0}

        def go() -> None:
            try:
                s.deeper(keys)
            except Exception as e:
                self.failures.append(f"deeper: {type(e).__name__} at " + " < ".join(f"{Path(f.filename).name}:{f.lineno}" for f in reversed(traceback.extract_tb(e.__traceback__)) if "criba" in f.filename))
                s.extra = {**s.extra, "end": True, "error": True}

        threading.Thread(target=go, daemon=True).start()
        return {}

    def result(self, _: dict) -> dict:
        s = self._ready()
        used = {i for g in s.groups for i in g.entries}
        sizes: dict[str, dict[str, int]] = {x.id: {"size": 0, "files": 0} for x in s.sources.values()}
        for e in s.entries.values():
            sizes[e.source]["size"] += e.size
            sizes[e.source]["files"] += 1
        # Copying a document changes its date, but not the one it has written inside.
        written = {i: s.seen[i]["when"] for g in s.groups if g.kind == "versions" for i in g.entries if s.seen.get(i, {}).get("when")}
        can = {x.id: x.can_trash and not x.look_only for x in s.sources.values()}
        return {
            "later": {k: len(v) for k, v in s.later().items()}, "groups": [asdict(g) for g in s.groups], "info": s.info, "sizes": sizes, "about": s.about, "errors": s.errors,
            "entries": {i: [s.entries[i].source, s.entries[i].path, s.entries[i].size, written.get(i, s.entries[i].mtime), s.entries[i].cloud_only, s.entries[i].mine and can[s.entries[i].source]] for i in used},
        }

    def space(self, body: dict) -> dict:
        """What takes the space inside a folder, and how much of it is left over. Without a source, the places."""
        s = self._ready()
        sid, folder = body.get("source"), (body.get("path") or "").strip("/")
        if sid is not None and sid not in s.sources:
            _bad("unknown")
        extra = {i for g in s.groups if g.kind in LEFT_OVER for i in g.entries if i != g.keep and i not in g.careful and i not in (g.sets[0] if g.sets else ())}
        start = f"{folder}/" if folder else ""
        found: dict[str, list] = {}
        for e in s.entries.values():
            if sid is None:
                name, inside = e.source, True
            elif e.source == sid and e.path.startswith(start):
                name, _, rest = e.path[len(start):].partition("/")
                inside = bool(rest)
            else:
                continue
            row = found.setdefault(name, [name, 0, 0, inside, 0])
            row[1] += e.size
            row[2] += 1
            row[4] += e.size if e.id in extra else 0
        rows = sorted((r for r in found.values() if r[1]), key=lambda r: (-r[1], r[0]))
        rest = rows[SHOWN:]
        return {
            "size": sum(r[1] for r in rows), "extra": sum(r[4] for r in rows), "items": rows[:SHOWN],
            "rest": {"count": len(rest), "size": sum(r[1] for r in rest)} if rest else None,
        }

    @staticmethod
    def _key(s: Scan, g: Group) -> str:
        return s.key(g, s.entries)

    def hush(self, body: dict) -> dict:
        """'These are not copies': the same group is not shown again."""
        s = self._ready()
        g = next((g for g in s.groups if g.id == body["id"]), None) or _bad("unknown")
        self.quiet.add(self._key(s, g))
        s.groups.remove(g)
        _store(rclone.home() / "quiet.json", sorted(self.quiet))
        return {}

    def unhush(self, _: dict) -> dict:
        self.quiet.clear()
        _store(rclone.home() / "quiet.json", [])
        return {}

    def compare(self, body: dict) -> dict:
        """What one document says and the other does not."""
        s = self._ready()
        a, b = (s.entries[int(i)] for i in body["ids"])
        texts = []
        readers = Readers(1)
        try:
            for e in (a, b):
                if not s.reachable(e):
                    _bad("cloud")
                known = s.seen.get(e.id, {})
                do = "written" if "text" in known else "text"
                texts.append(known.get("text") or s._ask(readers, e, do=do, timeout=300).get("text") or _bad("no_text"))
        finally:
            readers.close()
        # A PDF or a scan cuts its lines anywhere, so the lines of two formats never match.
        return changes.between(*texts, together=a.ext != b.ext or a.ext == ".pdf" or any("text" in s.seen.get(e.id, {}) for e in (a, b)))

    # Afterwards

    def history(self, _: dict) -> dict:
        out = []
        for i, x in enumerate(_removed()):
            full = x.get("full", "")
            out.append({"n": i, "when": x["when"], "source": x["source"], "path": x["path"], "size": x["size"], "service": x.get("service", "none"), "local": bool(full), "back": bool(full) and Path(full).exists()})
        return {"files": out[::-1][:500]}

    def restore(self, body: dict) -> dict:
        log = _removed()
        done, failed = 0, []
        for n in body["items"][:500]:
            x = log[int(n)]
            if not x.get("full"):
                failed.append([x["path"], "in_cloud"])
                continue
            try:
                bin.restore(Path(x["full"]), x["size"])
                done += 1
            except (bin.NotThereError, OSError) as e:
                failed.append([x["path"], str(e)[:60]])
        self.scan = None if done else self.scan
        return {"done": done, "failed": failed}

    def report(self, _: dict) -> dict:
        """What helps to fix a problem, without a single name of a file, a folder or a person."""
        s = self.scan
        lines = [
            f"Criba {VERSION}, Python {platform.python_version()}, {platform.system()} {platform.release()} {platform.machine()}, rclone {rclone.VERSION if rclone.program() else 'no'}",
            "Places: " + (", ".join(f"{x.kind} {x.service}{' look only' if x.look_only else ''}" for x in self.sources) or "none"),
        ]
        if s:
            kinds = Counter(g.kind for g in s.groups)
            why = Counter(f"{x['state']} {x.get('why', '')} {s.entries[i].ext if len(s.entries[i].ext) < 7 else ''}".strip() for i, x in getattr(s, "seen", {}).items() if x["state"] != "ok")
            lines += [
                f"Last review: {s.step}, {len(s.entries)} files, {s.info.get('closed', 0)} closed folders", "Found: " + ", ".join(f"{k} {n}" for k, n in kinds.items()), f"Opened: {json.dumps(s.info.get('opened', {}))}",
                "Not read: " + (", ".join(f"{k} ×{n}" for k, n in why.most_common(20)) or "none"), "Places with errors: " + (", ".join(e if e in rclone.CAUSES else "other" for e in s.errors.values()) or "none"),
            ]
        lines += [f"Failure: {x}" for x in self.failures[-5:]]
        return {"text": "\n".join(lines)}

    def _ready(self) -> Scan:
        if not self.scan or self.scan.step != "ready":
            _bad("not_ready")
        return self.scan  # type: ignore[return-value]

    def take(self, body: dict) -> dict:
        s = self._ready()
        chosen = [int(i) for i in body.get("entries", [])]
        folders = [(str(a), str(b)) for a, b in body.get("folders", [])]
        allowed = {i for g in s.groups for i in g.entries}
        empties = {f for g in s.groups if g.kind == "empty" for f in g.folders}
        if not set(chosen) <= allowed or not set(folders) <= empties or len(set(chosen)) != len(chosen):
            _bad("unknown")
        if self.work.get("kind") == "take" and not self.work.get("end") or s.extra and not s.extra.get("end"):
            _bad("busy")
        try:
            remove.check(s.groups, set(chosen))
        except remove.RefusedError as e:
            _bad(str(e))
        self.work = {"kind": "take", "done": 0, "total": len(chosen)}

        def tick(done: int, total: int) -> None:
            self.work = {**self.work, "done": done, "total": total}

        def go() -> None:
            done, kept = remove.take(chosen, s.groups, s.entries, s.sources, tick, s.stopped.is_set)
            clean = 0
            for sid, folder in folders:
                with contextlib.suppress(OSError, remove.RefusedError):
                    remove.empty_folder(s.sources[sid], folder)
                    clean += 1
            gone = set(done)
            freed = sum(s.entries[i].size for i in done)
            tidy = [(g.folders[k], s.sources[g.folders[k][0]]) for g in s.groups if g.kind in ("folders", "made") for k, some in enumerate(g.sets or [g.entries]) if some and gone.issuperset(some)]
            for (_, folder), source in tidy:
                if source.local:
                    with contextlib.suppress(OSError, remove.RefusedError):
                        remove.empty_folder(source, folder)
            for g in s.groups:
                g.entries = [i for i in g.entries if i not in gone]
                g.careful = [i for i in g.careful if i not in gone]
                g.sets = [[i for i in some if i not in gone] for some in g.sets]
                if g.sets:
                    g.folders = [f for f, some in zip(g.folders, g.sets, strict=True) if some]
                    g.sets = [some for some in g.sets if some]
            s.groups = [g for g in s.groups if _still(g, folders)]
            for i in done:
                del s.entries[i]
            _measure(s)
            clouds = sorted({x.service for x in s.sources.values() if x.service != "none"})
            self.work = {"kind": "take", "end": True, "files": len(done), "folders": clean, "size": freed, "kept": [{"path": s.entries[i].path, "why": why} for i, why in kept], "clouds": clouds}

        threading.Thread(target=go, daemon=True).start()
        return {}

    def show(self, body: dict) -> dict:
        s = self._ready()
        if "folder" in body:
            sid, folder = body["folder"]
            if (sid, folder) not in {tuple(f) for g in s.groups for f in g.folders}:
                _bad("unknown")
            source, path = s.sources[sid], folder
        else:
            e = s.entries[int(body["id"])]
            source, path = s.sources[e.source], e.path
        if not source.local:
            _bad("only_local")
        full = source.file(path)
        if sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", str(full)])
        else:
            subprocess.Popen(["open", "-R", str(full)] if sys.platform == "darwin" else ["xdg-open", str(full.parent)])
        return {}

    def thumb(self, i: int, side: int = 480) -> bytes:
        s = self._ready()
        e = s.entries[i]
        if not s.readable(e):
            _bad("cloud")
        with Image.open(s.sources[e.source].file(e.path)) as raw:
            raw.draft("RGB", (side, side))
            image = ImageOps.exif_transpose(raw).convert("RGB")
            image.thumbnail((side, side))
            out = io.BytesIO()
            image.save(out, "JPEG", quality=85)
        return out.getvalue()


def _still(g: Group, folders: list[tuple[str, str]]) -> bool:
    """Whether there is anything left to decide in a group."""
    if g.kind == "empty":
        return g.folders[0] not in folders
    if g.kind == "folders":
        return len(g.sets) > 1
    return g.kind == "project" or len(g.entries) >= (2 if g.kind in ("twins", "photos", "versions", "inside", "films") else 1)


def _measure(s: Scan) -> None:
    for g in s.groups:
        if g.kind in ("empty", "project"):
            continue
        if g.kind == "folders":
            g.size = sum(s.entries[i].size for some in g.sets[1:] for i in some)
        elif g.kind in ("twins", "photos", "versions", "inside", "films"):
            if g.keep not in g.entries:
                g.keep = g.entries[0]
            g.size = sum(s.entries[i].size for i in g.entries if i != g.keep)
        else:
            g.size = sum(s.entries[i].size for i in g.entries)


def _folders() -> list[dict[str, str]]:
    home = Path.home()
    return [{"name": n, "path": str(home / n)} for n in ("Downloads", "Descargas", "Pictures", "Imágenes", "Documents", "Documentos", "Desktop", "Escritorio", "Videos") if (home / n).is_dir()]


def _load(file: Path, otherwise):
    """A file that was cut by a power failure must not keep the program from opening."""
    try:
        return json.loads(file.read_text("utf8"))
    except FileNotFoundError:
        return otherwise
    except (OSError, ValueError):
        with contextlib.suppress(OSError):
            file.replace(file.with_suffix(".broken"))
        return otherwise


def _store(file: Path, value: object) -> None:
    new = file.with_suffix(".new")
    new.write_text(json.dumps(value, ensure_ascii=False, indent=2), "utf8")
    new.replace(file)


def _removed() -> list[dict]:
    out = []
    with contextlib.suppress(FileNotFoundError):
        for line in (rclone.home() / "removed.jsonl").read_text("utf8").splitlines():
            with contextlib.suppress(ValueError):
                out.append(json.loads(line))
    return out


def _bad(why: str) -> None:
    raise Bad(why)


def make(app: App, port: int) -> tuple[ThreadingHTTPServer, str]:
    key = secrets.token_urlsafe(24)
    actions = {name: getattr(app, name) for name in ("state", "add_folder", "add_account", "drop", "set_main", "start", "stop", "result", "take", "show",
                                                       "enough", "deeper", "look_only", "reconnect", "ping", "hush", "unhush", "compare", "history", "restore", "report", "space")}

    class Handler(BaseHTTPRequestHandler):
        server_version = "Criba"
        sys_version = ""

        def log_message(self, *_: object) -> None:
            pass

        def send(self, code: int, body: bytes, kind: str, extra: dict[str, str] | None = None) -> None:
            self.send_response(code)
            head = {
                "content-type": kind, "content-length": str(len(body)), "x-content-type-options": "nosniff", "referrer-policy": "no-referrer", "cache-control": "no-store", "x-frame-options": "DENY",
                "content-security-policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'", **(extra or {}),
            }
            for k, v in head.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def allowed(self) -> bool:
            # The host check stops other pages from reaching this one under a borrowed name.
            if self.headers.get("host") != f"127.0.0.1:{self.server.server_address[1]}":
                return False
            cookies = dict(c.strip().split("=", 1) for c in (self.headers.get("cookie") or "").split(";") if "=" in c)
            return secrets.compare_digest(cookies.get(f"criba{self.server.server_address[1]}", ""), key)

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            if url.path == "/" and secrets.compare_digest(parse_qs(url.query).get("key", [""])[0], key):
                return self.send(302, b"", "text/plain", {"location": "/", "set-cookie": f"criba{self.server.server_address[1]}={key}; HttpOnly; SameSite=Strict; Path=/"})
            if not self.allowed():
                return self.send(403, b"Open Criba again from its icon or from the terminal.", "text/plain; charset=utf-8")
            if url.path.startswith(("/thumb/", "/photo/")):
                try:
                    return self.send(200, app.thumb(int(url.path[7:]), 480 if url.path.startswith("/thumb/") else 1800), "image/jpeg")
                except (Bad, OSError, ValueError, KeyError, SyntaxError):
                    return self.send(404, b"", "text/plain")
            name = url.path.lstrip("/") or "index.html"
            file = WEB / name
            if "/" in name or not file.is_file():
                return self.send(404, b"", "text/plain")
            return self.send(200, file.read_bytes(), f"{mimetypes.guess_type(name)[0] or 'application/octet-stream'}{'; charset=utf-8' if not name.endswith('woff2') else ''}")

        def do_POST(self) -> None:
            action = actions.get(self.path.removeprefix("/api/"))
            if not self.allowed() or self.headers.get("content-type") != "application/json":
                return self.send(403, b"{}", "application/json")
            try:
                size = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(size) or b"{}") if size < 20 << 20 else _bad("too_big")
                out, code = (action(body) if action else _bad("unknown")), 200
            except (Bad, rclone.CloudError) as e:
                out, code = {"error": str(e)}, 400
            except (KeyError, ValueError, TypeError, OSError, IndexError) as e:
                app.failures.append(f"{self.path}: {type(e).__name__}")
                out, code = {"error": f"{type(e).__name__}: {e}"[:200]}, 400
            return self.send(code, json.dumps(out, ensure_ascii=False).encode(), "application/json")

    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    return server, f"http://127.0.0.1:{server.server_address[1]}/?key={key}"


def main() -> None:
    parser = argparse.ArgumentParser(prog="criba", description="Finds repeated files and junk in your folders and clouds.")
    parser.add_argument("folder", nargs="*", help="folders to add")
    parser.add_argument("--port", type=int, default=8026)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    running = rclone.home() / "running.json"
    url = _already(running)
    if url and not args.folder:
        # Two at once would write on the same memory, so the open one is shown.
        print(f"Criba: {url}", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        return
    app = App()
    for folder in args.folder:
        try:
            app.add_folder({"path": str(Path(folder).resolve())})
        except Bad as e:
            print(f"{folder}: {e}", file=sys.stderr)
    server, url = make(app, args.port)
    _store(running, {"url": url})
    with contextlib.suppress(OSError):
        running.chmod(0o600)
    print(f"Criba: {url}", flush=True)
    if not args.no_browser:
        threading.Thread(target=lambda: (time.sleep(0.3), webbrowser.open(url)), daemon=True).start()
        threading.Thread(target=_leave, args=(app, server), daemon=True).start()
    try:
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
    finally:
        running.unlink(missing_ok=True)


def _already(file: Path) -> str | None:
    url = _load(file, {}).get("url", "")
    if not re.fullmatch(r"http://127\.0\.0\.1:\d+/\?key=[\w-]+", url):
        return None
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor()).open(url, timeout=2) as r:
            return url if b"Criba" in r.read(3000) else None
    except OSError:
        return None


def _leave(app: App, server: ThreadingHTTPServer, minutes: int = 10, minute: float = 60) -> None:
    """Closes by itself when its page has been closed for a while, so it does not stay behind using memory."""
    alone, last = 0, -1
    while alone < minutes:
        time.sleep(minute)
        alone = 0 if app.busy() or app.pinged != last else alone + 1
        last = app.pinged
    server.shutdown()


if __name__ == "__main__":
    main()
