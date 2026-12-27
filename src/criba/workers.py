"""A few reader processes. If one hangs or dies with a file, that file is skipped and another process takes its place."""

import contextlib
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path


class Readers:
    def __init__(self, count: int = 0) -> None:
        self.free: queue.SimpleQueue[subprocess.Popen | None] = queue.SimpleQueue()
        self.count = count or min(4, max(2, (os.cpu_count() or 2)))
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
