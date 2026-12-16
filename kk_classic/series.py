"""Classic display semantics. Heights and offsets in the 6000 x 5800 reference."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Track:
    key: str
    kind: str
    color: str
    offset: int
    height: int


ROWS = tuple(
    Track(*r)
    for r in [
        ("boost", "overlay", "#FFFFFF", 135, 280),
        ("haste", "line", "#F0F0F0", 435, 280),
        ("focus", "line", "#22FF06", 735, 280),
        ("bombcombo", "line", "#A0A0A0", 1035, 280),
        ("balloonaura", "line", "#3350C3", 1335, 280),
        ("inspire", "line", "#F4EF14", 1635, 280),
        ("reindeerfetch", "line", "#CC2C2C", 1935, 280),
        ("honeymark", "levels", "#FFD119", 2235, 120),
        ("pollenmark", "levels", "#FFE994", 2375, 120),
        ("festivemark", "binary", "#C84335", 2515, 120),
        ("passive", "binary", "#0096FF", 2655, 110),
        ("melody", "binary", "#F0F0F0", 2785, 110),
        ("bear", "binary", "#B26F3E", 2915, 110),
        ("babylove", "binary", "#8DE4F3", 3045, 110),
        ("jbshare", "binary", "#F9CCFF", 3175, 110),
        ("guiding", "binary", "#FFEF8E", 3305, 110),
    ]
)
BOOST = {"whiteboost": "#FFFFFF", "redboost": "#E46156", "blueboost": "#56A4E4"}
PASSIVE = {"popstar": "#0096FF", "scorchingstar": "#E31919", "gummystar": "#F9CCFF"}
NEC = {
    "comforting": "#7E9EB3",
    "motivating": "#937DB3",
    "satisfying": "#B398A7",
    "refreshing": "#78B375",
    "invigorating": "#B35951",
}
PHASE = {
    "gather": "#A6FF7C",
    "convert": "#FECA40",
    "other": "#859AAD",
    "paused": "#BBB5BD",
    "unknown": "#655E67",
}
LIMITS = {
    **dict.fromkeys(BOOST, 10),
    **{r.key: 10 for r in ROWS if r.kind == "line"},
    "inspire": 50,
    "honeymark": 3,
    "pollenmark": 3,
}


def ceiling(key, points):
    if key == "inspire":
        return max(5, ((max((v or 0 for t, v in points), default=0) + 4) // 5) * 5)
    return LIMITS.get(key, 1)


def height(kind, value):
    if value is None:
        return None
    return int(value > 0) if kind == "binary" else value
