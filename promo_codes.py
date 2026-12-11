"""One-time activation keys and shared campaigns, atomic with pass orders."""
import re
import secrets
from storage import StorageError
from referrals import discounted_price

FREE_RE = re.compile(r"(FREE-MS|FREE-KK)-[0-9A-F]{24}")
PUBLIC_RE = re.compile(r"[A-Z0-9][A-Z0-9_-]{2,31}")
CODE_RE = re.compile(r"(?:(?:FREE-MS|FREE-KK)-[0-9A-F]{24}|[A-Z0-9][A-Z0-9_-]{2,31})")
KINDS = {"free-ms": "FREE-MS", "free-kk": "FREE-KK"}


class PromoError(Exception):
    pass


class PromoMixin:
    def init_promos(self, db):
        db.execute("CREATE TABLE IF NOT EXISTS promo_codes ("
                   "id TEXT PRIMARY KEY, digest BLOB UNIQUE NOT NULL, pair BLOB, data BLOB NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS promo_pair ON promo_codes(pair)")
        if "campaign" not in {row[1] for row in db.execute("PRAGMA table_info(promo_codes)")}:
            db.execute("ALTER TABLE promo_codes ADD COLUMN campaign TEXT")
        db.execute("CREATE INDEX IF NOT EXISTS promo_campaign ON promo_codes(campaign)")

    def verify(self, db, legacy_table):
        # Backwards-compatible with orders created before promo support.
        if "promo_codes" not in self.tables(db):
            return super().verify(db, legacy_table)
        if self.tables(db) != {"storage_key", "records", "promo_codes"}:
            raise StorageError("Неизвестная схема заказов.")
        rows = db.execute("SELECT canary FROM storage_key LIMIT 2").fetchall()
        if len(rows) != 1 or self.crypto.open(rows[0][0], b"key-check") != "v1":
            raise StorageError("Не удалось проверить хранилище.")

    def _promo_pair(self, owner, subject):
        return self.crypto.index("promo_pair", f"{owner}:{subject}")

    def _promo_read(self, row):
        oid, digest, pair, blob, campaign = row
        item = self.crypto.open(blob, b"promo:" + oid.encode() + digest + (pair or b"\0"*32))
        expected = self._promo_pair(item["owner"], item["subject"]) if item["owner"] else None
        if item["id"] != oid or expected != pair or item.get("campaign") != campaign:
            raise StorageError("Нарушена целостность ключа.")
        return item

    def _promo_save(self, db, item, digest, *, new=False):
        oid = item["id"]
        pair = self._promo_pair(item["owner"], item["subject"]) if item["owner"] else None
        blob = self.crypto.seal(item, b"promo:" + oid.encode() + digest + (pair or b"\0"*32))
        if new:
            db.execute("INSERT INTO promo_codes (id,digest,pair,data,campaign) VALUES (?,?,?,?,?)", (oid,digest,pair,blob,item.get("campaign")))
        else:
            db.execute("UPDATE promo_codes SET pair=?,data=? WHERE id=?", (pair,blob,oid))

    def _promo_row(self, db, oid):
        return db.execute("SELECT * FROM promo_codes WHERE id=?", (oid,)).fetchone()

    def generate_promo(self, kind, *, percent=0, days=30):
        if kind not in KINDS or not isinstance(days,int) or not 0 <= days <= 365 or percent:
            raise PromoError("Срок: 0 (бессрочно) или 1–365 дней. Только бесплатные ключи.")
        code = KINDS[kind] + "-" + secrets.token_hex(12).upper()
        oid = secrets.token_hex(12)
        with self.connect(write=True) as db:
            if db.execute("SELECT COUNT(*) FROM promo_codes").fetchone()[0] >= 5000:
                raise PromoError("Лимит ключей. Обратитесь к обслуживанию хранилища.")
            self._promo_save(db, {"id":oid,"kind":kind,"percent":percent,"created":self.clock(),
                                 "expires":self.clock()+days*86400 if days else None,"owner":None,"subject":None,
                                 "order":None,"revoked":False},
                             self.crypto.index("promo_code",code),new=True)
        return oid, code

    def _active(self,item):
        return not item["revoked"] and (item["expires"] is None or item["expires"] > self.clock())

    def _reserved(self,db,item):
        order = self._get(db,item["order"]) if item["order"] else None
        return bool(order and order["state"] != "cancelled" and not
                    (order["state"] == "invoice" and order["expires"] <= self.clock()))

    def _campaign_usage(self,db,cid):
        reserved=paid=0
        for row in db.execute("SELECT * FROM promo_codes WHERE campaign=?", (cid,)):
            item=self._promo_read(row)
            if self._reserved(db,item):
                reserved+=1
                order=self._get(db,item["order"])
                paid+=int(bool(order["charge"]))
        return reserved,paid

    def _campaign_open(self,db,item):
        if not self._active(item):
            return False
        return item["limit"] == 0 or self._campaign_usage(db,item["id"])[0] < item["limit"]

    def create_campaign(self,name,percent,days=30,limit=0):
        name=name.strip().upper()
        if (not PUBLIC_RE.fullmatch(name) or name.startswith(("FREE-","SALE-")) or
                not isinstance(percent,int) or not 1 <= percent <= 90 or
                not isinstance(days,int) or not 0 <= days <= 365 or
                not isinstance(limit,int) or not 0 <= limit <= 5000):
            raise PromoError("Код 3–32 символа A–Z/0–9/_/-. Скидка 1–90%, срок 0–365, лимит 0–5000.")
        with self.connect(write=True) as db:
            digest=self.crypto.index("promo_code",name)
            if db.execute("SELECT 1 FROM promo_codes WHERE digest=?",(digest,)).fetchone():
                raise PromoError("Промокод с таким названием уже существует.")
            if db.execute("SELECT COUNT(*) FROM promo_codes").fetchone()[0]>=5000:
                raise PromoError("Лимит записей промокодов.")
            oid=secrets.token_hex(12)
            self._promo_save(db,{"id":oid,"kind":"campaign-ms","name":name,"percent":percent,
                                 "created":self.clock(),"expires":self.clock()+days*86400 if days else None,
                                 "limit":limit,"owner":None,"subject":None,"order":None,"revoked":False},digest,new=True)
            return oid

    def _promo_usable(self, db, item):
        if not self._active(item):
            return False
        if item["kind"] == "campaign-ms":
            return self._campaign_open(db,item)
        if item.get("campaign"):
            parent=self._promo_row(db,item["campaign"])
            if not parent or not self._campaign_open(db,self._promo_read(parent)):
                return False
        if item["order"]:
            order = self._get(db,item["order"])
            if order and not (order["state"] == "cancelled" or
                              (order["state"] == "invoice" and order["expires"] <= self.clock())):
                return False
            # A free key is never reusable even if its reserved order disappears.
            if item["kind"] != "sale-ms":
                return False
        return True

    def promo_list(self, offset=0):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM promo_codes WHERE campaign IS NULL ORDER BY rowid DESC LIMIT 9 OFFSET ?",
                              (max(0,min(offset,5000)),)).fetchall()
            items=[]
            for row in rows[:8]:
                item=self._promo_read(row)
                item["usable"]=self._promo_usable(db,item)
                if item["kind"]=="campaign-ms":
                    item["reserved"],item["paid"]=self._campaign_usage(db,item["id"])
                items.append(item)
            return items,len(rows)>8

    def revoke_promo(self, oid):
        with self.connect(write=True) as db:
            row = self._promo_row(db,oid)
            if not row:
                return False
            item = self._promo_read(row)
            item["revoked"] = True
            self._promo_save(db,item,row[1])
            return True

    def _discount_row(self, db, owner, subject):
        candidates=[]
        for row in db.execute("SELECT * FROM promo_codes WHERE pair=?",
                              (self._promo_pair(owner,subject),)):
            item = self._promo_read(row)
            if (item["kind"] == "sale-ms" and item["owner"] == str(owner)
                    and item["subject"] == str(subject) and self._promo_usable(db,item)):
                candidates.append((row,item))
        return min(candidates,key=lambda entry:(-entry[1]["percent"],entry[1]["id"])) if candidates else (None,None)

    def promo_discount(self, owner, subject):
        with self.connect() as db:
            _,item = self._discount_row(db,owner,subject)
            return (item["id"],item["percent"]) if item else (None,0)

    def promo_name(self,owner,subject):
        with self.connect() as db:
            _,item=self._discount_row(db,owner,subject)
            parent=self._promo_row(db,item["campaign"]) if item and item.get("campaign") else None
            return self._promo_read(parent)["name"] if parent else None

    def promo_kind(self, code):
        if not CODE_RE.fullmatch(code):
            return None
        with self.connect() as db:
            row = db.execute("SELECT * FROM promo_codes WHERE digest=?",
                             (self.crypto.index("promo_code",code),)).fetchone()
            if row:
                item = self._promo_read(row)
                return ("sale-ms" if item["kind"] == "campaign-ms" else item["kind"]) if self._promo_usable(db,item) else None
        return None

    def redeem_promo(self, owner, subject, code, *, allow_discount=False):
        if not CODE_RE.fullmatch(code):
            raise PromoError("Ключ недействителен или недоступен.")
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM promo_codes WHERE digest=?",
                             (self.crypto.index("promo_code",code),)).fetchone()
            if not row:
                raise PromoError("Ключ недействителен или недоступен.")
            item = self._promo_read(row)
            if item["kind"] == "campaign-ms":
                if not allow_discount or not self._campaign_open(db,item):
                    raise PromoError("Промокод недоступен или лимит исчерпан.")
                parent=item
                digest=self.crypto.index("campaign_binding",f"{parent['id']}:{owner}:{subject}")
                binding=db.execute("SELECT * FROM promo_codes WHERE digest=?",(digest,)).fetchone()
                if binding:
                    row=binding
                    item=self._promo_read(row)
                else:
                    if db.execute("SELECT COUNT(*) FROM promo_codes").fetchone()[0]>=5000:
                        raise PromoError("Лимит записей промокодов.")
                    item={"id":secrets.token_hex(12),"kind":"sale-ms","campaign":parent["id"],
                          "percent":parent["percent"],"created":self.clock(),"expires":parent["expires"],
                          "owner":None,"subject":None,"order":None,"revoked":False}
                    self._promo_save(db,item,digest,new=True)
                    row=self._promo_row(db,item["id"])
            if item["kind"] == "free-kk":
                raise PromoError("Активация Konturnaya Karta пока не открыта.")
            if not self._promo_usable(db,item) or (item["owner"] and
                    (item["owner"],item["subject"]) != (str(owner),str(subject))):
                raise PromoError("Ключ недействителен или недоступен.")
            if item["kind"] == "sale-ms":
                if not allow_discount:
                    raise PromoError("Продажи пока закрыты.")
                _,other = self._discount_row(db,owner,subject)
                if other and other["id"] != item["id"]:
                    raise PromoError("Сначала удалите текущий промокод.")
            # Prevent reusing prior paid/refunded identities; do not cancel authorized invoices.
            for existing in db.execute("SELECT * FROM records WHERE owner=? OR subject=?",
                                       (self._index("owner",owner),self._index("subject",subject))):
                order = self._read(existing)
                if order["state"] == "cancelled":
                    continue
                if order["state"] == "invoice" and order["expires"] <= self.clock():
                    continue
                raise PromoError("Уже есть заказ. Проверьте покупки или обратитесь в поддержку.")
            item.update(owner=str(owner),subject=str(subject))
            if item["kind"] == "free-ms":
                self._check_new(db,owner,subject)
                oid = secrets.token_hex(12)
                self._save(db,{"id":oid,"owner":str(owner),"roblox":str(subject),
                               "amount":0,"currency":None,"expires":None,"checkout":None,
                               "charge":None,"state":"reward_ready","kind":"activation",
                               "promo_id":item["id"],"created":self.clock()},new=True)
                item["order"] = oid
            self._promo_save(db,item,row[1])
            return item["kind"],item["order"],item["percent"]

    def remove_discount(self,owner,subject):
        with self.connect(write=True) as db:
            for row in db.execute("SELECT * FROM promo_codes WHERE pair=?",(self._promo_pair(owner,subject),)).fetchall():
                item=self._promo_read(row)
                if item["kind"] != "sale-ms" or self._reserved(db,item):
                    continue
                if item.get("campaign"):
                    db.execute("DELETE FROM promo_codes WHERE id=?",(item["id"],))
                else:
                    item.update(owner=None,subject=None,revoked=True)
                    self._promo_save(db,item,row[1])

    def _reserve_discount(self,db,owner,subject,promo_id,amount,base,oid):
        if db.execute("SELECT 1 FROM records WHERE (owner=? OR subject=?) AND state='refunded'",
                      (self._index("owner",owner),self._index("subject",subject))).fetchone():
            raise PromoError("Предыдущий возврат требует проверки администратора.")
        row,item = self._discount_row(db,owner,subject)
        if (not item or item["id"] != promo_id or
                discounted_price(base,item["percent"]) != amount):
            raise PromoError("Промокод изменился. Откройте магазин заново.")
        item["order"] = oid
        self._promo_save(db,item,row[1])

    def _valid_activation(self,db,item):
        row = self._promo_row(db,item.get("promo_id"))
        if not row:
            return False
        key = self._promo_read(row)
        return (key["kind"] == "free-ms" and key["order"] == item["id"] and
                (key["owner"],key["subject"]) == (item["owner"],item["roblox"]))

    def delete_unused_promos(self,owner):
        with self.connect(write=True) as db:
            for row in db.execute("SELECT * FROM promo_codes WHERE pair IS NOT NULL").fetchall():
                item = self._promo_read(row)
                if item["owner"] != str(owner):
                    continue
                order = self._get(db,item["order"]) if item["order"] else None
                if item["kind"] == "free-ms" and item["order"]:
                    continue
                if order and order["state"] not in {"invoice","cancelled"}:
                    continue
                if order and order["state"] == "invoice" and order["expires"] > self.clock():
                    continue
                # Remove unused campaign binding, without revoking the shared code.
                if item.get("campaign"):
                    db.execute("DELETE FROM promo_codes WHERE id=?",(item["id"],))
                else:
                    item.update(owner=None,subject=None,revoked=True)
                    self._promo_save(db,item,row[1])

    def prune_promos(self):
        """Remove old unused/revoked keys without deleting transaction evidence."""
        with self.connect(write=True) as db:
            for row in db.execute("SELECT * FROM promo_codes").fetchall():
                item = self._promo_read(row)
                if item["kind"] == "campaign-ms":
                    continue  # Preserve named campaign and evidence; never silently recycle a name.
                expires=item["expires"]
                if item.get("campaign"):
                    parent=self._promo_row(db,item["campaign"])
                    if parent and self._promo_read(parent)["revoked"] and not self._reserved(db,item):
                        db.execute("DELETE FROM promo_codes WHERE id=?",(item["id"],))
                        continue
                if expires is None or expires > self.clock()-30*86400:
                    continue
                order = self._get(db,item["order"]) if item["order"] else None
                if item["kind"] == "free-ms" and item["order"]:
                    continue
                if order and order["state"] not in {"invoice","cancelled"}:
                    continue
                if order and order["state"] == "invoice" and order["expires"] > self.clock():
                    continue
                db.execute("DELETE FROM promo_codes WHERE id=?",(item["id"],))

    def promo_summary(self):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM promo_codes").fetchall()
            counts = {"total":0,"available":0,"bound":0,"used":0,"campaigns":0,"campaigns_active":0}
            for row in rows:
                item = self._promo_read(row)
                if item["kind"]=="campaign-ms":
                    counts["campaigns"]+=1
                    counts["campaigns_active"]+=int(self._campaign_open(db,item))
                    continue
                if item.get("campaign"):
                    continue
                counts["total"]+=1
                if self._promo_usable(db,item):
                    counts["bound" if item["owner"] else "available"] += 1
                elif item["order"]:
                    counts["used"] += 1
            return counts
