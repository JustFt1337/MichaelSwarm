"""Persistent test invoices. This module never grants Roblox access."""
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

PRICE = 15
CURRENCY = "XTR"
CHECKOUT_SECONDS = 900


class TestOrders:
    def __init__(self, path, clock=time.time):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS test_orders (
                payload TEXT PRIMARY KEY NOT NULL, owner TEXT NOT NULL,
                currency TEXT NOT NULL, amount INTEGER NOT NULL,
                expires_at REAL NOT NULL, checkout TEXT, charge TEXT UNIQUE
            )""")

    def connect(self):
        return closing(sqlite3.connect(self.path, isolation_level=None, timeout=2))

    def create(self, owner):
        payload = f"hybrids_test_{secrets.token_urlsafe(24)}"
        with self.connect() as db:
            db.execute("DELETE FROM test_orders WHERE checkout IS NULL AND expires_at <= ?", (self.clock(),))
            db.execute("INSERT INTO test_orders VALUES (?, ?, ?, ?, ?, NULL, NULL)",
                       (payload, str(owner), CURRENCY, PRICE, self.clock() + CHECKOUT_SECONDS))
        return payload

    def authorize(self, payload, owner, currency, amount, query_id):
        with self.connect() as db:
            return db.execute("""UPDATE test_orders SET checkout = ?
                WHERE payload = ? AND owner = ? AND currency = ? AND amount = ?
                AND expires_at > ? AND charge IS NULL AND (checkout IS NULL OR checkout = ?)""",
                (query_id, payload, str(owner), currency, amount, self.clock(), query_id),
            ).rowcount == 1

    def record(self, payload, owner, currency, amount, charge):
        if not charge:
            return "invalid"
        with self.connect() as db:
            written = db.execute("""UPDATE OR IGNORE test_orders SET charge = ?
                WHERE payload = ? AND owner = ? AND currency = ? AND amount = ?
                AND checkout IS NOT NULL AND charge IS NULL""",
                (charge, payload, str(owner), currency, amount),
            ).rowcount
            if written:
                return "paid"
            row = db.execute("""SELECT 1 FROM test_orders WHERE payload = ? AND owner = ?
                AND currency = ? AND amount = ? AND charge = ?""",
                (payload, str(owner), currency, amount, charge),
            ).fetchone()
            return "duplicate" if row else "invalid"
