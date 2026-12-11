"""News UI and channel source verification."""
from aiogram import F
from aiogram.filters import Command
from aiogram.enums import ChatType
from aiogram.types import Message, InlineKeyboardButton
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from menu import keyboard, back, show_panel
from html import escape

class NewsUI:
    def __init__(self,store,admin,source,documents,privacy,enabled):
        self.store,self.admin,self.source=store,str(admin),source
        self.documents,self.privacy,self.enabled=documents,privacy,enabled
        self.channel=None
        self.handle=None

    async def configure(self,bot,bot_id):
        if not self.enabled:
            return "Рассылки выключены."
        try:
            chat=await bot.get_chat(self.source)
            member=await bot.get_chat_member(chat.id,bot_id)
            if chat.type==ChatType.CHANNEL and chat.username and member.status in {"administrator","creator"}:
                if isinstance(self.source,int) and chat.id!=self.source:
                    return "Рассылки: неверный ID."
                if isinstance(self.source,str) and chat.username.casefold()!=self.source.lstrip("@").casefold():
                    return "Рассылки: неверный username."
                self.channel,self.handle=chat.id,chat.username
                return f"Рассылки: канал подтверждён. NEWS_CHANNEL_ID={chat.id}"
        except TelegramAPIError:
            pass
        return "Рассылки: источник не подтверждён; отправка отключена."

    async def panel(self,message,text,rows,edit=False):
        try:
            await show_panel(message,text,keyboard(*rows),edit=edit)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise

    async def user(self,message,owner,edit=False):
        on=self.store.subscribed(owner)
        text=("📢 <b>Рассылки</b>\n\n"
              "Новые публичные посты Michael Swarm будут приходить в этот личный чат. "
              "Частота зависит от публикаций. Подписка добровольная; отписаться можно в любой момент.\n\n"
              f"Статус: <b>{'подписаны' if on else 'не подписаны'}</b>\n"
              f'<a href="{escape(self.privacy,quote=True)}">Политика конфиденциальности</a>')
        rows=[]
        if on:
            rows.append([InlineKeyboardButton(text="Отписаться",callback_data="news:off")])
        elif self.channel is not None:
            rows.append([InlineKeyboardButton(text="Подписаться",callback_data="news:on",style="primary")])
        else:
            text+="\n\nПодписка временно недоступна."
        await self.panel(message,text,[*rows,[back("Настройки","settings")]],edit)

    async def dashboard(self,message,edit=False):
        counts=self.store.stats()
        mode="Пауза" if self.store.paused() else "AUTO" if self.channel is not None else "Отключено"
        text=(f"📢 <b>Рассылки</b>\n\nРежим: <b>{mode}</b>\n"
              f"Источник: {'@'+self.handle if self.handle else 'не подтверждён'}\n"
              f"Подписчики: <b>{counts.get('sub',0)}</b>\n\n"
              f"<b>Доставка · последние 30 дней</b>\nВ очереди: {counts.get('queued',0)}\n"
              f"Отправлено: {counts.get('sent',0)}\nОшибки: {counts.get('failed',0)}\nНе подтверждено: {counts.get('unknown',0)}\n\n"
              "Пауза останавливает очередь и приём новых постов.")
        rows=[[InlineKeyboardButton(text="Возобновить AUTO" if self.store.paused() else "Приостановить",callback_data="news:resume" if self.store.paused() else "news:pause")],
              [InlineKeyboardButton(text="Обновить",callback_data="news:admin")],
              [InlineKeyboardButton(text="‹ Админ-панель",callback_data="manage:home")]]
        await self.panel(message,text,rows,edit)

    def register(self,dp):
        @dp.channel_post()
        async def post(message):
            if (self.channel is None or message.chat.id!=self.channel or
                message.has_protected_content or message.media_group_id or
                not (message.text or message.photo or message.video or message.document or message.animation or message.audio)):
                return
            self.store.enqueue(self.channel,message.message_id,message.date.timestamp())

        @dp.message(Command("unsubscribe"))
        async def unsubscribe(message):
            if message.from_user and message.chat.id==message.from_user.id:
                self.store.unsubscribe(message.from_user.id)
                await message.answer("Вы отписались от новостей.")

        @dp.callback_query(F.data.startswith("news:"))
        async def action(query):
            owner=query.from_user.id
            message=query.message
            if not isinstance(message,Message) or message.chat.type!=ChatType.PRIVATE or message.chat.id!=owner:
                await query.answer()
                return
            action=query.data[5:]
            if action in {"admin","pause","resume"}:
                if str(owner)!=self.admin:
                    await query.answer("Нет доступа",show_alert=True)
                    return
                await query.answer()
                if action!="admin":
                    self.store.pause(action=="pause")
                await self.dashboard(message,True)
                return
            await query.answer()
            if action=="off":
                self.store.unsubscribe(owner)
            elif action=="on":
                if self.channel is None or not await self.documents.available():
                    await message.answer("Подписка временно недоступна.")
                    return
                if not self.store.subscribe(owner):
                    await message.answer("Лимит подписчиков достигнут.")
                    return
            elif action!="home":
                return
            await self.user(message,owner,True)
