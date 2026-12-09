import asyncio
import logging
import os
import re
from urllib.parse import urlsplit

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from account_link import AccountLinks, ID_PATTERN, OAUTH_PATH
from roblox import Roblox, RobloxError
from roblox_login import start_login_server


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


def oauth_config():
    names = ("ROBLOX_OAUTH_CLIENT_ID", "ROBLOX_OAUTH_CLIENT_SECRET", "ROBLOX_OAUTH_REDIRECT_URI")
    if not any(os.environ.get(name, "").strip() for name in names):
        return None
    client_id, secret, redirect_uri = map(required, names)
    parsed = urlsplit(redirect_uri)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.path != OAUTH_PATH or "?" in redirect_uri or "#" in redirect_uri):
        raise SystemExit(f"ROBLOX_OAUTH_REDIRECT_URI должен быть https://<домен>{OAUTH_PATH}")
    try:
        port = int(os.environ.get("PORT", "8080"))
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise SystemExit("PORT должен быть числом от 1 до 65535.") from None
    return AccountLinks("data/account_links.sqlite3", client_id, redirect_uri), secret, port


async def main():
    token = required("BOT_TOKEN")
    key = required("ROBLOX_API_KEY")
    group_id = required_id("ROBLOX_GROUP_ID")
    # Optional until the owner looks up their ID. Without it, no one can approve.
    admin_id = os.environ.get("ADMIN_TELEGRAM_ID", "").strip()
    if admin_id and not re.fullmatch(ID_PATTERN, admin_id):
        raise SystemExit("ADMIN_TELEGRAM_ID должен содержать числовой ID.")

    oauth = oauth_config()
    links = oauth[0] if oauth else None
    dp = Dispatcher()
    dp.message.filter(F.chat.type == ChatType.PRIVATE)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
        roblox = Roblox(session, key, group_id)
        approve_lock = asyncio.Lock()

        async def show_link(message: Message):
            if not message.from_user:
                return
            if links is None:
                await message.answer("Привязка Roblox пока не настроена. Узнать свой Telegram ID: /id.")
                return
            telegram_id = message.from_user.id
            existing = links.linked_roblox(telegram_id)
            if existing:
                await message.answer(f"Привязан Roblox-аккаунт: {existing}.")
                return
            url = links.begin(telegram_id)
            if url is None:
                await message.answer("Сейчас много запросов на вход. Попробуй позже: /roblox.")
                return
            keyboard = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="Привязать Roblox", url=url)
            ]])
            await message.answer(
                "Войди в свой аккаунт на сайте Roblox, затем подтверди привязку в Telegram. "
                "Ссылка действует 10 минут — не пересылай её. Новая ссылка: /roblox.",
                reply_markup=keyboard,
            )

        @dp.message(CommandStart())
        async def start(message: Message, command: CommandObject):
            args = command.args or ""
            if not args.startswith("link_"):
                await show_link(message)
                return
            if not message.from_user:
                return
            if links is None:
                await message.answer("Привязка Roblox пока не настроена.")
                return
            result, roblox_id = links.confirm(args[5:], message.from_user.id)
            if result == "linked":
                await message.answer(f"Roblox-аккаунт {roblox_id} привязан. Доступ к игре пока не менялся.")
            elif result == "conflict":
                await message.answer("Этот Roblox-аккаунт или твой Telegram уже связан с другим аккаунтом.")
            else:
                await message.answer("Ссылка истекла, уже использована или создана не для тебя. Начни заново: /roblox.")

        @dp.message(Command("roblox"))
        async def link_roblox(message: Message):
            await show_link(message)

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
            runner = None
            try:
                if oauth:
                    _, secret, port = oauth
                    username = (await bot.me()).username
                    if not username:
                        raise SystemExit("Не удалось определить username Telegram-бота.")
                    runner = await start_login_server(links, secret, session, username, port)
                await dp.start_polling(bot, close_bot_session=False, allowed_updates=["message"])
            finally:
                if runner:
                    await runner.cleanup()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
