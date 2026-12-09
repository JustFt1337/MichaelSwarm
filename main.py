import asyncio
import logging
import os
import re

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import Message

from roblox import Roblox, RobloxError


ID_PATTERN = r"[1-9][0-9]{0,19}"


def required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"Укажи переменную {name} в настройках Bothost.")
    return value


def required_id(name):
    value = required(name)
    if not re.fullmatch(ID_PATTERN, value):
        raise SystemExit(f"{name} должен содержать числовой ID.")
    return value


async def main():
    token = required("BOT_TOKEN")
    key = required("ROBLOX_API_KEY")
    group_id = required_id("ROBLOX_GROUP_ID")
    # Optional until the owner looks up their ID. Without it, no one can approve.
    admin_id = os.environ.get("ADMIN_TELEGRAM_ID", "").strip()
    if admin_id and not re.fullmatch(ID_PATTERN, admin_id):
        raise SystemExit("ADMIN_TELEGRAM_ID должен содержать числовой ID.")

    dp = Dispatcher()
    dp.message.filter(F.chat.type == ChatType.PRIVATE)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
        roblox = Roblox(session, key, group_id)
        approve_lock = asyncio.Lock()

        @dp.message(CommandStart())
        async def start(message: Message):
            await message.answer("Тестовый бот для заявок в группу Roblox. Узнать свой Telegram ID: /id.")

        @dp.message(Command("id"))
        async def show_id(message: Message):
            if message.from_user:
                await message.answer(f"Твой Telegram ID: {message.from_user.id}")

        @dp.message(Command("approve"))
        async def approve(message: Message, command: CommandObject):
            if not admin_id or not message.from_user or str(message.from_user.id) != admin_id:
                await message.answer("Эта команда доступна только администратору.")
                return
            user_id = (command.args or "").strip()
            if not re.fullmatch(ID_PATTERN, user_id):
                await message.answer("Формат: /approve <числовой ID пользователя Roblox>.")
                return
            try:
                async with approve_lock:
                    async with asyncio.timeout(30):
                        approved = await roblox.approve(user_id)
            except RobloxError as exc:
                if exc.status in (401, 403):
                    detail = "Проверь ключ, права на группу и ограничение по IP."
                elif exc.status == 404:
                    detail = "Проверь ID группы и наличие заявки: её могли уже принять или отозвать."
                elif exc.status == 429:
                    detail = "Слишком много запросов. Проверь статус заявки и попробуй позже."
                else:
                    detail = "Проверь статус заявки в Roblox перед повтором."
                await message.answer(f"Ответ Roblox: HTTP {exc.status}. {detail}")
                return
            except (aiohttp.ClientError, TimeoutError, ValueError, TypeError, AttributeError):
                await message.answer("Не удалось подтвердить результат. Проверь заявку в Roblox перед повтором.")
                return
            if approved:
                await message.answer(f"Заявка пользователя Roblox {user_id} принята.")
            else:
                await message.answer(f"Заявка пользователя Roblox {user_id} не найдена.")

        async with Bot(token) as bot:
            await dp.start_polling(bot, close_bot_session=False, allowed_updates=["message"])


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
