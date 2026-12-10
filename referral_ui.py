"""Referral UI: invite attribution before an invoice and a single free pass reward."""
import asyncio
import re
import sqlite3
import time
from html import escape
from urllib.parse import quote

from aiogram import F
from aiogram.enums import ChatType
from aiogram.types import InlineKeyboardButton, Message

from menu import back, button, keyboard, link, show_panel
from pass_access import access_rows
from pass_orders import OrderError
from pass_payments import FAILURES
from referrals import ReferralError, discounted_price, price_description
from storage import StorageError

CODE = re.compile(r"[0-9a-f]{24}")


def rb(text, action, style=None):
    return InlineKeyboardButton(text=text, callback_data=f"ref:{action}", style=style)


class ReferralUI:
    def __init__(self, store, orders, links, access, payments, documents, privacy, terms, percent):
        self.store, self.orders, self.links = store, orders, links
        self.access, self.payments, self.documents = access, payments, documents
        self.privacy, self.terms, self.percent = privacy, terms, percent
        self.pending = {}
        self.username = None

    def prune(self):
        now = time.monotonic()
        for owner, (_, expiry) in list(self.pending.items()):
            if expiry <= now:
                self.pending.pop(owner, None)

    def cancel(self, owner):
        self.pending.pop(owner, None)

    async def panel(self, message, text, rows, *, edit=False):
        await self.payments.display(message, text, rows, edit=edit)

    async def home(self, message, owner, *, edit=False):
        subject = self.links.linked_roblox(owner)
        title = "🎁 <b>Пригласи друзей</b>"
        if not subject:
            await self.panel(message, title + "\n\nПривяжите Roblox, чтобы получить персональную ссылку.",
                             [[button("Привязать Roblox", "link", "primary")], [back("Профиль", "profile")]], edit=edit)
            return
        member = await self.access.membership(owner, subject)
        if member is True:
            await self.panel(message, title + "\n\n✅ У вас уже есть проходка. Награда предназначена для игроков без доступа.",
                             [*access_rows(), [back("Профиль", "profile")]], edit=edit)
            return
        if member is not False:
            await self.panel(message, title + "\n\nНе удалось проверить доступ. Попробуйте позже.",
                             [[rb("Проверить снова", "home")], [back("Профиль", "profile")]], edit=edit)
            return
        count = self.orders.referral_progress(owner, subject)
        reward_ready = self.orders.reward_available(owner, subject)
        prior = self.orders.has_prior(owner, subject)
        if prior and not reward_ready:
            await self.panel(message, title + f"\n\nПодтверждённые покупки друзей: {min(count, 2)}/2.\n"
                             "У вас уже есть заказ. Проверьте его в «Мои покупки»; повторная награда недоступна.",
                             [[button("Мои покупки", "purchases")], [back("Профиль", "profile")]], edit=edit)
            return
        if not self.username:
            await message.answer("Реферальные ссылки пока недоступны.")
            return
        code = self.store.code(owner, subject)
        url = f"https://t.me/{self.username}?start=ref_{code}"
        price = discounted_price(self.payments.price, self.percent)
        text = (f"{title}\n\nПригласите двух друзей, которые купят проходку по вашей ссылке, "
                "и получите свою проходку бесплатно!\n\n"
                f"{price_description(price, self.payments.price, self.percent)}.\n"
                f"Подтверждённые покупки: <b>{min(count, 2)}/2</b>\n\n"
                f"Ваша ссылка:\n<code>{escape(url)}</code>\n\n"
                "Учитываются только две разные подтверждённые покупки с выданным доступом. "
                "Тестовые платежи, бесплатные проходки и возвраты не засчитываются.")
        rows = [[InlineKeyboardButton(text="Поделиться ссылкой", url="https://t.me/share/url?url=" + quote(url, safe=""))]]
        if reward_ready:
            rows.insert(0, [rb("Получить проходку бесплатно", "claim", "primary")])
        rows.extend([[rb("Обновить прогресс", "home")], [back("Профиль", "profile")]])
        await self.panel(message, text, rows, edit=edit)

    async def invitation(self, message, owner, code):
        if not CODE.fullmatch(code):
            await message.answer("Недействительная реферальная ссылка.")
            return
        inviter = self.store.lookup(code)
        if not inviter or inviter["owner"] == str(owner):
            await message.answer("Приглашение недействительно или принадлежит вам.")
            return
        price = discounted_price(self.payments.price, self.percent)
        text = (f"🎁 <b>Вас пригласили в Michael Swarm!</b>\n\n"
                f"{price_description(price, self.payments.price, self.percent)}.\n\n"
                "Чтобы закрепить приглашение, подтвердите его и привяжите свой Roblox. "
                "Ваша покупка с выданным доступом засчитается пригласившему; "
                "он увидит только общий прогресс, а не ваш аккаунт или платёжные данные.\n\n"
                + link("Условия использования", self.terms) + "\n" + link("Политика конфиденциальности", self.privacy))
        await self.panel(message, text, [[rb("Принять приглашение", f"accept:{code}", "primary")], [back()]])

    async def apply(self, message, owner, subject, code):
        if not await self.documents.available():
            await message.answer("Документы недоступны. Приглашение пока не закреплено.")
            return False
        member = await self.access.membership(owner, subject)
        if member is not False or self.links.linked_roblox(owner) != subject:
            await message.answer("Приглашение доступно только после подтверждения Roblox-аккаунта без проходки.")
            return False
        inviter = self.store.lookup(code)
        if not inviter or self.links.linked_roblox(int(inviter["owner"])) != inviter["subject"]:
            await message.answer("Приглашение больше недействительно.")
            return False
        if self.orders.has_prior(owner, subject):
            await message.answer("Приглашение нужно принять до оформления первого заказа.")
            return False
        self.store.accept(owner, subject, code)
        self.cancel(owner)
        await message.answer("✅ Приглашение закреплено! Скидка применится к цене проходки автоматически.",
                             reply_markup=keyboard([button("Открыть магазин", "shop", "primary")]))
        return True

    async def after_link(self, message, owner):
        self.prune()
        pending = self.pending.get(owner)
        subject = self.links.linked_roblox(owner)
        if pending and subject:
            try:
                await self.apply(message, owner, subject, pending[0])
            except (ReferralError, StorageError, sqlite3.Error):
                self.cancel(owner)
                await message.answer("Не удалось закрепить приглашение. Откройте ссылку снова.")

    async def accept(self, message, owner, code):
        inviter = self.store.lookup(code)
        if not inviter or inviter["owner"] == str(owner):
            raise ReferralError("Недействительное приглашение.")
        subject = self.links.linked_roblox(owner)
        if subject:
            await self.apply(message, owner, subject, code)
            return
        self.prune()
        if owner in self.pending and self.pending[owner][0] != code:
            raise ReferralError("Сначала завершите принятие первого приглашения.")
        if len(self.pending) >= 1000 and owner not in self.pending:
            raise ReferralError("Сейчас слишком много запросов. Попробуйте позже.")
        self.pending[owner] = (code, time.monotonic() + 600)
        await self.panel(message, "Привяжите Roblox в течение 10 минут, чтобы закрепить приглашение. "
                         "Если время истечёт, откройте ссылку снова.",
                         [[button("Привязать Roblox", "link", "primary")], [back()]], edit=True)

    async def claim(self, message, owner):
        subject = self.links.linked_roblox(owner)
        if not subject or not self.payments.enabled:
            return
        if not await self.documents.available():
            await message.answer("Документы недоступны. Получение награды приостановлено.")
            return
        try:
            async with asyncio.timeout(6):
                async with self.payments.lock:
                    member = await self.payments.roblox.is_member(subject)
                    pending = await self.payments.roblox.pending_request(subject) if member is False else None
                    if member is not False or not pending or self.links.linked_roblox(owner) != subject:
                        oid = None
                    else:
                        oid = self.orders.create_reward(owner, subject)
        except FAILURES:
            await message.answer("Не удалось проверить заявку Roblox. Попробуйте позже.")
            return
        if not oid:
            await message.answer("Для получения награды подайте заявку в группу Roblox с привязанного аккаунта без проходки.",
                                 reply_markup=keyboard([InlineKeyboardButton(text="Открыть группу Roblox",
                                      url=f"https://www.roblox.com/communities/{self.payments.group_id}")]))
            return
        await self.payments.deliver(message.bot, oid)

    def register(self, dp):
        @dp.callback_query(F.data.startswith("ref:"))
        async def actions(query):
            message, owner = query.message, query.from_user.id
            if (not isinstance(message, Message) or message.chat.type != ChatType.PRIVATE
                    or message.chat.id != owner):
                await query.answer()
                return
            await query.answer()
            action = query.data[4:]
            try:
                if action == "home":
                    await self.home(message, owner, edit=True)
                elif action.startswith("accept:") and CODE.fullmatch(action[7:]):
                    await self.accept(message, owner, action[7:])
                elif action == "claim":
                    await self.claim(message, owner)
            except (ReferralError, OrderError) as exc:
                await message.answer(str(exc))
            except (StorageError, sqlite3.Error):
                await message.answer("Не удалось обработать приглашение. Обратитесь в поддержку.")
