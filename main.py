import asyncio
import logging
import os
import re
import sqlite3
from html import escape
from pathlib import Path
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
from kk_service import KKService
from kk_store import KKStore
from kk_ui import KKUI
from kk_web import add_kk_routes
from menu import back, button, keyboard, show_panel, show_screen
from privacy import Actions, Documents, PRIVACY_URL, TERMS_URL, document_url
from roblox_profile import PublicProfiles
from storage import KEY_ENV, StorageError, parse_key
from roblox import Roblox, RobloxError
from roblox_login import health_app, login_app, start_login_server, start_web_server
from stars import CURRENCY, PRICE, TestOrders
from ui_v2 import compact_avatar
from support_tickets import SupportTickets
from support_ui import SupportUI
from pass_orders import PassOrders
from pass_payments import PassPayments
from pass_access import PassAccess
from referrals import Referrals, ReferralError
from referral_ui import ReferralUI
from admin_ui import AdminUI
from news import NewsStore, dispatch
from news_ui import NewsUI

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


def http_port():
    try:
        port = int(os.environ.get("PORT", "8080"))
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise SystemExit("PORT должен быть числом от 1 до 65535.") from None
    return port


def oauth_config():
    names = ("ROBLOX_OAUTH_CLIENT_ID", "ROBLOX_OAUTH_CLIENT_SECRET", "ROBLOX_OAUTH_REDIRECT_URI")
    if not any(os.environ.get(name, "").strip() for name in names):
        return None
    client_id, secret, redirect_uri = map(required, names)
    parsed = urlsplit(redirect_uri)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.path != OAUTH_PATH or "?" in redirect_uri or "#" in redirect_uri):
        raise SystemExit(f"ROBLOX_OAUTH_REDIRECT_URI должен быть https://<домен>{OAUTH_PATH}")
    port = http_port()
    return AccountLinks("data/account_links.sqlite3", client_id, redirect_uri, key=data_key()), secret, port


def startup(message):
    # Fixed messages only; keep startup diagnostics visible even with APP_LOG_LEVEL=OFF.
    print(f"[MichaelSwarm] {message}", flush=True)


def stars_mode():
    """Canonical production switch is on; accept legacy live for compatibility."""
    mode = os.environ.get("STARS_MODE", "off").strip().lower()
    return "on" if mode == "live" else mode


def configuration_report():
    """Only print allowlisted variable names, never values or secrets."""
    def present(name):
        return bool(os.environ.get(name, "").strip())

    mode = stars_mode()
    sandbox = mode == "test"
    live = mode == "on"
    oauth_names = ("ROBLOX_OAUTH_CLIENT_ID", "ROBLOX_OAUTH_CLIENT_SECRET",
                   "ROBLOX_OAUTH_REDIRECT_URI")
    oauth_partial = any(present(name) for name in oauth_names)
    support = os.environ.get("SUPPORT_TICKETS_ENABLED", "0").strip() == "1"
    promo = os.environ.get("PROMO_REDEMPTION_ENABLED", "0").strip() == "1"
    kk = os.environ.get("KK_INTEGRATION_ENABLED", "0").strip() == "1"
    required_names = {"BOT_TOKEN", "ROBLOX_GROUP_ID"}
    if sandbox:
        required_names.update({"ADMIN_TELEGRAM_ID", KEY_ENV})
    else:
        required_names.add("ROBLOX_API_KEY")
        if live or promo or oauth_partial or Path("data/account_links.sqlite3").exists():
            required_names.update(oauth_names)
            required_names.add(KEY_ENV)
        if support or live or promo:
            required_names.add("ADMIN_TELEGRAM_ID")
            required_names.add(KEY_ENV)
        if Path("data/support.sqlite3").exists() or Path("data/stars_live.sqlite3").exists() or Path("data/referrals.sqlite3").exists():
            required_names.add(KEY_ENV)
        if live:
            required_names.update({"PASS_PRICE_STARS", "PASS_SALES_APPROVED"})
        if promo:
            required_names.add("PROMO_CODES_APPROVED")
        if kk:
            required_names.add(KEY_ENV)
            required_names.add("ADMIN_TELEGRAM_ID")
        if Path("data/kk.sqlite3").exists():
            required_names.add(KEY_ENV)
    if not sandbox and (os.environ.get("NEWS_ENABLED","0")=="1" or Path("data/news.sqlite3").exists()):
        required_names.update({KEY_ENV,"ADMIN_TELEGRAM_ID"})
    known = required_names | set(oauth_names) | {
        "NEWS_ENABLED", "NEWS_CHANNEL_ID",
        "ADMIN_TELEGRAM_ID", KEY_ENV, "PORT", "PRIVACY_URL", "TERMS_URL",
        "PROFILE_CACHE_SECONDS", "APP_LOG_LEVEL", "STARS_MODE",
        "SUPPORT_TICKETS_ENABLED", "PROFILE_WIDGETS_ENABLED",
        "PASS_PRICE_STARS", "PASS_SALES_APPROVED", "ROBLOX_API_KEY",
        "PRIVATE_CHAT_ID", "PRIVATE_CHAT_ENABLED", "REFERRALS_ENABLED", "REFERRAL_DISCOUNT_PERCENT",
        "PROMO_REDEMPTION_ENABLED", "PROMO_CODES_APPROVED",
        "KK_INTEGRATION_ENABLED",
    }
    missing = sorted(name for name in required_names if not present(name))
    optional = sorted(name for name in known - required_names if not present(name))
    if optional:
        startup("Не заданы необязательные переменные (по умолчанию или функция отключена): "
                + ", ".join(optional))
    if missing:
        startup("Не хватает обязательных переменных: " + ", ".join(missing))
        raise SystemExit("Восстанови перечисленные обязательные переменные в Bothost.")
    startup("Все обязательные переменные присутствуют; проверяю формат.")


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
    configuration_report()
    token = required("BOT_TOKEN")
    group_id = required_id("ROBLOX_GROUP_ID")
    # Optional until the owner looks up their ID. Without it, no one can approve.
    admin_id = os.environ.get("ADMIN_TELEGRAM_ID", "").strip()
    if admin_id and not re.fullmatch(ID_PATTERN, admin_id):
        raise SystemExit("ADMIN_TELEGRAM_ID должен содержать числовой ID.")

    mode = stars_mode()
    if mode not in {"off", "test", "on"}:
        raise SystemExit("STARS_MODE: разрешены off, test и on (live — прежнее имя on).")
    live = mode == "on"
    price = 0
    if live:
        if os.environ.get("PASS_SALES_APPROVED", "0") != "1":
            raise SystemExit("До запуска продаж проверь разрешение Roblox и обнови документы; PASS_SALES_APPROVED должен быть 1.")
        if not admin_id:
            raise SystemExit("Для продаж укажи ADMIN_TELEGRAM_ID.")
        try:
            price = int(required("PASS_PRICE_STARS"))
            if not 1 <= price <= 10000:
                raise ValueError
        except ValueError:
            raise SystemExit("PASS_PRICE_STARS: целое число 1–10000.") from None
    sandbox = mode == "test"
    if sandbox and not admin_id:
        raise SystemExit("Для тестовых счетов укажи ADMIN_TELEGRAM_ID из песочницы Telegram.")
    kk_flag = os.environ.get("KK_INTEGRATION_ENABLED", "0").strip()
    if kk_flag not in {"0", "1"}:
        raise SystemExit("KK_INTEGRATION_ENABLED: 0 или 1.")
    if kk_flag == "1" and sandbox:
        raise SystemExit("KK_INTEGRATION_ENABLED нельзя включать при STARS_MODE=test.")
    kk_enabled = kk_flag == "1"
    if kk_enabled and not admin_id:
        raise SystemExit("Для Konturnaya Karta укажи ADMIN_TELEGRAM_ID.")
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
    if live and not links:
        raise SystemExit("Для продажи проходки нужна настроенная привязка Roblox.")
    promo_flag = os.environ.get("PROMO_REDEMPTION_ENABLED", "0").strip()
    if promo_flag not in {"0", "1"}:
        raise SystemExit("PROMO_REDEMPTION_ENABLED: 0 или 1.")
    promo_enabled = not sandbox and promo_flag == "1"
    if promo_enabled and (os.environ.get("PROMO_CODES_APPROVED", "0") != "1" or not links or not admin_id):
        raise SystemExit("Для активации ключей нужны документы, разрешение платформы (PROMO_CODES_APPROVED=1), OAuth и администратор.")
    live_path = Path("data/stars_live.sqlite3")
    live_orders = (PassOrders(live_path, key=data_key())
                   if not sandbox and (live or promo_enabled or (admin_id and links is not None) or live_path.exists()) else None)
    if live_orders:
        live_orders.recover_interrupted()
    ref_flag = os.environ.get("REFERRALS_ENABLED", "0").strip()
    if ref_flag not in {"0", "1"}:
        raise SystemExit("REFERRALS_ENABLED: 0 или 1.")
    try:
        discount = int(os.environ.get("REFERRAL_DISCOUNT_PERCENT", "20"))
        if not 1 <= discount <= 90:
            raise ValueError
    except ValueError:
        raise SystemExit("REFERRAL_DISCOUNT_PERCENT: целое число 1–90.") from None
    referral_enabled = live and ref_flag == "1"
    referral_path = Path("data/referrals.sqlite3")
    referral_store = (Referrals(referral_path, key=data_key())
                      if not sandbox and (referral_enabled or referral_path.exists()) else None)
    widgets_enabled = os.environ.get("PROFILE_WIDGETS_ENABLED", "0").strip() == "1"
    support_flag = os.environ.get("SUPPORT_TICKETS_ENABLED", "0").strip()
    if support_flag not in {"0", "1"}:
        raise SystemExit("SUPPORT_TICKETS_ENABLED: 0 или 1.")
    support_enabled = support_flag == "1" and not sandbox
    if support_enabled and not admin_id:
        raise SystemExit("Для поддержки укажи ADMIN_TELEGRAM_ID.")
    support_path = Path("data/support.sqlite3")
    # Existing records remain deletable and expire even when new tickets are disabled.
    tickets = (SupportTickets(support_path, key=data_key())
               if not sandbox and (support_enabled or support_path.exists()) else None)
    support_ui = SupportUI(tickets, admin_id, privacy) if support_enabled else None
    news_flag = os.environ.get("NEWS_ENABLED", "0")
    if news_flag not in {"0", "1"}:
        raise SystemExit("NEWS_ENABLED: 0 или 1.")
    news_enabled = not sandbox and news_flag == "1"
    news_path = Path("data/news.sqlite3")
    news_source = os.environ.get("NEWS_CHANNEL_ID", "").strip()
    if news_source and not re.fullmatch(r"-[0-9]+", news_source):
        raise SystemExit("NEWS_CHANNEL_ID: отрицательный числовой ID.")
    news_store = NewsStore(news_path,key=data_key()) if not sandbox and (news_enabled or news_path.exists()) else None
    kk_path = Path("data/kk.sqlite3")
    kk_store = (KKStore(kk_path, key=data_key())
                if not sandbox and (kk_enabled or kk_path.exists()) else None)
    kk_service = KKService(kk_store, links) if kk_store else None
    kk_ui = KKUI(kk_store, kk_service, links, admin_id) if kk_enabled and kk_store else None
    dp = Dispatcher()
    dp.message.filter(F.chat.type == ChatType.PRIVATE)

    @dp.errors()
    async def safe_error(_event):
        logger.warning("Ошибка обработки обновления Telegram; содержимое не записано.")
        return True
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
        roblox = Roblox(session, key, group_id) if key else None
        approve_lock = asyncio.Lock()
        chat_flag = os.environ.get("PRIVATE_CHAT_ENABLED", "1").strip()
        if chat_flag not in {"0", "1"}:
            raise SystemExit("PRIVATE_CHAT_ENABLED: 0 или 1.")
        chat_id_raw = os.environ.get("PRIVATE_CHAT_ID", "").strip()
        if chat_id_raw and not re.fullmatch(r"-[0-9]+", chat_id_raw):
            raise SystemExit("PRIVATE_CHAT_ID: отрицательный числовой ID Telegram-чата.")
        access = PassAccess(links, roblox, live_orders,
                            chat_id=int(chat_id_raw) if chat_id_raw else None, lock=approve_lock)
        chat_enabled = not sandbox and chat_flag == "1" and links is not None
        if chat_enabled:
            access.register(dp)
        profiles = PublicProfiles(session, profile_ttl)
        documents = Documents(session, privacy, terms)
        payments = (PassPayments(live_orders, links, roblox, approve_lock, documents,
                                 admin_id, group_id, privacy, terms, enabled=live, price=price,
                                 access=access, referrals=referral_store if referral_enabled else None,
                                 discount=discount, promo_enabled=promo_enabled)
                    if live_orders else None)
        referral_ui = (ReferralUI(referral_store, live_orders, links, access, payments, documents,
                                  privacy, terms, discount) if referral_enabled else None)
        if referral_ui:
            referral_ui.register(dp)
        else:
            @dp.callback_query(F.data.startswith("ref:"))
            async def referrals_closed(query: CallbackQuery):
                await query.answer("Реферальная программа пока закрыта.", show_alert=True)
        news_ui = NewsUI(news_store,admin_id,int(news_source) if news_source else "@MichaelSwarm",documents,privacy,news_enabled) if news_store else None
        if news_ui:
            news_ui.register(dp)
        admin_ui = AdminUI(admin_id, links, tickets, live_orders, referral_store, payments, access, documents,
                           privacy, terms, mode, support_enabled=support_ui is not None,
                           promo_enabled=promo_enabled)
        admin_ui.news_ui = news_ui
        if not sandbox:
            admin_ui.register(dp)
        if kk_ui:
            kk_ui.register(dp)
        actions = Actions()

        async def maintenance():
            tick = 0
            while True:
                actions.prune()
                admin_ui.prune()
                profiles.prune()
                if support_ui:
                    support_ui.prune()
                if referral_ui:
                    referral_ui.prune()
                if links:
                    links.prune()
                if kk_service and kk_ui:
                    try:
                        await kk_service.deliver_due(bot, limit=2)
                    except Exception:
                        logger.warning("Не удалось доставить отчёты Konturnaya Karta.")
                if tick % 6 == 0:
                    try:
                        if links:
                            links.clean_storage()
                        if orders:
                            orders.prune()
                        if tickets:
                            tickets.prune()
                        if live_orders:
                            live_orders.prune()
                            if tick % 60 == 0:
                                live_orders.prune_promos()
                        if referral_store:
                            referral_store.prune()
                        if news_store:
                            news_store.prune()
                        if kk_store:
                            kk_store.prune()
                    except (StorageError, sqlite3.Error):
                        logger.warning("Не удалось очистить просроченные записи.")
                tick += 1
                await asyncio.sleep(10)

        def remove_user(owner, *, everything):
            if links:
                links.unlink(owner)
            if everything and orders:
                orders.delete_user(owner)
            if everything and tickets:
                tickets.delete_user(owner)
            if live_orders:
                live_orders.delete_unpaid(owner)
                if everything:
                    live_orders.delete_unused_promos(owner)
            if everything and news_store:
                news_store.unsubscribe(owner)
            if everything and kk_store:
                kk_store.delete_user(owner)
            admin_ui.cancel(owner)
            if referral_store and everything:
                referral_store.delete_user(owner)
            if referral_ui:
                referral_ui.cancel(owner)
            if support_ui:
                support_ui.cancel(owner)
            actions.cancel(owner)
            profiles.discard(owner)

        def may_test(telegram_id):
            return orders is not None and str(telegram_id) == admin_id

        async def panel(message, text, markup, *, edit=False):
            try:
                await show_panel(message, text, markup, edit=edit)
            except TelegramBadRequest as exc:
                if not edit or "message is not modified" not in str(exc).lower():
                    raise

        async def render(message, name, telegram_id, *, edit=False, refresh=False):
            if payments and name in {"purchases", "purchases_profile"}:
                await payments.list_orders(message, telegram_id, edit=edit)
                return
            linked = links.linked_roblox(telegram_id, touch=(name == "profile")) if links else None
            profile = None
            avatar_data = None
            access_checked = bool(linked and not sandbox and name in {"profile", "shop", "pass"})
            member = await access.membership(telegram_id, linked) if access_checked else None
            if access_checked and links.linked_roblox(telegram_id) != linked:
                return
            if name == "profile" and linked:
                profile = await profiles.get(telegram_id, linked, refresh=refresh)
                if widgets_enabled and profile and profile.avatar:
                    avatar_data = await compact_avatar(session, profile.avatar)
                if links.linked_roblox(telegram_id) != linked:
                    return  # Deleted or relinked during the request.
            quoted_price, _, applied_promo, applied_discount = (payments.quote_details(telegram_id, linked)
                if live and payments else (None, None, None, 0))
            try:
                await show_screen(message, name, edit=edit, linked=linked, profile=profile,
                                  test_checkout=may_test(telegram_id),
                                  privacy=privacy, terms=terms, avatar_data=avatar_data, widgets_enabled=widgets_enabled,
                                  support_enabled=support_ui is not None,
                                  live_price=quoted_price, orders_enabled=payments is not None,
                                  referral_enabled=referral_enabled, base_price=price if live else None, discount_percent=applied_discount,
                                  promo_enabled=promo_enabled, promo_applied=bool(applied_promo),
                                  admin_panel=not sandbox, news_available=news_ui is not None,
                                  kk_enabled=kk_ui is not None,
                                  reward_available=bool(referral_enabled and linked and payments.reward_available(telegram_id, linked)),
                                  member=member, access_checked=access_checked,
                                  is_admin=bool(admin_id) and str(telegram_id) == admin_id)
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
            support = (f"\nОбращения в поддержку: {tickets.count_user(owner)}. "
                       "Хранятся до 30 дней с последнего действия или до удаления." if tickets else "")
            purchase_data = (f"\nЗаказы и награды: {live_orders.count_user(owner)}. Подтверждённые или ожидающие сверки платежи "
                             "не удаляются автоматически: нужны для выдачи доступа, возвратов и обязательного учёта. "
                             "По вопросам срока хранения обращайтесь в поддержку." if live_orders else "")
            ref_data = ("\nРеферальная запись: есть. Содержит идентификаторы привязки и приглашения; "
                        "хранится до 180 дней с последней реферальной активности или до удаления. "
                        "Сведения в уже оформленных заказах сохраняются."
                        if referral_store and referral_store.has_user(owner) else "")
            news_data = ("\nПодписка на новости: " + ("есть" if news_store.subscribed(owner) else "нет") + ". Отписка удаляет подписку и записи доставки." if news_store else "")
            kk_data = ""
            if kk_store:
                summary = kk_store.user_summary(owner)
                if summary["keys"] or summary["reports"]:
                    kk_data = (f"\nKonturnaya Karta: API-ключей — {summary['keys']}, отчётов — {summary['reports']}. "
                               "Ключи и отчёты удаляются при удалении данных; лицензия Konturnaya Karta хранится отдельно до истечения или отзыва.")
            return ("<b>Мои данные</b>\n\n" + news_data + "\n" + status + test + support + purchase_data + ref_data + kk_data + ("\nНеиспользованные привязки промокодов можно удалить. Использованные ключи и промокоды сохраняются с заказом." if live_orders else "") + "\n\nНезавершённый вход — до 10 минут в памяти. "
                    "Профиль — только в памяти; OAuth-токены не сохраняются. "
                    "Чат, Roblox и копии хостинга управляются отдельно.")

        async def show_data(message, owner, *, edit=False):
            await panel(message, data_text(owner), keyboard(
                [button("Удалить мои данные", "delete")], [back("Настройки", "settings")]), edit=edit)

        DELETE_TEXT = ("<b>Удалить мои данные?</b>\n\nБот удалит твою привязку, обращения в поддержку, подписку на новости и записи доставки, временные данные и, "
                       "в песочнице, твои тестовые счета. Это не удаляет переписку Telegram, "
                       "данные Roblox или уже созданные резервные копии. "
                       "Реферальная запись, неиспользованные приглашения и незадействованные привязки ключей удаляются. Реальные заказы, активации и начисленные награды "
                       "могут сохраняться для исполнения, возвратов и учёта.")
        if kk_store:
            DELETE_TEXT += ("\nAPI-ключ Konturnaya Karta и сохранённые отчёты этого Telegram-аккаунта также удаляются. "
                            "Лицензия Konturnaya Karta хранится отдельно до истечения или отзыва.")

        @dp.message(CommandStart())
        async def start(message: Message, command: CommandObject):
            if not message.from_user:
                return
            telegram_id = message.from_user.id
            if support_ui:
                support_ui.cancel(telegram_id)
            args = command.args or ""
            if args.startswith("ref_"):
                if referral_ui:
                    try:
                        await referral_ui.invitation(message, telegram_id, args[4:])
                    except (ReferralError, StorageError, sqlite3.Error):
                        await message.answer("Не удалось открыть приглашение.")
                else:
                    await message.answer("Реферальная программа пока закрыта.")
                return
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
            admin_ui.cancel(telegram_id)
            if support_ui:
                support_ui.cancel(telegram_id)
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
                    if referral_ui:
                        await referral_ui.after_link(query.message, telegram_id)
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
                    text = ("Привязка, обращения и удаляемые данные очищены. Реальные заказы, требующие исполнения или учёта, сохраняются. Переписка Telegram, системы Roblox и резервные копии не изменены."
                            if kind == "delete" else "Аккаунт отвязан. Можно привязать другой. Разрешения в Roblox не изменены.")
                    await panel(query.message, text, keyboard([back("Мой аккаунт", "profile")]), edit=True)
            elif action in {"home", "welcome", "shop", "pass", "purchases", "purchases_profile", "stats", "stats_game",
                            "stats_macro", "profile", "settings", "help", "help_contact", "faq", "documents", "privacy", "terms"}:
                if action == "stats_macro" and kk_ui:
                    await kk_ui.open(query.message, telegram_id, edit=True)
                else:
                    await render(query.message, action, telegram_id, edit=True)

        @dp.pre_checkout_query()
        async def checkout(query: PreCheckoutQuery):
            if not sandbox:
                if payments:
                    await payments.checkout(query)
                else:
                    await query.answer(ok=False, error_message="Оплата недоступна.")
                return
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
            if not sandbox:
                if payments:
                    await payments.successful(message)
                elif message.from_user:
                    await message.answer("Получен платёж, но хранилище заказов недоступно. Не оплачивайте повторно; обратитесь в /paysupport.")
                return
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

        @dp.message(F.refunded_payment)
        async def refunded_payment(message: Message):
            if payments:
                await payments.refunded(message)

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

        if payments:
            payments.register(dp)
        if support_ui:
            support_ui.register(dp)
        async with Bot(token, session=AiohttpSession(api=TEST) if sandbox else None) as bot:
            runner = None
            cleanup = asyncio.create_task(maintenance())
            news_task = None
            try:
                startup("Настройки и хранилище проверены. Проверяю Telegram API.")
                identity = await telegram_identity(bot)
                startup("Telegram API ответил на getMe.")
                if news_ui:
                    startup(await news_ui.configure(bot,identity.id))
                    if news_ui.channel is not None:
                        news_task=asyncio.create_task(dispatch(news_store,bot,news_ui.channel,news_ui.handle))
                if chat_enabled:
                    startup(await access.configure_chat(bot, identity.id))
                if referral_ui:
                    referral_ui.username = identity.username
                if oauth or kk_ui:
                    port = oauth[2] if oauth else http_port()
                    if oauth and not identity.username:
                        raise SystemExit("Не удалось определить username Telegram-бота.")
                    if oauth and not kk_ui:
                        try:
                            runner = await start_login_server(links, oauth[1], session,
                                                              identity.username, port)
                        except OSError:
                            raise SystemExit(f"Не удалось открыть внутренний порт {port} для Roblox OAuth. "
                                             "Проверь PORT и занятость порта.") from None
                        startup(f"Roblox OAuth слушает внутренний порт {port}.")
                    else:
                        app = (login_app(links, oauth[1], session, identity.username)
                               if oauth else health_app())
                        if kk_ui:
                            add_kk_routes(app, kk_service, bot=bot)
                        try:
                            runner = await start_web_server(app, port)
                        except OSError:
                            raise SystemExit(f"Не удалось открыть внутренний порт {port}. "
                                             "Проверь PORT и занятость порта.") from None
                        if oauth:
                            startup(f"Roblox OAuth слушает внутренний порт {port}.")
                        if kk_ui:
                            startup(f"Konturnaya Karta API слушает внутренний порт {port}.")
                startup("Начинаю получать обновления Telegram (polling).")
                await dp.start_polling(bot, close_bot_session=False, allowed_updates=dp.resolve_used_update_types())
            finally:
                if news_task:
                    news_task.cancel()
                    await asyncio.gather(news_task,return_exceptions=True)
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
