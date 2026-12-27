"""A few reader processes. If one hangs or dies with a file, that file is skipped and another process takes its place."""

import contextlib
import json
import os
import queue
import struct
import subprocess
import sys
import threading
from collections.abc import Iterable
from pathlib import Path


def spins(folder: str) -> bool:
    """Whether a folder is on a disk with a moving arm, where reading several files at once is slower than one by one."""
    try:
        if sys.platform == "win32":
            import pywintypes
            import win32file

            try:
                disk = win32file.CreateFile(f"\\\\.\\{Path(folder).drive}", 0, 3, None, 3, 0, None)
                try:
                    # IOCTL_STORAGE_QUERY_PROPERTY with StorageDeviceSeekPenaltyProperty.
                    return bool(win32file.DeviceIoControl(disk, 0x2D1400, struct.pack("III", 7, 0, 0), 12, None)[8])
                finally:
                    disk.Close()
            except pywintypes.error:
                return False
        dev = os.stat(folder).st_dev
        block = Path(f"/sys/dev/block/{os.major(dev)}:{os.minor(dev)}").resolve()
        # A partition does not say it: the disk that holds it does. A virtual disk always claims to spin.
        disk = next(d for d in (block, block.parent) if (d / "queue/rotational").is_file())
        return not disk.name.startswith(("vd", "xvd", "loop", "dm")) and (disk / "queue/rotational").read_text().strip() == "1"
    except (OSError, StopIteration, IndexError):
        return False


def hands(folders: Iterable[str], most: int = 12) -> int:
    """How many files to work on at once in this computer."""
    if any(spins(f) for f in folders):
        return 2
    # One processor stays free, so that the computer can still be used.
    return max(2, min(most, (os.cpu_count() or 2) - 1))


class Readers:
    def __init__(self, count: int = 0) -> None:
        self.free: queue.SimpleQueue[subprocess.Popen | None] = queue.SimpleQueue()
        self.count = count or hands(())
        for _ in range(self.count):
            self.free.put(None)
        self.all: set[subprocess.Popen] = set()

    def _start(self) -> subprocess.Popen:
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(Path(__file__).parent.parent), *filter(None, sys.path)]), "PYTHONIOENCODING": "utf8"}
        flags = 0x08000000 | 0x4000 if sys.platform == "win32" else 0  # without a window, and below the programs in use
        p = subprocess.Popen([sys.executable, "-m", "criba.reader"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, creationflags=flags)
        self.all.add(p)
        return p

    def ask(self, timeout: float = 90, **question: object) -> dict:
        p = self.free.get()
        try:
            if p is None or p.poll() is not None:
                p = self._start()
            assert p.stdin and p.stdout
            late = threading.Event()

            def end() -> None:
                late.set()
                p.kill()

            clock = threading.Timer(timeout, end)
            clock.start()
            try:
                p.stdin.write(json.dumps(question).encode() + b"\n")
                p.stdin.flush()
                line = p.stdout.readline()
                if line.endswith(b"\n"):
                    return json.loads(line)
            except (OSError, ValueError):
                pass
            finally:
                clock.cancel()
            self._drop(p)
            p = None
            return {"state": "unread", "kind": "other", "why": "slow" if late.is_set() else "crash"}
        finally:
            self.free.put(p)

    def many(self, questions: list[dict]) -> list[dict]:
        """Small files go together, because the trip costs more than opening them. If one breaks the reader, they go again one by one."""
        if len(questions) > 1 and (found := self.ask(many=questions).get("many")):
            return found
        return [self.ask(**q) for q in questions]

    def _drop(self, p: subprocess.Popen) -> None:
        p.kill()
        p.wait()
        for pipe in (p.stdin, p.stdout):
            if pipe:
                with contextlib.suppress(OSError):
                    pipe.close()
        self.all.discard(p)

    def close(self) -> None:
        for p in list(self.all):
            self._drop(p)
