import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from menu import screen
from support_tickets import RETENTION, SupportTickets, TicketError
from support_ui import SupportUI
from storage import StorageError


class TicketStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "support.sqlite3"
        self.now = 1800000000.0
        self.store = SupportTickets(self.path, key=b"x" * 32, clock=lambda: self.now)

    def test_owner_isolation_and_admin_history(self):
        ticket = self.store.create(111, "private problem")
        self.assertIsNone(self.store.get(ticket, 222))
        self.assertEqual(self.store.list(222)[0], [])
        with self.assertRaises(TicketError):
            self.store.append(ticket, 222, "not my ticket")
        self.assertFalse(self.store.delete(ticket, 222))
        self.assertIsNone(self.store.close(ticket, 222))
        self.assertEqual(self.store.append(ticket, 999, "admin answer", admin=True), "111")
        item = self.store.get(ticket, 111)
        self.assertEqual([x[2] for x in item["messages"]], ["private problem", "admin answer"])
        self.assertEqual(self.store.list(999, admin=True)[0][0]["ticket"], ticket)

    def test_close_delete_and_expiry(self):
        first = self.store.create(111, "first")
        self.assertEqual(self.store.close(first, 111), "111")
        with self.assertRaises(TicketError):
            self.store.append(first, 111, "closed")
        self.assertTrue(self.store.get(first, 111)["closed"])
        self.assertTrue(self.store.delete(first, 111))
        second = self.store.create(111, "second")
        self.now += RETENTION
        self.assertIsNone(self.store.get(second, 111))
        self.store.prune()
        self.assertEqual(self.store.count_user(111), 0)

    def test_rate_limit_and_delete_all(self):
        self.store.create(111, "one")
        with self.assertRaises(TicketError):
            self.store.create(111, "too soon")
        self.now += 61
        self.store.create(111, "two")
        self.now += 61
        self.store.create(111, "three")
        self.now += 61
        with self.assertRaises(TicketError):
            self.store.create(111, "four")
        self.store.delete_user(111)
        self.assertEqual(self.store.count_user(111), 0)

    def test_encrypted_at_rest_and_wrong_key(self):
        marker = "plain-text-marker-should-not-be-on-disk"
        ticket = self.store.create(111, marker)
        self.assertNotIn(marker.encode(), self.path.read_bytes())
        reopened = SupportTickets(self.path, key=b"x" * 32, clock=lambda: self.now)
        self.assertEqual(reopened.get(ticket, 111)["messages"][0][2], marker)
        with self.assertRaises(StorageError):
            SupportTickets(self.path, key=b"y" * 32)


class TicketUITests(unittest.IsolatedAsyncioTestCase):
    async def test_admin_queue_rejects_nonadmin(self):
        store = AsyncMock()
        ui = SupportUI(store, "999", "https://example.com/privacy")
        await ui.queue(AsyncMock(), 111, admin=True)
        store.list.assert_not_called()

    def test_menu_access(self):
        def callbacks(name, **kwargs):
            return [b.callback_data for row in screen(name, **kwargs)[1].inline_keyboard for b in row]
        self.assertIn("sup:new", callbacks("help", support_enabled=True))
        self.assertNotIn("sup:new", callbacks("help"))
        self.assertNotIn("sup:alist:open:0", callbacks("home", support_enabled=True))
        self.assertIn("sup:alist:open:0", callbacks("home", support_enabled=True, is_admin=True))
        self.assertIn("Управляйте аккаунтом", screen("home")[0])


if __name__ == "__main__":
    unittest.main()
