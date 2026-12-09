"""Encrypted, expiring test invoices. This module never grants Roblox access."""
import secrets
import time

from storage import EncryptedDB, StorageError

PRICE = 15
CURRENCY = "XTR"
CHECKOUT_SECONDS = 900
ORDER_RETENTION = 7 * 86400
SCHEMA = """CREATE TABLE records (payload BLOB PRIMARY KEY NOT NULL,
             owner BLOB NOT NULL, charge BLOB UNIQUE, expires REAL NOT NULL, data BLOB NOT NULL)"""


class TestOrders(EncryptedDB):
    def __init__(self, path, *, key, clock=time.time):
        super().__init__(path, key, "stars_test", "test_orders", SCHEMA)
        self.clock = clock
        with self.connect(write=True) as db:
            db.execute("CREATE INDEX IF NOT EXISTS orders_owner ON records(owner)")

    def _indexes(self, payload, owner, charge):
        return (self.crypto.index("payload", payload), self.crypto.index("owner", owner),
                None if charge is None else self.crypto.index("charge", charge))

    @staticmethod
    def _aad(payload, owner, charge, expires):
        return payload + owner + (charge or b"") + repr(expires).encode()

    def _read(self, row):
        payload, owner, charge, expires, data = row
        values = self.crypto.open(data, self._aad(payload, owner, charge, expires))
        if self._indexes(values[0], values[1], values[6]) != row[:3]:
            raise StorageError("Некорректный индекс тестового платежа.")
        return values

    def insert(self, db, payload, owner, currency, amount, expires, checkout, charge):
        indexes = self._indexes(payload, owner, charge)
        data = self.crypto.seal([payload, str(owner), currency, amount, expires, checkout, charge],
                                self._aad(*indexes, float(expires)))
        db.execute("INSERT INTO records VALUES (?, ?, ?, ?, ?)", (*indexes, float(expires), data))
        return 1

    def records(self, db):
        for row in db.execute("SELECT * FROM records"):
            yield self._read(row)

    def prune(self):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE expires <= ?", (self.clock() - ORDER_RETENTION,))

    def count_user(self, owner):
        with self.connect() as db:
            return db.execute("SELECT count(*) FROM records WHERE owner=? AND expires>?",
                              (self.crypto.index("owner", owner), self.clock() - ORDER_RETENTION)).fetchone()[0]

    def delete_user(self, owner):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE owner=?", (self.crypto.index("owner", owner),))

    def create(self, owner):
        payload = f"hybrids_test_{secrets.token_urlsafe(24)}"
        with self.connect(write=True) as db:
            self.insert(db, payload, owner, CURRENCY, PRICE, self.clock() + CHECKOUT_SECONDS, None, None)
        return payload

    def _find(self, db, payload, owner, currency, amount):
        row = db.execute("SELECT * FROM records WHERE payload=? AND owner=?",
                         self._indexes(payload, owner, None)[:2]).fetchone()
        if not row or row[3] <= self.clock() - ORDER_RETENTION:
            return None, None
        values = self._read(row)
        return (row, values) if values[:4] == [payload, str(owner), currency, amount] else (None, None)

    def _update(self, db, row, values):
        indexes = self._indexes(values[0], values[1], values[6])
        data = self.crypto.seal(values, self._aad(*indexes, row[3]))
        return db.execute("UPDATE OR IGNORE records SET charge=?, data=? WHERE payload=?",
                          (indexes[2], data, row[0])).rowcount == 1

    def authorize(self, payload, owner, currency, amount, query_id):
        with self.connect(write=True) as db:
            row, values = self._find(db, payload, owner, currency, amount)
            if not values or values[4] <= self.clock() or values[6] is not None:
                return False
            if values[5] not in (None, query_id):
                return False
            values[5] = query_id
            return self._update(db, row, values)

    def record(self, payload, owner, currency, amount, charge):
        if not charge:
            return "invalid"
        with self.connect(write=True) as db:
            row, values = self._find(db, payload, owner, currency, amount)
            if not values or values[5] is None:
                return "invalid"
            if values[6] is not None:
                return "duplicate" if values[6] == charge else "invalid"
            values[6] = charge
            return "paid" if self._update(db, row, values) else "invalid"
