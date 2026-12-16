"""Private, explicitly configured raster pack. No downloader or embedded game art."""

import hashlib
import io
import json
import os
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageFont

TEXT = "#FFFFFF"
DIM = "#D2D1D1"
GRID = "#383539"
BG = "#121212"
CATALOG = json.loads(
    Path(__file__).with_name("resources.json").read_text(encoding="utf8")
)


@lru_cache(maxsize=64)
def font(size, bold=False):
    for family in ("LiberationSans", "DejaVuSans"):
        try:
            return ImageFont.truetype(
                family
                + (
                    "-Bold"
                    if bold
                    else "-Regular"
                    if family == "LiberationSans"
                    else ""
                )
                + ".ttf",
                size,
            )
        except OSError:
            pass
    raise OSError("Install Liberation Sans or DejaVu Sans")


def fit(value, f, max_width):
    if f.getlength(value) <= max_width:
        return value
    while value and f.getlength(value + "…") > max_width:
        value = value[:-1]
    return value + "…" if f.getlength("…") <= max_width else ""


def label(d, xy, s, size=21, color=TEXT, bold=False, anchor="lm", width=None):
    f = font(size, bold)
    s = str(s)
    if width:
        s = fit(s, f, width)
    d.text(xy, s, fill=color, font=f, anchor=anchor)


@lru_cache(maxsize=96)
def raster(directory, key, size):
    path = Path(directory) / (key + ".png")
    expected = CATALOG.get(key, {}).get("sha256")
    if not expected or not path.is_file():
        return None
    with path.open("rb") as stream:
        raw = stream.read(512 * 1024)
    if hashlib.sha256(raw).hexdigest() != expected:
        return None
    with Image.open(io.BytesIO(raw)) as im:
        return im.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)


def stamp(im, x, y, key, size):
    folder = os.getenv("KK_CLASSIC_ART")
    img = raster(folder, key, size) if folder else None
    if img is None:
        return False
    im.paste(img, (round(x - size / 2), round(y - size / 2)), img)
    return True
