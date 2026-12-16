import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncio
import sqlite3

from menu import screen
from pass_orders import OrderError, PassOrders
from pass_payments import PassPayments
from referrals import Referrals, ReferralError, RETENTION, discounted_price, price_label, price_description


class ReferralTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1800000000.0
        self.store = Referrals(Path(self.temp.name) / "refs.sqlite3", key=b"r" * 32,
                               clock=lambda: self.now)
        self.code = self.store.code(10, "20")

    def test_discount_integer_amount(self):
        self.assertEqual(discounted_price(100, 20), 80)
        self.assertEqual(discounted_price(99, 20), 80)
        self.assertEqual(discounted_price(1, 90), 1)

    def test_self_and_changed_identity_rejected(self):
        with self.assertRaises(ReferralError):
            self.store.accept(10, "21", self.code)
        with self.assertRaises(ReferralError):
            self.store.accept(11, "20", self.code)
        with self.assertRaises(ReferralError):
            self.store.code(10, "21")
        self.assertEqual(self.store.accept(11, "21", self.code), ["10", "20"])
        self.assertEqual(self.store.accept(11, "21", self.code), ["10", "20"])
        other = self.store.code(12, "22")
        with self.assertRaises(ReferralError):
            self.store.accept(11, "21", other)
        self.assertIsNone(self.store.attribution(11, "23"))

    def test_deletion_and_expiry(self):
        self.store.accept(11, "21", self.code)
        self.store.delete_user(10)
        self.assertIsNone(self.store.lookup(self.code))
        self.assertIsNone(self.store.attribution(11, "21"))
        another = self.store.code(12, "22")
        self.store.accept(11, "21", another)
        self.now += RETENTION + 1
        self.assertIsNone(self.store.attribution(11, "21"))
        self.store.prune()
        self.assertFalse(self.store.has_user(11))
        self.assertNotEqual(self.store.code(10, "20"), self.code)


class RewardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "orders.sqlite3"
        self.store = PassOrders(self.path, key=b"p" * 32)
        self.refs = Referrals(Path(self.temp.name) / "ref.sqlite3", key=b"r" * 32)
        self.code = self.refs.code(10, "20")

    def buy(self, owner, subject, *, granted=True):
        oid = self.store.create(owner, subject, 80, referrer=["10", "20"])
        self.assertTrue(self.store.authorize(oid, owner, subject, "XTR", 80, f"q{owner}"))
        self.assertEqual(self.store.record(oid, owner, "XTR", 80, f"charge{owner}"), "paid")
        if granted:
            self.assertIsNotNone(self.store.begin_delivery(oid))
            self.store.transition(oid, {"delivering"}, "granted")
        return oid

    async def test_real_granted_orders_and_one_reward(self):
        first = self.buy(11, "21")
        second = self.buy(12, "22", granted=False)
        self.assertEqual(self.store.referral_progress(10, "20"), 1)
        with self.assertRaises(OrderError):
            self.store.create_reward(10, "20")
        self.store.begin_delivery(second)
        self.store.transition(second, {"delivering"}, "granted")
        self.assertEqual(self.store.referral_progress(10, "20"), 2)
        reward = self.store.create_reward(10, "20")
        item = self.store.get(reward)
        self.assertEqual(item["state"], "reward_ready")
        self.assertEqual(item["amount"], 0)
        self.assertIsNone(item["charge"])
        with self.assertRaises(OrderError):
            self.store.create_reward(10, "20")
        self.assertEqual(self.store.record(reward, 10, "XTR", 0, "fake"), "invalid")
        self.assertIsNotNone(self.store.begin_delivery(reward))
        self.store.transition(reward, {"delivering"}, "granted")
        self.assertEqual(self.store.referral_progress(10, "20"), 2)
        self.assertIsNone(self.store.transition(reward, {"granted"}, "refunding"))
        self.assertFalse(self.store.chat_blocked("20"))
        self.store.record_refund(first, 11, "XTR", 80, "charge11")
        self.assertEqual(self.store.referral_progress(10, "20"), 1)
        self.assertTrue(self.store.chat_blocked("20"))

    async def test_reward_replaces_only_unapproved_invoice(self):
        old = self.store.create(10, "20", 100)
        self.buy(11, "21")
        self.buy(12, "22")
        self.assertTrue(self.store.reward_available(10, "20"))
        self.assertFalse(self.store.authorize(old, 10, "20", "XTR", 100, "q", prefer_reward=True))
        reward = self.store.create_reward(10, "20")
        self.assertIsNone(self.store.get(old))
        self.assertEqual(self.store.get(reward)["state"], "reward_ready")

    async def test_authorized_invoice_is_not_cancelled_for_reward(self):
        old = self.store.create(10, "20", 100)
        self.assertTrue(self.store.authorize(old, 10, "20", "XTR", 100, "q"))
        self.buy(11, "21")
        self.buy(12, "22")
        self.assertFalse(self.store.reward_available(10, "20"))
        with self.assertRaises(OrderError):
            self.store.create_reward(10, "20")
        self.assertEqual(self.store.get(old)["state"], "authorized")

    async def test_refund_before_reward_delivery_blocks_approval(self):
        first = self.buy(11, "21")
        self.buy(12, "22")
        reward = self.store.create_reward(10, "20")
        self.store.record_refund(first, 11, "XTR", 80, "charge11")
        self.assertIsNone(self.store.begin_delivery(reward))
        self.assertEqual(self.store.get(reward)["state"], "review")

    async def test_quote_and_free_delivery_use_original_subject(self):
        self.refs.accept(11, "21", self.code)
        rb = SimpleNamespace(approve=AsyncMock(return_value=True), is_member=AsyncMock(return_value=False))
        bot = SimpleNamespace(send_message=AsyncMock())
        ui = PassPayments(self.store, None, rb, asyncio.Lock(), None, "99", "123",
                          "https://example.com/privacy", "https://example.com/terms",
                          enabled=True, price=100, referrals=self.refs, discount=20)
        self.assertEqual(ui.quote(11, "21"), (80, ["10", "20"]))
        self.assertEqual(ui.quote(11, "23"), (100, None))
        self.buy(11, "21")
        self.buy(12, "22")
        reward = self.store.create_reward(10, "20")
        await asyncio.gather(ui.deliver(bot, reward), ui.deliver(bot, reward))
        rb.approve.assert_awaited_once_with("20")
        self.assertIn("Бесплатная проходка получена", bot.send_message.await_args_list[0].args[1])
        self.assertEqual(self.store.get(reward)["state"], "granted")
        self.assertIsNone(self.store.get(reward)["charge"])

    async def test_existing_database_migration(self):
        oid = self.store.create(51, "61", 100)
        db = sqlite3.connect(self.path)
        try:
            db.execute("DROP INDEX pass_referrer")
            db.execute("ALTER TABLE records DROP COLUMN referrer")
        finally:
            db.close()
        reopened = PassOrders(self.path, key=b"p" * 32)
        self.assertEqual(reopened.get(oid)["amount"], 100)
        self.assertEqual(reopened.referral_progress(10, "20"), 0)

    def test_dynamic_price_labels(self):
        for base, percent, amount in [(50, 20, 40), (200, 15, 170), (99, 20, 80)]:
            with self.subTest(base=base, percent=percent):
                self.assertEqual(discounted_price(base, percent), amount)
                self.assertEqual(price_label(amount, base, percent), f"⭐️ {amount} (−{percent}%)")
                self.assertIn(f"<s>{base} ⭐</s>", price_description(amount, base, percent))
                _, markup = screen("pass", linked="21", live_price=amount, base_price=base,
                                   referral_enabled=True, discount_percent=percent)
                self.assertIn(f"Купить · ⭐️ {amount} (−{percent}%)", [b.text for row in markup.inline_keyboard for b in row])
        self.assertEqual(price_label(1, 1, 90), "⭐️ 1")
        self.assertNotIn("<s>", price_description(1, 1, 90))

    def test_referral_menu_flag_and_discount(self):
        for name in ("profile", "shop", "pass"):
            text, markup = screen(name, linked="21", live_price=80, base_price=100, referral_enabled=True)
            self.assertIn("ref:home", [b.callback_data for row in markup.inline_keyboard for b in row])
            if name in {"shop", "pass"}:
                self.assertIn("<s>100 ⭐</s> → <b>80 ⭐</b> (−20%)", text)
            if name == "pass":
                self.assertIn("Купить · ⭐️ 80 (−20%)", [b.text for row in markup.inline_keyboard for b in row])
        _, markup = screen("shop", linked="21", referral_enabled=False)
        self.assertNotIn("ref:home", [b.callback_data for row in markup.inline_keyboard for b in row])


if __name__ == "__main__":
    unittest.main()
