"""Small inline storefront; regular emoji work without Telegram Premium."""
from html import escape

from aiogram.enums import ParseMode
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from privacy import DEVELOPER, PRIVACY_URL, SUPPORT, TERMS_URL
from stars import PRICE


def button(text, action, style=None):
    return InlineKeyboardButton(text=text, callback_data=f"hy:{action}", style=style)


def keyboard(*rows):
    return InlineKeyboardMarkup(inline_keyboard=list(rows))


def back():
    return button("‹ Главное меню", "home")


def screen(name, group_id, linked=None, test_checkout=False, support_id=None, profile=None,
           privacy=PRIVACY_URL, terms=TERMS_URL):
    group = InlineKeyboardButton(text="↗ Открыть группу Roblox", url=f"https://www.roblox.com/communities/{group_id}")
    if name == "pass":
        rows = []
        if test_checkout:
            rows.append([button(f"🧪 Выставить тестовый счёт · {PRICE} ⭐", "invoice", "success")])
            status = "<b>Тестовый режим.</b> Реальные звёзды не списываются, доступ не выдаётся."
        elif not linked:
            rows.append([button("🔗 Привязать Roblox", "link", "primary")])
            status = "Продажи пока закрыты. Можно заранее привязать свой аккаунт Roblox."
        else:
            rows.append([group])
            status = "Аккаунт привязан. Продажи пока закрыты."
        return (
            f"🎟 <b>Пропуск Hybrids</b>\n\nВход в закрытую игру через группу Roblox.\n"
            f"<b>Цена: {PRICE} ⭐</b>\n\n{status}", keyboard(*rows, [back()]),
        )
    if name == "profile":
        status = (f"✅ Roblox привязан · <code>{linked}</code>" if linked
                  else "Roblox пока не привязан. Привяжи аккаунт, с которого будешь заходить в игру.")
        if linked:
            if profile and (profile.username or profile.display_name):
                status += "\n\nUsername: " + escape(profile.username or "недоступно")
                status += "\nDisplay Name: " + escape(profile.display_name or "недоступно")
            else:
                status += "\n\nДанные профиля временно недоступны. Привязка сохранена."
            rows = [[InlineKeyboardButton(text="↗ Профиль Roblox", url=f"https://www.roblox.com/users/{linked}/profile")],
                    [button("🔄 Обновить профиль", "refresh"), button("Отвязать аккаунт", "unlink")], [group]]
        else:
            rows = [[button("🔗 Привязать Roblox", "link", "primary")]]
        rows += [[button("📋 Мои данные", "data"), button("Удалить мои данные", "delete")]]
        return f"👤 <b>Мой аккаунт</b>\n\n{status}", keyboard(*rows, [back()])
    if name in {"privacy", "terms"}:
        title, url = ("Условия", terms) if name == "terms" else ("Конфиденциальность", privacy)
        selected = InlineKeyboardButton(text=title, url=url)
        return f"📄 <b>{selected.text}</b>", keyboard([selected], [button("‹ Помощь", "help")], [back()])
    if name == "help":
        contact = f'\nМожно также написать <a href="tg://user?id={support_id}">администратору</a>.' if support_id else ""
        return ("💬 <b>Помощь и оплата</b>\n\n"
                f"Разработчик: {DEVELOPER}\nПоддержка: {SUPPORT}\n"
                "Не присылай пароли, токены или коды входа." + contact,
                keyboard([button("📄 Политика конфиденциальности", "privacy")],
                         [button("📄 Условия использования", "terms")], [back()]))
    return (
        "<b>HYBRIDS</b>  ·  🎟 <b>Пропуск</b>\n\n"
        "Вход в закрытую игру Roblox.\nВсё нужное — в меню ниже.",
        keyboard([button("🎟 Пропуск", "pass", "primary")],
                 [button("👤 Мой аккаунт", "profile"), button("💬 Помощь", "help")]),
    )


async def show_screen(message, name, group_id, *, edit=False, **kwargs):
    text, markup = screen(name, group_id, **kwargs)
    await show_panel(message, text, markup, edit=edit,
                     photo=kwargs["profile"].avatar if name == "profile" and kwargs.get("profile") else None)


async def show_panel(message, text, markup, *, edit=False, photo=None):
    from aiogram.exceptions import TelegramBadRequest

    options = dict(reply_markup=markup, parse_mode=ParseMode.HTML)
    if photo and edit and message.photo:
        from aiogram.types import InputMediaPhoto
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
    if edit and not message.photo:
        await message.edit_text(text, **options)
    else:
        await message.answer(text, **options)
        if edit:
            try:
                await message.delete()
            except TelegramBadRequest:
                pass
