"""Michael Swarm inline screens."""
from html import escape

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, LinkPreviewOptions

from privacy import PRIVACY_URL, SUPPORT, TERMS_URL
from stars import PRICE


def button(text, action, style=None):
    return InlineKeyboardButton(text=text, callback_data=f"hy:{action}", style=style)


def keyboard(*rows):
    return InlineKeyboardMarkup(inline_keyboard=list(rows))


def back(label="В меню", action="home"):
    return button(f"‹ {label}", action)


def link(text, url):
    return f'<a href="{escape(url, quote=True)}">{escape(text)}</a>'


def screen(name, *, linked=None, test_checkout=False, profile=None,
           privacy=PRIVACY_URL, terms=TERMS_URL):
    if name == "welcome":
        return ("🌟 <b>Добро пожаловать в Michael Swarm!</b>\n\n"
                "Это официальный бот игрового проекта. Привяжите аккаунт Roblox, "
                "чтобы пользоваться персональными возможностями, или познакомьтесь с меню.",
                keyboard([button("Привязать Roblox", "link", "primary")],
                         [button("Перейти в меню", "home")]))
    if name == "shop":
        return ("🛒 <b>Магазин Michael Swarm</b>\n\n"
                "🎟 <b>Пропуск в Michael Swarm</b>\n"
                "Доступ к закрытой игре в Roblox.\n\n"
                + ("Доступен только тестовый платёж." if test_checkout else "Продажи пока закрыты."),
                keyboard([button("Пропуск в игру", "pass", "primary")],
                         [button("Мои покупки", "purchases")], [back()]))
    if name == "pass":
        title = "🎟 <b>Пропуск в Michael Swarm</b>"
        if test_checkout:
            return (f"{title}\n\nТестовый платёж не даёт доступ к игре.",
                    keyboard([button(f"Тестовый счёт · {PRICE} ⭐", "invoice", "primary")],
                             [back("Магазин", "shop")]))
        return (f"{title}\n\nПродажи пока закрыты. Оплата и выдача доступа ещё не запущены.",
                keyboard([back("Магазин", "shop")]))
    if name in {"purchases", "purchases_profile"}:
        destination = back("Профиль", "profile") if name == "purchases_profile" else back("Магазин", "shop")
        return ("🧾 <b>Мои покупки</b>\n\nИстория покупок пока находится в разработке.",
                keyboard([destination]))
    if name == "stats":
        return ("📊 <b>Статистика</b>\n\nВыберите проект. Оба раздела находятся в разработке.",
                keyboard([button("🐝 Michael Swarm", "stats_game")],
                         [button("🗺 Konturnaya Karta", "stats_macro")], [back()]))
    if name in {"stats_game", "stats_macro"}:
        title = "🐝 Michael Swarm" if name == "stats_game" else "🗺 Konturnaya Karta"
        description = ("Здесь появится ваш игровой прогресс." if name == "stats_game"
                       else "Здесь появятся данные о работе макроса.")
        return (f"<b>{title}</b>\n\n{description}\n\n🚧 Раздел в разработке.",
                keyboard([back("Статистика", "stats")]))
    if name == "profile":
        footer = [[button("Мои покупки", "purchases_profile")],
                  [button("⚙ Настройки", "settings")], [back()]]
        if not linked:
            return ("👤 <b>Мой профиль</b>\n\nАккаунт Roblox ещё не привязан.",
                    keyboard([button("Привязать Roblox", "link", "primary")], *footer))
        username = profile.username if profile else None
        display = profile.display_name if profile else None
        profile_url = f"https://www.roblox.com/users/{linked}/profile"
        handle = link(f"@{username}" if username else "Открыть профиль Roblox", profile_url)
        caption = ["👤 <b>Мой профиль</b>", ""]
        if display and display != username:
            caption.append(f"<b>{escape(display)}</b>")
        caption.extend([handle, "", "✓ Аккаунт Roblox привязан"])
        return "\n".join(caption), keyboard(*footer)
    if name == "settings":
        rows = []
        if linked:
            rows.extend([[button("Обновить профиль", "refresh")],
                         [button("Отвязать Roblox", "unlink")]])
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
        return ("<b>Частые вопросы</b>\n\n"
                "<b>Как привязать Roblox?</b>\nОткройте «Профиль» и выберите привязку аккаунта.\n\n"
                "<b>Как получить пропуск?</b>\nПродажи ещё не открыты.\n\n"
                "<b>Где статистика?</b>\nОба раздела пока в разработке.",
                keyboard([back("Помощь", "help")]))
    if name == "help":
        return ("💬 <b>Помощь</b>\n\nВозникли вопросы? Мы постараемся вам помочь.\n\n"
                f"Пока система обращений в разработке. Связаться с поддержкой: {escape(SUPPORT)}",
                keyboard([button("Частые вопросы", "faq")],
                         [button("Правовые документы", "documents")], [back()]))
    return ("🌟 <b>Добро пожаловать в официальный бот Michael Swarm!</b>\n\n"
            "Управляйте аккаунтом, открывайте игровые возможности и следите за прогрессом.\n\n"
            "🐝 Чем бы вы хотели заняться?",
            keyboard([button("🛒 Магазин", "shop", "primary")],
                     [button("📊 Статистика", "stats")],
                     [button("👤 Профиль", "profile"), button("💬 Помощь", "help")]))


async def show_screen(message, name, *, edit=False, **kwargs):
    text, markup = screen(name, **kwargs)
    profile = kwargs.get("profile") if name == "profile" else None
    await show_panel(message, text, markup, edit=edit, photo=profile.avatar if profile else None)


async def show_panel(message, text, markup, *, edit=False, photo=None):
    options = dict(reply_markup=markup, parse_mode=ParseMode.HTML)
    if photo and edit and message.photo:
        try:
            await message.edit_media(InputMediaPhoto(media=photo, caption=text, parse_mode=ParseMode.HTML),
                                     reply_markup=markup)
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
            photo = None
    if photo:
        try:
            await message.answer_photo(photo, caption=text, **options)
        except TelegramBadRequest:
            photo = None
        else:
            if edit:
                try:
                    await message.delete()
                except TelegramBadRequest:
                    pass
            return
    options["link_preview_options"] = LinkPreviewOptions(is_disabled=True)
    if edit and not message.photo:
        await message.edit_text(text, **options)
    else:
        await message.answer(text, **options)
        if edit:
            try:
                await message.delete()
            except TelegramBadRequest:
                pass
