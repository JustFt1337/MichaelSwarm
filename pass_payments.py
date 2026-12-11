"""Stars checkout and fulfilment UI; production sales are explicitly opt-in."""
import asyncio
import logging
import re
import sqlite3

import aiohttp
from aiogram import F
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, LabeledPrice, Message

from menu import back, button, keyboard, link, show_panel
from pass_orders import CURRENCY, OrderError
from pass_access import access_rows
from referrals import discounted_price, price_description, price_label
from promo_codes import PromoError
from roblox import RobloxError
from storage import StorageError

logger = logging.getLogger(__name__)
OID = re.compile(r"[0-9a-f]{24}")
PREFIX = "ms_pass_"
LABELS = {
    "invoice": "Счёт", "authorized": "Ожидает подтверждения оплаты",
    "paid": "Оплачено", "delivering": "Выдаётся",
    "awaiting_request": "Нужна заявка в группу", "review": "Нужна проверка",
    "granted": "Доступ выдан", "refunding": "Возврат обрабатывается",
    "refund_review": "Проверка возврата", "refunded": "Возвращено",
    "cancelled": "Отменено", "reward_ready": "Награда готова к выдаче",
}
FAILURES = (RobloxError, aiohttp.ClientError, TimeoutError, ValueError, TypeError, AttributeError)


def pb(text, action, style=None):
    return InlineKeyboardButton(text=text, callback_data=f"pay:{action}", style=style)


class PassPayments:
    def __init__(self, store, links, roblox, lock, documents, admin_id, group_id,
                 privacy, terms, *, enabled=False, price=0, access=None, referrals=None, discount=20, promo_enabled=False):
        self.store, self.links, self.roblox, self.lock = store, links, roblox, lock
        self.documents, self.admin_id, self.group_id = documents, str(admin_id), group_id
        self.privacy, self.terms, self.enabled, self.price = privacy, terms, enabled, price
        self.access = access
        self.referrals, self.discount = referrals, discount
        self.promo_enabled = promo_enabled

    def reward_available(self, owner, subject):
        return bool(self.referrals and subject and self.store.reward_available(owner, subject))

    def quote_details(self, owner, subject):
        referrer = self.referrals.attribution(owner, subject) if self.referrals and subject else None
        amount = discounted_price(self.price, self.discount) if referrer else self.price
        percent = self.discount if referrer else 0
        if self.promo_enabled and subject and self.enabled:
            promo_id, promo_percent = self.store.promo_discount(owner, subject)
            if promo_id:
                promo_amount = discounted_price(self.price, promo_percent)
                if promo_amount < amount:
                    return promo_amount, None, promo_id, promo_percent
        return amount, referrer, None, percent

    def quote(self, owner, subject):
        amount, referrer, _, _ = self.quote_details(owner, subject)
        return amount, referrer

    def may_deliver(self, item):
        return self.promo_enabled if item.get("kind") == "activation" else self.enabled

    def admin(self, owner):
        return bool(self.admin_id) and str(owner) == self.admin_id

    def linked(self, owner):
        return self.links.linked_roblox(owner) if self.links else None

    @staticmethod
    def order_id(payload):
        oid = payload[len(PREFIX):] if payload.startswith(PREFIX) else ""
        return oid if OID.fullmatch(oid) else None

    async def display(self, message, text, rows, *, edit=False):
        try:
            await show_panel(message, text, keyboard(*rows), edit=edit)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise

    async def notify(self, bot, target, text, rows, *, html=False):
        if not target:
            return False
        try:
            await bot.send_message(int(target), text, reply_markup=keyboard(*rows),
                                   **({"parse_mode": "HTML"} if html else {}))
            return True
        except TelegramAPIError:
            logger.warning("Payment notification was not delivered.")
            return False

    async def list_orders(self, message, owner, *, admin=False, offset=0, edit=False):
        if admin and not self.admin(owner):
            return
        orders, more = self.store.list(None if admin else owner, offset)
        rows = [[pb(f"#{o['id'][:8]} · {'Ключ' if o.get('kind') == 'activation' else 'Награда' if o.get('kind') == 'reward' else str(o['amount']) + ' ⭐'} · {LABELS[o['state']]}",
                    f"{'adminview' if admin else 'view'}:{o['id']}")] for o in orders]
        navigation = []
        prefix = "adminlist" if admin else "list"
        if offset:
            navigation.append(pb("‹", f"{prefix}:{max(0, offset - 8)}"))
        if more:
            navigation.append(pb("›", f"{prefix}:{offset + 8}"))
        if navigation:
            rows.append(navigation)
        rows.append([InlineKeyboardButton(text="‹ Админ-панель", callback_data="manage:home") if admin else back("Магазин", "shop")])
        title = "🛡 <b>Заказы</b>" if admin else "🧾 <b>Мои покупки</b>"
        await self.display(message, f"{title}\n\nСтраница {offset // 8 + 1}"
                           + ("" if orders else "\n\nПокупок пока нет."), rows, edit=edit)

    async def detail(self, message, owner, oid, *, admin=False, edit=False):
        if admin and not self.admin(owner):
            return
        item = self.store.get(oid, None if admin else owner)
        if not item:
            await self.display(message, "Заказ недоступен.", [[back()]], edit=edit)
            return
        state = item["state"]
        activation = item.get("kind") == "activation"
        reward = item.get("kind") in {"reward", "activation"}
        cost = "Ключ активации · бесплатно" if activation else "Реферальная награда · бесплатно" if reward else f"{item['amount']} ⭐"
        text = (f"🎟 <b>Заказ #{oid[:8]}</b>\n\nПропуск в Michael Swarm\n"
                f"Стоимость: {cost}\nСтатус: {LABELS[state]}\n"
                f"Roblox ID: <code>{item['roblox']}</code>")
        rows = []
        if state == "granted" and not admin:
            text += "\n\n<b>Обязательно вступите в закрытый чат Michael Swarm!</b>"
            rows.extend(access_rows())
        if state == "awaiting_request":
            text += "\n\nОтправьте заявку в группу Roblox, затем повторите выдачу."
            rows.append([InlineKeyboardButton(text="Открыть группу Roblox",
                         url=f"https://www.roblox.com/communities/{self.group_id}")])
        if self.may_deliver(item) and state in {"paid", "awaiting_request", "reward_ready"}:
            rows.append([pb("Выдать доступ" if admin else "Получить доступ",
                            f"{'admindeliver' if admin else 'deliver'}:{oid}", "primary")])
        if admin:
            if not reward and state in {"paid", "awaiting_request"}:
                rows.append([pb("Возврат Stars", f"refund:{oid}", "danger")])
            if state in {"review", "awaiting_request"}:
                text += "\n\nПроверь членство в Roblox вручную. Не повторяй выдачу вслепую."
                rows.append([pb("Доступ подтверждён", f"resolve_granted:{oid}")])
                if state == "review":
                    rows.append([pb("Доступ не выдан", f"resolve_ungranted:{oid}")])
            if state == "authorized":
                text += "\n\nСверь транзакции Telegram: счёт мог быть оплачен с задержкой."
            if state == "refund_review":
                text += "\n\nПроверь фактический возврат в истории транзакций Telegram."
            if not reward and state in {"authorized", "refund_review", "paid", "review", "granted", "awaiting_request"}:
                rows.append([pb("Сверить транзакции Telegram", f"reconcile:{oid}")])
        rows.append([button("Поддержка", "help")])
        rows.append([pb("‹ К заказам", "adminlist:0" if admin else "list:0")])
        await self.display(message, text, rows, edit=edit)

    async def offer(self, message, owner):
        subject = self.linked(owner)
        if not self.enabled or not subject:
            await message.answer("Для покупки нужна привязка Roblox и открытые продажи.",
                                 reply_markup=keyboard([button("Профиль", "profile")], [back()]))
            return
        member = await self.access.membership(owner, subject) if self.access else None
        if member is True:
            await self.display(message, "✅ <b>Пропуск уже есть!</b>\n\nПовторная покупка не требуется. "
                               "<b>Обязательно вступите в закрытый чат!</b>",
                               [*access_rows(), [back("Магазин", "shop")]], edit=True)
            return
        if member is not False:
            await message.answer("Не удалось проверить наличие доступа. Покупка временно недоступна.")
            return
        if self.reward_available(owner, subject):
            await self.display(message, "🎁 <b>Ваша бесплатная проходка уже доступна!</b>", 
                               [[InlineKeyboardButton(text="Получить проходку бесплатно", callback_data="ref:home", style="primary")],
                                [back("Магазин", "shop")]], edit=True)
            return
        amount, referrer, promo_id, percent = self.quote_details(owner, subject)
        price_note = price_description(amount, self.price, percent)
        if promo_id:
            price_note = price_note.replace("По приглашению:", "По промокоду:")
        text = (f"🎟 <b>Пропуск в Michael Swarm</b>\n\n{price_note}\n"
                f"Roblox ID: <code>{subject}</code>\n\n"
                "Сначала отправьте заявку в группу Roblox. Оплата привязана к этому аккаунту. "
                "После предоставления доступа добровольный возврат при изменении решения не предусмотрен. "
                "Обязательные права на возврат сохраняются. Перед оплатой ознакомьтесь с документами.\n\n"
                + link("Условия использования", self.terms) + "\n"
                + link("Политика конфиденциальности", self.privacy))
        await self.display(message, text, [
            [InlineKeyboardButton(text="Открыть группу Roblox", url=f"https://www.roblox.com/communities/{self.group_id}")],
            [pb(f"Принимаю · {price_label(amount, self.price, percent)}", f"confirm:{amount}:{subject}", "primary")],
            *([[InlineKeyboardButton(text="🏷 Промокоды и ключи", callback_data="promo:home")]] if self.promo_enabled else []),
            [back("Магазин", "shop")]], edit=True)

    async def invoice(self, message, owner, price, subject):
        if not self.enabled or subject != self.linked(owner) or price != str(self.quote(owner, subject)[0]):
            await message.answer("Цена или привязка изменилась. Откройте магазин заново.")
            return
        if not await self.documents.available():
            await message.answer("Документы недоступны. Оплата приостановлена.")
            return
        try:
            async with asyncio.timeout(6):
                async with self.lock:
                    member = await self.roblox.is_member(subject)
                    pending = await self.roblox.pending_request(subject) if member is False else None
        except FAILURES:
            await message.answer("Не удалось проверить заявку Roblox. Попробуйте позже.")
            return
        if member is True and subject == self.linked(owner):
            await self.display(message, "✅ <b>Пропуск уже есть!</b>\n\nПовторная покупка не требуется. "
                               "<b>Обязательно вступите в закрытый чат!</b>",
                               [*access_rows(), [back("Магазин", "shop")]])
            return
        if not pending or subject != self.linked(owner):
            await message.answer("Отправьте заявку в группу с привязанного аккаунта. Если уже состоите в группе, не оплачивайте повторно.")
            return
        try:
            amount, referrer, promo_id, percent = self.quote_details(owner, subject)
            if str(amount) != price:
                await message.answer("Цена изменилась. Откройте магазин заново.")
                return
            oid = self.store.create(owner, subject, amount, referrer=referrer, prefer_reward=self.referrals is not None,
                                    promo_id=promo_id, base_price=self.price)
        except (OrderError, PromoError) as exc:
            await message.answer(str(exc), reply_markup=keyboard([pb("Мои покупки", "list:0")]))
            return
        await message.answer_invoice(title="Пропуск Michael Swarm",
                                     description="Разовый доступ для привязанного аккаунта Roblox.",
                                     payload=PREFIX + oid, currency=CURRENCY, provider_token="",
                                     prices=[LabeledPrice(label="Пропуск", amount=amount)],
                                     start_parameter="michaelswarm_pass")

    async def checkout(self, query):
        oid = self.order_id(query.invoice_payload)
        owner = query.from_user.id
        ok = False
        try:
            subject = self.linked(owner)
            if self.enabled and oid and subject:
                # The amount is the immutable invoice price, not today's configured price.
                item = self.store.get(oid, owner)
                if (item and item["roblox"] == subject and item["amount"] == query.total_amount
                        and query.currency == CURRENCY and item["state"] in {"invoice", "authorized"}
                        and item["expires"] > self.store.clock()):
                    try:
                        async with asyncio.timeout(4):
                            async with self.lock:
                                member = await self.roblox.is_member(subject)
                                pending = await self.roblox.pending_request(subject) if member is False else None
                    except FAILURES:
                        pending = None
                    if pending and subject == self.linked(owner):
                        ok = self.store.authorize(oid, owner, subject, query.currency,
                                                  query.total_amount, query.id, prefer_reward=self.referrals is not None)
        except (StorageError, sqlite3.Error):
            logger.warning("Live checkout validation failed.")
        await query.answer(ok=ok, **({} if ok else {"error_message":
                           "Счёт недействителен или заявка недоступна. Откройте магазин заново."}))

    async def deliver(self, bot, oid):
        # The same lock is used by /approve, and the DB transition is atomic.
        async with self.lock:
            existing = self.store.get(oid)
            if not existing or not self.may_deliver(existing):
                return
            item = self.store.begin_delivery(oid)
            if not item:
                return
            try:
                async with asyncio.timeout(30):
                    granted = await self.roblox.approve(item["roblox"])
                    if not granted:
                        granted = await self.roblox.is_member(item["roblox"]) is True
                state = "granted" if granted else "awaiting_request"
            except FAILURES:
                # A POST may have succeeded despite a timeout. No blind retry.
                state = "review"
            updated = self.store.transition(oid, {"delivering"}, state)
            if not updated:
                return
        reward = item.get("kind") in {"reward", "activation"}
        text = ("✅ Оплата подтверждена. Заявка в Roblox принята." if state == "granted" else
                "Оплата подтверждена. Не найдена заявка в группу Roblox; проверьте заявку или обратитесь в поддержку."
                if state == "awaiting_request" else
                "Оплата подтверждена. Выдача требует проверки администратором; повторно не оплачивайте.")
        if state == "granted":
            await self.send_success(bot, item["owner"], reward=reward)
            await self.notify_referrer(bot, item)
        else:
            if reward:
                text = ("Бесплатная проходка зарезервирована. Подайте заявку в группу Roblox и повторите выдачу."
                        if state == "awaiting_request" else "Выдача бесплатной проходки требует проверки администратора.")
            await self.notify(bot, item["owner"], text, [[pb("Открыть заказ", f"view:{oid}")]])
        await self.notify(bot, self.admin_id, f"Заказ #{oid[:8]} · {LABELS[state]}",
                          [[pb("Открыть заказ", f"adminview:{oid}")]])

    async def notify_referrer(self, bot, item):
        target = item.get("referrer")
        if (target and self.referrals and self.referrals.active_pair(*target)
                and item.get("kind", "purchase") == "purchase"):
            count = self.store.referral_progress(*target)
            await self.notify(bot, target[0], f"🎁 Подтверждённые покупки по вашей ссылке: {min(count, 2)}/2.",
                              [[InlineKeyboardButton(text="Реферальная программа", callback_data="ref:home")]])

    async def send_success(self, bot, owner, *, reward=False):
        title = "🎁 <b>Бесплатная проходка получена!</b>" if reward else "✅ <b>Успешная оплата!</b>"
        await self.notify(bot, owner, title + "\n\n"
                          "Проходка в Michael Swarm получена. Теперь вы можете зайти в игру!\n\n"
                          "💬 <b>Обязательно вступите в закрытый чат Michael Swarm!</b>\n"
                          "Отправьте заявку с этого же Telegram-аккаунта. Бот проверит ваш доступ.",
                          access_rows(), html=True)

    async def successful(self, message):
        if not message.from_user:
            return
        payment = message.successful_payment
        owner = message.from_user.id
        oid = self.order_id(payment.invoice_payload)
        result = "invalid"
        try:
            if oid:
                result = self.store.record(oid, owner, payment.currency, payment.total_amount,
                                           payment.telegram_payment_charge_id)
        except (StorageError, sqlite3.Error):
            logger.warning("Live payment could not be recorded.")
        if result == "paid":
            await self.notify(message.bot, self.admin_id, f"Оплачен заказ #{oid[:8]}",
                              [[pb("Открыть заказ", f"adminview:{oid}")]])
            await self.notify(message.bot, owner, "✅ Платёж сохранён. Не оплачивайте повторно.",
                              [[pb("Открыть заказ", f"view:{oid}")]])
            await self.deliver(message.bot, oid)
        elif result == "invalid":
            # Never grant on an unmatched receipt. Telegram transaction history is the
            # authoritative reconciliation source if storage was unavailable.
            await self.notify(message.bot, owner, "Платёж получен, но не удалось сверить заказ. Не оплачивайте повторно. Обратитесь в поддержку /paysupport.", [[button("Поддержка", "help")]])
            await self.notify(message.bot, self.admin_id,
                              "Несопоставленный платёж Stars. Сверь историю транзакций Telegram; доступ не выдан.",
                              [[pb("Заказы", "adminlist:0")]])

    async def refund(self, bot, oid):
        async with self.lock:
            item = self.store.transition(oid, {"paid", "awaiting_request"}, "refunding")
            if not item:
                return
            try:
                async with asyncio.timeout(15):
                    ok = await bot.refund_star_payment(user_id=int(item["owner"]),
                                                       telegram_payment_charge_id=item["charge"])
                state = "refunded" if ok else "refund_review"
            except (TelegramAPIError, TimeoutError):
                state = "refund_review"
            self.store.transition(oid, {"refunding"}, state)
        await self.notify(bot, item["owner"], f"Заказ #{oid[:8]} · {LABELS[state]}",
                          [[pb("Открыть заказ", f"view:{oid}")]])

    async def reconcile(self, message, item):
        """Bounded reconciliation; a missing result is NOT proof of no payment."""
        oid = item["id"]
        paid, refunds = [], []
        try:
            async with asyncio.timeout(20):
                for offset in range(0, 500, 100):
                    result = await message.bot.get_star_transactions(offset=offset, limit=100)
                    for tx in result.transactions:
                        if getattr(tx, "nanostar_amount", 0) not in (0, None):
                            continue
                        for partner, collection in ((tx.source, paid), (tx.receiver, refunds)):
                            if (getattr(partner, "type", None) == "user"
                                    and getattr(partner, "transaction_type", None) == "invoice_payment"
                                    and str(partner.user.id) == item["owner"]
                                    and abs(tx.amount) == item["amount"]
                                    and (getattr(partner, "invoice_payload", None) == PREFIX + oid
                                         or (item["charge"] and tx.id == item["charge"]))):
                                collection.append(tx.id)
                    if len(result.transactions) < 100:
                        break
        except (TelegramAPIError, TimeoutError):
            await message.answer("Сверка недоступна. Не повторяй оплату или возврат вслепую.")
            return
        charge = item["charge"] or (paid[0] if len(set(paid)) == 1 else None)
        if charge and charge in refunds:
            async with self.lock:
                self.store.record_refund(oid, item["owner"], CURRENCY, item["amount"], charge)
            await message.answer("Возврат найден. Проверь доступ Roblox вручную.")
        elif charge and charge in paid and item["state"] == "authorized":
            # Never fulfil automatically from a history scan. Admin can open the
            # confirmed order and choose delivery after review.
            async with self.lock:
                result = self.store.record(oid, item["owner"], CURRENCY, item["amount"], charge)
            await message.answer("Платёж найден и сохранён. Проверь заказ перед выдачей."
                                 if result == "paid" else "Проверь текущее состояние заказа.")
        elif charge and charge in paid:
            await message.answer("Платёж найден; подтверждённый возврат в просмотренных транзакциях не обнаружен.")
        else:
            await message.answer("В просмотренных транзакциях нет однозначного совпадения. "
                                 "Это не доказательство отсутствия оплаты; проверь историю вручную.")
        await self.detail(message, message.chat.id, oid, admin=True)

    async def refunded(self, message):
        payment = message.refunded_payment
        oid = self.order_id(payment.invoice_payload)
        if not oid:
            return
        try:
            async with self.lock:
                previous = self.store.record_refund(oid, message.chat.id, payment.currency,
                                                    payment.total_amount, payment.telegram_payment_charge_id)
        except (StorageError, sqlite3.Error):
            logger.warning("Refund event could not be reconciled.")
            previous = None
        if previous:
            await self.notify(message.bot, self.admin_id,
                              f"Возврат по заказу #{oid[:8]}. Проверь доступ Roblox вручную.",
                              [[pb("Открыть заказ", f"adminview:{oid}")]])

    def register(self, dp):
        @dp.message(Command("orders"))
        async def admin_orders(message):
            if message.from_user and self.admin(message.from_user.id):
                await self.list_orders(message, message.from_user.id, admin=True)

        @dp.callback_query(F.data.startswith("pay:"))
        async def actions(query):
            message, owner = query.message, query.from_user.id
            if (not isinstance(message, Message) or message.chat.type != ChatType.PRIVATE
                    or message.chat.id != owner):
                await query.answer()
                return
            parts = query.data.split(":")
            action = parts[1] if len(parts) > 1 else ""
            admin = action in {"adminlist", "adminview", "admindeliver", "refund",
                               "confirm_refund", "resolve_granted", "resolve_ungranted", "reconcile"}
            if admin and not self.admin(owner):
                await query.answer("Доступ запрещён.", show_alert=True)
                return
            await query.answer()
            try:
                if action == "buy" and len(parts) == 2:
                    await self.offer(message, owner)
                elif action == "confirm" and len(parts) == 4:
                    await self.invoice(message, owner, parts[2], parts[3])
                elif action in {"list", "adminlist"} and len(parts) == 3:
                    if parts[2].isdigit() and len(parts[2]) <= 6:
                        await self.list_orders(message, owner, admin=admin, offset=int(parts[2]), edit=True)
                elif len(parts) == 3 and OID.fullmatch(parts[2]):
                    oid = parts[2]
                    item = self.store.get(oid, None if admin else owner)
                    if not item:
                        return
                    if action in {"view", "adminview"}:
                        await self.detail(message, owner, oid, admin=admin, edit=True)
                    elif action in {"deliver", "admindeliver"}:
                        await self.deliver(message.bot, oid)
                        await self.detail(message, owner, oid, admin=admin, edit=True)
                    elif action == "refund" and item.get("kind", "purchase") == "purchase" and item["state"] in {"paid", "awaiting_request"}:
                        await self.display(message, "Возврат всей суммы Stars. Сначала вручную проверь, что доступ не выдан "
                                           "или отозван. Возврат необратим.",
                                           [[pb("Подтверждаю возврат", f"confirm_refund:{oid}", "danger")],
                                            [pb("Отмена", f"adminview:{oid}")]], edit=True)
                    elif action == "reconcile" and item.get("kind", "purchase") == "purchase":
                        await self.reconcile(message, item)
                    elif action == "confirm_refund" and item.get("kind", "purchase") == "purchase":
                        await self.refund(message.bot, oid)
                        await self.detail(message, owner, oid, admin=True, edit=True)
                    elif action in {"resolve_granted", "resolve_ungranted"}:
                        state = "granted" if action == "resolve_granted" else "awaiting_request"
                        expected = {"review", "awaiting_request"} if state == "granted" else {"review"}
                        updated = self.store.transition(oid, expected, state)
                        if updated and state == "granted":
                            await self.send_success(message.bot, updated["owner"], reward=updated.get("kind") in {"reward", "activation"})
                            await self.notify_referrer(message.bot, updated)
                        await self.detail(message, owner, oid, admin=True, edit=True)
            except (StorageError, sqlite3.Error):
                await message.answer("Не удалось обработать заказ. Не оплачивайте повторно; обратитесь в поддержку.")
