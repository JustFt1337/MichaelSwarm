"""Public Roblox profile adapter; no OAuth credentials or game permissions."""
import asyncio
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import aiohttp

from account_link import ID_PATTERN


@dataclass(frozen=True)
class Profile:
    username: str | None = None
    display_name: str | None = None
    avatar: str | None = None


def avatar_url(value):
    if isinstance(value, str) and len(value) <= 512:
        try:
            parsed = urlsplit(value)
            if (parsed.scheme == "https" and parsed.netloc == "tr.rbxcdn.com"
                    and re.fullmatch(r"/[A-Za-z0-9_./-]+", parsed.path) and not parsed.query and not parsed.fragment):
                return value
        except ValueError:
            pass
    return None


def label(data, name):
    value = data.get(name) if isinstance(data, dict) else None
    return value[:100] if isinstance(value, str) and value.strip() else None


class PublicProfiles:
    def __init__(self, session, ttl, clock=time.monotonic):
        self.session, self.ttl, self.clock = session, ttl, clock
        self.cache = {}
        self.pending = {}
        self.retry_after = {}

    async def json(self, url, **kwargs):
        if self.retry_after.get(url.split("/")[2], 0) > self.clock():
            return None
        try:
            async with self.session.get(url, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=5), **kwargs) as reply:
                if reply.status == 429:
                    delay = reply.headers.get("Retry-After", "")
                    seconds = min(300, max(15, int(delay))) if re.fullmatch(r"[0-9]{1,5}", delay) else 30
                    self.retry_after[url.split("/")[2]] = self.clock() + seconds
                if reply.status == 200:
                    data = await reply.json()
                    if isinstance(data, dict):
                        return data
        except (aiohttp.ClientError, TimeoutError, ValueError):
            pass
        return None

    async def fetch(self, roblox_id):
        user, thumbs = await asyncio.gather(
            self.json(f"https://users.roblox.com/v1/users/{roblox_id}"),
            self.json("https://thumbnails.roblox.com/v1/users/avatar-headshot", params={
                "userIds": roblox_id, "size": "150x150", "format": "Png", "isCircular": "false",
            }),
        )
        username = display_name = avatar = None
        if user and str(user.get("id")) == roblox_id:
            username, display_name = label(user, "name"), label(user, "displayName")
        items = thumbs.get("data") if thumbs else None
        if isinstance(items, list) and items:
            item = items[0]
            if isinstance(item, dict) and str(item.get("targetId")) == roblox_id and item.get("state") == "Completed":
                avatar = avatar_url(item.get("imageUrl"))
        return Profile(username, display_name, avatar)

    def discard(self, owner):
        self.cache.pop(owner, None)
        entry = self.pending.pop(owner, None)
        if entry:
            entry[1].cancel()

    def prune(self):
        now = self.clock()
        for owner, (_, _, expiry, _) in list(self.cache.items()):
            if expiry <= now:
                self.cache.pop(owner, None)

    async def get(self, owner, roblox_id, *, refresh=False):
        if not re.fullmatch(ID_PATTERN, roblox_id):
            return None
        self.prune()
        now = self.clock()
        cached = self.cache.get(owner)
        if cached and cached[0] == roblox_id and (not refresh or cached[3] > now):
            return cached[1]
        pending = self.pending.get(owner)
        if pending and pending[0] != roblox_id:
            self.discard(owner)
            pending = None
        if pending is None:
            if len(self.pending) >= 10:
                return None
            pending = roblox_id, asyncio.create_task(self.fetch(roblox_id))
            self.pending[owner] = pending
        task = pending[1]
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled():
                return None  # Deletion invalidated an in-flight lookup.
            raise
        if self.pending.get(owner) is pending:
            self.pending.pop(owner)
            end = self.clock()
            ttl = self.ttl if all((result.username, result.display_name, result.avatar)) else min(15, self.ttl)
            if len(self.cache) >= 1000:
                self.cache.pop(next(iter(self.cache)))
            self.cache[owner] = (roblox_id, result, end + ttl, end + min(10, ttl))
        return result
