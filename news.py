"""Opt-in news delivery; no retry after ambiguous sends."""
import asyncio
import time
import sqlite3
from storage import EncryptedDB, StorageError
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter, TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

SCHEMA = """CREATE TABLE records (id BLOB PRIMARY KEY, kind TEXT NOT NULL,
 expires REAL NOT NULL, data BLOB NOT NULL)"""

class NewsStore(EncryptedDB):
    def __init__(self,path,*,key,clock=time.time):
        super().__init__(path,key,"news_v1","news",SCHEMA)
        self.clock=clock
        with self.connect(write=True) as db:
            db.execute("CREATE INDEX IF NOT EXISTS news_kind ON records(kind,expires)")
            for row in db.execute("SELECT * FROM records WHERE kind='sending'").fetchall():
                item=self.read(row)
                self.put(db,row[0],"unknown",item,self.clock()+30*86400)

    def read(self,row):
        oid,kind,expires,blob=row
        return self.crypto.open(blob,oid+kind.encode()+repr(float(expires)).encode())

    def put(self,db,oid,kind,item,expires):
        expires=float(expires)
        blob=self.crypto.seal(item,oid+kind.encode()+repr(expires).encode())
        db.execute("INSERT OR REPLACE INTO records VALUES (?,?,?,?)",(oid,kind,expires,blob))

    def subid(self,owner):
        return self.crypto.index("subscriber",owner)

    def subscribed(self,owner):
        with self.connect() as db:
            return bool(db.execute("SELECT 1 FROM records WHERE id=? AND kind='sub'",(self.subid(owner),)).fetchone())

    def subscribe(self,owner):
        with self.connect(write=True) as db:
            oid=self.subid(owner)
            if db.execute("SELECT 1 FROM records WHERE id=?",(oid,)).fetchone():
                return True
            if db.execute("SELECT COUNT(*) FROM records WHERE kind='sub'").fetchone()[0]>=5000:
                return False
            self.put(db,oid,"sub",{"owner":str(owner),"since":self.clock(),"notice":1},0)
            return True

    def unsubscribe(self,owner):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE id=?",(self.subid(owner),))
            for row in db.execute("SELECT * FROM records WHERE kind IN ('queued','sending','sent','failed','unknown')").fetchall():
                if self.read(row)["owner"]==str(owner):
                    db.execute("DELETE FROM records WHERE id=?",(row[0],))

    def paused(self):
        with self.connect() as db:
            return bool(db.execute("SELECT 1 FROM records WHERE kind='pause'").fetchone())

    def pause(self,value):
        with self.connect(write=True) as db:
            oid=self.crypto.index("control","pause")
            if value:
                self.put(db,oid,"pause",{},0)
            else:
                db.execute("DELETE FROM records WHERE id=?",(oid,))

    def enqueue(self,channel,mid,posted):
        now=self.clock()
        if posted<now-86400 or posted>now+300:
            return False
        oid=self.crypto.index("post",f"{channel}:{mid}")
        with self.connect(write=True) as db:
            if db.execute("SELECT 1 FROM records WHERE id=?",(oid,)).fetchone():
                return False
            if db.execute("SELECT 1 FROM records WHERE kind='pause'").fetchone():
                return False
            subs=db.execute("SELECT * FROM records WHERE kind='sub'").fetchall()
            pending=db.execute("SELECT COUNT(*) FROM records WHERE kind IN ('queued','sending')").fetchone()[0]
            total=db.execute("SELECT COUNT(*) FROM records").fetchone()[0]
            if pending+len(subs)>20000 or total+len(subs)>100000:
                return False
            self.put(db,oid,"post",{"channel":channel,"mid":mid},now+30*86400)
            for row in subs:
                sub=self.read(row)
                if sub["since"]>posted:
                    continue
                target=self.crypto.index("delivery",f"{channel}:{mid}:{sub['owner']}")
                self.put(db,target,"queued",{"owner":sub["owner"],"channel":channel,"mid":mid,"deadline":posted+86400},posted+86400)
            return True

    def claim(self,channel):
        with self.connect(write=True) as db:
            if db.execute("SELECT 1 FROM records WHERE kind='pause'").fetchone():
                return None
            for row in db.execute("SELECT * FROM records WHERE kind='queued' AND expires>? ORDER BY rowid",(self.clock(),)):
                item=self.read(row)
                if item["channel"]!=channel:
                    continue
                if not db.execute("SELECT 1 FROM records WHERE id=? AND kind='sub'",(self.subid(item["owner"]),)).fetchone():
                    db.execute("DELETE FROM records WHERE id=?",(row[0],))
                    continue
                self.put(db,row[0],"sending",item,row[2])
                return row[0],item
            return None

    def finish(self,oid,state):
        with self.connect(write=True) as db:
            row=db.execute("SELECT * FROM records WHERE id=? AND kind='sending'",(oid,)).fetchone()
            if row:
                item=self.read(row)
                self.put(db,oid,state,item,item["deadline"] if state=="queued" else self.clock()+30*86400)

    def prune(self):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE expires>0 AND expires<=?",(self.clock(),))

    def stats(self):
        with self.connect() as db:
            return dict(db.execute("SELECT kind,COUNT(*) FROM records GROUP BY kind"))

async def dispatch(store,bot,channel,handle):
    while True:
        try:
            claimed=store.claim(channel)
            if not claimed:
                await asyncio.sleep(1)
                continue
            oid,item=claimed
            if store.paused() or not store.subscribed(item["owner"]):
                store.finish(oid,"queued")
                continue
            rows=[]
            if handle:
                rows.append([InlineKeyboardButton(text="Оригинал поста",url=f"https://t.me/{handle}/{item['mid']}")])
            rows.append([InlineKeyboardButton(text="Отписаться от новостей",callback_data="news:off")])
            try:
                await bot.copy_message(chat_id=int(item["owner"]),from_chat_id=channel,
                    message_id=item["mid"],reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
            except TelegramRetryAfter as exc:
                store.finish(oid,"queued")
                await asyncio.sleep(max(1,exc.retry_after))
            except TelegramForbiddenError:
                store.unsubscribe(item["owner"])
            except TelegramBadRequest:
                store.finish(oid,"failed")
            except (TelegramAPIError, TimeoutError, OSError):
                store.finish(oid,"unknown")
            else:
                store.finish(oid,"sent")
            await asyncio.sleep(0.1)
        except (StorageError,sqlite3.Error):
            await asyncio.sleep(5)
