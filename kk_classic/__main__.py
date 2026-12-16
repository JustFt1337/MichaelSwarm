"""Offline demo and Linux benchmark. Writes synthetic artifacts only."""

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

from .fixture import encode, example, reference, short


def columnar(report):
    """Measurement only. Never sent to a service."""
    import copy

    out = copy.deepcopy(report)
    graph = out["graph"]
    for group, key in [(graph, k) for k in ("honey", "bag", "panel12h")] + [
        (b, "samples") for b in graph["buffs"]
    ]:
        pts = group[key]
        group[key] = {
            "at_s": [p["at_s"] for p in pts],
            "value": [p["value"] for p in pts],
        }
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--runs", type=int, default=5, choices=range(1, 51))
    parser.add_argument(
        "--scene", choices=["session", "reference", "partial"], default="session"
    )
    args = parser.parse_args()
    args.directory.mkdir(exist_ok=True, parents=True)
    wall = time.perf_counter()
    cpu = time.process_time()
    from .contract import normalize
    from .presentation import caption, view
    from .render import render

    report = {"reference": reference, "session": example, "partial": short}[
        args.scene
    ]()
    raw = encode(report)
    v = view(*normalize(raw))
    timings = []
    for i in range(args.runs + 1):
        a, b = time.perf_counter(), time.process_time()
        data = render(v)
        timings.append([time.perf_counter() - a, time.process_time() - b])
        if i == 0:
            first = [time.perf_counter() - wall, time.process_time() - cpu]
            png = data
        elif png != data:
            raise RuntimeError("unstable PNG")
    (args.directory / "KK-Classic.png").write_bytes(png)
    (args.directory / "synthetic.json").write_bytes(raw)
    for lang in ["ru", "en"]:
        (args.directory / (lang + ".txt")).write_text(
            caption(v, lang) + "\n", encoding="utf8"
        )
    peak = None
    if sys.platform.startswith("linux"):
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    import PIL

    print(
        json.dumps(
            {
                "python": sys.version.split()[0],
                "pillow": PIL.__version__,
                "json_bytes": len(raw),
                "png_bytes": len(png),
                "columnar_bytes": len(encode(columnar(report))),
                "peak_rss_mib": peak,
                "units": ["wall_seconds", "cpu_seconds"],
                "cold_pipeline": first,
                "cold_render": timings[0],
                "warm_render": timings[1:],
                "median_warm": list(map(statistics.median, zip(*timings[1:]))),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
