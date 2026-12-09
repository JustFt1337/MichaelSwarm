"""Consent/document configuration and owner-bound single-use UI actions."""
import asyncio
import re
import secrets
import time
from urllib.parse import urlsplit

import aiohttp

BASE = "https://github.com/JustFt1337/MichaelSwarm-legal/blob/main"
PRIVACY_URL = f"{BASE}/privacy.md"
TERMS_URL = f"{BASE}/terms.md"
SUPPORT = "tochnonesupersecretnayapochta@gmail.com"
DEVELOPER = "6ImToGoodForYou7"


def document_url(value):
    try:
        url = urlsplit(value)
        if (not re.search(r"\s", value) and len(value) <= 512 and url.scheme == "https"
                and url.hostname and url.username is None and not url.fragment and not url.query):
            return value
    except ValueError:
        pass
    raise ValueError("URL документов должны быть публичными HTTPS-ссылками без query и fragment.")


class Documents:
    def __init__(self, session, privacy, terms):
        self.session, self.privacy, self.terms = session, privacy, terms
        self.result = None
        self.lock = asyncio.Lock()

    async def reachable(self, url):
        try:
            async with self.session.get(url, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=4)) as response:
                return response.status == 200 and response.content_type in {"text/html", "application/xhtml+xml"}
        except (aiohttp.ClientError, TimeoutError, ValueError):
            return False

    async def available(self):
        async with self.lock:
            if self.result and self.result[1] > time.monotonic():
                return self.result[0]
            result = all(await asyncio.gather(self.reachable(self.privacy), self.reachable(self.terms)))
            self.result = result, time.monotonic() + (300 if result else 30)
            return result


class Actions:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.pending = {}

    def prune(self):
        for owner, item in list(self.pending.items()):
            if item[2] <= self.clock():
                self.pending.pop(owner, None)

    def cancel(self, owner):
        self.pending.pop(owner, None)

    def issue(self, owner, action):
        self.prune()
        if len(self.pending) >= 1000 and owner not in self.pending:
            return None
        ticket = secrets.token_urlsafe(18)
        self.pending[owner] = (action, ticket, self.clock() + 300)
        return ticket

    def check(self, owner, action, ticket, *, consume=False):
        self.prune()
        item = self.pending.get(owner)
        if not item or item[:2] != (action, ticket):
            return False
        if consume:
            self.cancel(owner)
        return True
