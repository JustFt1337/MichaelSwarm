"""Semantic and pixel regressions, in addition to the S0 acceptance suite."""

import io
import os
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops, ImageStat

from .art import CATALOG, raster
from .contract import normalize
from .fixture import encode, example, reference
from .metrics import gather_mean
from .plots import Plot, extrema, gradient, phase_lines, rate_lines, runs
from .presentation import view
from .render import effect_text, render
from .series import BOOST, ROWS, ceiling, height


class Fidelity(unittest.TestCase):
    def test_reference(self):
        r = reference()
        v = view(*normalize(encode(r)))
        self.assertEqual(v["duration"], 3600)
        self.assertEqual(v["net"], 471500000000000)
        self.assertEqual(v["net"], int(v["session"]["net"]))
        self.assertEqual(list(v["phases"].values()), [3269, 80, 251, 0, 0])
        self.assertEqual(len(v["panel"]), 16)
        self.assertEqual(v["panel"][0][0], -3600)
        self.assertEqual([p["type_id"] for p in v["pots"].values()], [4, 1, 5])
        self.assertIn("scorchingstar", v["tracks"])

    def test_all_rows(self):
        self.assertEqual(
            [r.key for r in ROWS],
            [
                "boost",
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
            ],
        )
        self.assertEqual([r.height for r in ROWS], [280] * 7 + [120] * 3 + [110] * 6)
        self.assertEqual(list(BOOST.values()), ["#FFFFFF", "#E46156", "#56A4E4"])
        for row in ROWS:
            with self.subTest(key=row.key):
                self.assertIsNone(height(row.kind, None))
                self.assertEqual(height(row.kind, 0), 0)
                if row.kind == "binary":
                    self.assertEqual(height(row.kind, 7), 1)
                elif row.kind == "levels":
                    self.assertEqual(ceiling(row.key, [(0, 1)]), 3)
                elif row.kind == "line":
                    self.assertEqual(
                        ceiling(row.key, [(0, 1)]), 5 if row.key == "inspire" else 10
                    )
                else:
                    for k in BOOST:
                        self.assertEqual(ceiling(k, [(0, 1)]), 10)

    def test_inspire_reindeer(self):
        for v, c in [(0, 5), (5, 5), (6, 10), (11, 15), (50, 50)]:
            self.assertEqual(ceiling("inspire", [(0, None), (6, v)]), c)
        self.assertEqual(height("line", 8), 8)
        r = example()
        fetch = next(b for b in r["graph"]["buffs"] if b["key"] == "reindeerfetch")
        self.assertEqual(fetch["unit"], "stacks")
        fetch["samples"][0]["value"] = 7
        self.assertEqual(normalize(encode(r))[0]["tracks"]["reindeerfetch"][0], (0, 7))
        fetch["samples"][0]["value"] = 11
        with self.assertRaises(ValueError):
            normalize(encode(r))

    def test_gather_boundaries(self):
        events = [
            {"at_s": 0, "phase": "convert"},
            {"at_s": 3, "phase": "gather"},
            {"at_s": 14, "phase": "other"},
        ]
        self.assertEqual(
            round(gather_mean([(0, 10), (6, 0), (12, None)], events, 18), 3),
            Decimal("3.333"),
        )
        self.assertIsNone(gather_mean([(0, 9)], events, 3))
        self.assertEqual(gather_mean([(0, 0)], events, 6), 0)

    def test_phase_interpolation(self):
        lines = list(rate_lines([(0, 60, 10), (60, 90, 40), (150, 180, -5)]))
        self.assertEqual(
            lines,
            [
                [(0, 10), (30, 10), (75, 40), (90, 40)],
                [(150, -5), (165, -5), (180, -5)],
            ],
        )
        parts = list(
            phase_lines(
                lines[0],
                [
                    {"at_s": 0, "phase": "gather"},
                    {"at_s": 45, "phase": "convert"},
                    {"at_s": 60, "phase": "other"},
                ],
            )
        )
        self.assertEqual(parts[2], ("convert", (45, 20), (60, 30)))
        self.assertEqual(parts[1][-1], parts[2][1])
        self.assertEqual(parts[3][1], parts[2][-1])

    def test_bag_gradient_and_extrema(self):
        seq = [(0, 43), (1, 100), (2, 0), (3, 50), (4, 39)]
        self.assertEqual(list(extrema(seq, 5, 1)), [seq[i] for i in [0, 1, 2, 4]])
        self.assertEqual(len(list(runs([(0, 3), (1, None), (2, 9), (5, 8)], 1))), 3)
        colors = gradient(101)
        self.assertEqual(
            [colors.getpixel((0, i)) for i in (0, 20, 80, 100)],
            [(255, 0, 0), (255, 128, 0), (65, 255, 128), (65, 255, 128)],
        )

    def test_pixel_marks_and_binary(self):
        for row in ROWS[7:]:
            p = Plot(
                Image.new("RGB", (90, 90)),
                (0, 0, 90, 90),
                18,
                0,
                3 if row.kind == "levels" else 1,
            )
            p.bars([(0, 1), (6, 2), (12, 3)], row.color, row.kind)
            for x in [45, 135, 225]:
                count = sum(
                    p.canvas.getpixel((x, y))[0] > 60
                    or p.canvas.getpixel((x, y))[2] > 80
                    for y in range(270)
                )
                expected = 90 * (1 + x // 90) if row.kind == "levels" else 270
                self.assertLessEqual(abs(count - expected), 1, row.key)

    def test_unknown_gap_pixels(self):
        for color, step in [(None, 1), ("#CC2C2C", 6)]:
            p = Plot(Image.new("RGB", (90, 90)), (0, 0, 90, 90), 3 * step, 0, 10)
            before = p.canvas.copy()
            p.curve([(0, 8), (step, None), (step * 2, 9)], color)
            self.assertIsNone(
                ImageChops.difference(before, p.canvas)
                .crop((105, 0, 165, 270))
                .getbbox()
            )

    def test_units(self):
        self.assertEqual(
            [
                effect_text(k, n)
                for k, n in [
                    ("clock", 5),
                    ("blessing", 39),
                    ("mondo", 6),
                    ("bloat", 456),
                    ("tideblessing", 112),
                    ("bloat", 0),
                    ("mondo", None),
                ]
            ],
            ["×5", "×39", "×6", "×4.56", "×1.12", "×0", "—"],
        )
        r = example()
        r["summary"]["effects"][2]["value"] = 601
        with self.assertRaises(ValueError):
            normalize(encode(r))

    def test_registry(self):
        for k in [
            "timer",
            "boost",
            "tackyplanter",
            "petalplanter",
            "pesticideplanter",
            "blessing",
            "bloat",
            "mondo",
            "tideblessing",
            "clock",
            "popstar",
            "scorchingstar",
        ]:
            self.assertIn(k, CATALOG)
            self.assertTrue(CATALOG[k]["distribution"].startswith("blocked"))
        self.assertIsNone(raster("/missing", "haste", 38))

    def test_image_regression(self):
        # Public golden has no third-party rasters. Compare layout and chart pixels separately.
        golden = Image.open(
            Path(__file__).resolve().parents[1] / "docs/kk-classic/KK-Classic.png"
        )
        with patch.dict(os.environ, KK_CLASSIC_ART=""):
            actual = Image.open(io.BytesIO(render(view(*normalize(encode(example()))))))
        boxes = [(40, 40, 1435, 411), (40, 450, 1435, 683), (1473, 40, 2008, 1940)]
        for row in ROWS:
            y = 722 + round(row.offset * 2048 / 6000)
            boxes.append((149, y, 1378, y + round(row.height * 2048 / 6000)))
        for box in boxes:
            a, b = [img.crop(box).resize((256, 96)) for img in (actual, golden)]
            self.assertLess(
                max(ImageStat.Stat(ImageChops.difference(a, b)).mean), 2.5, str(box)
            )
