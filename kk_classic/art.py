"""Original geometric pictograms, drawn at export scale. No downloaded icons."""

import math
from functools import lru_cache

from PIL import Image, ImageFont

BG = "#08121f"
PANEL = "#101f30"
INSET = "#0b1928"
TEXT = "#f2f6fa"
DIM = "#a0b6ca"
GRID = "#26394b"
MINT = "#5ee2bb"
GOLD = "#ffc361"
SKY = "#6fbfff"
PINK = "#ff8079"
LILAC = "#bd9aff"
COLORS = [MINT, GOLD, SKY, LILAC, PINK]
PHASE_COLOR = dict(zip(["gather", "convert", "other", "paused", "unknown"], COLORS))


@lru_cache(maxsize=64)
def font(size, bold=False):
    return ImageFont.truetype("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf", size)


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


def icon(d, x, y, color, index, r=18):
    def polygon(n, radius, angle=0):
        return [
            (
                x + radius * math.cos(angle + i * math.tau / n),
                y + radius * math.sin(angle + i * math.tau / n),
            )
            for i in range(n)
        ]

    d.polygon(polygon(6, r + 2, math.pi / 6), color)
    shape = index % 6
    if shape == 0:
        d.polygon(polygon(6, r * 0.55, math.pi / 6), INSET)
        d.ellipse((x - 3, y - 3, x + 3, y + 3), color)
    elif shape == 1:
        d.polygon(
            [
                (x + 3, y - 12),
                (x - 8, y + 2),
                (x, y + 2),
                (x - 3, y + 12),
                (x + 9, y - 3),
                (x + 1, y - 3),
            ],
            INSET,
        )
    elif shape == 2:
        for i in (0, math.pi / 2, math.pi / 4, -math.pi / 4):
            a, b = math.sin(i) * 10, math.cos(i) * 10
            d.line((x - a, y - b, x + a, y + b), INSET, 4)
    elif shape == 3:
        d.ellipse((x - 9, y - 9, x + 9, y + 9), outline=INSET, width=3)
        d.line((x, y - 6, x, y, x + 5, y + 3), INSET, 3)
    elif shape == 4:
        for offset in (-5, 3):
            d.line(
                (x - 8, y + offset + 4, x, y + offset - 2, x + 8, y + offset + 4),
                INSET,
                4,
            )
    else:
        d.polygon(polygon(4, 10), INSET)
        d.line((x - 4, y, x + 4, y), color, 3)


def plant(d, x, y, color, i):
    d.ellipse((x - 32, y + 24, x + 32, y + 33), BG)
    d.line((x, y + 4, x, y - 29), MINT, 4)
    for side in (-1, 1):
        a, b = sorted([x + side * 23, x])
        d.ellipse(
            (a, y - 26 + (side * 5), b, y - 13 + (side * 5)),
            MINT if side == 1 else "#31968c",
        )
    if i != 2:
        icon(d, x, y - 30, color, i, 11)
    d.polygon(
        [(x - 24, y - 1), (x + 24, y - 1), (x + 17, y + 27), (x - 17, y + 27)], color
    )
    d.rounded_rectangle((x - 28, y - 7, x + 28, y + 2), 4, fill=TEXT)
    d.polygon([(x, y + 6), (x + 7, y + 13), (x, y + 20), (x - 7, y + 13)], PANEL)


def gradient(image, box, color, top=125, bottom=0):
    x, y, a, b = box
    if b <= y or a <= x:
        return
    alpha = (
        Image.linear_gradient("L")
        .resize((a - x, b - y))
        .point(lambda v: top + (bottom - top) * v / 255)
    )
    image.paste(color, box, alpha)
