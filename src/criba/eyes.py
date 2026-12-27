"""How open the eyes of each face in a photo are. It says nothing about who they are, and nothing of a face is saved."""

from functools import cache
from pathlib import Path

import numpy as np
import onnxruntime as ort
from PIL import Image, ImageOps

MODELS = Path(__file__).parent / "models"
SIDE = 640
LIDS = ((33, 160, 158, 133, 153, 144), (362, 385, 387, 263, 373, 380))


@cache
def _net(name: str) -> ort.InferenceSession:
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.log_severity_level = 3
    return ort.InferenceSession(MODELS / f"{name}.onnx", options, providers=["CPUExecutionProvider"])


def faces(image: Image.Image) -> list[np.ndarray]:
    """Box and the two eyes of every face that is big enough to see its eyelids: x, y, width, height, x, y, x, y."""
    scale = SIDE / max(image.size)
    small = Image.new("RGB", (SIDE, SIDE))
    small.paste(image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.Resampling.BILINEAR, reducing_gap=2.0))
    net = _net("face")
    out = dict(zip((o.name for o in net.get_outputs()), net.run(None, {net.get_inputs()[0].name: np.asarray(small, np.float32)[:, :, ::-1].transpose(2, 0, 1)[None]}), strict=True))
    found = []
    for step in (8, 16, 32):
        sure = np.sqrt(np.clip(out[f"cls_{step}"][0, :, 0], 0, 1) * np.clip(out[f"obj_{step}"][0, :, 0], 0, 1))
        for i in np.nonzero(sure > 0.8)[0]:
            y, x = divmod(int(i), SIDE // step)
            dx, dy, w, h = out[f"bbox_{step}"][0, i]
            w, h = np.exp(w) * step, np.exp(h) * step
            points = (out[f"kps_{step}"][0, i, :4].reshape(2, 2) + (x, y)) * step
            found.append((sure[i], np.array([(x + dx) * step - w / 2, (y + dy) * step - h / 2, w, h, *points.ravel()]) / scale))
    keep: list[np.ndarray] = []
    for _, f in sorted(found, key=lambda s: -s[0]):
        middle = f[:2] + f[2:4] / 2
        if all((np.abs(middle - (k[:2] + k[2:4] / 2)) > k[2:4] / 2).any() for k in keep):
            keep.append(f)
    return [f for f in keep if f[2] >= 60]


def look(path: Path) -> list[list[float]]:
    """For each face, where it is in the photo and how open its eyes are."""
    with Image.open(path) as raw:
        raw.draft("RGB", (1600, 1600))
        image = ImageOps.exif_transpose(raw).convert("RGB")
    image.thumbnail((1600, 1600))
    out = []
    net = _net("mesh")
    for f in faces(image)[:12]:
        (ax, ay), (bx, by) = f[4:6], f[6:8]
        cos, sin = np.array([bx - ax, by - ay]) / max(1e-6, np.hypot(bx - ax, by - ay))
        side = 1.5 * max(f[2:4]) / 192
        x, y = f[:2] + f[2:4] / 2
        turned = image.transform((192, 192), Image.Transform.AFFINE, (cos * side, -sin * side, x - 96 * side * (cos - sin), sin * side, cos * side, y - 96 * side * (sin + cos)), Image.Resampling.BILINEAR)
        found = {o.size: o for o in net.run(None, {net.get_inputs()[0].name: np.asarray(turned, np.float32)[None] / 255})}
        if found[1].item() < 0.5:
            continue
        p = found[1404].reshape(468, 3)[:, :2]
        gap = [(np.hypot(*(p[b] - p[f_])) + np.hypot(*(p[c] - p[e]))) / (2 * np.hypot(*(p[a] - p[d]))) for a, b, c, d, e, f_ in LIDS]
        out.append([round(float(v), 3) for v in (x / image.width, y / image.height, sum(gap) / 2)])
    return out


def closed(one: list[list[float]], others: list[list[list[float]]]) -> int:
    """How many people have their eyes closed here and open in another shot of the same moment."""
    count = 0
    for x, y, gap in one:
        rest = [g for some in others for a, b, g in some if abs(a - x) < 0.12 and abs(b - y) < 0.12]
        count += bool(rest) and gap < 0.28 and gap < 0.8 * max(rest)
    return count
