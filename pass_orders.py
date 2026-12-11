"""Persistent Stars pass orders; never interpret checkout approval as payment."""
import secrets
import time

from storage import EncryptedDB, StorageError
from promo_codes import PromoMixin

CURRENCY = "XTR"
INVOICE_TTL = 900
SCHEMA = """CREATE TABLE records (
    id TEXT PRIMARY KEY NOT NULL, owner BLOB NOT NULL, subject BLOB NOT NULL,
    charge BLOB UNIQUE, state TEXT NOT NULL, updated REAL NOT NULL, data BLOB NOT NULL)"""
STATES = {"invoice", "authorized", "paid", "delivering", "awaiting_request",
          "review", "granted", "refunding", "refund_review", "refunded", "cancelled", "reward_ready"}


class OrderError(Exception):
    pass


class PassOrders(PromoMixin, EncryptedDB):
    def __init__(self, path, *, key, clock=time.time):
        super().__init__(path, key, "stars_live_v1", "live_orders", SCHEMA)
        self.clock = clock
        with self.connect(write=True) as db:
            db.execute("CREATE INDEX IF NOT EXISTS pass_owner ON records(owner)")
            db.execute("CREATE INDEX IF NOT EXISTS pass_subject ON records(subject)")
            db.execute("CREATE INDEX IF NOT EXISTS pass_state ON records(state,updated)")
            # Existing encrypted orders are unchanged; old orders have no referrer.
            if "referrer" not in {row[1] for row in db.execute("PRAGMA table_info(records)")}:
                db.execute("ALTER TABLE records ADD COLUMN referrer BLOB")
            db.execute("CREATE INDEX IF NOT EXISTS pass_referrer ON records(referrer,state)")
            self.init_promos(db)

    def _index(self, name, value):
        return self.crypto.index(name, value)

    def _columns(self, item):
        return (item["id"], self._index("owner", item["owner"]),
                self._index("subject", item["roblox"]),
                self._index("charge", item["charge"]) if item["charge"] else None,
                item["state"], float(item["updated"]))

    @staticmethod
    def _aad(cols):
        oid, owner, subject, charge, state, updated = cols
        return (oid.encode("ascii") + owner + subject + (charge or b"\0" * 32)
                + state.encode("ascii") + b"\0" + repr(updated).encode("ascii"))

    def _ref_index(self, item):
        target = item.get("referrer")
        return self._index("referrer_pair", f"{target[0]}:{target[1]}") if target else None

    def _read(self, row):
        item = self.crypto.open(row[6], self._aad(row[:6]))
        if self._columns(item) != row[:6] or item["state"] not in STATES or self._ref_index(item) != row[7]:
            raise StorageError("Нарушена целостность заказа.")
        return item

    def _save(self, db, item, *, new=False):
        item["updated"] = float(self.clock())
        cols = self._columns(item)
        data = self.crypto.seal(item, self._aad(cols))
        if new:
            db.execute("INSERT INTO records (id,owner,subject,charge,state,updated,data,referrer) VALUES (?,?,?,?,?,?,?,?)",
                       (*cols, data, self._ref_index(item)))
        else:
            db.execute("UPDATE records SET owner=?,subject=?,charge=?,state=?,updated=?,data=?,referrer=? WHERE id=?",
                       (*cols[1:], data, self._ref_index(item), cols[0]))

    def _get(self, db, oid):
        row = db.execute("SELECT * FROM records WHERE id=?", (oid,)).fetchone()
        return self._read(row) if row else None

    def get(self, oid, owner=None):
        with self.connect() as db:
            item = self._get(db, oid)
            return item if item and (owner is None or item["owner"] == str(owner)) else None

    def list(self, owner=None, offset=0):
        with self.connect() as db:
            sql = "SELECT * FROM records WHERE state NOT IN ('invoice','cancelled')"
            args = []
            if owner is not None:
                sql += " AND owner=?"
                args.append(self._index("owner", owner))
            rows = db.execute(sql + " ORDER BY updated DESC,id LIMIT 9 OFFSET ?",
                              (*args, max(0, min(offset, 100000)))).fetchall()
            return [self._read(row) for row in rows[:8]], len(rows) > 8

    def chat_blocked(self, roblox):
        """A refunded or disputed refund requires manual access reconciliation."""
        with self.connect() as db:
            rows = db.execute("SELECT * FROM records WHERE subject=? AND (charge IS NOT NULL OR state='granted') "
                              "ORDER BY updated DESC,id", (self._index("subject", roblox),)).fetchall()
            for row in rows:
                item = self._read(row)
                if item["state"] == "granted":
                    return (item.get("kind") == "reward" and
                            len(self._qualifying(db, item["owner"], item["roblox"])) < 2)
                if item["state"] in {"refunding", "refund_review", "refunded"}:
                    return True
            return False

    def has_prior(self, owner, roblox):
        """Do not retrofit a discount to an existing order or prior completed purchase."""
        with self.connect() as db:
            rows = db.execute("SELECT * FROM records WHERE owner=? OR subject=?",
                              (self._index("owner", owner), self._index("subject", roblox))).fetchall()
            return any(o["state"] not in {"cancelled"} and
                       (o["state"] != "invoice" or o["expires"] > self.clock())
                       for o in map(self._read, rows))

    def _qualifying(self, db, owner, subject):
        target = [str(owner), str(subject)]
        owners, subjects, evidence = set(), set(), []
        for row in db.execute("SELECT * FROM records WHERE referrer=? AND state='granted' AND charge IS NOT NULL",
                              (self._index("referrer_pair", f"{target[0]}:{target[1]}"),)):
            item = self._read(row)
            if (item.get("referrer") != target or item.get("kind", "purchase") != "purchase"
                    or item["amount"] < 1 or item["owner"] == target[0] or item["roblox"] == target[1]
                    or item["owner"] in owners or item["roblox"] in subjects):
                continue
            owners.add(item["owner"])
            subjects.add(item["roblox"])
            evidence.append(item["id"])
        return evidence

    def referral_progress(self, owner, subject):
        with self.connect() as db:
            return len(self._qualifying(db, owner, subject))

    def _can_reward(self, db, owner, roblox):
        if len(self._qualifying(db, owner, roblox)) < 2:
            return False
        for row in db.execute("SELECT * FROM records WHERE owner=? OR subject=?",
                              (self._index("owner", owner), self._index("subject", roblox))):
            item = self._read(row)
            if item["state"] == "cancelled":
                continue
            if item["state"] == "invoice" and (item["expires"] <= self.clock() or
                    (item["owner"], item["roblox"]) == (str(owner), str(roblox))):
                continue
            return False
        return True

    def reward_available(self, owner, roblox):
        with self.connect() as db:
            return self._can_reward(db, owner, roblox)

    def _check_new(self, db, owner, roblox, *, replace_invoice=False):
        rows = db.execute("SELECT * FROM records WHERE (owner=? OR subject=?) "
                          "AND state NOT IN ('cancelled','refunded')",
                          (self._index("owner", owner), self._index("subject", roblox))).fetchall()
        for row in rows:
            old = self._read(row)
            if old["state"] == "invoice" and (old["expires"] <= self.clock() or
                    (replace_invoice and (old["owner"], old["roblox"]) == (str(owner), str(roblox)))):
                db.execute("DELETE FROM records WHERE id=?", (old["id"],))
            else:
                raise OrderError("Уже есть активный счёт или покупка. Откройте «Мои покупки» или обратитесь в поддержку.")

    def create_reward(self, owner, roblox):
        with self.connect(write=True) as db:
            # One reward per Telegram OR Roblox identity; no fake charge or paid receipt.
            if not self._can_reward(db, owner, roblox):
                raise OrderError("Награда недоступна: нужны две подтверждённые покупки и отсутствие другого заказа. При спорной оплате обратитесь в поддержку.")
            self._check_new(db, owner, roblox, replace_invoice=True)
            oid = secrets.token_hex(12)
            self._save(db, {"id": oid, "owner": str(owner), "roblox": str(roblox),
                            "amount": 0, "currency": None, "expires": None,
                            "checkout": None, "charge": None, "state": "reward_ready",
                            "kind": "reward", "created": self.clock()}, new=True)
            return oid

    def begin_delivery(self, oid):
        with self.connect(write=True) as db:
            item = self._get(db, oid)
            if not item or item["state"] not in {"paid", "awaiting_request", "reward_ready"}:
                return None
            if item.get("kind") == "reward":
                if len(self._qualifying(db, item["owner"], item["roblox"])) < 2:
                    item["state"] = "review"
                    self._save(db, item)
                    return None
            elif item.get("kind") == "activation":
                if not self._valid_activation(db,item):
                    return None
            elif not item["charge"]:
                return None
            item["state"] = "delivering"
            self._save(db, item)
            return item

    def create(self, owner, roblox, amount, *, referrer=None, prefer_reward=False, promo_id=None, base_price=None):
        if not isinstance(amount, int) or not 1 <= amount <= 10000:
            raise OrderError("Некорректная цена.")
        now = self.clock()
        with self.connect(write=True) as db:
            if prefer_reward and self._can_reward(db, owner, roblox):
                raise OrderError("Бесплатная проходка уже доступна в разделе «Пригласи друзей».")
            self._check_new(db, owner, roblox)
            if referrer is not None:
                if (len(referrer) != 2 or str(referrer[0]) == str(owner)
                        or str(referrer[1]) == str(roblox)):
                    raise OrderError("Недействительное приглашение.")
                referrer = [str(v) for v in referrer]
            oid = secrets.token_hex(12)
            if promo_id:
                if referrer is not None:
                    raise OrderError("Скидки не суммируются.")
                self._reserve_discount(db,owner,roblox,promo_id,amount,base_price,oid)
            self._save(db, {"id": oid, "owner": str(owner), "roblox": str(roblox),
                            "amount": amount, "currency": CURRENCY, "expires": now + INVOICE_TTL,
                            "checkout": None, "charge": None, "state": "invoice",
                            "created": now, "kind": "purchase", "referrer": referrer, "promo_id": promo_id}, new=True)
            return oid

    def authorize(self, oid, owner, roblox, currency, amount, query_id, *, prefer_reward=False):
        with self.connect(write=True) as db:
            item = self._get(db, oid)
            if (not item or item["owner"] != str(owner) or item["roblox"] != str(roblox)
                    or item["currency"] != currency or item["amount"] != amount
                    or item["expires"] <= self.clock()):
                return False
            if item["state"] == "authorized":
                return item["checkout"] == query_id
            if item["state"] != "invoice":
                return False
            if prefer_reward and self._can_reward(db, owner, roblox):
                return False
            item.update(state="authorized", checkout=query_id)
            self._save(db, item)
            return True

    def record(self, oid, owner, currency, amount, charge):
        """Accept late successful payments; retain confirmed charge independently of price changes."""
        if not charge:
            return "invalid"
        with self.connect(write=True) as db:
            item = self._get(db, oid)
            if (not item or item["owner"] != str(owner) or item["currency"] != currency
                    or item["amount"] != amount):
                return "invalid"
            if item["charge"]:
                return "duplicate" if item["charge"] == charge else "invalid"
            if item["state"] != "authorized":
                return "invalid"
            if db.execute("SELECT 1 FROM records WHERE charge=?",
                          (self._index("charge", charge),)).fetchone():
                return "invalid"
            item.update(state="paid", charge=charge)
            self._save(db, item)
            return "paid"

    def record_refund(self, oid, owner, currency, amount, charge):
        """Reconcile a Telegram refund event, including an out-of-order receipt."""
        if not charge:
            return None
        with self.connect(write=True) as db:
            item = self._get(db, oid)
            if (not item or item["owner"] != str(owner) or item["currency"] != currency
                    or item["amount"] != amount or item["state"] == "refunded"
                    or item["charge"] not in (None, charge)
                    or (not item["charge"] and item["state"] != "authorized")):
                return None
            previous = item["state"]
            if db.execute("SELECT 1 FROM records WHERE charge=? AND id!=?",
                          (self._index("charge", charge), oid)).fetchone():
                return None
            item.update(state="refunded", charge=charge)
            self._save(db, item)
            return previous

    def transition(self, oid, expected, state):
        if state not in STATES:
            raise ValueError("Invalid state")
        with self.connect(write=True) as db:
            item = self._get(db, oid)
            if not item or item["state"] not in expected:
                return None
            if item.get("kind") in {"reward", "activation"}:
                if state in {"refunding", "refund_review", "refunded", "paid"}:
                    return None
                if item.get("kind") == "activation" and state == "granted" and not self._valid_activation(db,item):
                    return None
                if item.get("kind") == "reward" and state == "granted" and item["state"] != "delivering" and len(self._qualifying(db, item["owner"], item["roblox"])) < 2:
                    return None
            item["state"] = state
            self._save(db, item)
            return item

    def recover_interrupted(self):
        with self.connect(write=True) as db:
            for row in db.execute("SELECT * FROM records WHERE state IN ('delivering','refunding')").fetchall():
                item = self._read(row)
                item["state"] = "review" if item["state"] == "delivering" else "refund_review"
                self._save(db, item)

    def prune(self):
        # Never expire an approved checkout or a charge that may still need reconciliation.
        with self.connect(write=True) as db:
            for row in db.execute("SELECT * FROM records WHERE state='invoice'").fetchall():
                item = self._read(row)
                if item["expires"] <= self.clock():
                    db.execute("DELETE FROM records WHERE id=?", (item["id"],))

    def delete_unpaid(self, owner):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE owner=? AND state='invoice'",
                       (self._index("owner", owner),))

    def count_user(self, owner):
        with self.connect() as db:
            return db.execute("SELECT count(*) FROM records WHERE owner=? AND state!='invoice'",
                              (self._index("owner", owner),)).fetchone()[0]
