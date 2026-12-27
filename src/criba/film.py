"""What a video shows at a few moments, so that the same one can be recognized in another size or format."""

import base64
from pathlib import Path

MOMENTS = 12
KINDS = {".mp4", ".m4v", ".mov", ".3gp", ".mkv", ".avi", ".webm", ".wmv", ".mpg", ".mpeg", ".flv"}


def length(path: Path) -> float:
    """In seconds. Only the ones that last the same are worth looking at."""
    import av

    with av.open(str(path)) as video:
        return round(video.duration / 1e6, 2) if video.duration and video.streams.video else 0.0


def look(path: Path) -> dict:
    import av

    with av.open(str(path)) as video:
        if not video.streams.video:
            return {}
        stream = video.streams.video[0]
        stream.thread_type = "AUTO"
        length = float(stream.duration * stream.time_base) if stream.duration else (video.duration or 0) / 1e6
        if length < 1 or stream.time_base is None:
            return {}
        first = float((stream.start_time or 0) * stream.time_base)
        shown = []
        for k in range(MOMENTS):
            when = first + length * (k + 1) / (MOMENTS + 1)
            video.seek(int(when / float(stream.time_base)), stream=stream)
            frame = next((f for f in video.decode(stream) if f.time is not None and f.time >= when - 0.02), None)
            if frame is None:
                break
            image = frame.to_image(width=64, height=64, interpolation="AREA").resize((16, 16))
            turn = round(getattr(frame, "rotation", 0) or 0) % 360
            shown.append(base64.b64encode((image.rotate(turn) if turn else image).tobytes()).decode())
        return {"length": round(length, 2), "pixels": stream.width * stream.height, "shown": shown} if len(shown) >= MOMENTS - 2 else {}


def near(a: float, b: float) -> bool:
    return abs(a - b) <= max(0.7, 0.01 * a)


def _parts(x: dict) -> list[bytes]:
    return [base64.b64decode(s) for s in x["shown"]]


def _off(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / len(a)


def moves(x: dict) -> bool:
    """Whether its moments are different from each other. A black screen or a still picture looks like any other."""
    parts = _parts(x)
    return sum(_off(a, b) > 6 for a, b in zip(parts, parts[1:], strict=False)) >= 3


def same(a: dict, b: dict) -> bool:
    if not near(a["length"], b["length"]):
        return False
    off = sorted(_off(x, y) for x, y in zip(_parts(a), _parts(b), strict=False))
    # Two moments may fall on each side of a cut.
    return len(off) > 4 and off[-3] < 9
