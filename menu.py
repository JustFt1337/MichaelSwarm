"""Michael Swarm inline screens."""
from html import escape

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

from privacy import PRIVACY_URL, SUPPORT, TERMS_URL
from stars import PRICE
from pass_access import access_rows, GAME_URL, CHAT_URL
from referrals import price_label, price_description
from roblox_profile import avatar_url
from ui_v2 import media_panel, profile_widget, retire_panel, rich_html, simple_profile_widget, try_profile_widget, try_rich


def button(text, action, style=None):
    return InlineKeyboardButton(text=text, callback_data=f"hy:{action}", style=style)


def keyboard(*rows):
    return InlineKeyboardMarkup(inline_keyboard=list(rows))


def back(label="В меню", action="home"):
    return button(f"‹ {label}", action)


def link(text, url):
    return f'<a href="{escape(url, quote=True)}">{escape(text)}</a>'


def screen(name, *, linked=None, test_checkout=False, profile=None,
           privacy=PRIVACY_URL, terms=TERMS_URL, support_enabled=False, is_admin=False,
           live_price=None, orders_enabled=False, member=None, access_checked=False,
           referral_enabled=False, base_price=None, reward_available=False, discount_percent=20, promo_enabled=False, promo_applied=False,
           admin_panel=False, news_available=False, kk_enabled=False):
    referral_rows = ([[InlineKeyboardButton(text="🎁 Пригласи друзей", callback_data="ref:home")]]
                     if referral_enabled else [])
    price_text = price_description(live_price, base_price or live_price, discount_percent) if live_price else ""
    buy_label = price_label(live_price, base_price or live_price, discount_percent) if live_price else ""
    if promo_applied:
        price_text = price_text.replace("По приглашению:", "По промокоду:")
    promo_rows = [[InlineKeyboardButton(text="🏷 Промокоды и ключи", callback_data="promo:home")]] if promo_enabled else []
    if name == "welcome":
        return ("🌟 <b>Добро пожаловать в официального бота Michael Swarm!</b>\n\n"
                "Это официальный бот игрового проекта. Привяжите аккаунт Roblox, "
                "чтобы пользоваться персональными возможностями, или познакомьтесь с меню.",
                keyboard([button("Привязать Roblox", "link", "primary")],
                         [button("Перейти в меню", "home")]))
    if name == "shop":
        return ("🛒 <b>Магазин Michael Swarm</b>\n\n"
                "Выберите интересующий вас товар.\n\n"
                "🎟 <b>Пропуск в Michael Swarm</b>\n"
                "Доступ к закрытой игре в Roblox.\nРазовая покупка.\n\n"
                + ("✅ Пропуск уже есть." if member is True else
                   "Не удалось проверить наличие доступа. Обновите профиль." if linked and access_checked and member is None else
                   "🎁 Ваша бесплатная проходка доступна!" if reward_available else
                   price_text if live_price else
                   "Доступен только тестовый платёж." if test_checkout else "Продажи пока закрыты."),
                keyboard([button("Пропуск в игру", "pass", "primary")],
                         [button("Мои покупки", "purchases")], *referral_rows, *promo_rows, [back()]))
    if name == "pass":
        title = "🎟 <b>Пропуск в Michael Swarm</b>"
        if member is True:
            return (f"{title}\n\n✅ <b>Пропуск уже есть!</b>\nВаш аккаунт состоит в группе Roblox. Повторная покупка не требуется.\n\n"
                    "<b>Обязательно вступите в закрытый чат Michael Swarm!</b>",
                    keyboard(*access_rows(), [back("Магазин", "shop")]))
        if linked and access_checked and member is None:
            return (f"{title}\n\nНе удалось проверить наличие доступа. Покупка временно недоступна.",
                    keyboard([button("Проверить снова", "pass", "primary")], [back("Магазин", "shop")]))
        if reward_available:
            return (f"{title}\n\n🎁 <b>Ваша бесплатная проходка уже доступна!</b>",
                    keyboard([InlineKeyboardButton(text="Получить бесплатно", callback_data="ref:home", style="primary")],
                             [back("Магазин", "shop")]))
        if live_price:
            rows = ([InlineKeyboardButton(text=f"Купить · {buy_label}", callback_data="pay:buy", style="primary")]
                    if linked else [button("Привязать Roblox", "link", "primary")])
            return (f"{title}\n\nРазовая покупка для привязанного Roblox-аккаунта. "
                    f"{price_text}.\n\nСначала подайте заявку в группу Roblox.",
                    keyboard(rows, *referral_rows, *promo_rows, [back("Магазин", "shop")]))
        if test_checkout:
            return (f"{title}\n\nТестовый платёж не даёт доступ к игре.",
                    keyboard([button(f"Тестовый счёт · {PRICE} ⭐", "invoice", "primary")],
                             [back("Магазин", "shop")]))
        return (f"{title}\n\nПродажи пока закрыты. Оплата и выдача доступа ещё не запущены.",
                keyboard(*promo_rows, [back("Магазин", "shop")]))
    if name in {"purchases", "purchases_profile"}:
        destination = back("Профиль", "profile") if name == "purchases_profile" else back("Магазин", "shop")
        return ("🧾 <b>Мои покупки</b>\n\nИстория покупок пока находится в разработке.",
                keyboard([destination]))
    if name == "stats":
        return ("📊 <b>Статистика</b>\n\nВыберите проект. "
                + ("Konturnaya Karta уже доступна; Michael Swarm пока в разработке."
                   if kk_enabled else "Оба раздела находятся в разработке."),
                keyboard([button("🐝 Michael Swarm", "stats_game")],
                         [button("🗺 Konturnaya Karta", "stats_macro")], [back()]))
    if name in {"stats_game", "stats_macro"}:
        title = "🐝 Michael Swarm" if name == "stats_game" else "🗺 Konturnaya Karta"
        description = ("Здесь появится ваш игровой прогресс." if name == "stats_game"
                       else "Здесь появятся данные о работе макроса.")
        return (f"<b>{title}</b>\n\n{description}\n\n🚧 Раздел в разработке.",
                keyboard([back("Статистика", "stats")]))
    if name == "profile":
        purchases = button("🛒 Покупки", "purchases_profile")
        settings = button("⚙️ Настройки", "settings")
        referral = InlineKeyboardButton(text="🎁 Рефералка", callback_data="ref:home") if referral_enabled else None
        if not linked:
            rows = [[button("Привязать Roblox", "link", "primary")], [purchases, settings]]
            if referral:
                rows.append([referral])
            return ("👤 <b>Мой профиль</b>\n\nАккаунт Roblox ещё не привязан.",
                    keyboard(*rows, [back()]))
        username = profile.username if profile else None
        display = profile.display_name if profile else None
        profile_url = f"https://www.roblox.com/users/{linked}/profile"
        handle = link(f"@{username}" if username else "Открыть профиль Roblox", profile_url)
        caption = ["👤 <b>Мой профиль</b>", ""]
        if display and display != username:
            caption.append(f"<b>{escape(display)}</b>")
        caption.extend([handle, "✓ Аккаунт Roblox привязан", "",
                        "✅ Пропуск уже есть" if member is True else
                        "Пропуск: не удалось проверить" if access_checked and member is None else
                        "🎁 Бесплатная проходка доступна в разделе «Пригласи друзей»." if reward_available else
                        f"Пропуск в игру: {live_price} ⭐. Статус заказа — в «Мои покупки»." if live_price else
                        "Пропуск в игру: статус заказа — в «Мои покупки»." if orders_enabled else
                        "Пропуск в игру: продажи закрыты."])
        roblox_profile = InlineKeyboardButton(text="🌐 Профиль", url=profile_url)
        if member is True:
            caption.extend(["", "<b>Обязательно вступите в закрытый чат!</b>"])
            rows = [
                [InlineKeyboardButton(text="🎮 Игра", url=GAME_URL, style="primary"),
                 InlineKeyboardButton(text="💬 Чат", url=CHAT_URL)],
                [roblox_profile, purchases],
                [referral, settings] if referral else [settings],
            ]
        else:
            rows = [[roblox_profile, button("🛍 Магазин", "shop")],
                    [purchases, referral] if referral else [purchases, settings]]
            if referral:
                rows.append([settings])
        return "\n".join(caption), keyboard(*rows, [back()])
    if name == "settings":
        rows = []
        if linked:
            rows.extend([[button("Обновить профиль", "refresh")],
                         [button("Отвязать Roblox", "unlink")]])
        if news_available:
            rows.append([InlineKeyboardButton(text="📢 Рассылки",callback_data="news:home")])
        rows.append([button("Мои данные", "data")])
        return ("⚙ <b>Настройки аккаунта</b>\n\nУправляйте привязкой и персональными данными.",
                keyboard(*rows, [back("Профиль", "profile")]))
    if name in {"privacy", "terms"}:
        title, url = ("Условия использования", terms) if name == "terms" else ("Политика конфиденциальности", privacy)
        return f"📄 {link(title, url)}", keyboard([back("Документы", "documents")])
    if name == "documents":
        return ("📄 <b>Правовые документы</b>\n\n"
                f"{link('Условия использования', terms)}\n{link('Политика конфиденциальности', privacy)}",
                keyboard([back("Помощь", "help")]))
    if name == "faq":
        stats_note = ("Konturnaya Karta доступна в разделе «Статистика»; Michael Swarm пока в разработке."
                      if kk_enabled else "Оба раздела пока в разработке.")
        return ("<b>Частые вопросы</b>\n\n"
                "<b>Как привязать Roblox?</b>\nОткройте «Профиль» и выберите привязку аккаунта.\n\n"
                "<b>Как получить пропуск?</b>\n" + ("Привяжите Roblox, подайте заявку в группу и оформите покупку в магазине." if live_price else "Продажи ещё не открыты.") + "\n\n"
                "<b>Где статистика?</b>\n" + stats_note,
                keyboard([back("Помощь", "help")]))
    if name == "help_contact":
        return ("💬 <b>Связаться с поддержкой</b>\n\n"
                f"Напишите на нашу почту:\n{escape(SUPPORT)}",
                keyboard([back("Помощь", "help")]))
    if name == "help":
        rows = ([[InlineKeyboardButton(text="Создать обращение", callback_data="sup:new", style="primary")],
                 [InlineKeyboardButton(text="Мои обращения", callback_data="sup:list:all:0")]]
                if support_enabled else [[button("Связаться с поддержкой", "help_contact")]])
        description = ("Создайте обращение, чтобы связаться с поддержкой и получить ответ прямо здесь."
                       if support_enabled else "Пока система обращений в разработке. Связаться с поддержкой можно через контакт ниже.")
        return ("💬 <b>Помощь</b>\n\nВозникли вопросы? Мы постараемся вам помочь.\n\n" + description,
                keyboard(*rows, [button("Частые вопросы", "faq"),
                                 button("Правовые документы", "documents")], [back()]))
    rows = [[button("🛒 Магазин", "shop", "primary")],
            [button("📊 Статистика", "stats")],
            [button("👤 Профиль", "profile"), button("💬 Помощь", "help")]]
    if is_admin and admin_panel:
        rows.append([InlineKeyboardButton(text="🛡 Админ-панель", callback_data="manage:home")])
    else:
        if support_enabled and is_admin:
            rows.append([InlineKeyboardButton(text="🛡 Админ-панель", callback_data="sup:alist:open:0")])
        if orders_enabled and is_admin:
            rows.append([InlineKeyboardButton(text="⭐ Заказы", callback_data="pay:adminlist:0")])
    return ("🌟 <b>Добро пожаловать в официального бота Michael Swarm!</b>\n\n"
            "Управляйте аккаунтом, открывайте игровые возможности и следите за прогрессом.\n\n"
            "🐝 Чем бы вы хотели заняться?", keyboard(*rows))


async def show_screen(message, name, *, edit=False, avatar_data=None, widgets_enabled=False, **kwargs):
    text, markup = screen(name, **kwargs)
    if widgets_enabled and not kwargs.get("access_checked") and not kwargs.get("orders_enabled") and name == "profile" and kwargs.get("linked"):
        profile = kwargs.get("profile")
        html = profile_widget(profile, avatar_data)
        # Caption provides a compact text identity on clients without widgets.
        username = getattr(profile, "username", None)
        caption = (f"Roblox: @{username} · аккаунт привязан"
                   if username else "Аккаунт Roblox привязан")
        if await try_profile_widget(message, html, caption, markup, edit=edit,
                                    retry_html=simple_profile_widget(profile, avatar_data)):
            return
    if name == "profile" and kwargs.get("linked"):
        avatar = avatar_url(getattr(kwargs.get("profile"), "avatar", None))
        if avatar:
            # Native small link preview is only a hint; clients may omit it.
            preview = LinkPreviewOptions(url=avatar, prefer_small_media=True, show_above_text=True)
            try:
                await show_panel(message, text, markup, edit=edit, preview=preview)
                return
            except TelegramBadRequest as exc:
                if "message is not modified" in str(exc).lower():
                    return
    if await try_rich(message, rich_html(name, text), markup, edit=edit):
        return
    await show_panel(message, text, markup, edit=edit)


async def show_panel(message, text, markup, *, edit=False, photo=None, preview=None):
    """Ordinary HTML is retained for consent, security prompts and automatic fallback."""
    options = dict(reply_markup=markup, parse_mode=ParseMode.HTML,
                   link_preview_options=preview or LinkPreviewOptions(is_disabled=True))
    if edit and not media_panel(message):
        await message.edit_text(text, **options)
    else:
        await message.answer(text, **options)
        if edit:
            await retire_panel(message)
