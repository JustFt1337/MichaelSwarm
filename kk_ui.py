"""Telegram UI: Konturnaya Karta status, API keys and admin license commands."""
import logging
import os
import re
import sqlite3

from aiogram import F
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, Message

from kk_store import KKError, MAX_LICENSE_DAYS, ROBLOX_ID_RE, iso_time
from menu import back, keyboard, show_panel
from storage import StorageError

logger = logging.getLogger(__name__)


def kb(text, action, style=None):
    return InlineKeyboardButton(text=text, callback_data=f"kk:{action}", style=style)


class _DemoReply:
    def __init__(self, message):
        self.message = message

    async def send(self, result):
        if result.png is None:
            await self.message.answer(result.caption, parse_mode=None)
        else:
            await self.message.answer_document(
                BufferedInputFile(result.png, filename="KK-Classic-demo.png"),
                caption=result.caption, parse_mode=None,
            )


class KKUI:
    def __init__(self, store, service, links, admin_id):
        self.store, self.service = store, service
        self.links = links
        self.admin_id = str(admin_id or "")
        self.preview = None
        if os.getenv("KK_CLASSIC_DEMO") == "1":
            from kk_classic.preview import Preview
            self.preview = Preview()

    def admin(self, owner):
        return bool(self.admin_id) and str(owner) == self.admin_id

    def view(self, telegram_id, *, raw_key=None, notice=None):
        data = self.service.account(telegram_id)
        linked, license_info, key = data["linked"], data["license"], data["key"]
        status = license_info["status"]
        lines = ["🗺 <b>Konturnaya Karta</b>", ""]
        if notice:
            lines.extend([notice, ""])
        if raw_key:
            lines.extend([
                "🔑 <b>Новый API-ключ</b>",
                f"<code>{raw_key}</code>",
                "⚠️ Ключ показывается один раз. Сохраните его сейчас: повторно бот его не покажет.",
                "Вставьте ключ в Konturnaya Karta: Integrations → Telegram.",
                "",
            ])
        if linked:
            lines.append(f"✓ Roblox привязан: <code>{linked}</code>")
        else:
            lines.append("✗ Roblox не привязан.")
        if status == "active":
            lines.append(f"✅ Лицензия Konturnaya Karta активна до {iso_time(license_info['expires_at'])}.")
        elif status == "expired":
            lines.append(f"⌛ Лицензия Konturnaya Karta истекла {iso_time(license_info['expires_at'])}.")
        elif status == "revoked":
            lines.append("🚫 Лицензия Konturnaya Karta отозвана администратором.")
        else:
            lines.append("❌ Лицензии Konturnaya Karta нет.")
        lines.append("Пропуск Michael Swarm не используется и не проверяется; "
                     "лицензия Konturnaya Karta не выдаёт пропуск.")
        if key:
            lines.append(f"🔑 API-ключ: есть · отпечаток <code>{key['fingerprint']}</code>")
            if linked and str(key["roblox_id"]) != str(linked):
                lines.append("⚠️ Ключ выпущен для другого Roblox ID — доступ к отчётам "
                             "закрыт. Перевыпустите ключ для текущей привязки.")
        else:
            lines.append("🔑 API-ключ: нет.")
        lines.extend([
            "",
            "Ключ показывается один раз при создании или перевыпуске. "
            "Вставьте его в Konturnaya Karta: Integrations → Telegram.",
        ])
        if status == "missing":
            lines.append("Лицензию выдаёт администратор. Обратитесь в поддержку.")
        rows = []
        if not linked:
            if self.links is None:
                lines.append("Привязка Roblox сейчас недоступна: OAuth не настроен.")
            rows.append([InlineKeyboardButton(text="Привязать Roblox",
                                              callback_data="hy:link", style="primary")])
        if key:
            key_actions = []
            if linked and status == "active":
                key_actions.append(kb("♻ Перевыпустить", "rotate"))
            key_actions.append(kb("🗑 Отозвать", "revoke"))
            rows.append(key_actions)
        elif linked and status == "active":
            rows.append([kb("🔑 Создать API-ключ", "create", "primary")])
        if self.preview and self.admin(telegram_id):
            rows.append([kb("Демо Classic · RU", "demo_ru"), kb("Classic demo · EN", "demo_en")])
        rows.append([kb("🔄 Обновить", "home")])
        rows.append([back("Статистика", "stats")])
        return "\n".join(lines), keyboard(*rows)

    async def render(self, message, telegram_id, *, edit=False, raw_key=None, notice=None):
        text, markup = self.view(telegram_id, raw_key=raw_key, notice=notice)
        try:
            await show_panel(message, text, markup, edit=edit)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise

    async def open(self, message, telegram_id, *, edit=False):
        await self.render(message, telegram_id, edit=edit)

    async def issue_key(self, query, telegram_id, *, rotate):
        try:
            raw_key, _key = self.service.issue_key(telegram_id)
        except KKError as exc:
            notice = {
                "not_linked": "Сначала привяжите Roblox.",
                "no_license": "Лицензия Konturnaya Karta не активна.",
            }.get(exc.code, "Не удалось создать API-ключ.")
            await self.render(query.message, telegram_id, edit=True, notice=notice)
            return
        except (StorageError, sqlite3.Error, OSError):
            await self.render(query.message, telegram_id, edit=True,
                              notice="Не удалось создать API-ключ. Попробуйте позже.")
            return
        notice = ("♻ Прежний ключ отозван. Выпущен новый API-ключ." if rotate
                  else "✅ API-ключ создан.")
        await self.render(query.message, telegram_id, edit=True, raw_key=raw_key, notice=notice)

    async def revoke_key(self, query, telegram_id):
        try:
            count = self.store.revoke_keys_for_owner(telegram_id)
        except (StorageError, sqlite3.Error, OSError):
            await self.render(query.message, telegram_id, edit=True,
                              notice="Не удалось отозвать ключ. Попробуйте позже.")
            return
        await self.render(query.message, telegram_id, edit=True,
                          notice="🗑 API-ключ отозван." if count else "Активного API-ключа уже нет.")

    async def license_command(self, message, command):
        if not message.from_user or not self.admin(message.from_user.id):
            await message.answer("Команда доступна только администратору.")
            return
        parts = (command.args or "").split()
        if len(parts) not in {2, 3}:
            await message.answer("Формат: /kk_license grant <roblox_id> <days>, "
                                 "revoke <roblox_id> или status <roblox_id>.")
            return
        operation, roblox_id = parts[0].lower(), parts[1]
        if not ROBLOX_ID_RE.fullmatch(roblox_id):
            await message.answer("Roblox ID должен быть числовым.")
            return
        try:
            if operation == "grant":
                if len(parts) != 3 or not re.fullmatch(r"[0-9]{1,4}", parts[2]):
                    await message.answer(f"Укажите срок в днях: 1–{MAX_LICENSE_DAYS}.")
                    return
                days = int(parts[2])
                if not 1 <= days <= MAX_LICENSE_DAYS:
                    await message.answer(f"Укажите срок в днях: 1–{MAX_LICENSE_DAYS}.")
                    return
                self.store.grant_license(roblox_id, days, actor=message.from_user.id)
                await message.answer(f"Лицензия Konturnaya Karta для Roblox ID {roblox_id} "
                                     f"выдана на {days} дн.")
            elif operation == "revoke":
                if len(parts) != 2:
                    await message.answer("Формат: /kk_license revoke <roblox_id>.")
                    return
                revoked = self.store.revoke_license(roblox_id, actor=message.from_user.id)
                await message.answer(
                    f"Лицензия для Roblox ID {roblox_id} отозвана." if revoked
                    else f"Лицензия для Roblox ID {roblox_id} не найдена.")
            elif operation == "status":
                if len(parts) != 2:
                    await message.answer("Формат: /kk_license status <roblox_id>.")
                    return
                info = self.store.license_info(roblox_id)
                if info["status"] == "missing":
                    await message.answer(f"Лицензия для Roblox ID {roblox_id} не найдена.")
                    return
                labels = {"active": "активна", "expired": "истекла", "revoked": "отозвана"}
                active_keys = self.store.count_active_keys(roblox_id)
                await message.answer(
                    f"Лицензия Konturnaya Karta: {labels.get(info['status'], info['status'])}"
                    + (f" до {iso_time(info['expires_at'])}" if info["expires_at"] else "")
                    + f". Активных API-ключей: {active_keys}.")
            else:
                await message.answer("Операция не найдена. Используйте grant, revoke или status.")
        except KKError as exc:
            await message.answer("Проверьте Roblox ID и срок лицензии." if exc.code == "invalid_request"
                                 else "Не удалось выполнить команду.")
        except (StorageError, sqlite3.Error, OSError):
            logger.warning("Konturnaya Karta license command failed.")
            await message.answer("Не удалось обновить лицензию. Попробуйте позже.")

    def register(self, dp):
        @dp.callback_query(F.data.startswith("kk:"), F.message.chat.type == ChatType.PRIVATE)
        async def kk_callback(query: CallbackQuery):
            if not isinstance(query.message, Message) or query.message.chat.id != query.from_user.id:
                await query.answer()
                return
            action = query.data[3:]
            telegram_id = query.from_user.id
            if action in {"demo_ru", "demo_en"} and self.preview and self.admin(telegram_id):
                await query.answer()
                sent = await self.preview.send(_DemoReply(query.message), action[-2:])
                if not sent:
                    await query.message.answer("Демо · повторите через 10 с / Try again in 10 s")
            elif action in {"home", "refresh"}:
                await query.answer()
                await self.render(query.message, telegram_id, edit=True)
            elif action in {"create", "rotate"}:
                await query.answer()
                await self.issue_key(query, telegram_id, rotate=action == "rotate")
            elif action == "revoke":
                await query.answer()
                await self.revoke_key(query, telegram_id)
            else:
                await query.answer()

        @dp.message(Command("kk"))
        async def kk_command(message: Message):
            if message.from_user:
                await self.render(message, message.from_user.id)

        @dp.message(Command("kk_license"))
        async def kk_license(message: Message, command: CommandObject):
            await self.license_command(message, command)
