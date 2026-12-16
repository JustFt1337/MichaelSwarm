import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp

from menu import screen, show_screen
from privacy import Actions, Documents
from roblox_profile import Profile, PublicProfiles

AVATAR = "https://tr.rbxcdn.com/AvatarHeadshot/Png"


class ProfileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = MagicMock()
        self.now = 0
        self.profiles = PublicProfiles(self.session, 30, clock=lambda: self.now)

    def response(self, status, data=None, headers=None):
        result = MagicMock()
        response = result.__aenter__.return_value
        response.status = status
        response.headers = headers or {}
        response.json = AsyncMock(return_value=data)
        response.content_type = "text/html"
        return result

    async def test_card_escapes_names_sends_avatar_and_uses_ttl(self):
        self.session.get.side_effect = [self.response(200, {"id": 42, "name": "A<&", "displayName": "<b>B"}),
                                        self.response(200, {"data": [{"targetId": 42, "state": "Completed", "imageUrl": AVATAR}]})]
        profile = await self.profiles.get(7, "42")
        self.assertEqual(profile, Profile("A<&", "<b>B", AVATAR))
        self.assertIs(await self.profiles.get(7, "42", refresh=True), profile)
        self.assertEqual(self.session.get.call_count, 2)
        message = SimpleNamespace(answer=AsyncMock())
        await show_screen(message, "profile", linked="42", profile=profile)
        message.answer.assert_awaited_once()
        caption = message.answer.await_args.args[0]
        self.assertIn("A&lt;&amp;", caption)
        self.assertIn("&lt;b&gt;B", caption)
        self.assertEqual(message.answer.await_args.kwargs["link_preview_options"].url, AVATAR)
        self.now = 30
        self.profiles.prune()
        self.assertFalse(self.profiles.cache)

    async def test_rate_limit_and_network_failure_do_not_remove_binding(self):
        self.session.get.side_effect = [self.response(429, headers={"Retry-After": "45"}), aiohttp.ClientError()]
        profile = await self.profiles.get(7, "42")
        text, markup = screen("profile", linked="42", profile=profile)
        self.assertIn("Roblox привязан", text)
        self.assertIn('href="https://www.roblox.com/users/42/profile"', text)
        self.assertEqual([b.callback_data for row in markup.inline_keyboard for b in row],
                         [None, "hy:shop", "hy:purchases_profile", "hy:settings", "hy:home"])
        self.session.get.side_effect = [aiohttp.ClientError()]
        self.now = 16
        await self.profiles.get(7, "42")
        self.assertEqual(self.session.get.call_count, 3)

    async def test_inflight_fetch_cannot_repopulate_deleted_cache(self):
        started = asyncio.Event()

        async def fetch(_subject):
            started.set()
            await asyncio.Event().wait()

        self.profiles.fetch = fetch
        get = asyncio.create_task(self.profiles.get(7, "42"))
        await started.wait()
        self.profiles.discard(7)
        self.assertIsNone(await get)
        self.assertFalse(self.profiles.pending or self.profiles.cache)

    async def test_document_check_requires_both_pages_and_caches_result(self):
        self.session.get.side_effect = [self.response(200), self.response(404)]
        docs = Documents(self.session, "https://example.test/privacy", "https://example.test/terms")
        self.assertFalse(await docs.available())
        self.assertFalse(await docs.available())
        self.assertEqual(self.session.get.call_count, 2)


class ActionTests(unittest.TestCase):
    def test_confirmation_bound_to_owner_action_expiry_and_single_use(self):
        now = [0]
        actions = Actions(lambda: now[0])
        ticket = actions.issue(7, "delete")
        self.assertFalse(actions.check(8, "delete", ticket, consume=True))
        self.assertFalse(actions.check(7, "unlink", ticket, consume=True))
        self.assertTrue(actions.check(7, "delete", ticket, consume=True))
        self.assertFalse(actions.check(7, "delete", ticket, consume=True))
        ticket = actions.issue(7, "unlink")
        now[0] = 300
        self.assertFalse(actions.check(7, "unlink", ticket, consume=True))
