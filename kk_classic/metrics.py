"""Pure functions. All durations in seconds and all balances exact."""

import itertools
from decimal import Decimal, localcontext

PHASES = ("gather", "convert", "other", "paused", "unknown")


def ratio(a, b):
    if a is None or not b:
        return None
    with localcontext() as ctx:
        ctx.prec = 48
        return Decimal(a) / Decimal(b)


def delta(a, b):
    return None if a is None or b is None else int(b) - int(a)


def phases(events, w):
    totals = dict.fromkeys(PHASES, 0)
    for event, nxt in zip(events, events[1:] + [{"at_s": w}]):
        totals[event["phase"]] += nxt["at_s"] - event["at_s"]
    return totals


def shares(values):
    total = sum(values.values())
    if not total:
        return dict.fromkeys(values, None)
    parts = {k: v * 100 // total for k, v in values.items()}
    for k in sorted(values, key=lambda k: values[k] * 100 % total, reverse=True)[
        : 100 - sum(parts.values())
    ]:
        parts[k] += 1
    return parts


def intervals(points, step, w):
    for t, v in points:
        if v is not None:
            yield t, min(w, (t // step + 1) * step), v


def stats(points, step, w):
    known = positive = area = 0
    for t, end, v in intervals(points, step, w):
        duration = end - t
        known += duration
        positive += duration * (v > 0)
        area += duration * v
    return {
        "observed": known,
        "coverage": ratio(known, w),
        "uptime": ratio(positive, known),
        "mean": ratio(area, known),
        "active_mean": ratio(area, positive),
    }


def segments(points, step):
    for (a, x), (b, y) in itertools.pairwise(points):
        if 0 < b - a <= step and x is not None and y is not None:
            yield a, b, x, y


def calculate(data):
    w = data["width"]
    honey = data["honey"]
    base = dict(honey).get(0)
    balance = dict(honey).get(w)
    net = delta(base, balance)
    rates = [(a, b, ratio(y - x, b - a)) for a, b, x, y in segments(honey, 60)]
    session_net = data["session"]["net"]
    return {
        "session_hourly": ratio(int(session_net) * 3600, data["duration"])
        if session_net is not None
        else None,
        "balance": balance,
        "net": net,
        "rate": ratio(net, w),
        "rates": rates,
        "cumulative": [(t, delta(base, v)) for t, v in honey],
        "phases": phases(data["events"], w),
        "gather_means": {
            k: gather_mean(v, data["events"], w) for k, v in data["tracks"].items()
        },
        "metrics": {k: stats(v, 6, w) for k, v in data["tracks"].items()},
        "coverage": ratio(sum(b - a for a, b, _ in rates), w),
    }


def gather_mean(points, events, w):
    """Integrate only known sample seconds intersecting half-open Gather spans."""
    spans = [
        (a["at_s"], b["at_s"])
        for a, b in zip(events, events[1:] + [{"at_s": w}])
        if a["phase"] == "gather"
    ]
    total = known = i = 0
    for start, end, v in intervals(points, 6, w):
        while i < len(spans) and spans[i][1] <= start:
            i += 1
        j = i
        while j < len(spans) and spans[j][0] < end:
            a, b = spans[j]
            n = max(0, min(end, b) - max(start, a))
            total += n * v
            known += n
            j += 1
    return ratio(total, known)
