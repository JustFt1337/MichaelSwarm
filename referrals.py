"""Encrypted referral codes and first accepted attribution; no payment data here."""
import secrets
import time

from storage import EncryptedDB, StorageError

RETENTION = 180 * 86400
SCHEMA = """CREATE TABLE records (
    owner BLOB PRIMARY KEY NOT NULL, subject BLOB UNIQUE NOT NULL,
    code BLOB UNIQUE NOT NULL, inviter BLOB, expires REAL NOT NULL, data BLOB NOT NULL)"""


class ReferralError(Exception):
    pass


class Referrals(EncryptedDB):
    def __init__(self, path, *, key, clock=time.time):
        super().__init__(path, key, "referrals_v1", "referrals", SCHEMA)
        self.clock = clock
        with self.connect(write=True) as db:
            db.execute("CREATE INDEX IF NOT EXISTS ref_inviter ON records(inviter)")
            db.execute("CREATE INDEX IF NOT EXISTS ref_expiry ON records(expires)")

    def _cols(self, item):
        return (*[self.crypto.index(k, item[k]) for k in ("owner", "subject", "code")],
                self.crypto.index("inviter", item["inviter"][0]) if item["inviter"] else None,
                float(item["expires"]))

    @staticmethod
    def _aad(cols):
        owner, subject, code, inviter, expires = cols
        return b"referral:" + owner + subject + code + (inviter or b"\0" * 32) + repr(expires).encode()

    def _read(self, row):
        item = self.crypto.open(row[5], self._aad(row[:5]))
        if self._cols(item) != row[:5]:
            raise StorageError("Нарушена целостность реферальной записи.")
        return item

    def _find(self, db, field, value):
        if field not in {"owner", "subject", "code"}:
            raise ValueError("Invalid index")
        row = db.execute(f"SELECT * FROM records WHERE {field}=? AND expires>?",
                         (self.crypto.index(field, value), self.clock())).fetchone()
        return self._read(row) if row else None

    def _save(self, db, item, *, new=False):
        cols = self._cols(item)
        blob = self.crypto.seal(item, self._aad(cols))
        if new:
            db.execute("INSERT INTO records VALUES (?,?,?,?,?,?)", (*cols, blob))
        else:
            db.execute("UPDATE records SET inviter=?,expires=?,data=? WHERE owner=?",
                       (cols[3], cols[4], blob, cols[0]))

    def _delete(self, db, owner):
        owner = str(owner)
        db.execute("DELETE FROM records WHERE owner=?", (self.crypto.index("owner", owner),))
        for row in db.execute("SELECT * FROM records WHERE inviter=?",
                              (self.crypto.index("inviter", owner),)).fetchall():
            item = self._read(row)
            if item["inviter"] and item["inviter"][0] == owner:
                item["inviter"] = None
                self._save(db, item)

    def _prune(self, db):
        rows = db.execute("SELECT * FROM records WHERE expires<=?", (self.clock(),)).fetchall()
        for row in rows:
            self._delete(db, self._read(row)["owner"])

    def prune(self):
        with self.connect(write=True) as db:
            self._prune(db)

    def _ensure(self, db, owner, subject):
        owner, subject = str(owner), str(subject)
        item = self._find(db, "owner", owner)
        other = self._find(db, "subject", subject)
        if (item and item["subject"] != subject) or (other and other["owner"] != owner):
            raise ReferralError("Реферальная программа привязана к исходной паре аккаунтов. Обратитесь в поддержку.")
        if item:
            return item
        item = {"owner": owner, "subject": subject, "code": secrets.token_hex(12),
                "inviter": None, "created": self.clock(), "expires": self.clock() + RETENTION}
        self._save(db, item, new=True)
        return item

    def code(self, owner, subject):
        with self.connect(write=True) as db:
            self._prune(db)
            item = self._ensure(db, owner, subject)
            if item["expires"] < self.clock() + RETENTION - 86400:
                item["expires"] = self.clock() + RETENTION
                self._save(db, item)
            return item["code"]

    def lookup(self, code):
        with self.connect() as db:
            return self._find(db, "code", code)

    def attribution(self, owner, subject):
        with self.connect() as db:
            item = self._find(db, "owner", owner)
            if not item or item["subject"] != str(subject) or not item["inviter"]:
                return None
            target = item["inviter"]
            inviter = self._find(db, "owner", target[0])
            return target if inviter and inviter["subject"] == target[1] else None

    def accept(self, owner, subject, code):
        with self.connect(write=True) as db:
            self._prune(db)
            inviter = self._find(db, "code", code)
            if not inviter or inviter["owner"] == str(owner) or inviter["subject"] == str(subject):
                raise ReferralError("Недействительное приглашение: нельзя пригласить себя.")
            item = self._ensure(db, owner, subject)
            target = [inviter["owner"], inviter["subject"]]
            if item["inviter"] is not None and item["inviter"] != target:
                raise ReferralError("Приглашение уже закреплено; изменить пригласившего нельзя.")
            if item["inviter"] is None:
                item["inviter"] = target
                item["expires"] = self.clock() + RETENTION
                inviter["expires"] = self.clock() + RETENTION
                self._save(db, item)
                self._save(db, inviter)
            return target

    def delete_user(self, owner):
        """Remove the profile and unused outgoing attributions; issued orders are independent."""
        with self.connect(write=True) as db:
            self._delete(db, owner)

    def has_user(self, owner):
        with self.connect() as db:
            return self._find(db, "owner", owner) is not None

    def active_pair(self, owner, subject):
        with self.connect() as db:
            item = self._find(db, "owner", owner)
            return bool(item and item["subject"] == str(subject))


def discounted_price(price, percent):
    """Round down the discount, not the payable amount; never create a zero-Star invoice."""
    return max(1, price - price * percent // 100)


def price_label(amount, base, percent):
    """Plain-text button label; Telegram inline buttons do not parse HTML."""
    if amount < base:
        return f"⭐️ {amount} (−{percent}%)"
    return f"⭐️ {amount}"


def price_description(amount, base, percent):
    """HTML message text. Show the real charged amount and the nominal discount."""
    if amount < base:
        return f"По приглашению: <s>{base} ⭐</s> → <b>{amount} ⭐</b> (−{percent}%)"
    return f"Стоимость: <b>{amount} ⭐</b>"

