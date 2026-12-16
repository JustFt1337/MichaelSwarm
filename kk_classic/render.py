"""One renderer. Widgets receive a local canvas and a prepared view."""

import io
import itertools
import json
from pathlib import Path

from PIL import Image, ImageDraw

from .art import (
    BG,
    COLORS,
    DIM,
    GOLD,
    GRID,
    INSET,
    LILAC,
    MINT,
    PANEL,
    PHASE_COLOR,
    PINK,
    SKY,
    TEXT,
    gradient,
    icon,
    label,
    plant,
)
from .metrics import intervals, segments
from .presentation import DASH, clock, compact, elapsed

LAYOUT = json.loads(Path(__file__).with_name("Classic.layout.json").read_text())
WIDGETS = {}


def widget(name):
    def register(func):
        WIDGETS[name] = func
        return func

    return register


def title(im, d, name, sub, color):
    d.rounded_rectangle((24, 23, 30, 50), 3, color)
    label(d, (46, 36), name, 27, TEXT, True)
    label(d, (im.width - 28, 37), sub, 18, color, True, "rm", im.width - 330)


def ticks(d, start, w, x, right, y, count=6):
    for i in range(count + 1):
        t = start + w * i // count
        label(
            d,
            (x + (right - x) * i / count, y),
            clock(t),
            16,
            DIM,
            anchor="lm" if not i else "rm" if i == count else "mm",
        )


def area(im, points, color, box):
    if len(points) < 2:
        return
    x, y, a, b = box
    poly = [(points[0][0], b), *points, (points[-1][0], b)]
    layer = Image.new("RGB", (a - x + 1, b - y + 1), INSET)
    gradient(layer, (0, 0, layer.width, layer.height), color, 150, 15)
    mask = Image.new("L", layer.size)
    ImageDraw.Draw(mask).polygon([(i - x, j - y) for i, j in poly], 255)
    im.paste(layer, (x, y), mask)
    ImageDraw.Draw(im).line(points, color, 3, joint="curve")


@widget("line_area")
def honey(im, d, v):
    title(im, d, "Honey / sec", "AVG   " + compact(v["rate"]) + " / s", GOLD)
    x, y, a, b = 130, 83, im.width - 32, im.height - 58
    w = v["width"]
    rates = v["rates"]
    lo = min([0] + [float(t[2]) for t in rates])
    hi = max([0] + [float(t[2]) for t in rates])
    if hi == lo:
        hi = 1

    def X(t):
        return x + round((a - x) * t / w)

    def Y(value):
        return b - round((float(value) - lo) * (b - y) / (hi - lo))

    for i in range(5):
        val = lo + (hi - lo) * i / 4
        d.line((x, Y(val), a, Y(val)), GRID, 1)
        label(d, (x - 14, Y(val)), compact(val, 1), 16, DIM, anchor="rm", width=x - 24)
    for i in range(7):
        tx = X(w * i / 6)
        d.line((tx, y, tx, b), GRID)
    for event, nxt in zip(v["events"], v["events"][1:] + [{"at_s": w}]):
        d.rectangle(
            (X(event["at_s"]), b + 9, X(nxt["at_s"]), b + 13),
            PHASE_COLOR[event["phase"]],
        )
    for start, stop, val in rates:
        l, r = X(start), X(stop)
        color = GOLD if val >= 0 else PINK
        top, bottom = sorted((Y(val), Y(0)))
        gradient(
            im,
            (l, top, r, bottom),
            color,
            155 if val >= 0 else 20,
            20 if val >= 0 else 155,
        )
        d.line((l, Y(val), r, Y(val)), color, 3)
    for one, two in itertools.pairwise(rates):
        if one[1] == two[0]:
            d.line((X(one[1]), Y(one[2]), X(two[0]), Y(two[2])), GOLD, 2)
    if not rates:
        label(d, ((x + a) / 2, (y + b) / 2), "No observations", 22, DIM, anchor="mm")
    ticks(d, v["start"], w, x, a, b + 34)


def peak_columns(rows, w, pixels):
    result = [None] * pixels
    for t, value in rows:
        if value is None:
            continue
        l = t * pixels // w
        for i in range(l, max(l + 1, (t + 1) * pixels // w)):
            result[i] = max(value, result[i] or 0)
    return result


@widget("gradient")
def backpack(im, d, v):
    peak = max((n for _, n in v["bag"] if n is not None), default=None)
    title(
        im, d, "Backpack", "PEAK   " + (DASH if peak is None else str(peak) + "%"), MINT
    )
    x, y, a, b = 130, 70, im.width - 32, im.height - 43
    for i in (0, 50, 100):
        ty = b - round(i * (b - y) / 100)
        d.line((x, ty, a, ty), GRID)
        label(d, (x - 14, ty), str(i) + "%", 16, DIM, anchor="rm")
    cols = peak_columns(v["bag"], v["width"], a - x)
    for j in range(b - y + 1):
        pct = 100 * j / (b - y)
        c0, c1, f = (
            (MINT, GOLD, pct / 75) if pct < 75 else (GOLD, PINK, (pct - 75) / 25)
        )
        c = tuple(
            round(int(c0[i : i + 2], 16) * (1 - f) + int(c1[i : i + 2], 16) * f)
            for i in [1, 3, 5]
        )
        for i, n in enumerate(cols):
            if n is not None and n >= pct:
                im.putpixel((x + i, b - j), c)
    ticks(d, v["start"], v["width"], x, a, b + 22)


ROWS = [
    "blueboost+redboost+whiteboost",
    "haste",
    "focus",
    "bombcombo",
    "balloonaura",
    "inspire",
    "reindeerfetch",
    "honeymark",
    "pollenmark",
    "festivemark",
    "passive",
    "melody",
    "bear",
    "babylove",
    "jbshare",
    "guiding",
]
NAMES = [
    "Boosts",
    "Haste",
    "Focus",
    "Bomb Combo",
    "Balloon Aura",
    "Inspire",
    "Reindeer Fetch",
    "Honey Mark",
    "Pollen Mark",
    "Festive Mark",
    "Passive",
    "Melody",
    "Bear",
    "Baby Love",
    "Jelly Bean",
    "Guiding Star",
]
PALETTE = [
    SKY,
    MINT,
    LILAC,
    PINK,
    GOLD,
    "#9bafff",
    "#ff967b",
    GOLD,
    "#a5e677",
    "#ef90bc",
    SKY,
    "#cba7ff",
    "#f9af7a",
    "#fc98ca",
    "#5cd4da",
    "#b4c6ff",
]


@widget("tracks")
def tracks(im, d, v):
    title(im, d, "Buff Uptime", "AVG STACKS   /   UPTIME", SKY)
    x, a = 255, im.width - 162
    w = v["width"]
    passive = next(
        (k for k in ("popstar", "scorchingstar", "gummystar") if k in v["tracks"]), None
    )
    for i, (row, name, color) in enumerate(zip(ROWS, NAMES, PALETTE)):
        y = 76 + i * 69
        if row == "passive":
            row = passive or row
            name = {
                "popstar": "Pop Star",
                "scorchingstar": "Scorching",
                "gummystar": "Gummy Star",
            }.get(row, name)
        d.rounded_rectangle((x, y, a, y + 54), 6, INSET)
        icon(d, 43, y + 27, color, i, 16)
        label(d, (76, y + 27), name, 19, TEXT, True, width=x - 80)
        for j in range(1, 6):
            tx = x + (a - x) * j / 6
            d.line((tx, y, tx, y + 54), GRID)
        keys = row.split("+")
        binary = row in ("reindeerfetch", "bear", "babylove", "guiding", passive)
        cap = max(
            [1] + [n for k in keys for _, n in v["tracks"].get(k, []) if n is not None]
        )
        for j, key in enumerate(keys):
            c = [SKY, PINK, TEXT][j] if not i else color
            m = v["tracks"].get(key)
            s = v["metrics"].get(key)
            result = DASH
            if s and s["observed"]:
                result = f"{s['uptime'] * 100:.1f}%" if binary else f"×{s['mean']:.2f}"
                if s["coverage"] < 1:
                    result += "*"
            label(
                d,
                (im.width - 30, y + (10 + 17 * j if not i else 27)),
                result,
                15 if not i else 19,
                c,
                True,
                "rm",
                120,
            )
            if not m:
                continue
            for t, end, n in intervals(m, 6, w):
                left = x + round((a - x) * t / w)
                right = x + round((a - x) * end / w)
                top = y + 49 - round(44 * n / cap)
                if n and (binary or 7 <= i <= 9 or i >= 11):
                    d.rectangle((left, top, max(left, right - 1), y + 49), c)
                else:
                    if i and n:
                        d.rectangle(
                            (left, top, right, y + 49),
                            tuple(int(c[j : j + 2], 16) // 3 for j in (1, 3, 5)),
                        )
                    d.line((left, top, right, top), c, 2)
    ticks(d, v["start"], w, x, a, im.height - 22)


@widget("panel")
def panel(im, d, v):
    d.rounded_rectangle(
        (0, 0, im.width - 1, im.height - 1), 28, fill="#0e1b2a", outline=GRID, width=2
    )


def header(im, d, text, right="", c=MINT):
    label(d, (20, 27), text, 23, TEXT, True)
    label(d, (im.width - 20, 28), right, 16, c, True, "rm", 218)


def card(im, d, v, session):
    h = im.height
    header(
        im,
        d,
        "Session" if session else ("Partial window" if v["partial"] else "Last Hour"),
        v["duration_text"] if session else v["hour"],
        SKY if session else GOLD,
    )
    totals = v["session"]["phase_s"] if session else v["phases"]
    percentages = v["session_split"] if session else v["split"]
    values = (
        (
            ("Balance", compact(v["balance"], 4)),
            (
                "Change",
                compact(v["session"]["net"] and int(v["session"]["net"]), 2, True),
            ),
        )
        if session
        else (
            ("Balance change", compact(v["net"], 2, True)),
            ("Average / sec", compact(v["rate"])),
        )
    )
    for i, (name, value) in enumerate(values):
        label(d, (20, 68 + i * 31), name, 19, DIM)
        label(d, (im.width - 20, 68 + i * 31), value, 22, TEXT, True, "rm", 236)
    angle = -90
    rows = [k for k in totals if totals[k] or k in ("gather", "convert", "other")]
    for j, k in enumerate(rows):
        stop = angle + 360 * totals[k] / sum(totals.values())
        c = PHASE_COLOR[k]
        if stop > angle:
            d.arc((24, 131, 138, 245), angle, stop, c, width=15)
        angle = stop
        y = 188 + (j - (len(rows) - 1) / 2) * min(37, 115 / len(rows))
        d.ellipse((164, y - 5, 174, y + 5), c)
        label(d, (182, y), k.title(), 16, DIM)
        label(d, (373, y), elapsed(totals[k]), 16, TEXT, anchor="rm", width=100)
        label(d, (446, y), str(percentages[k]) + "%", 16, c, True, "rm")
    label(d, (81, 189), str(percentages["gather"]) + "%", 23, MINT, True, "mm")
    points = v["panel"] if session else v["cumulative"]
    values = [n for _, n in points if n is not None]
    if not values:
        return
    low = min(values)
    span = max(1, max(values) - low)
    x, a, y, b = 20, im.width - 20, 284, h - 40
    start = -43200 if session else 0
    period = 43200 if session else v["width"]
    for i in range(5):
        tx = x + (a - x) * i / 4
        d.line((tx, y, tx, b), GRID)

    def point(t, n):
        return (
            x + round((a - x) * (t - start) / period),
            b - round((n - low) * (b - y) / span),
        )

    color = SKY if session else GOLD
    group = []
    for t, u, l, r in segments(points, 240 if session else 60):
        p, q = point(t, l), point(u, r)
        if group and group[-1] != p:
            area(im, group, color, (x, y, a, b))
            group = []
        group.extend((p, q))
    area(im, group, color, (x, y, a, b))
    label(
        d,
        (20, 266),
        "BALANCE  ·  12H" if session else "CUMULATIVE CHANGE",
        14,
        DIM,
        True,
    )
    label(
        d,
        (a, 266),
        compact(min(values)) + " → " + compact(max(values)),
        14,
        color,
        True,
        "rm",
        210,
    )
    ticks(
        d, v["start"] + (v["width"] if session else 0) + start, period, x, a, h - 18, 3
    )


@widget("window_card")
def window_card(im, d, v):
    card(im, d, v, False)


@widget("session_card")
def session_card(im, d, v):
    card(im, d, v, True)


@widget("effects_card")
def effects(im, d, v):
    header(im, d, "Buffs", "NECTAR  /  %")
    for j, (k, n) in enumerate(
        zip(
            ["clock", "blessing", "bloat", "tideblessing", "mondo"],
            ["Clock", "Blessing", "Bloat", "Tide", "Mondo"],
        )
    ):
        x = 55 + j * 89
        icon(d, x, 71, COLORS[j], j + 3, 19)
        label(d, (x, 107), n, 15, DIM, anchor="mm")
        val = v["effects"].get(k)
        label(
            d,
            (x, 130),
            ("×" + str(val) if not j and val is not None else elapsed(val)),
            16,
            TEXT,
            True,
            "mm",
            85,
        )
    for j, k in enumerate(
        ["comforting", "motivating", "satisfying", "refreshing", "invigorating"]
    ):
        x = 55 + j * 89
        val = v["effects"].get(k)
        bounds = (x - 29, 155, x + 29, 213)
        d.ellipse(bounds, outline=GRID, width=6)
        if val:
            d.arc(bounds, -90, -90 + 3.6 * val, COLORS[j], 6)
        label(d, (x, 184), val if val is not None else DASH, 17, TEXT, True, "mm")
        label(d, (x, 230), k[:3].upper(), 14, DIM, True, "mm")


@widget("planter_card")
def planters(im, d, v):
    header(im, d, "Planters", "TIME LEFT")
    for j, p in v["pots"].items():
        x = 80 + 153 * (j - 1)
        plant(d, x, 89, COLORS[j - 1], p["type_id"])
        field = {1: "Clover", 2: "Pine", 3: "Rose"}.get(p["field_id"], DASH)
        label(
            d,
            (x, 132),
            field + " · " + (p["nectar"] or DASH)[:3].upper(),
            15,
            DIM,
            anchor="mm",
        )
        label(d, (x, 155), elapsed(p["remaining_s"]), 18, TEXT, True, "mm")


@widget("events_card")
def events(im, d, v):
    header(im, d, "Stats", "WINDOW TOTALS")
    for i, (key, name) in enumerate(
        zip(
            [
                "tickets_net",
                "disconnects",
                "quests",
                "boss",
                "bug",
                "planters",
                "sprouts",
                "vicious",
                "windy",
            ],
            [
                "Tickets · net",
                "Disconnects",
                "Quests done",
                "Boss kills",
                "Bug kills",
                "Planters",
                "Sprouts",
                "Vicious kills",
                "Windy kills",
            ],
        )
    ):
        y = 69 + i * 38
        d.line((20, y + 18, im.width - 20, y + 18), GRID)
        icon(d, 34, y, COLORS[i % 5], i, 11)
        label(d, (61, y), name, 19, DIM)
        val = v["counters"][key]
        label(
            d,
            (im.width - 22, y),
            DASH if val is None else str(val),
            20,
            PINK if (val or 0) < 0 else TEXT,
            True,
            "rm",
        )
    label(d, (20, 407), "KK   /   CLASSIC", 15, GOLD, True)
    label(d, (im.width - 20, 407), v["date"], 15, DIM, True, "rm")


def render(view, layout=LAYOUT):
    size = layout["canvas"]
    im = Image.new("RGB", (size["width"], size["height"]), BG)
    d = ImageDraw.Draw(im)
    label(
        d,
        (42, 20),
        "K O N T U R N A Y A   K A R T A     /     C L A S S I C",
        16,
        GOLD,
        True,
    )
    label(
        d, (1024, 20), view["date"] + "    ·    " + view["period"], 17, DIM, True, "mm"
    )
    label(
        d,
        (2006, 20),
        "SYNTHETIC    /    " + ("PARTIAL" if view["partial"] else "DEMO"),
        16,
        SKY,
        True,
        "rm",
    )
    for item in sorted(layout["widgets"], key=lambda x: x["z"]):
        if not item["visible"]:
            continue
        x, y, w, h = [item[k] for k in ("x", "y", "w", "h")]
        tile = Image.new("RGB", (w, h), PANEL)
        WIDGETS[item["type"]](tile, ImageDraw.Draw(tile), view)
        mask = Image.new("L", (w, h))
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), 20, 255)
        im.paste(tile, (x, y), mask)
    if view["partial"]:
        label(
            d,
            (42, 1959),
            "* Partial coverage   ·   gaps indicate missing observations",
            16,
            DIM,
        )
    output = io.BytesIO()
    im.save(output, "PNG")
    return output.getvalue()
