"""The page: a small server that only this computer can use."""

import argparse
import contextlib
import io
import json
import mimetypes
import os
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PIL import Image, ImageOps

from criba import rclone, remove
from criba.find import Group
from criba.scan import Scan
from criba.sources import Source, clean_name, service_of, suggestions

WEB = Path(__file__).parent / "web"


class Bad(Exception):
    pass


class App:
    def __init__(self) -> None:
        self.file = rclone.home() / "places.json"
        saved = json.loads(self.file.read_text("utf8")) if self.file.is_file() else {}
        self.sources = [Source(**s) for s in saved.get("sources", [])]
        self.main: str | None = saved.get("main")
        self.scan: Scan | None = None
        self.work: dict = {}
        self.lock = threading.RLock()

    def save(self) -> None:
        self.file.write_text(json.dumps({"sources": [asdict(s) for s in self.sources], "main": self.main}, ensure_ascii=False, indent=2), "utf8")

    def find(self, sid: str) -> Source:
        return next((s for s in self.sources if s.id == sid), None) or _bad("source")

    # Places

    def state(self, _: dict) -> dict:
        used = {s.root.lower() for s in self.sources if s.local}
        free = [x for x in suggestions() if x["root"].lower() not in used]
        s = self.scan
        return {
            "sources": [{**asdict(x), "missing": x.local and not Path(x.root).is_dir()} for x in self.sources],
            "main": self.main, "suggested": free, "rclone": bool(rclone.program()), "work": self.work, "folders": _folders(),
            "scan": s and {"step": s.step, "done": s.done, "total": s.total, "error": s.error, "errors": s.errors},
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

    # Reviewing

    def start(self, body: dict) -> dict:
        if self.scan and self.scan.step in ("list", "read", "photos", "think"):
            _bad("busy")
        places = [s for s in self.sources if not s.local or Path(s.root).is_dir()]
        if not places:
            _bad("no_places")
        self.scan = Scan(places, self.main, bool(body.get("open_cloud")), bool(body.get("photos", True)))
        self.work = {}
        threading.Thread(target=self.scan.run, daemon=True).start()
        return {}

    def stop(self, _: dict) -> dict:
        if self.scan:
            self.scan.stopped.set()
        return {}

    def result(self, _: dict) -> dict:
        s = self._ready()
        used = {i for g in s.groups for i in g.entries}
        sizes: dict[str, dict[str, int]] = {x.id: {"size": 0, "files": 0} for x in s.sources.values()}
        for e in s.entries.values():
            sizes[e.source]["size"] += e.size
            sizes[e.source]["files"] += 1
        return {
            "groups": [asdict(g) for g in s.groups], "info": s.info, "sizes": sizes, "about": s.about, "errors": s.errors,
            "entries": {i: [s.entries[i].source, s.entries[i].path, s.entries[i].size, s.entries[i].mtime, s.entries[i].cloud_only, s.entries[i].mine] for i in used},
        }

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
        if self.work.get("kind") == "take" and not self.work.get("end"):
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

    def thumb(self, i: int) -> bytes:
        s = self._ready()
        e = s.entries[i]
        if not s.readable(e):
            _bad("cloud")
        with Image.open(s.sources[e.source].file(e.path)) as raw:
            raw.draft("RGB", (480, 480))
            image = ImageOps.exif_transpose(raw).convert("RGB")
            image.thumbnail((480, 480))
            out = io.BytesIO()
            image.save(out, "JPEG", quality=80)
        return out.getvalue()


def _still(g: Group, folders: list[tuple[str, str]]) -> bool:
    """Whether there is anything left to decide in a group."""
    if g.kind == "empty":
        return g.folders[0] not in folders
    if g.kind == "folders":
        return len(g.sets) > 1
    return g.kind == "project" or len(g.entries) >= (2 if g.kind in ("twins", "photos", "versions") else 1)


def _measure(s: Scan) -> None:
    for g in s.groups:
        if g.kind in ("empty", "project"):
            continue
        if g.kind == "folders":
            g.size = sum(s.entries[i].size for some in g.sets[1:] for i in some)
        elif g.kind in ("twins", "photos", "versions"):
            if g.keep not in g.entries:
                g.keep = g.entries[0]
            g.size = sum(s.entries[i].size for i in g.entries if i != g.keep)
        else:
            g.size = sum(s.entries[i].size for i in g.entries)


def _folders() -> list[dict[str, str]]:
    home = Path.home()
    return [{"name": n, "path": str(home / n)} for n in ("Downloads", "Descargas", "Pictures", "Imágenes", "Documents", "Documentos", "Desktop", "Escritorio", "Videos") if (home / n).is_dir()]


def _bad(why: str) -> None:
    raise Bad(why)


def make(app: App, port: int) -> tuple[ThreadingHTTPServer, str]:
    key = secrets.token_urlsafe(24)
    actions = {name: getattr(app, name) for name in ("state", "add_folder", "add_account", "drop", "set_main", "start", "stop", "result", "take", "show")}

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
            if url.path.startswith("/thumb/"):
                try:
                    return self.send(200, app.thumb(int(url.path[7:])), "image/jpeg")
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
            except (KeyError, ValueError, TypeError, OSError) as e:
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
    app = App()
    for folder in args.folder:
        try:
            app.add_folder({"path": str(Path(folder).resolve())})
        except Bad as e:
            print(f"{folder}: {e}", file=sys.stderr)
    server, url = make(app, args.port)
    print(f"Criba: {url}", flush=True)
    if not args.no_browser:
        threading.Thread(target=lambda: (time.sleep(0.3), webbrowser.open(url)), daemon=True).start()
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()
