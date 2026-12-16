"""python -m unittest -v kk_classic.checks (no network or database)."""

import asyncio
import io
import os
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from aiogram import Dispatcher
from aiogram.types import Message
from PIL import Image

from kk_ui import KKUI

from . import art, render
from .__main__ import columnar
from .contract import SCHEMA, Draft202012Validator, normalize, parse
from .fixture import TARGET, encode, example, point
from .metrics import delta, ratio, shares, stats
from .presentation import caption, view
from .preview import MemoryTransport, Preview, build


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


class Classic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v = view(*normalize(encode(example())))

    def test_committed_example(self):
        root = Path(__file__).resolve().parents[1] / "docs" / "kk-classic"
        self.assertEqual((root / "synthetic.json").read_bytes(), encode(example()))
        for lang in ["ru", "en"]:
            self.assertEqual(
                (root / (lang + ".txt")).read_text(encoding="utf8"),
                caption(self.v, lang) + "\n",
            )

    def test_M01(self):
        v = self.v
        self.assertEqual(
            (v["net"], v["balance"], v["coverage"]), (TARGET, 1764000000000000, 1)
        )
        self.assertEqual(round(v["rate"] / 10**9, 2), Decimal("110.33"))
        self.assertEqual(len(v["rates"]), 60)
        self.assertEqual(
            sum(round((b - a) * rate) for a, b, rate in v["rates"]), TARGET
        )
        self.assertEqual(v["cumulative"][-1], (3600, TARGET))
        self.assertEqual(v["panel"][-1], (0, v["balance"]))
        self.assertEqual(int(v["session"]["net"]), v["balance"] - v["panel"][0][1])

    def test_M02(self):
        self.assertEqual(list(self.v["phases"].values()), [3358, 76, 166, 0, 0])
        self.assertEqual(list(self.v["split"].values()), [93, 2, 5, 0, 0])
        self.assertEqual(sum(self.v["session_split"].values()), 100)

    def test_M03(self):
        s = stats([(0, 0), (6, 4), (12, 8), (18, None)], 6, 24)
        self.assertEqual(
            (s["mean"], s["active_mean"], s["coverage"]), (4, 6, Decimal(".75"))
        )
        self.assertEqual(round(s["uptime"] * 100, 2), Decimal("66.67"))
        self.assertEqual(stats([(3, 8)], 6, 6)["observed"], 3)

    def test_M04(self):
        self.assertIsNone(ratio(1, 0))
        self.assertIsNone(shares({"a": 0})["a"])
        self.assertEqual(delta(0, 0), 0)
        self.assertIsNone(stats([], 6, 90)["uptime"])
        v = view(*normalize(encode(short())))
        self.assertEqual(v["net"], -25)
        self.assertIn("-25", caption(v))
        r = short()
        r["window_end"] = r["observed_at"] = r["window_start"]
        with self.assertRaises(ValueError):
            normalize(encode(r))

    def test_negative_segments(self):
        r = short()
        r["graph"]["honey"][1] = point(60, "80")
        r["coverage"][0]["observed_s"] = 90
        v = view(*normalize(encode(r)))
        self.assertEqual(len(v["rates"]), 2)
        self.assertTrue(all(rate < 0 for _, _, rate in v["rates"]))
        self.assertTrue(render.render(v).startswith(b"\x89PNG"))

    def test_M05(self):
        r = example()
        i = r["graph"]["inventory"][0]
        self.assertEqual(i["gained"] - i["spent"], -25)
        i.update(gained=None, spent=None)
        self.assertEqual(
            normalize(encode(r))[0]["counters"]["tickets_net"], delta(100, 75)
        )
        i.update(gained=5, spent=29)
        with self.assertRaises(ValueError):
            normalize(encode(r))

    def test_M06(self):
        v = view(*normalize(encode(short(True))))
        self.assertEqual(
            (v["width"], v["duration"], v["phases"]["unknown"]), (90, 90, 60)
        )
        self.assertEqual(v["rates"], [])
        self.assertIsNone(v["rate"])
        self.assertIsNone(v["net"])
        self.assertEqual(v["coverage"], 0)
        self.assertIn("неполное", caption(v))
        self.assertTrue(render.render(v).startswith(b"\x89PNG"))
        self.assertEqual(self.v["duration"], 43200)

    def test_U01(self):
        labels = []

        def checked(
            d, xy, s, size=21, color=art.TEXT, bold=False, anchor="lm", width=None
        ):
            f = art.font(size, bold)
            val = art.fit(str(s), f, width) if width else str(s)
            self.assertNotIn("…", val)
            a, b, c, e = d.textbbox(xy, val, font=f, anchor=anchor)
            self.assertTrue(
                0 <= a <= c <= d._image.width and 0 <= b <= e <= d._image.height,
                (val, a, b, c, e),
            )
            labels.append(val)
            art.label(d, xy, s, size, color, bold, anchor, width)

        with patch.object(render, "label", checked):
            png = render.render(self.v)
        img = Image.open(io.BytesIO(png))
        self.assertEqual((img.size, img.format), ((2048, 1979), "PNG"))
        self.assertEqual(len(render.WIDGETS), 9)
        self.assertEqual(len(render.ROWS), 16)
        for i in range(16):
            y = 722 + 76 + i * 69
            self.assertGreater(len(img.crop((300, y, 1260, y + 54)).getcolors()), 2)
        for name in [
            "Honey / sec",
            "Backpack",
            "Buff Uptime",
            "Last Hour",
            "Session",
            "Buffs",
            "Planters",
            "Stats",
            "+397.2 T",
            "110.33 B",
            "1.764 Qa",
            "93%",
            "55:58",
            "1:16:48",
            "-25",
            "Clover · COM",
            "Pine · MOT",
            "Rose · SAT",
            "Windy kills",
            "Pop Star",
        ]:
            self.assertIn(name, labels)
        self.assertEqual(len(self.v["counters"]), 9)
        self.assertEqual(len(self.v["effects"]), 10)
        self.assertEqual(len(self.v["pots"]), 3)
        self.assertEqual(render.peak_columns([(0, 10), (1, 100), (2, 0)], 3, 1), [100])

    def test_locales_and_long_text(self):
        f = art.font(18)
        s = art.fit("Контурная карта " * 100, f, 160)
        self.assertLessEqual(f.getlength(s), 160)
        self.assertTrue(s.endswith("…"))
        self.assertNotEqual(bytes(f.getmask("Я")), bytes(f.getmask("Ф")))
        for lang, text in [("ru", "110,33 B/с"), ("en", "110.33 B/s")]:
            c = caption(self.v, lang)
            self.assertIn(text, c)
            self.assertLess(len(c), 1024)

    def test_contract(self):
        Draft202012Validator.check_schema(SCHEMA)
        for raw in [b" " * 524289, b'{"a":1,"a":2}', b'{"n":NaN}']:
            with self.assertRaises(ValueError):
                parse(raw)
        for mutate in [
            lambda r: r.update(chat_id=123),
            lambda r: r["graph"]["honey"][1].update(at_s=0),
            lambda r: r["coverage"][0].update(observed_s=1),
            lambda r: r["summary"]["effects"][0].update(unit="percent"),
            lambda r: r["session"]["phase_s"].update(other=0),
            lambda r: r["summary"].update(rate_per_s=0),
        ]:
            r = example()
            mutate(r)
            with self.assertRaises(ValueError):
                normalize(encode(r))

    def test_compact_round_trip(self):
        for r in [example(), short(True)]:
            out = columnar(r)
            g = out["graph"]
            for obj, k in [(g, n) for n in ("bag", "honey", "panel12h")] + [
                (b, "samples") for b in g["buffs"]
            ]:
                obj[k] = [
                    point(t, v)
                    for t, v in zip(obj[k]["at_s"], obj[k]["value"], strict=True)
                ]
            self.assertEqual(out, r)

    def test_fallback(self):
        with self.assertLogs("kk_classic.preview", level="ERROR"):
            result = build("en", Mock(side_effect=RuntimeError()))
        self.assertIsNone(result.png)
        self.assertIn("397.2 T", result.caption)


class Transport(unittest.IsolatedAsyncioTestCase):
    async def test_memory_transport(self):
        t = MemoryTransport()
        service = Preview()
        job = asyncio.create_task(service.send(t, "ru"))
        await asyncio.sleep(0.01)
        self.assertFalse(job.done())
        self.assertFalse(await service.send(t, "en"))
        self.assertTrue(await job)
        self.assertEqual(len(t.items), 1)
        self.assertTrue(t.items[0].png)

    async def test_kkui(self):
        service = Mock()
        service.account.return_value = {
            "linked": None,
            "key": None,
            "license": {"status": "missing"},
        }
        for flag, owner, enabled in [("0", 7, False), ("1", 8, False), ("1", 7, True)]:
            with patch.dict(os.environ, KK_CLASSIC_DEMO=flag):
                ui = KKUI(None, service, None, 7)
            self.assertEqual("kk:demo_ru" in str(ui.view(owner)[1]), enabled)
            dp = Dispatcher()
            ui.register(dp)
            query = Mock()
            query.message = Mock(spec=Message)
            query.message.chat = Mock(id=owner)
            query.message.answer_document = AsyncMock()
            query.from_user.id = owner
            query.data = "kk:demo_en"
            query.answer = AsyncMock()
            await dp.callback_query.handlers[0].callback(query)
            self.assertEqual(query.message.answer_document.await_count, int(enabled))
            if enabled:
                self.assertIn(
                    "Synthetic",
                    query.message.answer_document.await_args.kwargs["caption"],
                )
