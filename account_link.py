"""Short-lived Roblox login attempts and persistent one-to-one links."""
import base64
import hashlib
import re
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode


ID_PATTERN = r"[1-9][0-9]{0,19}"
OAUTH_PATH = "/roblox/callback"
OAUTH_BASE = "https://apis.roblox.com/oauth/v1"
ATTEMPT_SECONDS = 600
MAX_ATTEMPTS = 1000


@dataclass
class Attempt:
    telegram_id: int
    verifier: str
    expires_at: float
    exchanging: bool = False
    roblox_id: str | None = None


class AccountLinks:
    def __init__(self, db_path, client_id, redirect_uri, clock=time.monotonic):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.client_id = client_id
        self.redirect_uri = redirect_uri
        self.clock = clock
        self.attempts = {}
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS account_links (
                telegram_id TEXT PRIMARY KEY NOT NULL, roblox_id TEXT UNIQUE NOT NULL
            )""")

    def connect(self):
        # In autocommit mode each INSERT is atomic, including uniqueness checks.
        return closing(sqlite3.connect(self.db_path, isolation_level=None))

    def linked_roblox(self, telegram_id):
        with self.connect() as db:
            row = db.execute("SELECT roblox_id FROM account_links WHERE telegram_id = ?",
                             (str(telegram_id),)).fetchone()
        return row[0] if row else None

    def prune(self):
        now = self.clock()
        for ticket, attempt in list(self.attempts.items()):
            if attempt.expires_at <= now:
                del self.attempts[ticket]

    def begin(self, telegram_id):
        self.prune()
        for ticket, attempt in list(self.attempts.items()):
            if attempt.telegram_id == telegram_id:
                del self.attempts[ticket]
        if len(self.attempts) >= MAX_ATTEMPTS:
            return None
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        self.attempts[state] = Attempt(telegram_id, verifier, self.clock() + ATTEMPT_SECONDS)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        params = urlencode({
            "response_type": "code", "client_id": self.client_id,
            "redirect_uri": self.redirect_uri, "scope": "openid profile", "state": state,
            "code_challenge": challenge.decode().rstrip("="), "code_challenge_method": "S256",
        })
        return f"{OAUTH_BASE}/authorize?{params}"

    def take_state(self, state):
        self.prune()
        attempt = self.attempts.get(state)
        if attempt and not attempt.exchanging and attempt.roblox_id is None:
            attempt.exchanging = True  # Block duplicate callbacks before any network await.
            return attempt
        return None

    def stage_confirmation(self, state, roblox_id):
        self.prune()
        attempt = self.attempts.get(state)
        if (not attempt or not attempt.exchanging or not isinstance(roblox_id, str)
                or not re.fullmatch(ID_PATTERN, roblox_id)):
            return None
        del self.attempts[state]
        ticket = secrets.token_urlsafe(32)
        self.attempts[ticket] = Attempt(attempt.telegram_id, "", attempt.expires_at, roblox_id=roblox_id)
        return ticket

    def confirm(self, ticket, telegram_id):
        self.prune()
        attempt = self.attempts.get(ticket)
        if not attempt or attempt.telegram_id != telegram_id or not attempt.roblox_id:
            return "invalid", None
        with self.connect() as db:
            inserted = db.execute("INSERT OR IGNORE INTO account_links VALUES (?, ?)",
                                  (str(telegram_id), attempt.roblox_id)).rowcount
        del self.attempts[ticket]
        if inserted or self.linked_roblox(telegram_id) == attempt.roblox_id:
            return "linked", attempt.roblox_id
        return "conflict", None
