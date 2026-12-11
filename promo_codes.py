"""One-time activation/discount keys in the same transaction as pass orders."""
import re
import secrets
from storage import StorageError
from referrals import discounted_price

CODE_RE = re.compile(r"(FREE-MS|FREE-KK|SALE-MS)-[0-9A-F]{24}")
KINDS = {"free-ms": "FREE-MS", "free-kk": "FREE-KK", "sale-ms": "SALE-MS"}


class PromoError(Exception):
    pass


class PromoMixin:
    def init_promos(self, db):
        db.execute("CREATE TABLE IF NOT EXISTS promo_codes ("
                   "id TEXT PRIMARY KEY, digest BLOB UNIQUE NOT NULL, pair BLOB, data BLOB NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS promo_pair ON promo_codes(pair)")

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
        oid, digest, pair, blob = row
        item = self.crypto.open(blob, b"promo:" + oid.encode() + digest + (pair or b"\0"*32))
        expected = self._promo_pair(item["owner"], item["subject"]) if item["owner"] else None
        if item["id"] != oid or expected != pair:
            raise StorageError("Нарушена целостность ключа.")
        return item

    def _promo_save(self, db, item, digest, *, new=False):
        oid = item["id"]
        pair = self._promo_pair(item["owner"], item["subject"]) if item["owner"] else None
        blob = self.crypto.seal(item, b"promo:" + oid.encode() + digest + (pair or b"\0"*32))
        if new:
            db.execute("INSERT INTO promo_codes VALUES (?,?,?,?)", (oid,digest,pair,blob))
        else:
            db.execute("UPDATE promo_codes SET pair=?,data=? WHERE id=?", (pair,blob,oid))

    def _promo_row(self, db, oid):
        return db.execute("SELECT * FROM promo_codes WHERE id=?", (oid,)).fetchone()

    def generate_promo(self, kind, *, percent=0, days=30):
        if kind not in KINDS or not isinstance(days,int) or not 1 <= days <= 365:
            raise PromoError("Тип ключа или срок недействителен.")
        if kind == "sale-ms" and not 1 <= percent <= 90:
            raise PromoError("Скидка: 1–90%.")
        if kind != "sale-ms" and percent:
            raise PromoError("Для бесплатного ключа скидка не задаётся.")
        code = KINDS[kind] + "-" + secrets.token_hex(12).upper()
        oid = secrets.token_hex(12)
        with self.connect(write=True) as db:
            if db.execute("SELECT COUNT(*) FROM promo_codes").fetchone()[0] >= 5000:
                raise PromoError("Лимит ключей. Обратитесь к обслуживанию хранилища.")
            self._promo_save(db, {"id":oid,"kind":kind,"percent":percent,"created":self.clock(),
                                 "expires":self.clock()+days*86400,"owner":None,"subject":None,
                                 "order":None,"revoked":False},
                             self.crypto.index("promo_code",code),new=True)
        return oid, code

    def _promo_usable(self, db, item):
        if item["revoked"] or item["expires"] <= self.clock():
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
            rows = db.execute("SELECT * FROM promo_codes ORDER BY rowid DESC LIMIT 9 OFFSET ?",
                              (max(0,min(offset,5000)),)).fetchall()
            return [dict(self._promo_read(row), usable=self._promo_usable(db,self._promo_read(row)))
                    for row in rows[:8]],len(rows)>8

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
        for row in db.execute("SELECT * FROM promo_codes WHERE pair=?",
                              (self._promo_pair(owner,subject),)):
            item = self._promo_read(row)
            if (item["kind"] == "sale-ms" and item["owner"] == str(owner)
                    and item["subject"] == str(subject) and self._promo_usable(db,item)):
                return row,item
        return None,None

    def promo_discount(self, owner, subject):
        with self.connect() as db:
            _,item = self._discount_row(db,owner,subject)
            return (item["id"],item["percent"]) if item else (None,0)

    def promo_kind(self, code):
        if not CODE_RE.fullmatch(code):
            return None
        with self.connect() as db:
            row = db.execute("SELECT * FROM promo_codes WHERE digest=?",
                             (self.crypto.index("promo_code",code),)).fetchone()
            if row:
                item = self._promo_read(row)
                return item["kind"] if self._promo_usable(db,item) else None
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
                    raise PromoError("У вас уже есть действующий промокод.")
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

    def _reserve_discount(self,db,owner,subject,promo_id,amount,base,oid):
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
                # Revoke and remove unused attribution, including expired/revoked codes.
                item.update(owner=None,subject=None,revoked=True)
                self._promo_save(db,item,row[1])

    def prune_promos(self):
        """Remove old unused/revoked keys without deleting transaction evidence."""
        with self.connect(write=True) as db:
            for row in db.execute("SELECT * FROM promo_codes").fetchall():
                item = self._promo_read(row)
                if item["expires"] > self.clock()-30*86400:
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
            counts = {"total":len(rows),"available":0,"bound":0,"used":0}
            for row in rows:
                item = self._promo_read(row)
                if self._promo_usable(db,item):
                    counts["bound" if item["owner"] else "available"] += 1
                elif item["order"]:
                    counts["used"] += 1
            return counts
