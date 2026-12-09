import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
from aiogram.methods import GetMe

from main import telegram_identity


class StartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_network_error_then_recovers(self):
        identity = SimpleNamespace(username="synthetic_bot")
        error = TelegramNetworkError(GetMe(), "synthetic sensitive detail")
        bot = SimpleNamespace(me=AsyncMock(side_effect=[error, identity]))
        with patch("main.asyncio.sleep", new_callable=AsyncMock) as sleep, patch("main.startup") as log:
            self.assertIs(await telegram_identity(bot), identity)
        self.assertEqual(bot.me.await_count, 2)
        sleep.assert_awaited_once_with(2)
        self.assertNotIn("sensitive detail", str(log.call_args))

    async def test_network_error_stops_after_three_attempts(self):
        bot = SimpleNamespace(me=AsyncMock(side_effect=TimeoutError("synthetic sensitive detail")))
        with patch("main.asyncio.sleep", new_callable=AsyncMock) as sleep, patch("main.startup"):
            with self.assertRaisesRegex(SystemExit, "после трёх попыток") as exc:
                await telegram_identity(bot)
        self.assertEqual(bot.me.await_count, 3)
        self.assertEqual([call.args for call in sleep.await_args_list], [(2,), (4,)])
        self.assertNotIn("sensitive detail", str(exc.exception))

    async def test_unauthorized_does_not_retry_or_expose_error(self):
        error = TelegramUnauthorizedError(GetMe(), "synthetic sensitive detail")
        bot = SimpleNamespace(me=AsyncMock(side_effect=error))
        with self.assertRaisesRegex(SystemExit, "BOT_TOKEN") as exc:
            await telegram_identity(bot)
        bot.me.assert_awaited_once()
        self.assertNotIn("sensitive detail", str(exc.exception))
