"""Encrypted referral codes and first accepted attribution; no payment data here."""
import secrets
import time

from storage import EncryptedDB, StorageError

SCHEMA = """CREATE TABLE records (
    owner BLOB PRIMARY KEY NOT NULL, subject BLOB UNIQUE NOT NULL,
    code BLOB UNIQUE NOT NULL, data BLOB NOT NULL)"""


class ReferralError(Exception):
    pass


class Referrals(EncryptedDB):
    def __init__(self, path, *, key, clock=time.time):
        super().__init__(path, key, "referrals_v1", "referrals", SCHEMA)
        self.clock = clock

    def _cols(self, item):
        return tuple(self.crypto.index(k, item[k]) for k in ("owner", "subject", "code"))

    def _read(self, row):
        item = self.crypto.open(row[3], b"referral:" + b"".join(row[:3]))
        if self._cols(item) != row[:3]:
            raise StorageError("Нарушена целостность реферальной записи.")
        return item

    def _find(self, db, field, value):
        if field not in {"owner", "subject", "code"}:
            raise ValueError("Invalid index")
        row = db.execute(f"SELECT * FROM records WHERE {field}=?",
                         (self.crypto.index(field, value),)).fetchone()
        return self._read(row) if row else None

    def _save(self, db, item, *, new=False):
        cols = self._cols(item)
        blob = self.crypto.seal(item, b"referral:" + b"".join(cols))
        if new:
            db.execute("INSERT INTO records VALUES (?,?,?,?)", (*cols, blob))
        else:
            db.execute("UPDATE records SET data=? WHERE owner=?", (blob, cols[0]))

    def _ensure(self, db, owner, subject):
        owner, subject = str(owner), str(subject)
        item = self._find(db, "owner", owner)
        other = self._find(db, "subject", subject)
        if item and item["subject"] != subject or other and other["owner"] != owner:
            raise ReferralError("Реферальная программа привязана к исходной паре аккаунтов. Обратитесь в поддержку.")
        if item:
            return item
        item = {"owner": owner, "subject": subject, "code": secrets.token_hex(12),
                "inviter": None, "created": self.clock()}
        self._save(db, item, new=True)
        return item

    def code(self, owner, subject):
        with self.connect(write=True) as db:
            return self._ensure(db, owner, subject)["code"]

    def lookup(self, code):
        with self.connect() as db:
            return self._find(db, "code", code)

    def attribution(self, owner, subject):
        with self.connect() as db:
            item = self._find(db, "owner", owner)
            return item["inviter"] if item and item["subject"] == str(subject) else None

    def accept(self, owner, subject, code):
        with self.connect(write=True) as db:
            inviter = self._find(db, "code", code)
            if not inviter or inviter["owner"] == str(owner) or inviter["subject"] == str(subject):
                raise ReferralError("Недействительное приглашение: нельзя пригласить себя.")
            item = self._ensure(db, owner, subject)
            target = [inviter["owner"], inviter["subject"]]
            if item["inviter"] is not None and item["inviter"] != target:
                raise ReferralError("Приглашение уже закреплено; изменить пригласившего нельзя.")
            if item["inviter"] is None:
                item["inviter"] = target
                self._save(db, item)
            return target

    def delete_user(self, owner):
        """Remove the profile and unused outgoing attributions; issued orders are independent."""
        owner = str(owner)
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE owner=?", (self.crypto.index("owner", owner),))
            for row in db.execute("SELECT * FROM records").fetchall():
                item = self._read(row)
                if item["inviter"] and item["inviter"][0] == owner:
                    item["inviter"] = None
                    self._save(db, item)

    def has_user(self, owner):
        with self.connect() as db:
            return self._find(db, "owner", owner) is not None


def discounted_price(price, percent):
    """Round down the discount, not the payable amount; never create a zero-Star invoice."""
    return max(1, price - price * percent // 100)
