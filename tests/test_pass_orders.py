import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncio

from menu import screen
from pass_orders import OrderError, PassOrders
from pass_payments import PassPayments


class OrderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "orders.sqlite3"
        self.now = 1800000000.0
        self.store = PassOrders(self.path, key=b"x" * 32, clock=lambda: self.now)

    def test_price_snapshot_and_identity(self):
        oid = self.store.create(111, "222", 100)
        self.assertFalse(self.store.authorize(oid, 333, "222", "XTR", 100, "q"))
        self.assertFalse(self.store.authorize(oid, 111, "333", "XTR", 100, "q"))
        self.assertFalse(self.store.authorize(oid, 111, "222", "USD", 100, "q"))
        self.assertFalse(self.store.authorize(oid, 111, "222", "XTR", 150, "q"))
        self.assertTrue(self.store.authorize(oid, 111, "222", "XTR", 100, "q"))
        self.assertTrue(self.store.authorize(oid, 111, "222", "XTR", 100, "q"))
        self.assertFalse(self.store.authorize(oid, 111, "222", "XTR", 100, "other"))
        self.assertEqual(self.store.record(oid, 111, "XTR", 100, "charge-a"), "paid")
        self.assertEqual(self.store.record(oid, 111, "XTR", 100, "charge-a"), "duplicate")
        self.assertEqual(self.store.record(oid, 111, "XTR", 100, "charge-b"), "invalid")
        self.assertEqual(self.store.get(oid, 111)["amount"], 100)
        self.assertIsNone(self.store.get(oid, 999))

    def test_no_grant_before_receipt_and_duplicate_purchase(self):
        oid = self.store.create(111, "222", 100)
        self.assertIsNone(self.store.transition(oid, {"paid"}, "delivering"))
        self.assertEqual(self.store.record(oid, 111, "XTR", 100, "charge"), "invalid")
        with self.assertRaises(OrderError):
            self.store.create(111, "333", 100)
        with self.assertRaises(OrderError):
            self.store.create(999, "222", 100)
        self.store.authorize(oid, 111, "222", "XTR", 100, "q")
        self.now += 3600
        self.store.prune()
        self.assertEqual(self.store.record(oid, 111, "XTR", 100, "charge"), "paid")
        self.assertIsNotNone(self.store.transition(oid, {"paid"}, "delivering"))
        self.assertIsNone(self.store.transition(oid, {"paid"}, "delivering"))
        self.store.recover_interrupted()
        self.assertEqual(self.store.get(oid)["state"], "review")

    def test_refund_event_and_deletion(self):
        oid = self.store.create(111, "222", 100)
        self.store.authorize(oid, 111, "222", "XTR", 100, "q")
        self.store.delete_unpaid(111)
        self.assertEqual(self.store.get(oid)["state"], "authorized")
        self.assertEqual(self.store.record_refund(oid, 111, "XTR", 100, "charge"), "authorized")
        self.assertEqual(self.store.record(oid, 111, "XTR", 100, "charge"), "duplicate")
        self.assertEqual(self.store.get(oid)["state"], "refunded")
        self.assertIsNone(self.store.transition(oid, {"paid"}, "delivering"))
        self.assertIsNotNone(self.store.create(111, "222", 150))

    def test_unique_charge_and_encrypted_storage(self):
        a = self.store.create(111, "222", 100)
        b = self.store.create(333, "444", 100)
        self.store.authorize(a, 111, "222", "XTR", 100, "qa")
        self.store.authorize(b, 333, "444", "XTR", 100, "qb")
        marker = "sensitive-charge-id"
        self.assertEqual(self.store.record(a, 111, "XTR", 100, marker), "paid")
        self.assertEqual(self.store.record(b, 333, "XTR", 100, marker), "invalid")
        self.assertNotIn(marker.encode(), self.path.read_bytes())
        reopened = PassOrders(self.path, key=b"x" * 32, clock=lambda: self.now)
        self.assertEqual(reopened.get(a)["charge"], marker)


class PaymentFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = PassOrders(Path(self.temp.name) / "orders.sqlite3", key=b"k" * 32)
        self.roblox = SimpleNamespace(approve=AsyncMock(return_value=True), pending_request=AsyncMock(return_value="path"),
                                      is_member=AsyncMock(return_value=False))
        self.bot = SimpleNamespace(send_message=AsyncMock(), refund_star_payment=AsyncMock(return_value=True))
        self.ui = PassPayments(self.store, None, self.roblox, asyncio.Lock(), None, "999", "123",
                               "https://example.com/privacy", "https://example.com/terms", enabled=True, price=100)
        self.oid = self.store.create(111, "222", 100)

    def paid(self):
        self.store.authorize(self.oid, 111, "222", "XTR", 100, "q")
        self.store.record(self.oid, 111, "XTR", 100, "charge")

    async def test_no_fulfilment_without_payment(self):
        await self.ui.deliver(self.bot, self.oid)
        self.roblox.approve.assert_not_awaited()

    async def test_deliver_once_to_original_roblox_account(self):
        self.paid()
        await asyncio.gather(self.ui.deliver(self.bot, self.oid), self.ui.deliver(self.bot, self.oid))
        self.roblox.approve.assert_awaited_once_with("222")
        self.assertEqual(self.store.get(self.oid)["state"], "granted")

    async def test_success_includes_game_and_chat_links(self):
        self.paid()
        await self.ui.deliver(self.bot, self.oid)
        call = self.bot.send_message.await_args_list[0]
        self.assertIn("Успешная оплата", call.args[1])
        self.assertIn("<b>Обязательно вступите", call.args[1])
        self.assertEqual(call.kwargs["parse_mode"], "HTML")
        urls = [b.url for row in call.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertEqual(urls, ["https://www.roblox.com/games/104426432505747/Michael-Swarm",
                                "https://t.me/MichaelSwarm"])

    async def test_member_cannot_checkout_existing_invoice(self):
        self.ui.links = SimpleNamespace(linked_roblox=lambda owner: "222")
        self.roblox.is_member.return_value = True
        query = SimpleNamespace(invoice_payload="ms_pass_" + self.oid,
                                from_user=SimpleNamespace(id=111), currency="XTR",
                                total_amount=100, id="q", answer=AsyncMock())
        await self.ui.checkout(query)
        self.assertFalse(query.answer.await_args.kwargs["ok"])
        self.roblox.pending_request.assert_not_awaited()
        self.assertEqual(self.store.get(self.oid)["state"], "invoice")

    async def test_member_cannot_create_new_invoice(self):
        self.ui.links = SimpleNamespace(linked_roblox=lambda owner: "222")
        self.ui.documents = SimpleNamespace(available=AsyncMock(return_value=True))
        self.roblox.is_member.return_value = True
        message = SimpleNamespace(answer=AsyncMock(), answer_invoice=AsyncMock(), widget=None, photo=None)
        await self.ui.invoice(message, 111, "100", "222")
        message.answer_invoice.assert_not_awaited()
        self.roblox.pending_request.assert_not_awaited()

    async def test_no_request_and_refund(self):
        self.paid()
        self.roblox.approve.return_value = False
        await self.ui.deliver(self.bot, self.oid)
        self.assertEqual(self.store.get(self.oid)["state"], "awaiting_request")
        await self.ui.refund(self.bot, self.oid)
        self.bot.refund_star_payment.assert_awaited_once_with(user_id=111, telegram_payment_charge_id="charge")
        self.assertEqual(self.store.get(self.oid)["state"], "refunded")

    async def test_ambiguous_delivery_needs_review(self):
        self.paid()
        self.roblox.approve.side_effect = TimeoutError()
        await self.ui.deliver(self.bot, self.oid)
        self.assertEqual(self.store.get(self.oid)["state"], "review")
        await self.ui.deliver(self.bot, self.oid)
        await self.ui.refund(self.bot, self.oid)
        self.roblox.approve.assert_awaited_once()
        self.bot.refund_star_payment.assert_not_awaited()

    async def test_disabled_sales_never_deliver(self):
        self.paid()
        self.ui.enabled = False
        await self.ui.deliver(self.bot, self.oid)
        self.roblox.approve.assert_not_awaited()

    def test_menu_price_and_admin_visibility(self):
        def callbacks(name, **kwargs):
            return [b.callback_data for row in screen(name, **kwargs)[1].inline_keyboard for b in row]
        self.assertIn("100", screen("pass", linked="222", live_price=100)[0])
        self.assertIn("pay:buy", callbacks("pass", linked="222", live_price=100))
        self.assertNotIn("pay:buy", callbacks("pass", live_price=100))
        self.assertNotIn("pay:buy", callbacks("pass", linked="222"))
        self.assertIn("pay:adminlist:0", callbacks("home", orders_enabled=True, is_admin=True))
        self.assertNotIn("pay:adminlist:0", callbacks("home", orders_enabled=True))


if __name__ == "__main__":
    unittest.main()
