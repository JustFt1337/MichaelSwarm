"""Authenticated record encryption and keyed equality indexes for SQLite."""
import base64
import binascii
import hmac
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

KEY_ENV = "DATA_ENCRYPTION_KEY"


class StorageError(Exception):
    pass


class LegacyStorage(StorageError):
    pass


def parse_key(value):
    try:
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}=", value or ""):
            raise ValueError
        key = base64.b64decode(value, altchars=b"-_", validate=True)
        if len(key) != 32 or base64.urlsafe_b64encode(key).decode() != value:
            raise ValueError
        return key
    except (ValueError, binascii.Error):
        raise StorageError("Нужен корректный 32-байтный ключ DATA_ENCRYPTION_KEY (см. README).") from None


class Crypto:
    def __init__(self, key, domain):
        if not isinstance(key, bytes) or len(key) != 32:
            raise StorageError("Некорректный ключ хранилища.")
        self.domain = f"MichaelSwarm:v1:{domain}:".encode()
        derived = HKDF(algorithm=hashes.SHA256(), length=64, salt=None, info=self.domain).derive(key)
        self.aead = AESGCM(derived[:32])
        self.index_key = derived[32:]

    def index(self, kind, value):
        return hmac.digest(self.index_key, kind.encode() + b"\0" + str(value).encode(), "sha256")

    def seal(self, values, aad):
        nonce = os.urandom(12)
        blob = json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()
        return nonce + self.aead.encrypt(nonce, blob, self.domain + aad)

    def open(self, blob, aad):
        try:
            return json.loads(self.aead.decrypt(blob[:12], blob[12:], self.domain + aad))
        except (InvalidTag, ValueError, TypeError):
            raise StorageError("Не удалось проверить ключ или целостность данных.") from None


class EncryptedDB:
    def __init__(self, path, key, domain, legacy_table, schema):
        self.path = Path(path)
        self.crypto = Crypto(key, domain)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.connect(write=True) as db:
            if not self.tables(db):
                db.execute(schema)
                db.execute("CREATE TABLE storage_key (canary BLOB NOT NULL)")
                db.execute("INSERT INTO storage_key VALUES (?)", (self.crypto.seal("v1", b"key-check"),))
            else:
                self.verify(db, legacy_table)

    @staticmethod
    def tables(db):
        return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def verify(self, db, legacy_table):
        tables = self.tables(db)
        if legacy_table in tables:
            raise LegacyStorage("Обнаружена старая БД. Останови бота и выполни отдельную миграцию по README.")
        if tables != {"storage_key", "records"}:
            raise StorageError("Неизвестная схема хранилища.")
        rows = db.execute("SELECT canary FROM storage_key LIMIT 2").fetchall()
        if len(rows) != 1 or self.crypto.open(rows[0][0], b"key-check") != "v1":
            raise StorageError("Не удалось проверить хранилище.")

    @classmethod
    def read_existing(cls, db, key, domain, legacy_table):
        """Read-only record decoder for offline rotation; never issues writes."""
        store = cls.__new__(cls)
        store.crypto = Crypto(key, domain)
        store.verify(db, legacy_table)
        return store

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=2)
        try:
            db.execute("PRAGMA temp_store=MEMORY")
            db.execute("PRAGMA secure_delete=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        finally:
            db.close()  # Rolls back uncommitted changes, including failed constraint checks.
