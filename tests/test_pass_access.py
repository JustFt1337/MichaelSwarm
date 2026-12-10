import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from menu import screen
from pass_access import PassAccess, GAME_URL, CHAT_URL
from roblox import RobloxError


class AccessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.links = SimpleNamespace(linked_roblox=Mock(return_value="222"))
        self.roblox = SimpleNamespace(is_member=AsyncMock(return_value=True))
        self.orders = SimpleNamespace(chat_blocked=Mock(return_value=False))
        self.access = PassAccess(self.links, self.roblox, self.orders)
        self.access.chat_id = -10012345
        self.bot = SimpleNamespace(approve_chat_join_request=AsyncMock())
        self.req = SimpleNamespace(chat=SimpleNamespace(id=-10012345),
                                   from_user=SimpleNamespace(id=111, is_bot=False))

    async def test_member_approved_even_without_payment_history(self):
        await self.access.approve_request(self.req, self.bot)
        self.roblox.is_member.assert_awaited_once_with("222")
        self.bot.approve_chat_join_request.assert_awaited_once_with(chat_id=-10012345, user_id=111)

    async def test_other_chat_ignored(self):
        self.req.chat.id = -10099999
        await self.access.approve_request(self.req, self.bot)
        self.roblox.is_member.assert_not_awaited()
        self.bot.approve_chat_join_request.assert_not_awaited()

    async def test_unlinked_or_nonmember_not_approved(self):
        self.links.linked_roblox.return_value = None
        await self.access.approve_request(self.req, self.bot)
        self.roblox.is_member.assert_not_awaited()
        self.links.linked_roblox.return_value = "222"
        self.roblox.is_member.return_value = False
        await self.access.approve_request(self.req, self.bot)
        self.bot.approve_chat_join_request.assert_not_awaited()

    async def test_failed_membership_check_not_approved(self):
        self.roblox.is_member.side_effect = RobloxError(403)
        self.assertIsNone(await self.access.membership(111, "222"))
        await self.access.approve_request(self.req, self.bot)
        self.bot.approve_chat_join_request.assert_not_awaited()

    async def test_refund_blocks_approval(self):
        self.orders.chat_blocked.return_value = True
        await self.access.approve_request(self.req, self.bot)
        self.bot.approve_chat_join_request.assert_not_awaited()

    async def test_relinked_during_check_not_approved(self):
        async def change_link(_):
            self.links.linked_roblox.return_value = "333"
            return True
        self.roblox.is_member.side_effect = change_link
        await self.access.approve_request(self.req, self.bot)
        self.bot.approve_chat_join_request.assert_not_awaited()

    async def test_configure_requires_invite_permission(self):
        bot = SimpleNamespace(
            get_chat=AsyncMock(return_value=SimpleNamespace(id=-10012345, type="supergroup", username="MichaelSwarm")),
            get_chat_member=AsyncMock(return_value=SimpleNamespace(status="administrator", can_invite_users=False)))
        await self.access.configure_chat(bot, 555)
        self.assertIsNone(self.access.chat_id)
        bot.get_chat_member.return_value.can_invite_users = True
        await self.access.configure_chat(bot, 555)
        self.assertEqual(self.access.chat_id, -10012345)


class MenuAccessTests(unittest.TestCase):
    def test_compact_member_profile_exact_rows(self):
        _, markup = screen("profile", linked="222", member=True, access_checked=True,
                           referral_enabled=True)
        rows = markup.inline_keyboard
        self.assertEqual([[b.text for b in row] for row in rows], [
            ["🎮 Игра", "💬 Чат"],
            ["🌐 Профиль", "🛒 Покупки"],
            ["🎁 Рефералка", "⚙️ Настройки"],
            ["‹ В меню"],
        ])
        self.assertEqual([b.url for b in rows[0]], [GAME_URL, CHAT_URL])
        self.assertEqual(rows[1][0].url, "https://www.roblox.com/users/222/profile")
        self.assertEqual(rows[1][1].callback_data, "hy:purchases_profile")
        self.assertEqual(rows[2][0].callback_data, "ref:home")
        self.assertEqual(rows[2][1].callback_data, "hy:settings")
        self.assertEqual(rows[3][0].callback_data, "hy:home")

    def test_profile_without_referral_keeps_settings(self):
        _, markup = screen("profile", linked="222", member=True, access_checked=True)
        rows = markup.inline_keyboard
        self.assertEqual([len(row) for row in rows], [2, 2, 1, 1])
        self.assertEqual(rows[2][0].callback_data, "hy:settings")
        self.assertNotIn("ref:home", [b.callback_data for row in rows for b in row])

    def test_profile_without_verified_access_hides_game_and_chat(self):
        for linked, member in [("222", False), ("222", None), (None, None)]:
            for referral_enabled in (False, True):
                with self.subTest(linked=linked, member=member, referral_enabled=referral_enabled):
                    _, markup = screen("profile", linked=linked, member=member,
                                       access_checked=bool(linked), referral_enabled=referral_enabled)
                    rows = markup.inline_keyboard
                    buttons = [b for row in rows for b in row]
                    self.assertNotIn(GAME_URL, [b.url for b in buttons])
                    self.assertNotIn(CHAT_URL, [b.url for b in buttons])
                    self.assertTrue(all(1 <= len(row) <= 2 for row in rows))
                    self.assertIn("hy:settings", [b.callback_data for b in buttons])
                    self.assertIn("hy:purchases_profile", [b.callback_data for b in buttons])
                    self.assertIn("hy:shop" if linked else "hy:link",
                                  [b.callback_data for b in buttons])
                    self.assertEqual(rows[-1][0].callback_data, "hy:home")

    def test_member_cannot_buy_and_has_access_links(self):
        for name in ("pass", "profile"):
            text, markup = screen(name, linked="222", member=True, access_checked=True, live_price=100)
            buttons = [b for row in markup.inline_keyboard for b in row]
            self.assertIn("Пропуск уже есть", text)
            self.assertNotIn("pay:buy", [b.callback_data for b in buttons])
            self.assertIn(GAME_URL, [b.url for b in buttons])
            self.assertIn(CHAT_URL, [b.url for b in buttons])

    def test_unknown_membership_blocks_purchase(self):
        text, markup = screen("pass", linked="222", member=None, access_checked=True, live_price=100)
        self.assertNotIn("pay:buy", [b.callback_data for row in markup.inline_keyboard for b in row])

    def test_verified_nonmember_can_buy(self):
        _, markup = screen("pass", linked="222", member=False, access_checked=True, live_price=100)
        self.assertIn("pay:buy", [b.callback_data for row in markup.inline_keyboard for b in row])


if __name__ == "__main__":
    unittest.main()
