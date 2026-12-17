"""Conservative black-padding analysis, without resampling the print image."""
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple
from PIL import Image, ImageChops


class Padding(NamedTuple):
    zoom: float
    borders_mm: tuple[float, float, float, float]


def measure_padding(image, source_bleed_mm=0.0):
    """Detect continuous near-black strips on all four edges (L,T,R,B).

    Use a small analysis copy only. Preserve intentional full-art designs,
    normal frames, and asymmetric/ambiguous edges. Native bleed is excluded
    from the measured finished border. The output zoom is uniform, bounded,
    and preserves at least 2.4 mm of the detected black frame on every side.
    """
    sample = image.convert("RGB")
    sample.thumbnail((420, 590), Image.Resampling.BOX)
    w, h = sample.size
    if min(w, h) < 80:
        return Padding(1.0, (0.0,) * 4)
    r, g, b = sample.split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda x: 255 if x < 40 else 0)
    cols = list(mask.resize((w, 1), Image.Resampling.BOX).getdata())
    rows = list(mask.resize((1, h), Image.Resampling.BOX).getdata())
    def run(values):
        return next((i for i, v in enumerate(values) if v < 247), len(values))
    distances = (run(cols), run(rows), run(cols[::-1]), run(rows[::-1]))
    dims = (63 + 2 * source_bleed_mm, 88 + 2 * source_bleed_mm) * 2
    pixels = (w, h, w, h)
    trim = (63, 88, 63, 88)
    edges = tuple(d * size / px for d, size, px in zip(distances, dims, pixels))
    borders = tuple(max(0.0, edge - source_bleed_mm) for edge in edges)
    if min(borders) < 3.8 or max(borders) > 13 or abs(borders[0]-borders[2]) > 1.5 or abs(borders[1]-borders[3]) > 1.5:
        return Padding(1.0, borders)
    limits = [(t/2 - 2.4) / (size/2 - edge) for t, size, edge in zip(trim, dims, edges)]
    zoom = min(1.15, *limits)
    return Padding(zoom if zoom >= 1.02 else 1.0, borders)


@lru_cache(maxsize=1024)
def _cached(path, mtime_ns, size, source_bleed_mm):
    with Image.open(path) as image:
        return measure_padding(image, source_bleed_mm)


def analyze_padding(path: Path, source_bleed_mm=0.0):
    try:
        stat = path.stat()
        return _cached(str(path.resolve()), stat.st_mtime_ns, stat.st_size, source_bleed_mm)
    except (OSError, ValueError):
        return Padding(1.0, (0.0,) * 4)
