"""Tells which photos show the same thing and which came out blurry."""

import io
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat, UnidentifiedImageError
from pillow_heif import register_heif_opener

register_heif_opener()
Image.MAX_IMAGE_PIXELS = 300_000_000
KINDS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff"}
SIDE = 512


@dataclass(slots=True)
class Look:
    bits: int
    small: bytes
    pixels: int
    sharp: float
    taken: float
    plain: bool


def look(source: Path | bytes) -> Look | None:
    try:
        with Image.open(io.BytesIO(source) if isinstance(source, bytes) else source) as raw:
            pixels = raw.width * raw.height
            taken = _taken(raw)
            raw.draft("RGB", (SIDE, SIDE))
            image = ImageOps.exif_transpose(raw).convert("L")
    except (OSError, UnidentifiedImageError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None
    big = image.copy()
    big.thumbnail((SIDE, SIDE), Image.Resampling.LANCZOS)
    small = image.resize((16, 16), Image.Resampling.BOX)
    across, down = image.resize((9, 8), Image.Resampling.BOX).tobytes(), image.resize((8, 9), Image.Resampling.BOX).tobytes()
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = bits << 2 | (across[y * 9 + x] < across[y * 9 + x + 1]) << 1 | (down[y * 8 + x] < down[(y + 1) * 8 + x])
    return Look(bits, small.tobytes(), pixels, sharpness(big), taken, ImageStat.Stat(small).stddev[0] < 9)


def sharpness(image: Image.Image) -> float:
    """How strong the finest edges are next to the ones a bit thicker. A blurry photo has almost none of the first.

    Taken in the sharpest parts, so that a portrait with a soft background is not called blurry.
    """
    if min(image.size) < 64:
        return 1.0
    fine = ImageChops.difference(image, image.filter(ImageFilter.GaussianBlur(1)))
    thick = ImageChops.difference(image.filter(ImageFilter.GaussianBlur(1)), image.filter(ImageFilter.GaussianBlur(4)))
    cells = []
    w, h = image.width // 6, image.height // 6
    for y in range(6):
        for x in range(6):
            box = (x * w, y * h, (x + 1) * w, (y + 1) * h)
            wide = ImageStat.Stat(thick.crop(box)).rms[0]
            if wide > 3:
                cells.append(ImageStat.Stat(fine.crop(box)).rms[0] / wide)
    return sorted(cells)[-max(1, len(cells) // 6)] if cells else 1.0


BLURRY = 0.3


def _taken(image: Image.Image) -> float:
    try:
        text = image.getexif().get_ifd(0x8769).get(0x9003) or image.getexif().get(0x0132)
        return datetime.strptime(re.sub(r"\D", "", str(text))[:14], "%Y%m%d%H%M%S").timestamp()
    except (ValueError, TypeError, OSError, SyntaxError):
        return 0.0


def _far(a: Look, b: Look) -> tuple[int, float]:
    return (a.bits ^ b.bits).bit_count(), sum(abs(x - y) for x, y in zip(a.small, b.small, strict=True)) / 256


def same(a: Look, b: Look) -> bool:
    if a.plain or b.plain:
        return False
    bits, light = _far(a, b)
    if bits <= 10 and light < 7:
        return True
    # Shots of the same burst move a little.
    return bool(a.taken and b.taken and abs(a.taken - b.taken) <= 5 and bits <= 26 and light < 14)


def score(a: Look, size: int) -> tuple:
    return (round(min(a.sharp, 0.9), 1) if a.sharp < 0.45 else 1, a.pixels, a.sharp, size)


def group(looks: dict[int, Look], sizes: dict[int, int]) -> list[list[int]]:
    """Groups around the best photo of each, so that a chain of small changes does not join different ones."""
    order = sorted(looks, key=lambda i: score(looks[i], sizes[i]), reverse=True)
    # Two photos at 10 bits or less share at least one of 16 bytes.
    shelf: dict[tuple[int, int], list[int]] = defaultdict(list)
    times: dict[int, list[int]] = defaultdict(list)
    for i in order:
        for k in range(16):
            shelf[k, looks[i].bits >> (8 * k) & 255].append(i)
        if looks[i].taken:
            times[int(looks[i].taken // 5)].append(i)
    taken: set[int] = set()
    out = []
    for i in order:
        if i in taken:
            continue
        a = looks[i]
        near: Iterable[int] = {j for k in range(16) for j in shelf[k, a.bits >> (8 * k) & 255]}
        if a.taken:
            slot = int(a.taken // 5)
            near = {*near, *times[slot - 1], *times[slot], *times[slot + 1]}
        some = [j for j in near if j != i and j not in taken and same(a, looks[j])]
        if some:
            some.sort(key=lambda j: score(looks[j], sizes[j]), reverse=True)
            out.append([i, *some])
            taken |= {i, *some}
    return out
