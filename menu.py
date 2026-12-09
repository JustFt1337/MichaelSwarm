"""Small inline storefront; regular emoji work without Telegram Premium."""
from aiogram.enums import ParseMode
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from stars import PRICE


def button(text, action, style=None):
    return InlineKeyboardButton(text=text, callback_data=f"hy:{action}", style=style)


def keyboard(*rows):
    return InlineKeyboardMarkup(inline_keyboard=list(rows))


def back():
    return button("‹ Главное меню", "home")


def screen(name, group_id, linked=None, test_checkout=False, support_id=None):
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
        rows = [[group]] if linked else [[button("🔗 Привязать Roblox", "link", "primary")]]
        return f"👤 <b>Мой аккаунт</b>\n\n{status}", keyboard(*rows, [back()])
    if name == "help":
        contact = f'Напиши <a href="tg://user?id={support_id}">администратору</a>.' if support_id else "Контакт поддержки пока не настроен."
        return ("💬 <b>Помощь и оплата</b>\n\n"
                "Если возникла проблема, укажи Roblox ID и опиши, что пошло не так. "
                "Не присылай пароли или коды входа.\n\n" + contact), keyboard([back()])
    return (
        "<b>HYBRIDS</b>  ·  🎟 <b>Пропуск</b>\n\n"
        "Вход в закрытую игру Roblox.\nВсё нужное — в меню ниже.",
        keyboard([button("🎟 Пропуск", "pass", "primary")],
                 [button("👤 Мой аккаунт", "profile"), button("💬 Помощь", "help")]),
    )


async def show_screen(message, name, group_id, *, edit=False, **kwargs):
    text, markup = screen(name, group_id, **kwargs)
    send = message.edit_text if edit else message.answer
    await send(text, reply_markup=markup, parse_mode=ParseMode.HTML)
