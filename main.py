import asyncio
from collections import OrderedDict
import logging
import os
import re
import sqlite3
from html import escape
from urllib.parse import urlsplit

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TEST
from aiogram.enums import ChatType
from aiogram.exceptions import (TelegramAPIError, TelegramBadRequest, TelegramNetworkError,
                                TelegramServerError, TelegramUnauthorizedError)
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, LabeledPrice, Message, PreCheckoutQuery

from aiogram.utils.token import TokenValidationError

from account_link import AccountLinks, ID_PATTERN, OAUTH_PATH
from menu import back, button, keyboard, show_panel, show_screen
from privacy import Actions, Documents, PRIVACY_URL, TERMS_URL, document_url
from roblox_profile import PublicProfiles
from storage import KEY_ENV, StorageError, parse_key
from roblox import Roblox, RobloxError
from roblox_login import start_login_server
from stars import CURRENCY, PRICE, TestOrders
from ui_v2 import compact_avatar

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


def data_key():
    return parse_key(os.environ.get(KEY_ENV))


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
    return AccountLinks("data/account_links.sqlite3", client_id, redirect_uri, key=data_key()), secret, port


def startup(message):
    # Fixed messages only; keep startup diagnostics visible even with APP_LOG_LEVEL=OFF.
    print(f"[MichaelSwarm] {message}", flush=True)


async def telegram_identity(bot):
    for attempt in range(3):
        try:
            async with asyncio.timeout(8):
                return await bot.me()
        except TelegramUnauthorizedError:
            raise SystemExit("Telegram отклонил BOT_TOKEN. Проверь токен и режим Telegram.") from None
        except (TelegramNetworkError, TelegramServerError, TimeoutError):
            if attempt == 2:
                raise SystemExit("Telegram API недоступен после трёх попыток при запуске.") from None
            startup("Telegram API временно недоступен. Повторяю проверку.")
            await asyncio.sleep(2 ** (attempt + 1))
        except TelegramAPIError:
            raise SystemExit("Telegram API отклонил проверку getMe при запуске.") from None


async def main():
    startup("Процесс запущен. Проверяю настройки и хранилище.")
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
    try:
        privacy = document_url(os.environ.get("PRIVACY_URL", PRIVACY_URL))
        terms = document_url(os.environ.get("TERMS_URL", TERMS_URL))
        profile_ttl = int(os.environ.get("PROFILE_CACHE_SECONDS", "300"))
        if not 15 <= profile_ttl <= 900:
            raise ValueError
    except ValueError:
        raise SystemExit("Проверь HTTPS-ссылки документов и PROFILE_CACHE_SECONDS (15–900).") from None
    orders = TestOrders("data/stars_test.sqlite3", key=data_key()) if sandbox else None
    key = None if sandbox else required("ROBLOX_API_KEY")
    oauth = None if sandbox else oauth_config()
    links = oauth[0] if oauth else None
    dp = Dispatcher()
    dp.message.filter(F.chat.type == ChatType.PRIVATE)

    @dp.errors()
    async def safe_error(_event):
        logger.warning("Ошибка обработки обновления Telegram; содержимое не записано.")
        return True
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
        roblox = Roblox(session, key, group_id) if key else None
        approve_lock = asyncio.Lock()
        profiles = PublicProfiles(session, profile_ttl)
        documents = Documents(session, privacy, terms)
        actions = Actions()
        classic_users = OrderedDict()  # Bounded, process-local compatibility preference.

        async def maintenance():
            tick = 0
            while True:
                actions.prune()
                profiles.prune()
                if links:
                    links.prune()
                if tick % 6 == 0:
                    try:
                        if links:
                            links.clean_storage()
                        if orders:
                            orders.prune()
                    except (StorageError, sqlite3.Error):
                        logger.warning("Не удалось очистить просроченные записи.")
                tick += 1
                await asyncio.sleep(10)

        def remove_user(owner, *, everything):
            if links:
                links.unlink(owner)
            if everything and orders:
                orders.delete_user(owner)
            actions.cancel(owner)
            profiles.discard(owner)
            if everything:
                classic_users.pop(owner, None)

        def may_test(telegram_id):
            return orders is not None and str(telegram_id) == admin_id

        async def panel(message, text, markup, *, edit=False):
            try:
                await show_panel(message, text, markup, edit=edit)
            except TelegramBadRequest as exc:
                if not edit or "message is not modified" not in str(exc).lower():
                    raise

        async def render(message, name, telegram_id, *, edit=False, refresh=False):
            linked = links.linked_roblox(telegram_id, touch=(name == "profile")) if links else None
            profile = None
            avatar_data = None
            modern = telegram_id not in classic_users
            if name == "profile" and linked:
                profile = await profiles.get(telegram_id, linked, refresh=refresh)
                if modern and profile and profile.avatar:
                    avatar_data = await compact_avatar(session, profile.avatar)
                if links.linked_roblox(telegram_id) != linked:
                    return  # Deleted or relinked during the request.
            try:
                await show_screen(message, name, edit=edit, linked=linked, profile=profile,
                                  test_checkout=may_test(telegram_id),
                                  privacy=privacy, terms=terms, modern=modern, avatar_data=avatar_data)
            except TelegramBadRequest as exc:
                if not edit or "message is not modified" not in str(exc).lower():
                    raise

        async def prompt(message, owner, action, text, *, edit=False, docs=False):
            ticket = actions.issue(owner, action)
            if not ticket:
                await panel(message, "Сейчас много запросов. Попробуй позже.", keyboard([back()]), edit=edit)
                return
            if docs:
                text += (f'\n\n<a href="{escape(privacy, quote=True)}">Политика конфиденциальности</a>'
                         f'\n<a href="{escape(terms, quote=True)}">Условия использования</a>')
            await panel(message, text, keyboard(
                [button("Принимаю и продолжаю" if docs else "Подтвердить", f"ok:{action}:{ticket}",
                        "primary" if docs else "danger"),
                 button("Отмена", f"no:{action}:{ticket}")]), edit=edit)

        async def show_link(message, telegram_id, *, edit=False):
            if links and links.linked_roblox(telegram_id):
                await render(message, "profile", telegram_id, edit=edit)
            elif not links:
                notice = ("В песочнице проверяем только оплату. Вход в Roblox отключён." if sandbox
                          else "Вход в Roblox пока недоступен.")
                await panel(message, notice, keyboard([back()]), edit=edit)
            elif not await documents.available():
                await panel(message, "Документы сейчас недоступны. Вход приостановлен. Обратись в помощь.",
                            keyboard([button("💬 Помощь", "help")], [back()]), edit=edit)
            else:
                await prompt(message, telegram_id, "consent",
                             "<b>Привязка Roblox</b>\n\nБот сохраняет связку Roblox ID и Telegram ID в зашифрованной базе. "
                             "Имя и аватар для профиля остаются только в памяти. Токены входа не сохраняются. "
                              "Перед продолжением ознакомьтесь с условиями использования и политикой конфиденциальности.",
                             edit=edit, docs=True)

        def data_text(owner):
            linked = links.linked_roblox(owner) if links else None
            status = f"Связка в базе: Telegram <code>{owner}</code> ↔ Roblox <code>{linked}</code>." if linked else "Активной связки нет."
            test = "\nВ песочнице могут храниться только твои тестовые счета и подтверждения, до 7 дней после срока счёта." if orders else ""
            return ("<b>Мои данные</b>\n\n" + status + test + "\n\nНезавершённый вход — до 10 минут в памяти. "
                    "Профиль — только в памяти; OAuth-токены не сохраняются. "
                    "Чат, Roblox и копии хостинга управляются отдельно.")

        async def show_data(message, owner, *, edit=False):
            await panel(message, data_text(owner), keyboard(
                [button("Удалить мои данные", "delete")], [back("Настройки", "settings")]), edit=edit)

        DELETE_TEXT = ("<b>Удалить мои данные?</b>\n\nБот удалит твою привязку, временные данные и, "
                       "в песочнице, твои тестовые счета. Это не удаляет переписку Telegram, "
                       "данные Roblox или уже созданные резервные копии.")

        @dp.message(CommandStart())
        async def start(message: Message, command: CommandObject):
            if not message.from_user:
                return
            telegram_id = message.from_user.id
            args = command.args or ""
            if not args.startswith("link_"):
                await render(message, "welcome" if links and not links.linked_roblox(telegram_id) else "home", telegram_id)
                return
            if links is None:
                await message.answer("Привязка Roblox пока не настроена.", reply_markup=keyboard([back()]))
                return
            ticket = args[5:]
            subject = links.pending_subject(ticket, telegram_id)
            if not subject:
                await panel(message, "Ссылка больше не действует. Начни привязку заново.", keyboard([back()]))
                return
            await panel(message, f"<b>Это твой аккаунт?</b>\n\nRoblox ID: <code>{subject}</code>",
                        keyboard([button("Привязать", f"bind:{ticket}", "primary"),
                                  button("Отмена", f"unbind_ticket:{ticket}")]))

        @dp.message(Command("classic", "modern"))
        async def interface_mode(message: Message, command: CommandObject):
            if not message.from_user:
                return
            owner = message.from_user.id
            if command.command.lower() == "classic":
                classic_users[owner] = None
                classic_users.move_to_end(owner)
                if len(classic_users) > 2000:
                    classic_users.popitem(last=False)
            else:
                classic_users.pop(owner, None)
            await render(message, "home", owner)

        @dp.message(Command("emojis"))
        async def emoji_catalog(message: Message):
            if not message.from_user or str(message.from_user.id) != admin_id:
                return
            try:
                pack = await message.bot.get_sticker_set(name="beeswarmstickers_by_fStikBot")
            except TelegramAPIError:
                await message.answer("Не удалось загрузить набор эмодзи. Попробуйте позже.")
                return
            stickers = [sticker for sticker in pack.stickers if sticker.custom_emoji_id]
            if not stickers:
                await message.answer("В наборе не найдено кастомных эмодзи.")
                return
            await message.answer("Эмодзи Michael Swarm. Выберите номера для приветствия, магазина, статистики, профиля и помощи.")
            for offset in range(0, len(stickers), 20):
                rich, plain = [], []
                for number, sticker in enumerate(stickers[offset:offset + 20], offset + 1):
                    emoji = escape(sticker.emoji or "🌟")
                    emoji_id = escape(sticker.custom_emoji_id, quote=True)
                    rich.append(f'{number}. <tg-emoji emoji-id="{emoji_id}">{emoji}</tg-emoji> · <code>{emoji_id}</code>')
                    plain.append(f"{number}. {emoji} · <code>{emoji_id}</code>")
                try:
                    await message.answer("\n".join(rich), parse_mode="HTML")
                except TelegramBadRequest:
                    await message.answer("\n".join(plain), parse_mode="HTML")

        @dp.message(Command("roblox"))
        async def link_roblox(message: Message):
            if message.from_user:
                await show_link(message, message.from_user.id)

        @dp.message(Command("help", "paysupport"))
        async def pay_support(message: Message):
            if message.from_user:
                await render(message, "help", message.from_user.id)

        @dp.message(Command("privacy", "terms"))
        async def legal(message: Message, command: CommandObject):
            if message.from_user:
                await render(message, command.command.lower(), message.from_user.id)

        @dp.message(Command("my_data", "delete_my_data"))
        async def personal_data(message: Message, command: CommandObject):
            if not message.from_user:
                return
            owner = message.from_user.id
            if command.command.lower() == "my_data":
                await show_data(message, owner)
            else:
                await prompt(message, owner, "delete", DELETE_TEXT)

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
                    title="Michael Swarm · тестовый пропуск",
                    description="Песочница Telegram. Не выдаёт доступ к Roblox.",
                    payload=payload, currency=CURRENCY, provider_token="",
                    prices=[LabeledPrice(label="Тестовый пропуск", amount=PRICE)],
                    start_parameter="hybrids_test_pass",
                )
            elif action.startswith(("bind:", "unbind_ticket:")):
                kind, ticket = action.split(":", 1)
                if links and kind == "unbind_ticket" and links.pending_subject(ticket, telegram_id):
                    links.cancel(telegram_id)
                    actions.cancel(telegram_id)
                    await render(query.message, "profile", telegram_id, edit=True)
                    return
                result = links.confirm(ticket, telegram_id)[0] if links and kind == "bind" else "invalid"
                if result == "linked":
                    actions.cancel(telegram_id)
                    await render(query.message, "profile", telegram_id, edit=True)
                    return
                notice = ("Этот Roblox-аккаунт или твой Telegram уже связан с другим аккаунтом." if result == "conflict"
                          else "Ссылка больше не действует. Начни привязку заново.")
                await panel(query.message, notice, keyboard([back()]), edit=True)
            elif action == "link":
                await show_link(query.message, telegram_id, edit=True)
            elif action == "refresh":
                await render(query.message, "profile", telegram_id, edit=True, refresh=True)
            elif action == "data":
                await show_data(query.message, telegram_id, edit=True)
            elif action == "delete":
                await prompt(query.message, telegram_id, "delete", DELETE_TEXT, edit=True)
            elif action == "unlink" and links and links.linked_roblox(telegram_id):
                await prompt(query.message, telegram_id, "unlink",
                             "<b>Отвязать Roblox?</b>\n\nЭто удалит связь в боте, но не исключит из группы "
                             "и не отзовёт разрешения приложения. Отозвать их можно отдельно в настройках Roblox (Подключённые приложения).",
                             edit=True)
            elif action.startswith(("ok:", "no:")):
                parts = action.split(":")
                if len(parts) != 3:
                    return
                decision, kind, ticket = parts
                if not actions.check(telegram_id, kind, ticket):
                    await panel(query.message, "Подтверждение истекло или уже использовано.", keyboard([back()]), edit=True)
                    return
                if decision == "no":
                    actions.cancel(telegram_id)
                    if kind in {"consent", "login"} and links:
                        links.cancel(telegram_id)
                    if kind == "delete":
                        await show_data(query.message, telegram_id, edit=True)
                    else:
                        await render(query.message, "settings" if kind == "unlink" else "profile", telegram_id, edit=True)
                    return
                if kind == "consent" and links:
                    ready = await documents.available()
                    if not actions.check(telegram_id, kind, ticket, consume=True):
                        return  # Cancelled/replaced while the network check was running.
                    if not ready:
                        await panel(query.message, "Документы сейчас недоступны. Вход приостановлен. Обратись в помощь.",
                                    keyboard([button("💬 Помощь", "help")], [back()]), edit=True)
                        return
                    if links.linked_roblox(telegram_id):
                        await render(query.message, "profile", telegram_id, edit=True)
                        return
                    url = links.begin(telegram_id)
                    text = ("<b>Вход в Roblox</b>\n\nПосле входа вернись в Telegram и подтверди привязку. Ссылка действует 10 минут — не пересылай её."
                            if url else "Слишком много запросов. Попробуй позже.")
                    rows = [[InlineKeyboardButton(text="↗ Войти в Roblox", url=url, style="primary")]] if url else []
                    ticket = actions.issue(telegram_id, "login") if url else None
                    rows.append([button("Отменить вход", f"no:login:{ticket}") if ticket else back()])
                    await panel(query.message, text, keyboard(*rows), edit=True)
                elif kind in {"delete", "unlink"} and actions.check(telegram_id, kind, ticket, consume=True):
                    try:
                        remove_user(telegram_id, everything=kind == "delete")
                    except (StorageError, sqlite3.Error):
                        await panel(query.message, "Не удалось подтвердить удаление. Попробуй снова или обратись в поддержку.",
                                    keyboard([back()]), edit=True)
                        return
                    text = ("Данные удалены из активного хранилища бота. Переписка, системы Roblox и резервные копии не изменены."
                            if kind == "delete" else "Аккаунт отвязан. Можно привязать другой. Разрешения в Roblox не изменены.")
                    await panel(query.message, text, keyboard([back("Мой аккаунт", "profile")]), edit=True)
            elif action in {"home", "welcome", "shop", "pass", "purchases", "purchases_profile", "stats", "stats_game",
                            "stats_macro", "profile", "settings", "help", "faq", "documents", "privacy", "terms"}:
                await render(query.message, action, telegram_id, edit=True)

        @dp.pre_checkout_query()
        async def checkout(query: PreCheckoutQuery):
            try:
                ok = may_test(query.from_user.id) and orders.authorize(
                    query.invoice_payload, query.from_user.id, query.currency, query.total_amount, query.id)
            except (StorageError, sqlite3.Error):
                logger.warning("Could not validate test checkout")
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
            except (StorageError, sqlite3.Error):
                logger.warning("Could not record test payment")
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
            cleanup = asyncio.create_task(maintenance())
            try:
                startup("Настройки и хранилище проверены. Проверяю Telegram API.")
                identity = await telegram_identity(bot)
                startup("Telegram API ответил на getMe.")
                if oauth:
                    _, secret, port = oauth
                    if not identity.username:
                        raise SystemExit("Не удалось определить username Telegram-бота.")
                    try:
                        runner = await start_login_server(links, secret, session, identity.username, port)
                    except OSError:
                        raise SystemExit(f"Не удалось открыть внутренний порт {port} для Roblox OAuth. Проверь PORT и занятость порта.") from None
                    startup(f"Roblox OAuth слушает внутренний порт {port}.")
                startup("Начинаю получать обновления Telegram (polling).")
                await dp.start_polling(bot, close_bot_session=False, allowed_updates=dp.resolve_used_update_types())
            finally:
                cleanup.cancel()
                await asyncio.gather(cleanup, return_exceptions=True)
                if runner:
                    await runner.cleanup()


if __name__ == "__main__":
    os.umask(0o077)
    level = os.environ.get("APP_LOG_LEVEL", "WARNING").upper()
    if level not in {"WARNING", "ERROR", "OFF"}:
        raise SystemExit("APP_LOG_LEVEL: WARNING, ERROR или OFF.")
    logging.basicConfig(level=100 if level == "OFF" else level)
    for library in ("aiogram", "aiogram.event", "aiogram.dispatcher", "aiogram.middlewares",
                    "aiohttp", "aiohttp.server", "aiohttp.access", "asyncio", "aiohttp.internal"):
        logging.getLogger(library).setLevel(100)
    try:
        asyncio.run(main())
    except TokenValidationError:
        raise SystemExit("BOT_TOKEN имеет неверный формат. Проверь поле Bot Token на Bothost.") from None
    except StorageError as exc:
        raise SystemExit(str(exc)) from None
    except sqlite3.Error:
        raise SystemExit("Не удалось открыть хранилище SQLite. Проверь доступ и состояние данных.") from None
    except (aiohttp.ClientError, OSError, ValueError):
        raise SystemExit("Ошибка запуска. Проверь конфигурацию, сеть и внутренний порт.") from None
