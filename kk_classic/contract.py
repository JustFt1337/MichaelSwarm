"""Internal rc.3 fixture boundary. No bot input is deserialized here."""

import json
from decimal import Decimal, localcontext
from pathlib import Path

from jsonschema import Draft202012Validator

from .metrics import calculate, delta, segments, stats
from .series import LIMITS

SCHEMA = json.loads(
    Path(__file__).with_name("report.schema.json").read_text(encoding="utf8")
)
VALIDATOR = Draft202012Validator(SCHEMA)


def check(ok, field):
    if not ok:
        raise ValueError(field)


def unique(pairs):
    out = {}
    for k, v in pairs:
        check(k not in out, "duplicate key")
        out[k] = v
    return out


def parse(raw):
    check(len(raw) <= 524288, "size")

    def invalid(_):
        raise ValueError("non-finite")

    r = json.loads(
        raw.decode("utf8"),
        parse_float=Decimal,
        object_pairs_hook=unique,
        parse_constant=invalid,
    )

    def bounded(value, depth):
        check(depth <= 16, "depth")
        if isinstance(value, dict):
            for item in value.values():
                bounded(item, depth + 1)
        elif isinstance(value, list):
            for item in value:
                bounded(item, depth + 1)

    bounded(r, 0)
    error = next(VALIDATOR.iter_errors(r), None)
    if error:
        raise ValueError(error.json_path)
    return r


def normalize(raw):
    r = parse(raw)
    g, s = r["graph"], r["summary"]
    end = r["window_end"]
    w = end - r["window_start"]
    duration = end - r["session_start"]
    check(
        0 < w <= 3600
        and w <= duration
        and end == r["observed_at"]
        and s["elapsed_s"] == w,
        "window",
    )

    def series(seq, step, final=False, panel=False):
        rows = []
        for pt in seq:
            t, v = pt["at_s"], pt["value"]
            check(
                (-duration <= t <= 0 if panel else 0 <= t < w or (final and t == w)),
                "time",
            )
            check(
                not rows
                or (rows[-1][0] < t and (t == w or t // step != rows[-1][0] // step)),
                "order",
            )
            rows.append((t, None if v is None else int(v)))
        return rows

    events = g["activity"] or [{"at_s": 0, "phase": "unknown"}]
    times = [x["at_s"] for x in events]
    check(
        times[0] == 0 and times == sorted(set(times)) and times[-1] < w, "phase order"
    )
    tracks = unique((b["key"], series(b["samples"], 6)) for b in g["buffs"])
    check(
        len(tracks.keys() & {"popstar", "scorchingstar", "gummystar"}) <= 1, "passive"
    )
    for b in g["buffs"]:
        limit = LIMITS.get(
            b["key"], {"flag": 1, "percent": 100}.get(b["unit"], 2**53 - 1)
        )
        check(all(v is None or v <= limit for t, v in tracks[b["key"]]), "buff unit")
    effects = unique((e["key"], e["value"]) for e in s["effects"])
    for e in s["effects"]:
        check(
            e["at_s"] <= w and (e["unit"] != "percent" or (e["value"] or 0) <= 100),
            "effect",
        )
    pots = unique((p["slot"], p) for p in s["planters"])
    check(
        all(
            p["at_s"] <= w
            and p["field_id"] in (None, 1, 2, 3, 4, 5, 6)
            and p["type_id"] in (1, 2, 3, 4, 5)
            for p in pots.values()
        ),
        "planter",
    )
    inv = unique((i["item_id"], i) for i in g["inventory"])
    for key, i in inv.items():
        check(key == 1 and i["net"] == s["counters"]["tickets_net"], "tickets")
        check(
            (i["gained"] is None and i["spent"] is None)
            or (
                None not in (i["gained"], i["spent"])
                and i["gained"] - i["spent"] == i["net"]
            ),
            "ledger",
        )
    data = {
        "width": w,
        "start": r["window_start"],
        "duration": duration,
        "partial": r["partial"],
        "honey": series(g["honey"], 60, True),
        "bag": series(g["bag"], 1),
        "panel": series(g["panel12h"], 240, panel=True),
        "tracks": tracks,
        "events": events,
        "counters": s["counters"],
        "effects": effects,
        "pots": pots,
        "session": r["session"],
    }
    m = calculate(data)
    for key in ("net", "balance"):
        check(s[key] == (None if m[key] is None else str(m[key])), key)
    with localcontext() as ctx:
        ctx.prec = 48
        check(
            s["rate_per_s"] == (None if m["rate"] is None else round(m["rate"], 6)),
            "rate",
        )
    session = r["session"]
    ph = session["phase_s"]
    check(
        sum(ph.values()) == duration
        and session["observed_s"] == duration - ph["unknown"]
        and all(ph[k] >= v for k, v in m["phases"].items()),
        "session phases",
    )
    panel = dict(data["panel"])
    for t, v in data["honey"]:
        if v is not None and panel.get(t - w) is not None:
            check(panel[t - w] == v, "panel")
    origin = panel.get(-duration) if duration > w else dict(data["honey"]).get(0)
    if origin is not None and m["balance"] is not None:
        check(session["net"] == str(delta(origin, m["balance"])), "session net")
    coverage = unique(
        ((c["metric"], c["key"]), (c["observed_s"], c["expected_s"]))
        for c in r["coverage"]
    )
    observed = w - m["phases"]["unknown"]
    expected = {
        ("honey", None): (sum(b - a for a, b, _ in m["rates"]), w),
        ("bag", None): (stats(data["bag"], 1, w)["observed"], w),
        ("activity", None): (observed, w),
        ("session", None): (observed, w),
        ("panel12h", None): (
            sum(max(0, b - max(-w, a)) for a, b, _, _ in segments(data["panel"], 240)),
            w,
        ),
    }
    for k, v in m["metrics"].items():
        expected["buffs", k] = (v["observed"], w)
    for k, v in effects.items():
        expected["effects", k] = (int(v is not None), 1)
    for slot in pots:
        expected["planters", str(slot)] = (1, 1)
    for metric, items in [("counters", s["counters"]), ("inventory", inv)]:
        for k, v in items.items():
            idx = (metric, str(k))
            n = coverage.get(idx, (0, w))[0]
            check(n <= w and (not n or v is not None), metric)
            if v is not None or idx in coverage:
                expected[idx] = (n, w)
    for k in r["omitted"]:
        check(
            not any(metric == k and n for (metric, _), (n, _) in expected.items()),
            "omitted",
        )
        expected = {i: v for i, v in expected.items() if i[0] != k}
    check(expected == coverage, "coverage")
    check(all(0 <= n <= width for n, width in expected.values()), "coverage bounds")
    check(
        r["partial"]
        or (
            w == 3600 and not r["omitted"] and all(n == d for n, d in coverage.values())
        ),
        "partial",
    )
    return data, m
