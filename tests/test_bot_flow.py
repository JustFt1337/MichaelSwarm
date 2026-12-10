import itertools
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram import Bot, Dispatcher
from aiogram.types import Update

import main
from privacy import PRIVACY_URL, TERMS_URL
from account_link import LINK_IDLE, AccountLinks
from roblox_profile import Profile
from stats_delivery import StatsTokens
from test_account_link import KEY, REDIRECT, query


class BotFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_consent_confirmation_unlink_rebind_delete_and_foreign_attempt(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "links.sqlite3"
        links = AccountLinks(path, "stub", REDIRECT, key=KEY)
        with links.connect(write=True) as db:
            links.insert(db, 8, "83", int(links.wall()) + LINK_IDLE)
        sent = []
        ids = itertools.count(1)

        async def api(_bot, method, **_kwargs):
            sent.append(method)
            return True

        def actor(owner):
            return {"id": owner, "is_bot": False, "first_name": "Synthetic"}

        async def run_updates(dp, bot, **_kwargs):
            async def update(owner, text=None, callback=None, chat=None):
                number = next(ids)
                chat = owner if chat is None else chat
                message = {"chat": {"type": "private", "id": chat}, "date": 1700000000,
                           "message_id": number, "from": actor(owner), "text": text or "panel"}
                if callback is None:
                    message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
                    body = {"message": message}
                else:
                    body = {"callback_query": {"id": str(number), "from": actor(owner), "chat_instance": "synthetic",
                                               "data": callback, "message": message}}
                await dp.feed_update(bot, Update.model_validate({"update_id": number, **body}))

            def action(prefix):
                for method in reversed(sent):
                    markup = getattr(method, "reply_markup", None)
                    if markup:
                        for row in markup.inline_keyboard:
                            for button in row:
                                if button.callback_data and button.callback_data.startswith(prefix):
                                    return button.callback_data
                self.fail("Missing button: " + prefix)

            await update(7, "/start")
            self.assertEqual([[b.callback_data for b in row] for row in sent[-1].reply_markup.inline_keyboard],
                             [["hy:pass"], ["hy:profile", "hy:help"]])
            await update(7, callback="hy:help")
            self.assertEqual([[b.callback_data for b in row] for row in sent[-1].reply_markup.inline_keyboard],
                             [["hy:home"]])
            self.assertIn(PRIVACY_URL, sent[-1].text)
            self.assertIn(TERMS_URL, sent[-1].text)
            self.assertTrue(sent[-1].link_preview_options.is_disabled)
            await update(7, "/privacy")
            self.assertIn(PRIVACY_URL, sent[-1].text)
            await update(7, callback="hy:terms")
            self.assertIn(TERMS_URL, sent[-1].text)
            await update(7, "/roblox")
            self.assertIn(PRIVACY_URL, sent[-1].text)
            self.assertIn(TERMS_URL, sent[-1].text)
            self.assertTrue(all(b.url is None for row in sent[-1].reply_markup.inline_keyboard for b in row))
            self.assertFalse(links.attempts)
            consent = action("hy:ok:consent:")
            await update(7, callback=action("hy:no:consent:"))
            await update(7, callback=consent)
            self.assertFalse(links.attempts)
            await update(7, "/roblox")
            await update(7, callback=action("hy:ok:consent:"))
            url = sent[-1].reply_markup.inline_keyboard[0][0].url
            state = query(url)["state"]
            self.assertIsNotNone(links.take_state(state))
            ticket = links.stage_confirmation(state, "42")
            await update(7, "/start link_" + ticket)
            self.assertIsNone(links.linked_roblox(7))
            bind = action("hy:bind:")
            await update(8, callback=bind)
            self.assertEqual(links.linked_roblox(8), "83")
            await update(7, callback=bind)
            self.assertEqual(links.linked_roblox(7), "42")
            self.assertIn("SyntheticName", sent[-1].text)
            self.assertEqual([[b.callback_data for b in row] for row in sent[-1].reply_markup.inline_keyboard],
                             [["hy:settings"], ["hy:home"]])
            await update(7, callback="hy:settings")
            self.assertEqual([[b.callback_data for b in row] for row in sent[-1].reply_markup.inline_keyboard],
                             [["hy:refresh"], ["hy:unlink"], ["hy:data"], ["hy:profile"]])
            await update(7, callback="hy:unlink")
            await update(7, callback=action("hy:no:unlink:"))
            self.assertEqual(links.linked_roblox(7), "42")
            await update(7, callback="hy:unlink")
            await update(7, callback=action("hy:ok:unlink:"))
            self.assertIsNone(links.linked_roblox(7))
            state = query(links.begin(7))["state"]
            links.take_state(state)
            replacement = links.stage_confirmation(state, "44")
            self.assertEqual(links.confirm(replacement, 7), ("linked", "44"))
            await update(7, "/my_data")
            self.assertIn("44", sent[-1].text)
            await update(7, callback="hy:settings")
            await update(7, callback="hy:data")
            self.assertIn("44", sent[-1].text)
            await update(7, callback=action("hy:delete"))
            await update(7, callback=action("hy:no:delete:"))
            self.assertIn("Мои данные", sent[-1].text)
            await update(7, callback=action("hy:delete"))
            delete = action("hy:ok:delete:")
            await update(8, callback=delete, chat=7)
            await update(8, callback=delete)
            self.assertEqual(links.linked_roblox(7), "44")
            self.assertEqual(links.linked_roblox(8), "83")
            await update(7, callback=delete)
            self.assertIsNone(links.linked_roblox(7))
            self.assertIn("активного хранилища", sent[-1].text)

        env = {"BOT_TOKEN": "1:synthetic", "ROBLOX_GROUP_ID": "99", "ROBLOX_API_KEY": "stub", "STARS_MODE": "off"}
        with (patch.dict(os.environ, env, clear=True), patch("main.oauth_config", return_value=(links, "stub", 8080)),
              patch("main.start_login_server", new=AsyncMock()), patch("main.data_key", return_value=KEY),
              patch("main.StatsTokens", return_value=StatsTokens(path.parent / "stats.sqlite3", KEY, links)),
              patch.object(Bot, "__call__", api),
              patch.object(Bot, "me", new=AsyncMock(return_value=SimpleNamespace(username="fake_bot"))),
              patch("main.Documents.available", new=AsyncMock(return_value=True)),
              patch("main.PublicProfiles.get", new=AsyncMock(return_value=Profile("SyntheticName"))),
              patch.object(Dispatcher, "start_polling", run_updates)):
            await main.main()
