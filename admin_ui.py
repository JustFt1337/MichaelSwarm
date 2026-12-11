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
from aiogram.types import InlineKeyboardButton, Message, ForceReply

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
        self.inputs = {}
        self.last_generate = 0

    def admin(self, owner):
        return bool(self.admin_id) and str(owner) == self.admin_id

    def prune(self):
        now = time.monotonic()
        for owner, (_, _, expiry) in list(self.inputs.items()):
            if expiry <= now:
                self.inputs.pop(owner,None)
        for owner, (_, expiry) in list(self.attempts.items()):
            if expiry <= now:
                self.attempts.pop(owner,None)

    def cancel(self, owner):
        self.inputs.pop(owner,None)

    async def panel(self, message, text, rows, *, edit=False):
        try:
            await show_panel(message,text,keyboard(*rows),edit=edit)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise

    def stats(self, section="home"):
        linked = tickets = refs = waiting = 0
        if self.links:
            with self.links.connect() as db:
                linked=db.execute("SELECT COUNT(*) FROM records WHERE expires>?",(int(self.links.wall()),)).fetchone()[0]
        if self.tickets:
            with self.tickets.connect() as db:
                for row in db.execute("SELECT * FROM records WHERE closed=0 AND updated>?",(self.tickets.clock()-30*86400,)):
                    item=self.tickets._read(row)
                    tickets+=1
                    waiting+=int(bool(item["messages"] and item["messages"][-1][0]=="user"))
        if self.referrals:
            with self.referrals.connect() as db:
                refs=db.execute("SELECT COUNT(*) FROM records WHERE expires>?",(self.referrals.clock(),)).fetchone()[0]
        paid=refunds=delivered=free=review=0
        counts={"total":0,"available":0,"campaigns_active":0}
        if self.orders:
            with self.orders.connect() as db:
                for row in db.execute("SELECT * FROM records WHERE state NOT IN ('invoice','cancelled')"):
                    item=self.orders._read(row)
                    if item["charge"]:
                        paid+=item["amount"]
                        if item["state"]=="refunded":
                            refunds+=item["amount"]
                    if item["state"]=="granted":
                        delivered+=1
                        free+=int(item.get("kind")=="activation")
                    review+=int(item["state"] in {"review","refund_review","authorized","refunding","delivering"})
            counts=self.orders.promo_summary()
        mode=escape(self.mode.upper())
        codes="включены" if self.promo_enabled else "выключены"
        chat="подключён" if self.access.chat_id is not None else "не подключён"
        system=(f"<b>Статус системы</b> · Оплата: <b>{mode}</b>\n"
                f"• Коды: <b>{codes}</b>\n"
                f"• Закрытый чат: <b>{chat}</b>")
        users=(f"<b>Пользователи</b> · Привязки Roblox: <b>{linked}</b>\n"
               f"• Реферальные записи: <b>{refs}</b>")
        support=(f"<b>Поддержка</b> · Открытые обращения: <b>{tickets}</b>\n"
                 f"• Требуют внимания: <b>{waiting}</b>")
        sales=(f"<b>Продажи</b> · Выдано по заказам: <b>{delivered}</b>\n"
               f"• Бесплатно по ключам: <b>{free}</b>\n"
               f"• Платежи: <b>{paid} ⭐</b>\n"
               f"• Возвраты: <b>{refunds} ⭐</b>")
        codes_summary=(f"<b>Промокоды</b> · Всего ключей: <b>{counts['total']}</b>\n"
                       f"• Свободных: <b>{counts['available']}</b>\n"
                       f"• Активных промокодов: <b>{counts['campaigns_active']}</b>")
        if section=="users":
            return "👥 <b>Пользователи</b>\n\n"+users+"\n\n<i>Активные записи локальной базы.</i>"
        if section=="sales":
            return ("⭐ <b>Продажи</b>\n\n"+sales+
                    f"\n• Заказы на проверке: <b>{review}</b>\n\n<i>Локальный учёт, не баланс Telegram.</i>")
        if section=="system":
            return "⚙ <b>Система</b>\n\n"+system+"\n\nНастройки меняются через Bothost."
        return (system+"\n\n───\n\n"+users+"\n\n"+support+"\n\n"+sales+
                "\n\n"+codes_summary+"\n\n───\n\n<i>Показана локальная статистика бота.</i>")

    async def home(self,message,owner,*,edit=False):
        if not self.admin(owner):
            return
        rows=[[cb("👥 Пользователи","users"),cb("⭐ Продажи","sales")]]
        tools=[]
        if self.orders:
            tools.append(cb("🔑 Коды","keys","primary"))
        if self.support_enabled:
            tools.append(InlineKeyboardButton(text="💬 Тикеты",callback_data="sup:alist:open:0"))
        if tools:
            rows.append(tools)
        rows.extend([[cb("📢 Рассылки","news"),cb("⚙ Система","system")],[cb("🔄 Обновить","home")],[back()]])
        await self.panel(message,"🛡 <b>Админ-панель</b>\n\n"+self.stats(),rows,edit=edit)

    async def keys(self,message,offset=0,*,edit=False):
        records,more = self.orders.promo_list(offset)
        rows = [[cb("FREE-MS","new:free-ms"),cb("FREE-KK","new:free-kk")],
                [cb("➕ Создать промокод","campaign","primary")]]
        lines = ["🔑 <b>Ключи и промокоды</b>","",
                 "Ключи одноразовые; срок можно выбрать, в том числе бессрочный. Промокоды общие.",
                 "FREE-KK — резерв для будущего макроса, активации пока нет.",
                 "/key free-ms 0 — бессрочно. /promo NEWYEAR 50 14 100 — скидка, дни, лимит.",
                 "","Последние ключи (ID, не секрет):"]
        for item in records:
            label = item["name"] if item["kind"]=="campaign-ms" else KINDS.get(item["kind"],"Скидка")
            status = "отозван" if item["revoked"] else "свободен" if item["usable"] and not item["owner"] else "закреплён" if item["usable"] else "неактивен"
            date = datetime.fromtimestamp(item["expires"],timezone.utc).strftime("%d.%m.%Y") if item["expires"] is not None else "бессрочно"
            if item["kind"]=="campaign-ms":
                limit=item["limit"] or "∞"
                lines.append(f"{escape(label)} · −{item['percent']}% · {item['paid']} оплачено · {item['reserved']}/{limit} занято · {status} · {date}")
            else:
                lines.append(f"{label} · {item['id'][:8]} · {status} · {date}")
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
                             f"Срок: {str(days)+' дн.' if days else 'бессрочно'}\nID: <code>{oid}</code>\n"
                             "Сохраните ключ сейчас: повторно он не показывается. "
                             "Не публикуйте одноразовый ключ в открытом чате.",
                             parse_mode="HTML",
                             reply_markup=keyboard([cb("К списку ключей","keys")]))

    async def ask(self,message,owner,kind,text):
        self.prune()
        if owner not in self.inputs and len(self.inputs)>=1000:
            await message.answer("Слишком много запросов. Попробуйте позже.")
            return
        prompt=await message.answer(text,reply_markup=ForceReply(selective=True,input_field_placeholder="Введите ответ"))
        self.inputs[owner]=(kind,prompt.message_id,time.monotonic()+300)

    def matches_input(self,message):
        if not message.from_user or not private(message,message.from_user.id) or not message.reply_to_message:
            return False
        self.prune()
        pending=self.inputs.get(message.from_user.id)
        return bool(pending and message.reply_to_message.message_id==pending[1] and message.text and not message.text.startswith("/"))

    async def create_campaign(self,message,value):
        parts=value.split()
        if len(parts)!=4:
            raise PromoError("Введите: NEWYEAR 50 14 100 (название, %, дни, лимит; 0 = без срока/лимита).")
        try:
            name=parts[0].upper()
            percent,days,limit=map(int,parts[1:])
        except ValueError:
            raise PromoError("Скидка, срок и лимит должны быть числами.") from None
        self.orders.create_campaign(name,percent,days,limit)
        await message.answer(f"✅ Промокод {name} создан: −{percent}%, срок {days or 'бессрочно'}, лимит {limit or 'без лимита'}.",reply_markup=keyboard([cb("К списку","keys")]))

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
            await message.answer(f"✅ Промокод {code} применён: скидка {percent}%. Применяется самая выгодная скидка; скидки не суммируются. При покупке по промокоду реферальный зачёт не начисляется; при равной цене приоритет у реферала.",
                                 reply_markup=keyboard([button("Купить проходку","pass","primary")],[InlineKeyboardButton(text="Убрать промокод",callback_data="promo:remove")]))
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
                    raise PromoError("Пример: /key free-ms 0")
                kind = parts[0]
                if len(parts) in {1,2}:
                    await self.generate(message,kind,days=int(parts[1]) if len(parts)==2 else 30)
                else:
                    raise PromoError("Проверьте формат команды.")
            except (PromoError,ValueError):
                await message.answer("Формат: /key free-ms 0 или /key free-kk 30. Срок 0 (бессрочно) или 1–365 дней.")
            except (StorageError,sqlite3.Error):
                await message.answer("Не удалось создать ключ.")

        @dp.message(Command("promo"))
        async def campaign_command(message,command):
            if not message.from_user or not private(message,message.from_user.id) or not self.admin(message.from_user.id) or not self.orders:
                return
            try:
                await self.create_campaign(message,command.args or "")
            except PromoError as exc:
                await message.answer(str(exc))
            except (StorageError,sqlite3.Error):
                await message.answer("Не удалось создать промокод.")

        @dp.message(self.matches_input)
        async def input_reply(message):
            owner=message.from_user.id
            pending=self.inputs.pop(owner,None)
            if not pending or not message.reply_to_message or pending[1]!=message.reply_to_message.message_id:
                return
            try:
                if pending[0]=="campaign" and self.admin(owner) and self.orders:
                    await self.create_campaign(message,message.text)
                elif pending[0]=="redeem":
                    code=message.text.strip().upper()
                    try:
                        await message.delete()
                    except TelegramAPIError:
                        pass
                    await self.redeem(message,owner,code)
            except (PromoError,OrderError) as exc:
                await message.answer(str(exc),reply_markup=keyboard([InlineKeyboardButton(text="Повторить ввод",callback_data="promo:home")] if pending[0]=="redeem" else [cb("К списку","keys")]))
            except (StorageError,sqlite3.Error):
                await message.answer("Не удалось выполнить действие. Проверьте покупки или список ключей.")

        @dp.message(Command("cancel"),lambda message: bool(message.from_user and message.from_user.id in self.inputs))
        async def cancel_input(message):
            self.cancel(message.from_user.id)
            await message.answer("Ввод отменён.",reply_markup=keyboard([back("Магазин","shop")]))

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

        @dp.callback_query(F.data.in_({"promo:home","promo:input","promo:remove","promo:cancel"}))
        async def user_promo(query):
            owner=query.from_user.id
            if not private(query.message,owner):
                await query.answer()
                return
            await query.answer()
            self.inputs.pop(owner,None)
            if not self.promo_enabled:
                await self.panel(query.message,"Активация кодов пока закрыта.",[[back("Магазин","shop")]],edit=True)
                return
            subject=self.links.linked_roblox(owner) if self.links else None
            if query.data=="promo:input":
                if not subject:
                    await self.panel(query.message,"Сначала привяжите Roblox.",[[button("Привязать Roblox","link","primary")],[back("Магазин","shop")]],edit=True)
                    return
                await self.panel(query.message,"🔑 Введите код ответом на следующее сообщение.",[[InlineKeyboardButton(text="Отмена",callback_data="promo:cancel")]],edit=True)
                await self.ask(query.message,owner,"redeem","Отправьте промокод или ключ активации (например NEWYEAR).")
                return
            if query.data=="promo:remove" and subject:
                self.orders.remove_discount(owner,subject)
                await self.panel(query.message,"Неиспользованный промокод убран. Уже выставленные счета не меняются.",[[button("К проходке","pass")],[back("Магазин","shop")]],edit=True)
                return
            _,percent=self.orders.promo_discount(owner,subject) if subject else (None,0)
            text=("🔑 <b>Промокоды и ключи</b>\n\nЕсть промокод на скидку или ключ бесплатного доступа? "
                  "Нажмите «Ввести код» и отправьте его в ответ на сообщение.\n\n"
                  "Скидки не суммируются. При равной цене приоритет у реферала; покупка по промокоду не засчитывается рефереру. "
                  "Бесплатный ключ не является оплатой.\n\n"+link("Условия",self.terms)+" · "+link("Конфиденциальность",self.privacy))
            rows=[[InlineKeyboardButton(text="Ввести код",callback_data="promo:input",style="primary")]]
            if percent:
                name=self.orders.promo_name(owner,subject) or "скидка"
                text+=f"\n\nАктивный промокод: <b>{escape(name)}</b> · −{percent}%"
                rows.append([InlineKeyboardButton(text="Убрать промокод",callback_data="promo:remove")])
            await self.panel(query.message,text,[*rows,[back("Магазин","shop")]],edit=True)

        @dp.callback_query(F.data.startswith("manage:"))
        async def manage(query):
            owner,message = query.from_user.id,query.message
            if not private(message,owner) or not self.admin(owner):
                await query.answer("Доступ запрещён.",show_alert=True)
                return
            await query.answer()
            action = query.data[7:]
            self.cancel(owner)
            try:
                if action == "home":
                    await self.home(message,owner,edit=True)
                elif action in {"users","sales","system"}:
                    rows=[]
                    if action=="sales" and self.orders:
                        rows.append([InlineKeyboardButton(text="Открыть заказы",callback_data="pay:adminlist:0")])
                    await self.panel(message,self.stats(action),[*rows,[cb("‹ Админ-панель","home")]],edit=True)
                elif action == "news":
                    if getattr(self,"news_ui",None):
                        await self.news_ui.dashboard(message,True)
                        return
                    await self.panel(message,"📢 <b>Рассылки</b>\n\nПроект: добровольная подписка, копирование новых постов из закреплённого канала, остановка и отписка. Пока не подключено.",
                                     [[cb("‹ Админ-панель","home")]],edit=True)
                elif self.orders:
                    if action == "keys":
                        await self.keys(message,edit=True)
                    elif re.fullmatch(r"keys:[0-9]{1,4}",action):
                        await self.keys(message,int(action[5:]),edit=True)
                    elif action == "campaign":
                        await self.ask(message,owner,"campaign","Введите название, скидку (%), срок (дни), лимит использований. Пример: NEWYEAR 50 14 100. 0 для срока или лимита = без ограничения.")
                    elif action.startswith("new:") and action[4:] in KINDS:
                        kind=action[4:]
                        await self.panel(message,"Выберите срок действия одноразового ключа:",[[cb("7 дней",f"gen:{kind}:7"),cb("30 дней",f"gen:{kind}:30")],[cb("90 дней",f"gen:{kind}:90"),cb("♾ Бессрочно",f"gen:{kind}:0","primary")],[cb("Отмена","keys")]],edit=True)
                    elif re.fullmatch(r"gen:(free-ms|free-kk):(0|7|30|90)",action):
                        _,kind,days=action.split(":")
                        await self.generate(message,kind,days=int(days))
                    elif re.fullmatch(r"revoke:[0-9a-f]{24}",action):
                        oid=action[7:]
                        await self.panel(message,"Отозвать код? Новые активации будут запрещены. Уже выданный доступ и оформленные счета не отменяются.",
                                         [[cb("Отозвать","confirm:"+oid,"danger")],[cb("Отмена","keys")]],edit=True)
                    elif re.fullmatch(r"confirm:[0-9a-f]{24}",action):
                        self.orders.revoke_promo(action[8:])
                        await self.keys(message,edit=True)
            except (PromoError,OrderError) as exc:
                await message.answer(str(exc))
            except (StorageError,sqlite3.Error):
                await message.answer("Не удалось прочитать данные или выполнить действие.")
