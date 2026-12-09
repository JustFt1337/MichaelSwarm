"""Compact inline screens for Hybrids."""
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
    if name == "pass":
        title = "🎟 <b>Пропуск</b>"
        if test_checkout:
            return (f"{title}\n\nТестовый платёж не даёт доступ к игре.",
                    keyboard([button(f"Тестовый счёт · {PRICE} ⭐", "invoice", "primary")], [back()]))
        return f"{title}\n\nПродажи пока закрыты.", keyboard([back()])
    if name == "profile":
        footer = [[button("Настройки", "settings")], [back()]]
        if not linked:
            return ("👤 <b>Мой аккаунт</b>\n\nRoblox не привязан.",
                    keyboard([button("Привязать Roblox", "link", "primary")], *footer))
        username = profile.username if profile else None
        display = profile.display_name if profile else None
        profile_url = f"https://www.roblox.com/users/{linked}/profile"
        handle = link(f"@{username}" if username else "Открыть профиль Roblox", profile_url)
        caption = [f"<b>{escape(display)}</b>"] if display and display != username else []
        caption.extend([handle, "", "Roblox привязан"])
        return "\n".join(caption), keyboard(*footer)
    if name == "settings":
        rows = []
        if linked:
            rows.extend([[button("Обновить профиль", "refresh")], [button("Отвязать Roblox", "unlink")]])
        rows.append([button("Мои данные", "data")])
        return "<b>Настройки аккаунта</b>", keyboard(*rows, [back("Мой аккаунт", "profile")])
    if name in {"privacy", "terms"}:
        title, url = ("Условия использования", terms) if name == "terms" else ("Политика конфиденциальности", privacy)
        return f"📄 {link(title, url)}", keyboard([back("Помощь", "help")])
    if name == "help":
        return (f"💬 <b>Помощь</b>\n\nПоддержка: {SUPPORT}\n\n"
                f"{link('Политика конфиденциальности', privacy)}\n{link('Условия использования', terms)}",
                keyboard([back()]))
    return ("<b>HYBRIDS</b>\nЗакрытая игра в Roblox",
            keyboard([button("🎟 Пропуск", "pass", "primary")],
                     [button("👤 Мой аккаунт", "profile"), button("💬 Помощь", "help")]))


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
