"""Fingerprints of a file, in the kinds that each cloud publishes."""

import hashlib
from collections.abc import Iterable, Iterator
from pathlib import Path

CHUNK = 160 * 8192


class QuickXor:
    """The hash OneDrive publishes. Every byte is XORed into 160 bits, 11 places further than the one before.

    The places repeat every 160 bytes, so whole blocks can be folded together and spread at the end.
    """

    def __init__(self) -> None:
        self.fold = 0
        self.size = 0

    def update(self, data: bytes) -> None:
        start = self.size % 160
        self.size += len(data)
        data = bytes(start) + data
        value = int.from_bytes(data, "little")
        blocks = -(-len(data) // 160)
        while blocks > 1:
            half = -(-blocks // 2)
            value = (value & ((1 << (half * 1280)) - 1)) ^ (value >> (half * 1280))
            blocks = half
        self.fold ^= value

    def hexdigest(self) -> str:
        out = 0
        for i, byte in enumerate(self.fold.to_bytes(160, "little")):
            spot = i * 11 % 160
            out ^= byte << spot
        out = (out & ((1 << 160) - 1)) ^ (out >> 160)
        out ^= self.size << 96
        return (out & ((1 << 160) - 1)).to_bytes(20, "little").hex()


class DropboxHash:
    """Blocks of 4 MB hashed apart, and then all together."""

    BLOCK = 4 << 20

    def __init__(self) -> None:
        self.whole = hashlib.sha256()
        self.block = hashlib.sha256()
        self.left = self.BLOCK

    def update(self, data: bytes) -> None:
        while data:
            part, data = data[: self.left], data[self.left :]
            self.block.update(part)
            self.left -= len(part)
            if not self.left:
                self._close()

    def _close(self) -> None:
        self.whole.update(self.block.digest())
        self.block, self.left = hashlib.sha256(), self.BLOCK

    def hexdigest(self) -> str:
        if self.left < self.BLOCK:
            self._close()
        return self.whole.hexdigest()


KINDS = {
    "md5": lambda: hashlib.md5(usedforsecurity=False),
    "sha1": lambda: hashlib.sha1(usedforsecurity=False),
    "sha256": hashlib.sha256,
    "quickxor": QuickXor,
    "dropbox": DropboxHash,
}
# What each service publishes. Between folders of this computer sha256 is enough, and calculating the rest takes most of the time.
SPOKEN = {"drive": {"md5"}, "onedrive": {"quickxor", "sha1", "sha256"}, "dropbox": {"dropbox"}, "box": {"sha1"}}


def of_stream(parts: Iterable[bytes], kinds: Iterable[str] = KINDS) -> dict[str, str]:
    made = {name: KINDS[name]() for name in kinds}
    for part in parts:
        for h in made.values():
            h.update(part)
    return {name: h.hexdigest() for name, h in made.items()}


def read(path: Path) -> Iterator[bytes]:
    with path.open("rb") as f:
        while part := f.read(CHUNK):
            yield part


def sample(path: Path, size: int) -> bytes:
    """The two ends of a file: enough to tell most different files apart without reading them whole."""
    with path.open("rb") as f:
        head = f.read(65536)
        if size > 131072:
            f.seek(-65536, 2)
        return hashlib.sha256(head + f.read(65536)).digest()
