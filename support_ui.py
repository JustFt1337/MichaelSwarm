"""Private Telegram support UI: explicit reply prompts, owner-scoped tickets."""
import logging
import re
import sqlite3
import time
from datetime import datetime, timezone
from html import escape

from aiogram import F
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import ForceReply, InlineKeyboardButton, Message

from menu import back, keyboard, show_panel
from storage import StorageError
from support_tickets import MAX_TEXT, PAGE_SIZE, TicketError

logger = logging.getLogger(__name__)
PROMPT_TTL = 300
TICKET_ID = re.compile(r"[0-9a-f]{16}")
HISTORY_LIMIT = 3400
HISTORY_BATCH = 5


def sb(text, action, style=None):
    return InlineKeyboardButton(text=text, callback_data=f"sup:{action}", style=style)


def private(message):
    return (isinstance(message, Message) and message.from_user is not None
            and message.chat.type == ChatType.PRIVATE and message.chat.id == message.from_user.id)


def history_pages(messages, *, admin=False):
    """Keep full messages together and below Telegram's UTF-16 text limit."""
    pages, group, units = [], [], 0
    for index, entry in enumerate(messages):
        role, stamp, text = entry[:3]
        sender = "Поддержка" if role == "admin" else "Пользователь" if admin else "Вы"
        date = datetime.fromtimestamp(stamp, timezone.utc).strftime("%d.%m %H:%M")
        header = f"{sender} · {date} UTC"
        attachment = entry[3] if len(entry) > 3 else None
        suffix = ("\n📎 " + ("Фото" if attachment["kind"] == "photo" else "Файл")) if attachment else ""
        plain = f"{header}\n{text}{suffix}"
        size = len(plain.encode("utf-16-le")) // 2 + 4
        if group and (len(group) >= HISTORY_BATCH or units + size > HISTORY_LIMIT):
            pages.append(group)
            group, units = [], 0
        group.append((index, f"<b>{escape(header)}</b>\n{escape(text)}{suffix}", attachment))
        units += size
    if group:
        pages.append(group)
    return pages


class SupportUI:
    def __init__(self, store, admin_id, privacy, *, clock=time.monotonic):
        self.store, self.admin_id, self.privacy, self.clock = store, str(admin_id), privacy, clock
        self.pending = {}

    def admin(self, owner):
        return bool(self.admin_id) and str(owner) == self.admin_id

    def prune(self):
        for owner, entry in list(self.pending.items()):
            if entry[3] <= self.clock():
                self.pending.pop(owner, None)

    def cancel(self, owner):
        self.pending.pop(owner, None)

    def matches(self, message):
        if not private(message) or not message.reply_to_message:
            return False
        # Commands are handled by their own handlers, never stored as support text.
        if (message.text or message.caption or "").lstrip().startswith("/"):
            return False
        self.prune()
        entry = self.pending.get(message.from_user.id)
        return bool(entry and entry[2] == message.reply_to_message.message_id)

    async def display(self, message, text, rows, *, edit=False):
        try:
            await show_panel(message, text, keyboard(*rows), edit=edit)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise

    async def notify(self, bot, target, ticket, *, admin=False, closed=False):
        action = "aview" if admin else "view"
        text = ("Обращение закрыто" if closed else
                "Новое сообщение в поддержке" if admin else "Поддержка ответила на ваше обращение")
        try:
            await bot.send_message(int(target), f"{text} · #{ticket[:8]}",
                                   reply_markup=keyboard([sb("Открыть обращение", f"{action}:{ticket}")]))
            return True
        except TelegramAPIError:
            logger.warning("Support notification could not be delivered.")
            return False

    async def queue(self, message, owner, *, admin=False, closed=None, offset=0, edit=False):
        if admin and not self.admin(owner):
            return
        records, more = self.store.list(owner, admin=admin, closed=closed, offset=offset)
        title = "🛡 <b>Обращения пользователей</b>" if admin else "💬 <b>Мои обращения</b>"
        status = "Закрытые" if closed else "Открытые" if closed is False else "Все"
        text = f"{title}\n\n{status} · страница {offset // PAGE_SIZE + 1}"
        rows = []
        if not records:
            text += "\n\nЗдесь пока нет обращений."
        for item in records:
            ticket = item["ticket"]
            state = "Закрыто" if item["closed"] else (
                ("Нужен ответ" if admin else "Ожидает ответа")
                if item["messages"][-1][0] == "user" else ("Ответ отправлен" if admin else "Есть ответ"))
            action = "aview" if admin else "view"
            rows.append([sb(f"#{ticket[:8]} · {state}", f"{action}:{ticket}")])
        mode = "closed" if closed else "open" if closed is False else "all"
        prefix = "alist" if admin else "list"
        pagination = []
        if offset:
            pagination.append(sb("‹", f"{prefix}:{mode}:{max(0, offset - PAGE_SIZE)}"))
        if more:
            pagination.append(sb("›", f"{prefix}:{mode}:{offset + PAGE_SIZE}"))
        if pagination:
            rows.append(pagination)
        rows.append([sb("Открытые", f"{prefix}:open:0"), sb("Закрытые", f"{prefix}:closed:0"),
                     sb("Все", f"{prefix}:all:0")])
        if not admin:
            rows.append([sb("Создать обращение", "new", "primary")])
        rows.append([InlineKeyboardButton(text="‹ Админ-панель", callback_data="manage:home") if admin else back()])
        await self.display(message, text, rows, edit=edit)

    async def detail(self, message, owner, ticket, *, admin=False, index=None, edit=False):
        if admin and not self.admin(owner):
            return
        item = self.store.get(ticket, owner, admin=admin)
        if not item:
            await self.display(message, "Обращение недоступно или уже удалено.",
                               [[sb("К обращениям", "alist:open:0" if admin else "list:all:0")], [back()]],
                               edit=edit)
            return
        messages = item["messages"]
        pages = history_pages(messages, admin=admin)
        # Keep legacy callback indices working: locate the page containing that message.
        page = len(pages) - 1
        if index is not None:
            index = max(0, min(index, len(messages) - 1))
            page = next((i for i, group in enumerate(pages) if group[0][0] <= index <= group[-1][0]), page)
        group = pages[page]
        state = "Закрыто" if item["closed"] else "Открыто"
        body = (f"💬 <b>Обращение #{ticket[:8]}</b>\nСтатус: {state} · {page + 1}/{len(pages)}\n\n"
                + "\n\n".join(text for _, text, _ in group))
        rows = []
        action = "aview" if admin else "view"
        if not item["closed"]:
            rows.append([sb("Ответить" if admin else "Дополнить обращение",
                            f"{'areply' if admin else 'reply'}:{ticket}", "primary")])
        attachments = [sb(f"📎 {index + 1} · {'Фото' if media['kind'] == 'photo' else 'Файл'}",
                          f"{'afile' if admin else 'file'}:{ticket}:{index}")
                       for index, _, media in group if media]
        for offset in range(0, len(attachments), 2):
            rows.append(attachments[offset:offset + 2])
        navigation = []
        if page:
            navigation.append(sb("‹ Ранее", f"{action}:{ticket}:{pages[page - 1][0][0]}"))
        if page + 1 < len(pages):
            navigation.append(sb("Позже ›", f"{action}:{ticket}:{pages[page + 1][0][0]}"))
        if navigation:
            rows.append(navigation)
        controls = []
        if not item["closed"]:
            controls.append(sb("Закрыть", f"{'aclose' if admin else 'close'}:{ticket}"))
        if not admin:
            controls.append(sb("Удалить", f"delete:{ticket}", "danger"))
        if controls:
            rows.append(controls)
        rows.append([sb("‹ К обращениям", "alist:open:0" if admin else "list:all:0")])
        await self.display(message, body, rows, edit=edit)

    async def ask(self, message, owner, kind, ticket=None):
        self.prune()
        if len(self.pending) >= 1000 and owner not in self.pending:
            await message.answer("Слишком много запросов. Попробуйте позже.")
            return
        prompt = await message.answer(
            f"✍️ Напишите {'обращение' if kind == 'new' else 'ответ'} или прикрепите фото/файл до 20 МБ.\n"
            "Ответьте на это сообщение. /cancel — отмена.",
            reply_markup=ForceReply(input_field_placeholder="Введите сообщение…"),
        )
        self.pending[owner] = (kind, ticket, prompt.message_id, self.clock() + PROMPT_TTL)

    def register(self, dp):
        @dp.message(Command("admin"))
        async def admin_panel(message):
            if private(message) and self.admin(message.from_user.id):
                self.cancel(message.from_user.id)
                await self.queue(message, message.from_user.id, admin=True, closed=False)

        @dp.message(Command("cancel"))
        async def cancel_prompt(message):
            if private(message):
                self.cancel(message.from_user.id)
                await message.answer("Ввод отменён.", reply_markup=keyboard([back("Помощь", "help")]))

        @dp.callback_query(F.data.startswith("sup:"))
        async def action(query):
            message, owner = query.message, query.from_user.id
            if (not isinstance(message, Message) or message.chat.type != ChatType.PRIVATE
                    or message.chat.id != owner):
                await query.answer()
                return
            parts = query.data.split(":")
            kind = parts[1] if len(parts) > 1 else ""
            admin = kind in {"alist", "aview", "areply", "aclose", "aconfirm_close", "afile"}
            if admin and not self.admin(owner):
                await query.answer("Доступ запрещён.", show_alert=True)
                return
            self.cancel(owner)
            await query.answer()
            try:
                if kind == "new" and len(parts) == 2:
                    notice = (
                        "💬 <b>Создать обращение</b>\n\nОпишите проблему. Администратор увидит текст и "
                         "сможет ответить через бота. Можно приложить фото или файл. Переписка и ссылки на вложения хранятся в зашифрованном виде до 30 дней "
                        "с последнего действия или до удаления. Не отправляйте конфиденциальную информацию.\n\n"
                        f'<a href="{escape(self.privacy, quote=True)}">Политика конфиденциальности</a>')
                    await self.display(message, notice,
                                       [[sb("Продолжить", "new_confirm", "primary")],
                                        [back("Помощь", "help")]], edit=True)
                elif kind == "new_confirm" and len(parts) == 2:
                    await self.ask(message, owner, "new")
                elif kind in {"list", "alist"} and len(parts) == 4:
                    mode = parts[2]
                    if mode not in {"all", "open", "closed"} or not parts[3].isdigit() or len(parts[3]) > 4:
                        return
                    await self.queue(message, owner, admin=admin,
                                     closed=None if mode == "all" else mode == "closed",
                                     offset=min(5000, int(parts[3])), edit=True)
                elif kind in {"view", "aview", "reply", "areply", "close", "aclose",
                              "confirm_close", "aconfirm_close", "delete", "confirm_delete", "file", "afile"}:
                    if len(parts) not in {3, 4} or not TICKET_ID.fullmatch(parts[2]):
                        return
                    ticket = parts[2]
                    item = self.store.get(ticket, owner, admin=admin)
                    if not item:
                        await self.detail(message, owner, ticket, admin=admin, edit=True)
                        return
                    if kind in {"file", "afile"}:
                        if len(parts) != 4 or not parts[3].isdigit() or len(parts[3]) > 2:
                            return
                        index = int(parts[3])
                        if index >= len(item["messages"]) or len(item["messages"][index]) < 4:
                            return
                        media = item["messages"][index][3]
                        try:
                            if media["kind"] == "photo":
                                await message.answer_photo(media["file_id"])
                            elif media["kind"] == "document":
                                await message.answer_document(media["file_id"])
                        except TelegramAPIError:
                            await message.answer("Вложение недоступно в Telegram. Попросите отправить его снова.")
                    elif kind in {"view", "aview"}:
                        if len(parts) == 4 and (not parts[3].isdigit() or len(parts[3]) > 2):
                            return
                        await self.detail(message, owner, ticket, admin=admin,
                                          index=int(parts[3]) if len(parts) == 4 else None, edit=True)
                    elif kind in {"reply", "areply"} and len(parts) == 3 and not item["closed"]:
                        await self.ask(message, owner, kind, ticket)
                    elif kind in {"close", "aclose", "delete"} and len(parts) == 3:
                        confirm = "confirm_delete" if kind == "delete" else ("aconfirm_close" if admin else "confirm_close")
                        verb = "Удалить" if kind == "delete" else "Закрыть"
                        await self.display(message, f"<b>{verb} обращение #{ticket[:8]}?</b>",
                                           [[sb("Подтвердить", f"{confirm}:{ticket}", "danger")],
                                            [sb("Отмена", f"{'aview' if admin else 'view'}:{ticket}")]], edit=True)
                    elif kind in {"confirm_close", "aconfirm_close"} and len(parts) == 3:
                        target = self.store.close(ticket, owner, admin=admin)
                        if target:
                            await self.notify(message.bot, target if admin else self.admin_id, ticket,
                                              admin=not admin, closed=True)
                        await self.detail(message, owner, ticket, admin=admin, edit=True)
                    elif kind == "confirm_delete" and len(parts) == 3:
                        self.store.delete(ticket, owner)
                        await self.queue(message, owner, edit=True)
            except (StorageError, sqlite3.Error):
                await message.answer("Не удалось открыть хранилище обращений. Попробуйте позже.")

        @dp.message(self.matches)
        async def receive(message):
            owner = message.from_user.id
            entry = self.pending.pop(owner, None)
            if not entry or entry[3] <= self.clock():
                return
            kind, ticket, _, _ = entry
            admin = kind == "areply"
            if admin and not self.admin(owner):
                return
            try:
                if message.media_group_id:
                    raise TicketError("Отправьте одно фото или один файл, не альбом.")
                media = message.photo[-1] if message.photo else message.document
                attachment = None
                if media:
                    attachment = {"kind": "photo" if message.photo else "document",
                                  "file_id": media.file_id, "size": media.file_size}
                elif not message.text:
                    raise TicketError("Принимаются текст, фото и документы.")
                text = message.text or message.caption or ""
                if kind == "new":
                    ticket = self.store.create(owner, text, attachment=attachment)
                    target = self.admin_id
                else:
                    target = self.store.append(ticket, owner, text, admin=admin, attachment=attachment)
                    if not admin:
                        target = self.admin_id
            except TicketError as exc:
                rows = [[sb("Попробовать снова", "new" if kind == "new" else f"{kind}:{ticket}")],
                        [sb("К обращениям", "alist:open:0" if admin else "list:all:0")]]
                await message.answer(str(exc), reply_markup=keyboard(*rows))
                return
            except (StorageError, sqlite3.Error):
                await message.answer("Не удалось сохранить сообщение. Попробуйте позже.")
                return
            try:
                await message.bot.delete_message(chat_id=owner, message_id=entry[2])
            except TelegramAPIError:
                pass
            delivered = await self.notify(message.bot, target, ticket, admin=not admin)
            if not delivered:
                await message.answer("Сообщение сохранено, но доставить уведомление не удалось.")
            await self.detail(message, owner, ticket, admin=admin)
