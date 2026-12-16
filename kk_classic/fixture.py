"""Fixed UTC clock and integer-only generator. No external data or random seed."""

import json
from datetime import UTC, datetime
from decimal import Decimal

TRACKS = [
    "blueboost",
    "redboost",
    "whiteboost",
    "haste",
    "focus",
    "bombcombo",
    "balloonaura",
    "inspire",
    "reindeerfetch",
    "honeymark",
    "pollenmark",
    "festivemark",
    "popstar",
    "melody",
    "bear",
    "babylove",
    "jbshare",
    "guiding",
]
FLAGS = {"popstar", "bear", "babylove", "guiding"}
NECTAR = ["comforting", "motivating", "satisfying", "refreshing", "invigorating"]
TARGET = 397_200_000_000_000
BASE = 1_366_800_000_000_000
START = int(datetime(2026, 12, 16, 19, 20, tzinfo=UTC).timestamp())


def encode(obj):
    rate = obj["summary"]["rate_per_s"]
    raw = json.dumps(obj, separators=(",", ":"), allow_nan=False, default=str)
    if isinstance(rate, Decimal):
        raw = raw.replace(f'"rate_per_s":"{rate}"', f'"rate_per_s":{rate}')
    return raw.encode()


def point(t, v):
    return {"at_s": t, "value": v}


def noise_at(i, seed):
    # Stable integer mix instead of platform-dependent floating noise.
    x = (i + seed * 3571) * 2654435761 & 0xFFFFFFFF
    x = ((x ^ (x >> 16)) * 2246822519) & 0xFFFFFFFF
    return (x ^ (x >> 13)) % 1000


def level(k, i, j):
    n = noise_at(i, j)
    block = noise_at(i // 9, j)
    if k == "whiteboost":
        return 0
    if k == "redboost":
        return 10 if block > 180 and n > 24 else (6 if block > 90 and n > 400 else 0)
    if k == "blueboost":
        return 1 if i % 217 < 11 else 0
    if k == "haste":
        return min(10, (i % 31) // 3 + block % 3 + n % 2) if block > 100 else 0
    if k == "focus":
        return 10 if block > 122 and n > 26 else n % 4
    if k == "bombcombo":
        return (n % 11 if n > 495 else n % 3) if block > 130 else 0
    if k == "balloonaura":
        return 3 if n > 992 else int(n > 862)
    if k == "inspire":
        return 11 + n % 4 if n > 968 else (n % 5 if n > 790 else int(n > 710))
    if k == "reindeerfetch":
        return 0
    if k in ("honeymark", "pollenmark"):
        return n % 3 + 1 if n > 435 and block > 115 else 0
    if k == "festivemark":
        return int(i % 97 < 5)
    if k == "popstar":
        return int(7 < i % 41 < 19)
    if k == "melody":
        return 2 if n > 870 else int(n > 86)
    if k == "bear":
        return int(noise_at(i // 3, j) > 349)
    if k == "babylove":
        return int(noise_at(i // 5, j) > 360)
    if k == "jbshare":
        return 3 if i % 106 < 76 else 0
    return 0


def example():
    w = 3600
    weights = [
        32,
        52,
        16,
        151,
        87,
        130,
        48,
        42,
        37,
        8,
        102,
        17,
        45,
        56,
        33,
        34,
        52,
        55,
        18,
        37,
        80,
        94,
        46,
        149,
        35,
        181,
        212,
        7,
        23,
        41,
        52,
        35,
        26,
        38,
        19,
        78,
        40,
        33,
        17,
        162,
        9,
        89,
        50,
        59,
        15,
        114,
        124,
        70,
        95,
        55,
        38,
        36,
        35,
        74,
        29,
        53,
        24,
        219,
        34,
        12,
    ]
    honey = [
        point(i * 60, str(BASE + TARGET * sum(weights[:i]) // sum(weights)))
        for i in range(61)
    ]
    bag = []
    fill = 19
    for i in range(w):
        fill = max(0, min(100, fill + noise_at(i, 42) % 44 - 7))
        if i == 2160 or (i > 2160 and i < 2236):
            fill = max(0, fill - 10)
        bag.append(point(i, fill))
        if fill >= 100 or (fill > 50 and noise_at(i, 44) < 65):
            fill = noise_at(i, 46) % 28
    steps = [noise_at(i // 8, 11) + 100 for i in range(165)]
    panel = [
        point(
            (i - 180) * 240,
            str(
                BASE
                - 900_000_000_000_000
                + 900_000_000_000_000 * sum(steps[:i]) // sum(steps)
            ),
        )
        for i in range(165)
    ] + [point(q["at_s"] - w, q["value"]) for q in honey[::4]]
    buffs = [
        {
            "key": k,
            "unit": "flag" if k in FLAGS else "stacks",
            "samples": [point(i * 6, level(k, i, j)) for i in range(600)],
        }
        for j, k in enumerate(TRACKS)
    ]
    events = [
        (0, "gather"),
        (1120, "other"),
        (1200, "gather"),
        (2160, "convert"),
        (2236, "gather"),
        (3000, "other"),
        (3086, "gather"),
    ]
    counters = {
        "tickets_net": -25,
        "disconnects": 0,
        "quests": 3,
        "boss": 1,
        "bug": 18,
        "planters": 2,
        "sprouts": 5,
        "vicious": 1,
        "windy": 0,
    }
    effects = [
        {"key": k, "unit": u, "value": v, "at_s": w}
        for k, u, v in zip(
            ["clock", "blessing", "bloat", "tideblessing", "mondo"] + NECTAR,
            ["stacks", "stacks", "multiplier_x100", "multiplier_x100", "stacks"]
            + ["percent"] * 5,
            [5, 39, 456, 112, 6, 84, 79, 82, 95, 97],
        )
    ]
    pots = [
        {
            "slot": i,
            "type_id": i,
            "field_id": i,
            "nectar": NECTAR[i - 1],
            "remaining_s": t,
            "growth_pct": g,
            "at_s": w,
        }
        for i, (t, g) in enumerate([(1756, 72), (2923, 59), (4608, 34)], 1)
    ]
    cov = []

    def add(metric, key=None, n=w):
        cov.append({"metric": metric, "key": key, "expected_s": n, "observed_s": n})

    for m in ["honey", "bag", "activity", "session", "panel12h"]:
        add(m)
    for k in TRACKS:
        add("buffs", k)
    for k in counters:
        add("counters", k)
    for e in effects:
        add("effects", e["key"], 1)
    for i in range(1, 4):
        add("planters", str(i), 1)
    add("inventory", "1")
    net = int(honey[-1]["value"]) - int(honey[0]["value"])
    return {
        "schema": "kk.stats/1",
        "kind": "hour",
        "report_id": "demo-classic-00001",
        "run_id": "synthetic-run-0001",
        "settings_rev": 1,
        "registry_rev": 2,
        "session_start": START - 39600,
        "window_start": START,
        "window_end": START + w,
        "observed_at": START + w,
        "partial": False,
        "omitted": [],
        "coverage": cov,
        "session": {
            "net": str(int(honey[-1]["value"]) - int(panel[0]["value"])),
            "observed_s": 43200,
            "phase_s": {
                "gather": 39160,
                "convert": 1240,
                "other": 2800,
                "paused": 0,
                "unknown": 0,
            },
        },
        "summary": {
            "balance": honey[-1]["value"],
            "net": str(net),
            "rate_per_s": round(Decimal(net) / w, 6),
            "elapsed_s": w,
            "counters": counters,
            "effects": effects,
            "planters": pots,
        },
        "graph": {
            "honey": honey,
            "bag": bag,
            "panel12h": panel,
            "buffs": buffs,
            "activity": [{"at_s": t, "phase": k} for t, k in events],
            "inventory": [{"item_id": 1, "net": -25, "gained": 5, "spent": 30}],
        },
    }


def reference():
    """One synthetic hour shaped like the supplied 20:28 UTC reference."""
    from .metrics import phases

    r = example()
    start = START + 4080
    r.update(
        session_start=start,
        window_start=start,
        window_end=start + 3600,
        observed_at=start + 3600,
        run_id="reference-run-0001",
        report_id="reference-hour-001",
    )
    g, s = r["graph"], r["summary"]
    weights = [
        135,
        124,
        80,
        219,
        65,
        112,
        373,
        112,
        103,
        158,
        166,
        162,
        71,
        26,
        191,
        191,
        75,
        66,
        136,
        135,
        104,
        119,
        117,
        25,
        97,
        76,
        58,
        8,
        105,
        116,
        31,
        9,
        204,
        49,
        108,
        49,
        115,
        74,
        661,
        223,
        210,
        41,
        20,
        7,
        30,
        17,
        5,
        39,
        329,
        218,
        87,
        180,
        51,
        883,
        91,
        117,
        16,
        383,
        27,
        5,
    ]
    initial = 1_813_500_000_000_000
    g["honey"] = [
        point(
            i * 60,
            str(initial + 471_500_000_000_000 * sum(weights[:i]) // sum(weights)),
        )
        for i in range(61)
    ]
    g["panel12h"] = [point(q["at_s"] - 3600, q["value"]) for q in g["honey"][::4]]
    g["activity"] = [
        {"at_s": t, "phase": p}
        for t, p in [
            (0, "gather"),
            (1560, "other"),
            (1610, "gather"),
            (1890, "other"),
            (1951, "gather"),
            (2600, "convert"),
            (2680, "gather"),
            (2780, "other"),
            (2920, "gather"),
        ]
    ]
    for p in g["bag"]:
        i = p["at_s"]
        p["value"] = (
            0
            if 1860 <= i < 1960 or 2620 <= i < 2700
            else min(100, noise_at(i, 102) % 114)
            if i % 19 < 12
            else noise_at(i, 120) % 35
        )
    for b in g["buffs"]:
        if b["key"] == "festivemark":
            b["samples"] = [point(i * 6, 0) for i in range(600)]
        if b["key"] == "popstar":
            b["key"] = "scorchingstar"
            b["samples"] = [point(i * 6, int(0 < i % 20 < 9)) for i in range(600)]
    for c in r["coverage"]:
        if c["key"] == "popstar":
            c["key"] = "scorchingstar"
    net = int(g["honey"][-1]["value"]) - initial
    r["session"].update(
        net=str(net), observed_s=3600, phase_s=phases(g["activity"], 3600)
    )
    s.update(
        net=str(net),
        rate_per_s=round(Decimal(net) / 3600, 6),
        balance=g["honey"][-1]["value"],
    )
    for item, n in zip(s["effects"], [5, 39, 0, 0, 5, 97, 86, 77, 90, 93]):
        item["value"] = n
    for p, kind, field, nectar, remaining in zip(
        s["planters"],
        [4, 1, 5],
        [4, 5, 6],
        ["motivating", "satisfying", "satisfying"],
        [2520, 4428, 6019],
    ):
        p.update(type_id=kind, field_id=field, nectar=nectar, remaining_s=remaining)
    g["inventory"][0].update(net=-18, gained=5, spent=23)
    s["counters"].update(
        tickets_net=-18, quests=0, bug=9, planters=3, sprouts=0, vicious=0
    )
    return r


def short(unknown=False):
    r = example()
    r.update(
        partial=True,
        run_id="synthetic-run-0002",
        window_end=r["window_start"] + 90,
        observed_at=r["window_start"] + 90,
        session_start=r["window_start"],
        omitted=[
            "bag",
            "buffs",
            "inventory",
            "planters",
            "effects",
            "panel12h",
            "counters",
        ],
    )
    final = None if unknown else "75"
    r["graph"].update(
        honey=[point(0, "100"), point(60, None), point(90, final)],
        panel12h=[],
        inventory=[],
        buffs=[],
        bag=[],
        activity=[{"at_s": 0, "phase": "gather"}, {"at_s": 30, "phase": "unknown"}],
    )
    r["summary"].update(
        balance=final,
        net=None if unknown else "-25",
        rate_per_s=None if unknown else Decimal("-0.277778"),
        elapsed_s=90,
        effects=[],
        planters=[],
        counters=dict.fromkeys(r["summary"]["counters"]),
    )
    r["session"].update(
        net=r["summary"]["net"],
        observed_s=30,
        phase_s={"gather": 30, "unknown": 60, "convert": 0, "other": 0, "paused": 0},
    )
    r["coverage"] = [
        {"metric": k, "key": None, "observed_s": n, "expected_s": 90}
        for k, n in [("honey", 0), ("activity", 30), ("session", 30)]
    ]
    return r
