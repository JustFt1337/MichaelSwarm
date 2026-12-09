"""Short-lived Roblox login attempts and encrypted persistent one-to-one links."""
import base64
import hashlib
import re
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode

from storage import EncryptedDB, StorageError

ID_PATTERN = r"[1-9][0-9]{0,19}"
TICKET_PATTERN = r"[A-Za-z0-9_-]{43}"
OAUTH_PATH = "/roblox/callback"
OAUTH_BASE = "https://apis.roblox.com/oauth/v1"
ATTEMPT_SECONDS = 600
MAX_ATTEMPTS = 1000
BEGIN_INTERVAL = 5
LINK_IDLE = 180 * 86400
SCHEMA = """CREATE TABLE records (owner BLOB PRIMARY KEY NOT NULL,
             subject BLOB UNIQUE NOT NULL, expires INTEGER NOT NULL, data BLOB NOT NULL)"""


@dataclass
class Attempt:
    telegram_id: int
    verifier: str
    expires_at: float
    nonce: str = ""
    exchanging: bool = False
    roblox_id: str | None = None


class AccountLinks(EncryptedDB):
    def __init__(self, db_path, client_id, redirect_uri, *, key, clock=time.monotonic, wall=time.time):
        super().__init__(db_path, key, "links", "account_links", SCHEMA)
        self.client_id = client_id
        self.redirect_uri = redirect_uri
        self.clock = clock
        self.wall = wall
        self.attempts = {}
        self.cooldowns = {}

    def _owner(self, telegram_id):
        return self.crypto.index("telegram", telegram_id)

    def _values(self, owner, subject, expires, data):
        ids = self.crypto.open(data, self._aad(owner, subject, expires))
        if self._owner(ids[0]) != owner or self.crypto.index("roblox", ids[1]) != subject:
            raise StorageError("Некорректный индекс привязки.")
        return ids

    @staticmethod
    def _aad(owner, subject, expires):
        return owner + subject + str(expires).encode()

    def linked_roblox(self, telegram_id, *, touch=False):
        owner = self._owner(telegram_id)
        now = int(self.wall())
        with self.connect(write=touch) as db:
            row = db.execute("SELECT subject, expires, data FROM records WHERE owner=? AND expires>?",
                             (owner, now)).fetchone()
            if not row:
                return None
            subject, expires, data = row
            ids = self._values(owner, *row)
            if touch and expires < now + LINK_IDLE - 86400:
                new_expiry = now + LINK_IDLE
                db.execute("UPDATE records SET expires=?, data=? WHERE owner=?",
                           (new_expiry, self.crypto.seal(ids, self._aad(owner, subject, new_expiry)), owner))
            return ids[1]

    def insert(self, db, telegram_id, roblox_id, expires):
        ids = [str(telegram_id), str(roblox_id)]
        if not all(re.fullmatch(ID_PATTERN, value) for value in ids):
            raise StorageError("Некорректная строка привязки.")
        owner, subject = self._owner(ids[0]), self.crypto.index("roblox", ids[1])
        data = self.crypto.seal(ids, self._aad(owner, subject, expires))
        return db.execute("INSERT OR IGNORE INTO records VALUES (?, ?, ?, ?)",
                          (owner, subject, expires, data)).rowcount

    def records(self, db):
        for owner, subject, expires, data in db.execute("SELECT * FROM records"):
            yield (*self._values(owner, subject, expires, data), expires)

    def clean_storage(self):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE expires <= ?", (int(self.wall()),))

    def cancel(self, telegram_id):
        for ticket, attempt in list(self.attempts.items()):
            if attempt.telegram_id == telegram_id:
                del self.attempts[ticket]
        self.cooldowns.pop(telegram_id, None)

    def unlink(self, telegram_id):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE owner=?", (self._owner(telegram_id),))
        self.cancel(telegram_id)

    def prune(self):
        now = self.clock()
        for ticket, attempt in list(self.attempts.items()):
            if attempt.expires_at <= now:
                del self.attempts[ticket]
        for owner, expires in list(self.cooldowns.items()):
            if expires <= now:
                del self.cooldowns[owner]

    def begin(self, telegram_id):
        self.prune()
        if telegram_id in self.cooldowns or len(self.cooldowns) >= MAX_ATTEMPTS:
            return None
        self.cancel(telegram_id)
        if len(self.attempts) >= MAX_ATTEMPTS:
            return None
        now = self.clock()
        self.cooldowns[telegram_id] = now + BEGIN_INTERVAL
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        self.attempts[state] = Attempt(telegram_id, verifier, now + ATTEMPT_SECONDS, secrets.token_urlsafe(32))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        params = urlencode({
            "response_type": "code", "client_id": self.client_id,
            "redirect_uri": self.redirect_uri, "scope": "openid profile", "state": state,
            "nonce": self.attempts[state].nonce, "code_challenge": challenge.decode().rstrip("="), "code_challenge_method": "S256",
        })
        return f"{OAUTH_BASE}/authorize?{params}"

    def take_state(self, state):
        self.prune()
        attempt = self.attempts.get(state)
        if attempt and not attempt.exchanging and attempt.roblox_id is None:
            attempt.exchanging = True
            return attempt
        return None

    def stage_confirmation(self, state, roblox_id):
        self.prune()
        attempt = self.attempts.get(state)
        if not attempt or not attempt.exchanging:
            return None
        del self.attempts[state]
        if not isinstance(roblox_id, str) or not re.fullmatch(ID_PATTERN, roblox_id):
            return None
        ticket = secrets.token_urlsafe(32)
        self.attempts[ticket] = Attempt(attempt.telegram_id, "", attempt.expires_at, roblox_id=roblox_id)
        return ticket

    def pending_subject(self, ticket, telegram_id):
        self.prune()
        attempt = self.attempts.get(ticket)
        return attempt.roblox_id if attempt and attempt.telegram_id == telegram_id else None

    def confirm(self, ticket, telegram_id):
        self.prune()
        attempt = self.attempts.get(ticket)
        if not attempt or attempt.telegram_id != telegram_id or not attempt.roblox_id:
            return "invalid", None
        del self.attempts[ticket]
        with self.connect(write=True) as db:
            now = int(self.wall())
            db.execute("DELETE FROM records WHERE expires <= ?", (now,))
            inserted = self.insert(db, telegram_id, attempt.roblox_id, now + LINK_IDLE)
        if inserted or self.linked_roblox(telegram_id) == attempt.roblox_id:
            return "linked", attempt.roblox_id
        return "conflict", None
