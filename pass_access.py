"""Verify game access and admit only eligible applicants to the configured Telegram chat."""
import asyncio
import logging
import re
import sqlite3

import aiohttp
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton

from roblox import RobloxError
from storage import StorageError

GAME_URL = "https://www.roblox.com/games/104426432505747/Michael-Swarm"
CHAT_URL = "https://t.me/MichaelSwarm"
CHAT_USERNAME = "MichaelSwarm"
logger = logging.getLogger(__name__)


def access_rows():
    return [[InlineKeyboardButton(text="🐝 Перейти в игру", url=GAME_URL, style="primary")],
            [InlineKeyboardButton(text="💬 Вступить в закрытый чат", url=CHAT_URL)]]


class PassAccess:
    def __init__(self, links, roblox, orders, *, chat_id=None, lock=None):
        self.links, self.roblox, self.orders = links, roblox, orders
        self.configured_chat_id = chat_id
        self.chat_id = None
        self.limit = asyncio.Semaphore(8)
        self.lock = lock if lock is not None else asyncio.Lock()

    async def membership(self, owner, subject):
        """True, False, or None on uncertainty. Never treat a failed lookup as absence."""
        if not self.links or not self.roblox or not subject:
            return None
        try:
            async with asyncio.timeout(5):
                async with self.limit:
                    if self.links.linked_roblox(owner) != subject:
                        return None
                    result = await self.roblox.is_member(subject)
                    if self.links.linked_roblox(owner) != subject:
                        return None
                    return result if isinstance(result, bool) else None
        except (RobloxError, aiohttp.ClientError, TimeoutError, ValueError, TypeError,
                AttributeError, StorageError, sqlite3.Error):
            return None

    async def configure_chat(self, bot, bot_id):
        """Resolve the fixed public handle once, or pin the explicitly configured ID."""
        self.chat_id = None
        try:
            async with asyncio.timeout(10):
                target = self.configured_chat_id if self.configured_chat_id is not None else "@" + CHAT_USERNAME
                chat = await bot.get_chat(target)
                if chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP, ChatType.CHANNEL}:
                    return "Неверный тип закрытого чата."
                if self.configured_chat_id is None and (chat.username or "").casefold() != CHAT_USERNAME.casefold():
                    return "Не удалось подтвердить username закрытого чата."
                if self.configured_chat_id is not None and chat.id != self.configured_chat_id:
                    return "ID закрытого чата не совпадает."
                me = await bot.get_chat_member(chat.id, bot_id)
                if me.status not in {"administrator", "creator"} or (
                        me.status == "administrator" and not getattr(me, "can_invite_users", False)):
                    return "Закрытый чат: боту нужны права администратора и приглашения пользователей."
                self.chat_id = chat.id
                return f"Автоприём заявок в закрытый чат готов. PRIVATE_CHAT_ID={chat.id}"
        except (TelegramAPIError, TimeoutError):
            return "Закрытый чат недоступен. Проверь username/PRIVATE_CHAT_ID и права бота."

    async def approve_request(self, request, bot):
        if self.chat_id is None or request.chat.id != self.chat_id or not self.links:
            return
        owner = request.from_user.id
        if request.from_user.is_bot:
            return
        try:
            subject = self.links.linked_roblox(owner)
            if not subject or await self.membership(owner, subject) is not True:
                return
            # Serialize the final eligibility check with local payment/refund actions.
            async with asyncio.timeout(5):
                async with self.lock:
                    if self.orders and self.orders.chat_blocked(subject):
                        return
                    if self.links.linked_roblox(owner) != subject:
                        return
                    await bot.approve_chat_join_request(chat_id=self.chat_id, user_id=owner)
        except (TelegramAPIError, StorageError, sqlite3.Error, TimeoutError):
            logger.warning("Private chat request could not be approved; left pending.")

    def register(self, dp):
        @dp.chat_join_request()
        async def join_request(request, bot):
            await self.approve_request(request, bot)
