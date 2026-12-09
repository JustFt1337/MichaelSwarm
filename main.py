import asyncio
import logging
import os
import re
import sqlite3
from urllib.parse import urlsplit

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TEST
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, LabeledPrice, Message, PreCheckoutQuery

from account_link import AccountLinks, ID_PATTERN, OAUTH_PATH
from menu import back, button, keyboard, show_screen
from roblox import Roblox, RobloxError
from roblox_login import start_login_server
from stars import CURRENCY, PRICE, TestOrders

logger = logging.getLogger(__name__)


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
    group_id = required_id("ROBLOX_GROUP_ID")
    # Optional until the owner looks up their ID. Without it, no one can approve.
    admin_id = os.environ.get("ADMIN_TELEGRAM_ID", "").strip()
    if admin_id and not re.fullmatch(ID_PATTERN, admin_id):
        raise SystemExit("ADMIN_TELEGRAM_ID должен содержать числовой ID.")

    mode = os.environ.get("STARS_MODE", "off").strip().lower()
    if mode not in {"off", "test"}:
        raise SystemExit("STARS_MODE: разрешены только off и test.")
    sandbox = mode == "test"
    if sandbox and not admin_id:
        raise SystemExit("Для тестовых счетов укажи ADMIN_TELEGRAM_ID из песочницы Telegram.")
    orders = TestOrders("data/stars_test.sqlite3") if sandbox else None
    key = None if sandbox else required("ROBLOX_API_KEY")
    oauth = None if sandbox else oauth_config()
    links = oauth[0] if oauth else None
    dp = Dispatcher()
    dp.message.filter(F.chat.type == ChatType.PRIVATE)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
        roblox = Roblox(session, key, group_id) if key else None
        approve_lock = asyncio.Lock()

        def may_test(telegram_id):
            return orders is not None and str(telegram_id) == admin_id

        async def render(message, name, telegram_id, *, edit=False):
            linked = links.linked_roblox(telegram_id) if links is not None else None
            try:
                await show_screen(message, name, group_id, edit=edit, linked=linked,
                                  test_checkout=may_test(telegram_id), support_id=admin_id)
            except TelegramBadRequest as exc:
                if not edit or "message is not modified" not in str(exc).lower():
                    raise

        async def show_link(message, telegram_id, *, edit=False):
            if links is not None and links.linked_roblox(telegram_id):
                await render(message, "profile", telegram_id, edit=edit)
                return
            send = message.edit_text if edit else message.answer
            if links is None:
                notice = ("В песочнице проверяем только оплату. Вход в Roblox отключён." if sandbox
                          else "Вход в Roblox пока недоступен.")
                await send(notice, reply_markup=keyboard([back()]))
                return
            url = links.begin(telegram_id)
            if url is None:
                await send("Сейчас много запросов. Попробуй позже.", reply_markup=keyboard([back()]))
                return
            await send(
                "Войди на сайте Roblox, затем подтверди привязку в Telegram. "
                "Ссылка действует 10 минут — не пересылай её.",
                reply_markup=keyboard(
                    [InlineKeyboardButton(text="↗ Войти в Roblox", url=url, style="primary")], [back()]),
            )

        @dp.message(CommandStart())
        async def start(message: Message, command: CommandObject):
            if not message.from_user:
                return
            telegram_id = message.from_user.id
            args = command.args or ""
            if not args.startswith("link_"):
                await render(message, "home", telegram_id)
                return
            if links is None:
                await message.answer("Привязка Roblox пока не настроена.", reply_markup=keyboard([back()]))
                return
            result, roblox_id = links.confirm(args[5:], telegram_id)
            if result == "linked":
                await render(message, "profile", telegram_id)
                return
            notice = ("Этот Roblox-аккаунт или твой Telegram уже связан с другим аккаунтом."
                      if result == "conflict" else "Ссылка больше не действует. Начни привязку заново.")
            await message.answer(notice, reply_markup=keyboard([back()]))

        @dp.message(Command("roblox"))
        async def link_roblox(message: Message):
            if message.from_user:
                await show_link(message, message.from_user.id)

        @dp.message(Command("paysupport"))
        async def pay_support(message: Message):
            if message.from_user:
                await render(message, "help", message.from_user.id)

        @dp.callback_query(F.data.startswith("hy:"), F.message.chat.type == ChatType.PRIVATE)
        async def navigate(query: CallbackQuery):
            if not isinstance(query.message, Message) or query.message.chat.id != query.from_user.id:
                await query.answer()
                return
            action = query.data[3:]
            telegram_id = query.from_user.id
            if action == "invoice" and not may_test(telegram_id):
                await query.answer("Оплата пока недоступна.", show_alert=True)
                return
            await query.answer()
            if action == "invoice":
                payload = orders.create(telegram_id)
                await query.message.answer_invoice(
                    title="Hybrids · тестовый пропуск",
                    description="Песочница Telegram. Не выдаёт доступ к Roblox.",
                    payload=payload, currency=CURRENCY, provider_token="",
                    prices=[LabeledPrice(label="Тестовый пропуск", amount=PRICE)],
                    start_parameter="hybrids_test_pass",
                )
            elif action == "link":
                await show_link(query.message, telegram_id, edit=True)
            elif action in {"home", "pass", "profile", "help"}:
                await render(query.message, action, telegram_id, edit=True)

        @dp.pre_checkout_query()
        async def checkout(query: PreCheckoutQuery):
            try:
                ok = may_test(query.from_user.id) and orders.authorize(
                    query.invoice_payload, query.from_user.id, query.currency, query.total_amount, query.id)
            except sqlite3.Error:
                logger.exception("Could not validate test checkout")
                ok = False
            if ok:
                await query.answer(ok=True)
            else:
                await query.answer(ok=False, error_message="Тестовый счёт недействителен. Открой меню и выставь новый.")

        @dp.message(F.successful_payment)
        async def successful_payment(message: Message):
            if orders is None or not message.from_user:
                return
            payment = message.successful_payment
            try:
                result = orders.record(payment.invoice_payload, message.from_user.id, payment.currency,
                                       payment.total_amount, payment.telegram_payment_charge_id)
            except sqlite3.Error:
                logger.exception("Could not record test payment")
                result = "invalid"
            if result == "paid":
                await message.answer(f"✅ Тестовый платёж на {PRICE} ⭐ подтверждён. Доступ к Roblox не менялся.",
                                     reply_markup=keyboard([back()]))
            elif result == "invalid":
                logger.warning("Unmatched test payment received")
                await message.answer("Не удалось сверить тестовый платёж. Не выставляй новый счёт, обратись в помощь.",
                                     reply_markup=keyboard([button("💬 Помощь", "help")], [back()]))

        @dp.message(Command("id"))
        async def show_id(message: Message):
            if message.from_user:
                await message.answer(f"Твой Telegram ID: {message.from_user.id}")

        @dp.message(Command("approve"))
        async def approve(message: Message, command: CommandObject):
            if roblox is None or not admin_id or not message.from_user or str(message.from_user.id) != admin_id:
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

        async with Bot(token, session=AiohttpSession(api=TEST) if sandbox else None) as bot:
            runner = None
            try:
                if oauth:
                    _, secret, port = oauth
                    username = (await bot.me()).username
                    if not username:
                        raise SystemExit("Не удалось определить username Telegram-бота.")
                    runner = await start_login_server(links, secret, session, username, port)
                await dp.start_polling(bot, close_bot_session=False, allowed_updates=dp.resolve_used_update_types())
            finally:
                if runner:
                    await runner.cleanup()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
