"""Persistent, revocable credentials and Telegram delivery for session updates."""
import re
import secrets
import time
from aiohttp import web
from aiogram.exceptions import TelegramAPIError
from storage import EncryptedDB
from stats_messages import format_session_stats

SCHEMA = """CREATE TABLE records (owner BLOB PRIMARY KEY NOT NULL,
            subject BLOB UNIQUE NOT NULL, expires INTEGER NOT NULL, data BLOB NOT NULL)"""
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}\Z")


class StatsTokens(EncryptedDB):
    def __init__(self, path, key, links):
        super().__init__(path, key, "stats_tokens", "legacy_tokens", SCHEMA)
        self.links = links
        self.last_sent = {}

    def issue(self, owner):
        roblox_id = self.links.linked_roblox(owner)
        if not roblox_id:
            return None
        token = secrets.token_urlsafe(32)
        owner_idx = self.crypto.index("owner", owner)
        token_idx = self.crypto.index("token", token)
        data = self.crypto.seal([str(owner), roblox_id], owner_idx + token_idx)
        with self.connect(write=True) as db:
            db.execute("INSERT OR REPLACE INTO records VALUES (?,?,?,?)", (owner_idx, token_idx, 0, data))
        return token

    def revoke(self, owner):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE owner=?", (self.crypto.index("owner", owner),))
        self.last_sent.pop(str(owner), None)

    def authenticate(self, token):
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
            return None
        token_idx = self.crypto.index("token", token)
        with self.connect() as db:
            row = db.execute("SELECT owner,data FROM records WHERE subject=?", (token_idx,)).fetchone()
        if not row:
            return None
        owner_idx, data = row
        owner, roblox_id = self.crypto.open(data, owner_idx + token_idx)
        if self.crypto.index("owner", owner) != owner_idx or self.links.linked_roblox(int(owner)) != roblox_id:
            return None
        return owner, roblox_id


def register_stats_route(app, tokens, bot):
    async def report(request):
        header = request.headers.get("Authorization", "")
        identity = tokens.authenticate(header[7:] if header.startswith("Bearer ") else "")
        if not identity:
            return web.json_response({"error": "unauthorized"}, status=401)
        owner, roblox_id = identity
        now = time.monotonic()
        if owner in tokens.last_sent and now - tokens.last_sent[owner] < 30:
            return web.json_response({"error": "rate_limited"}, status=429)
        try:
            payload = await request.json()
        except (ValueError, UnicodeDecodeError):
            return web.json_response({"error": "invalid_json"}, status=400)
        if not isinstance(payload, dict) or str(payload.get("user_id")) != roblox_id:
            return web.json_response({"error": "invalid_account"}, status=403)
        scalar_keys = ("player", "honey", "session_honey", "honey_per_hour", "uptime", "field")
        if any(not isinstance(payload.get(k, ""), (str, int, float)) or len(str(payload.get(k, ""))) > 120 for k in scalar_keys):
            return web.json_response({"error": "invalid_fields"}, status=400)
        planters, nectars = payload.get("planters", []), payload.get("nectars", {})
        if planters == {}:
            planters = []
            payload["planters"] = planters
        if nectars == []:
            nectars = {}
            payload["nectars"] = nectars
        if not isinstance(planters, list) or len(planters) > 3 or not isinstance(nectars, dict) or len(nectars) > 5:
            return web.json_response({"error": "invalid_fields"}, status=400)
        if any(not isinstance(p, dict) or any(not isinstance(p.get(k, ""), (str, int, float)) or len(str(p.get(k, ""))) > 100 for k in ("name", "field", "growth")) for p in planters):
            return web.json_response({"error": "invalid_fields"}, status=400)
        if any(not isinstance(k, str) or not isinstance(v, (str, int, float)) or len(k) > 40 or len(str(v)) > 40 for k, v in nectars.items()):
            return web.json_response({"error": "invalid_fields"}, status=400)
        now = time.monotonic()
        if owner in tokens.last_sent and now - tokens.last_sent[owner] < 30:
            return web.json_response({"error": "rate_limited"}, status=429)
        tokens.last_sent[owner] = now
        try:
            await bot.send_message(int(owner), format_session_stats(payload), parse_mode="HTML")
        except TelegramAPIError:
            tokens.last_sent.pop(owner, None)
            return web.json_response({"error": "delivery_failed"}, status=502)
        return web.json_response({"ok": True})

    app.router.add_post("/stats/report", report)
