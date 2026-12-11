"""Owner-only dashboard, one-time key generation and explicit private redemption."""
import asyncio
import re
import sqlite3
import time
from datetime import datetime, timezone
from html import escape

from aiogram import F
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, Message

from menu import back, button, keyboard, show_panel, link
from pass_orders import OrderError
from pass_payments import FAILURES
from promo_codes import CODE_RE, KINDS, PromoError
from storage import StorageError


def cb(text, action, style=None):
    return InlineKeyboardButton(text=text, callback_data="manage:" + action, style=style)


def private(message, owner):
    return isinstance(message, Message) and message.chat.type == ChatType.PRIVATE and message.chat.id == owner


class AdminUI:
    def __init__(self, admin_id, links, tickets, orders, referrals, payments, access, documents,
                 privacy, terms, mode, *, support_enabled=False, promo_enabled=False):
        self.admin_id = str(admin_id or "")
        self.links, self.tickets, self.orders, self.referrals = links,tickets,orders,referrals
        self.payments,self.access,self.documents = payments,access,documents
        self.privacy,self.terms,self.mode = privacy,terms,mode
        self.support_enabled,self.promo_enabled = support_enabled,promo_enabled
        self.attempts = {}
        self.last_generate = 0

    def admin(self, owner):
        return bool(self.admin_id) and str(owner) == self.admin_id

    def prune(self):
        now = time.monotonic()
        for owner, (_, expiry) in list(self.attempts.items()):
            if expiry <= now:
                self.attempts.pop(owner,None)

    def cancel(self, owner):
        self.attempts.pop(owner,None)

    async def panel(self, message, text, rows, *, edit=False):
        try:
            await show_panel(message,text,keyboard(*rows),edit=edit)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise

    def stats(self):
        parts = [f"Оплата: <b>{self.mode.upper()}</b>",
                 "Активация ключей: " + ("включена" if self.promo_enabled else "выключена"),
                 "Закрытый чат: " + ("подключён" if self.access.chat_id is not None else "не подключён")]
        if self.links:
            with self.links.connect() as db:
                count = db.execute("SELECT COUNT(*) FROM records WHERE expires>?",(int(self.links.wall()),)).fetchone()[0]
            parts.append(f"Активные привязки Roblox: <b>{count}</b>")
        if self.tickets:
            with self.tickets.connect() as db:
                count = db.execute("SELECT COUNT(*) FROM records WHERE closed=0 AND updated>?",
                                   (self.tickets.clock()-30*86400,)).fetchone()[0]
            parts.append(f"Открытые обращения: <b>{count}</b>")
        if self.referrals:
            with self.referrals.connect() as db:
                count = db.execute("SELECT COUNT(*) FROM records WHERE expires>?",(self.referrals.clock(),)).fetchone()[0]
            parts.append(f"Активные реферальные записи: <b>{count}</b>")
        if self.orders:
            paid = refunds = delivered = review = free = 0
            with self.orders.connect() as db:
                for row in db.execute("SELECT * FROM records WHERE state NOT IN ('invoice','cancelled')"):
                    item = self.orders._read(row)
                    if item["charge"]:
                        paid += item["amount"]
                        if item["state"] == "refunded":
                            refunds += item["amount"]
                    if item["state"] == "granted":
                        delivered += 1
                        free += int(item.get("kind") in {"activation","reward"})
                    review += int(item["state"] in {"review","refund_review","authorized","refunding","delivering"})
            counts = self.orders.promo_summary()
            parts.extend([f"Выдано по заказам: <b>{delivered}</b> (бесплатно: {free})",
                          f"Требуют внимания: <b>{review}</b>",
                          f"Учтённые платежи: <b>{paid} ⭐</b>",
                          f"Подтверждённые возвраты: {refunds} ⭐",
                          f"Ключей: {counts['total']} · свободных: {counts['available']} · закреплённых: {counts['bound']}"])
        return "\n".join(parts)

    async def home(self,message,owner,*,edit=False):
        if not self.admin(owner):
            return
        rows = []
        tools = []
        if self.support_enabled:
            tools.append(InlineKeyboardButton(text="💬 Тикеты",callback_data="sup:alist:open:0"))
        if self.orders:
            tools.append(InlineKeyboardButton(text="⭐ Заказы",callback_data="pay:adminlist:0"))
        if tools:
            rows.append(tools)
        if self.orders:
            rows.append([cb("🔑 Ключи и промокоды","keys","primary")])
        rows.extend([[cb("📢 Рассылки","news"),cb("🔄 Обновить","home")],[back()]])
        await self.panel(message,"🛡 <b>Админ-панель</b>\n\n"+self.stats()+
                         "\n\nСтатистика локальной базы, не баланс Telegram и не полный список участников группы.",rows,edit=edit)

    async def keys(self,message,offset=0,*,edit=False):
        records,more = self.orders.promo_list(offset)
        rows = [[cb("FREE-MS","new:free-ms"),cb("FREE-KK","new:free-kk")],
                [cb("SALE-MS · −20%","new:sale-ms")]]
        lines = ["🔑 <b>Ключи и промокоды</b>","",
                 "Одноразовые ключи. По умолчанию срок 30 дней. Полный ключ показывается один раз.",
                 "FREE-KK — резерв для будущего макроса, активации пока нет.",
                 "Для другого срока/скидки: /key free-ms 30, /key free-kk 90, /key sale-ms 35 14.",
                 "","Последние ключи (ID, не секрет):"]
        for item in records:
            label = KINDS[item["kind"]]
            status = "отозван" if item["revoked"] else "свободен" if item["usable"] and not item["owner"] else "закреплён" if item["usable"] else "неактивен"
            date = datetime.fromtimestamp(item["expires"],timezone.utc).strftime("%d.%m.%Y")
            lines.append(f"{label} · {item['id'][:8]} · {status} · до {date}")
            if not item["revoked"]:
                rows.append([cb(f"Отозвать {label} · {item['id'][:8]}","revoke:"+item["id"])])
        nav=[]
        if offset:
            nav.append(cb("‹","keys:"+str(max(0,offset-8))))
        if more:
            nav.append(cb("›","keys:"+str(offset+8)))
        if nav:
            rows.append(nav)
        rows.append([cb("‹ Админ-панель","home")])
        await self.panel(message,"\n".join(lines),rows,edit=edit)

    async def generate(self,message,kind,percent=0,days=30):
        if time.monotonic()-self.last_generate < 2:
            await message.answer("Подождите две секунды перед созданием нового ключа.")
            return
        self.last_generate = time.monotonic()
        oid,code = self.orders.generate_promo(kind,percent=percent,days=days)
        await message.answer(f"🔑 <b>Ключ создан</b>\n\n<code>{escape(code)}</code>\n\n"
                             f"Срок: {days} дн. · {percent}% скидки\nID: <code>{oid}</code>\n"
                             "Сохраните ключ сейчас: повторно он не показывается. "
                             "Не публикуйте одноразовый ключ в открытом чате.",
                             parse_mode="HTML",
                             reply_markup=keyboard([cb("К списку ключей","keys")]))

    async def redeem(self,message,owner,code):
        if not self.promo_enabled or not self.payments or not self.links:
            await message.answer("Активация ключей пока закрыта.")
            return
        self.prune()
        now = time.monotonic()
        if owner not in self.attempts and len(self.attempts)>=1000:
            await message.answer("Попробуйте позже.")
            return
        count,expiry = self.attempts.get(owner,(0,now+60))
        if count>=5:
            await message.answer("Слишком много попыток. Попробуйте через минуту.")
            return
        self.attempts[owner] = (count+1,expiry)
        if not CODE_RE.fullmatch(code):
            raise PromoError("Ключ недействителен или недоступен.")
        subject = self.links.linked_roblox(owner)
        if not subject:
            await message.answer("Сначала привяжите Roblox.",reply_markup=keyboard([button("Привязать Roblox","link","primary")]))
            return
        if not await self.documents.available():
            await message.answer("Документы недоступны. Активация приостановлена.")
            return
        kind = self.orders.promo_kind(code)
        if kind == "free-kk":
            raise PromoError("Активация Konturnaya Karta пока не открыта.")
        if kind not in {"free-ms","sale-ms"}:
            raise PromoError("Ключ недействителен или недоступен.")
        if kind == "sale-ms" and not self.payments.enabled:
            raise PromoError("Продажи пока закрыты.")
        try:
            async with asyncio.timeout(7):
                async with self.payments.lock:
                    member = await self.payments.roblox.is_member(subject)
                    if member is not False or self.links.linked_roblox(owner) != subject:
                        raise PromoError("Нужен подтверждённый Roblox-аккаунт без проходки.")
                    if kind == "free-ms" and not await self.payments.roblox.pending_request(subject):
                        await message.answer("Сначала отправьте заявку в группу Roblox.",
                            reply_markup=keyboard([InlineKeyboardButton(text="Открыть группу Roblox",
                                url=f"https://www.roblox.com/communities/{self.payments.group_id}")]))
                        return
                    if self.links.linked_roblox(owner) != subject:
                        raise PromoError("Привязка изменилась. Повторите активацию.")
                    kind,oid,percent = self.orders.redeem_promo(owner,subject,code,allow_discount=self.payments.enabled)
        except FAILURES:
            await message.answer("Не удалось проверить Roblox. Ключ не использован; попробуйте позже.")
            return
        if kind == "sale-ms":
            await message.answer(f"✅ Промокод закреплён: скидка {percent}%. Применяется самая выгодная скидка; скидки не суммируются. При покупке по промокоду реферальный зачёт не начисляется; при равной цене приоритет у реферала.",
                                 reply_markup=keyboard([button("Магазин","shop","primary")]))
        else:
            await self.payments.deliver(message.bot,oid)

    def register(self,dp):
        @dp.message(Command("admin","adminpanel"))
        async def dashboard(message):
            if message.from_user and private(message,message.from_user.id) and self.admin(message.from_user.id):
                await self.home(message,message.from_user.id)

        @dp.message(Command("key"))
        async def create_key(message,command):
            if not message.from_user or not private(message,message.from_user.id) or not self.admin(message.from_user.id) or not self.orders:
                return
            try:
                parts = (command.args or "").split()
                if not parts or parts[0] not in KINDS:
                    raise PromoError("Пример: /key free-ms 30 или /key sale-ms 20 30")
                kind = parts[0]
                if kind == "sale-ms" and len(parts) in {2,3}:
                    await self.generate(message,kind,int(parts[1]),int(parts[2]) if len(parts)==3 else 30)
                elif kind != "sale-ms" and len(parts) in {1,2}:
                    await self.generate(message,kind,days=int(parts[1]) if len(parts)==2 else 30)
                else:
                    raise PromoError("Проверьте формат команды.")
            except (PromoError,ValueError):
                await message.answer("Формат: /key free-ms 30, /key free-kk 30, /key sale-ms 20 30. Срок 1–365 дней, скидка 1–90%.")
            except (StorageError,sqlite3.Error):
                await message.answer("Не удалось создать ключ.")

        @dp.message(Command("redeem"))
        async def redeem_command(message,command):
            if not message.from_user or not private(message,message.from_user.id):
                return
            owner = message.from_user.id
            code = (command.args or "").strip().upper()
            if code:
                try:
                    await message.delete()
                except TelegramAPIError:
                    pass
            try:
                await self.redeem(message,owner,code)
            except (PromoError,OrderError) as exc:
                await message.answer(str(exc))
            except (StorageError,sqlite3.Error):
                await message.answer("Не удалось обработать ключ. Проверьте покупки перед повторной активацией.")

        @dp.callback_query(F.data == "promo:home")
        async def user_promo(query):
            if not private(query.message,query.from_user.id):
                await query.answer()
                return
            await query.answer()
            text = ("🔑 <b>Активировать код</b>\n\nОтправьте команду /redeem КОД в этот личный чат. "
                    "Ключ закрепляется за исходной парой аккаунтов. Скидки не суммируются; "
                    "при равной цене приоритет у реферала. Покупка по промокоду не засчитывается рефереру. Бесплатный ключ не считается оплатой.\n\n"
                    +link("Условия",self.terms)+" · "+link("Конфиденциальность",self.privacy)
                    if self.promo_enabled else "Активация ключей пока закрыта.")
            await self.panel(query.message,text,[[back("Магазин","shop")]],edit=True)

        @dp.callback_query(F.data.startswith("manage:"))
        async def manage(query):
            owner,message = query.from_user.id,query.message
            if not private(message,owner) or not self.admin(owner):
                await query.answer("Доступ запрещён.",show_alert=True)
                return
            await query.answer()
            action = query.data[7:]
            try:
                if action == "home":
                    await self.home(message,owner,edit=True)
                elif action == "news":
                    await self.panel(message,"📢 <b>Рассылки</b>\n\nПроект: добровольная подписка, копирование новых постов из закреплённого канала, остановка и отписка. Пока не подключено.",
                                     [[cb("‹ Админ-панель","home")]],edit=True)
                elif self.orders:
                    if action == "keys":
                        await self.keys(message,edit=True)
                    elif re.fullmatch(r"keys:[0-9]{1,4}",action):
                        await self.keys(message,int(action[5:]),edit=True)
                    elif action.startswith("new:") and action[4:] in KINDS:
                        kind=action[4:]
                        await self.generate(message,kind,20 if kind=="sale-ms" else 0)
                    elif re.fullmatch(r"revoke:[0-9a-f]{24}",action):
                        oid=action[7:]
                        await self.panel(message,"Отозвать ключ? Новые активации будут запрещены. Уже выданный доступ и оформленные счета не отменяются.",
                                         [[cb("Отозвать","confirm:"+oid,"danger")],[cb("Отмена","keys")]],edit=True)
                    elif re.fullmatch(r"confirm:[0-9a-f]{24}",action):
                        self.orders.revoke_promo(action[8:])
                        await self.keys(message,edit=True)
            except (PromoError,OrderError) as exc:
                await message.answer(str(exc))
            except (StorageError,sqlite3.Error):
                await message.answer("Не удалось прочитать данные или выполнить действие.")
