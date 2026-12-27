"""The only door to the accounts. rclone keeps the sign-in; Criba never sees a password."""

import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

VERSION = "1.76.1"
FILES = {
    ("win32", "amd64"): ("windows-amd64", "dd427474e0cdb8bf1461c742340c893f153ec7bede92e5c1c80659248ec1dfa8"),
    ("win32", "arm64"): ("windows-arm64", "66b5f01604aa913284689a6b0c1111523c4d8317d47650232cf995a9fe50f805"),
    ("linux", "x86_64"): ("linux-amd64", "76e009a1d5d9325eeec3f9e0f6140c48f7b06a8cc66cec4d8ce8f1024ffa6c31"),
}
# Services where deleting sends to a trash that can be opened again. Any other one is only read.
TRASH = {"drive", "onedrive", "dropbox", "box"}
SAFE = {"drive": ["--drive-use-trash=true"], "onedrive": ["--onedrive-hard-delete=false"]}
HIDE = {"CREATE_NO_WINDOW": 0x08000000}


class CloudError(Exception):
    pass


def home() -> Path:
    base = os.environ.get("CRIBA_HOME") or (Path(os.environ["LOCALAPPDATA"]) / "Criba" if sys.platform == "win32" else Path.home() / ".local/share/criba")
    folder = Path(base)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def program() -> str | None:
    own = home() / ("rclone.exe" if sys.platform == "win32" else "rclone")
    return str(own) if own.is_file() else shutil.which("rclone")


def install() -> None:
    """Downloads rclone from its own releases and keeps it only if it is exactly the expected file."""
    if program():
        return
    key = (sys.platform, platform.machine().lower())
    if key not in FILES:
        raise CloudError("rclone")
    name, expected = FILES[key]
    with urllib.request.urlopen(f"https://github.com/rclone/rclone/releases/download/v{VERSION}/rclone-v{VERSION}-{name}.zip", timeout=60) as r:
        data = r.read(200 << 20)
    if hashlib.sha256(data).hexdigest() != expected:
        raise CloudError("rclone: checksum")
    exe = "rclone.exe" if sys.platform == "win32" else "rclone"
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        inside = next(n for n in z.namelist() if n.endswith("/" + exe))
        (home() / exe).write_bytes(z.read(inside))
    (home() / exe).chmod(0o755)


def _command(*args: str) -> list[str]:
    exe = program()
    if not exe:
        raise CloudError("rclone")
    return [exe, "--config", str(home() / "rclone.conf"), "--retries", "3", "--low-level-retries", "10", "--tpslimit", "8", *args]


def _flags() -> int:
    return HIDE["CREATE_NO_WINDOW"] if sys.platform == "win32" else 0


def run(*args: str, timeout: float = 120) -> str:
    try:
        done = subprocess.run(_command(*args), capture_output=True, timeout=timeout, creationflags=_flags(), check=False)
    except subprocess.TimeoutExpired as e:
        raise CloudError("timeout") from e
    if done.returncode:
        raise CloudError(explain(done.stderr.decode("utf8", "replace")))
    return done.stdout.decode("utf8")


# What the services say, turned into something the page can explain.
CAUSES = {
    "expired": r"invalid_grant|token expired|couldn't fetch token|unauthenticated|InvalidAuthenticationToken|expired_access_token|empty token",
    "limit": r"rateLimitExceeded|userRateLimitExceeded|too_many_requests|too many requests|\b429\b|activityLimitReached",
    "full": r"storageQuotaExceeded|insufficient_space|quotaLimitReached|\b507\b",
    "offline": r"no such host|network is unreachable|connection refused|i/o timeout|TLS handshake|dial tcp",
    "denied": r"insufficientFilePermissions|accessDenied|\b403\b|insufficient permission",
}


def explain(text: str) -> str:
    """The last line of an error, without keys or tokens."""
    for cause, words in CAUSES.items():
        if re.search(words, text, re.I):
            return cause
    lines = [re.sub(r"^\S+ \S+ \w+\s*: ", "", x) for x in text.strip().splitlines() if x.strip()]
    return re.sub(r"(token|secret|key|code)[\"'=: ]+\S+", r"\1 …", lines[-1] if lines else "?", flags=re.I)[:200]


def connect(name: str, service: str, client: tuple[str, str] | None = None) -> None:
    """Opens the sign-in page of the service in the browser and waits for it."""
    args = ["config", "create", name, service, "config_is_local=true"]
    if service == "drive":
        if not client:
            raise CloudError("client")
        args += [f"client_id={client[0]}", f"client_secret={client[1]}", "scope=drive"]
    try:
        run(*args, "--no-output", timeout=300)
        run("lsjson", f"{name}:", "--max-depth", "1", *SAFE.get(service, []), timeout=60)
    except CloudError:
        forget(name)
        raise
    (home() / "rclone.conf").chmod(0o600)


def reconnect(name: str) -> None:
    """Signs in again to an account whose permission ran out."""
    run("config", "reconnect", f"{name}:", "--auto-confirm", timeout=300)


def forget(name: str) -> None:
    if (home() / "rclone.conf").is_file():
        run("config", "delete", name)


def remotes() -> dict[str, str]:
    return {k: v.get("type", "") for k, v in json.loads(run("config", "dump")).items()} if program() else {}


def client_from(text: str) -> tuple[str, str]:
    """Reads the file that Google gives when a client is made."""
    try:
        data = json.loads(text)
        data = data.get("installed") or data["web"]
        found = data["client_id"], data["client_secret"]
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise CloudError("client") from e
    if not found[0].endswith(".apps.googleusercontent.com"):
        raise CloudError("client")
    return found


def listing(remote: str, service: str) -> Iterator[dict]:
    args = ["lsjson", f"{remote}:", "-R", "--files-only", "--hash", "--fast-list", *SAFE.get(service, [])]
    if service == "drive":
        args += ["--metadata", "--drive-metadata-owner", "read", "--drive-skip-gdocs", "--drive-skip-shortcuts", "--drive-skip-dangling-shortcuts"]
    process = subprocess.Popen(_command(*args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_flags())
    assert process.stdout and process.stderr
    # One file per line, between brackets.
    for raw in process.stdout:
        line = raw.decode("utf8").strip().rstrip(",")
        if line in ("", "[", "]"):
            continue
        f = json.loads(line)
        if f["Size"] >= 0:
            yield f
    error = process.stderr.read().decode("utf8", "replace")
    if process.wait():
        raise CloudError(explain(error))


def owner(remote: str) -> str | None:
    try:
        return json.loads(run("config", "userinfo", f"{remote}:", "--json", timeout=30)).get("email")
    except (CloudError, ValueError):
        return None


def about(remote: str) -> dict[str, int]:
    try:
        return json.loads(run("about", f"{remote}:", "--json", timeout=60))
    except (CloudError, ValueError):
        return {}


def stat(remote: str, path: str) -> dict | None:
    """The file as it is right now, or None if it is gone."""
    try:
        f = json.loads(run("lsjson", f"{remote}:{path}", "--stat", "--hash", timeout=60))
    except CloudError as e:
        if "not found" in str(e):
            return None
        raise
    return f


def content(remote: str, path: str) -> Iterator[bytes]:
    process = subprocess.Popen(_command("cat", f"{remote}:{path}"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_flags())
    assert process.stdout
    while part := process.stdout.read(1 << 20):
        yield part
    if process.wait():
        raise CloudError("cat")


def trash(remote: str, service: str, path: str) -> None:
    if service not in TRASH:
        raise CloudError("no trash")
    run("deletefile", f"{remote}:{path}", *SAFE.get(service, []), timeout=60)


def when(text: str) -> float:
    try:
        return datetime.fromisoformat(re.sub(r"\.(\d{6})\d*", r".\1", text)).timestamp()
    except ValueError:
        return 0.0
