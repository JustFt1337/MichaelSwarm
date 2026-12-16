"""OAuth callback for Roblox; Telegram remains on long polling."""
import asyncio
import html
import logging
import re
import time
from collections import deque

import aiohttp
import jwt
from aiohttp import web

from account_link import ID_PATTERN, OAUTH_BASE, OAUTH_PATH, TICKET_PATTERN

ISSUER = "https://apis.roblox.com/oauth/"
MAX_REQUEST_BYTES = 3 * 1024 * 1024


PAGE_CSS = """
:root{color-scheme:dark;--gold:#ffd66b;--muted:#acb2bf;--panel:#1b1e26}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;
font:16px/1.55 system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
color:#f6f6f4;background:radial-gradient(ellipse at 50% 0,#383020 0,#11131a 50%,#101117 100%)}
main{width:100%;max-width:460px;padding:32px 26px;border:1px solid #ffffff18;
background:var(--panel);border-radius:24px;box-shadow:0 20px 64px #0006;text-align:center}
.brand{display:flex;justify-content:center;align-items:center;gap:9px;
font-weight:800;letter-spacing:.1em;font-size:13px;color:var(--gold);margin-bottom:30px}
.mark{font-size:25px;letter-spacing:0}
.icon{display:grid;place-items:center;margin:0 auto 20px;width:72px;height:72px;
font-size:36px;border:1px solid #ffffff20;border-radius:22px;background:#313540;color:var(--gold)}
.success .icon{color:#8fe8b4;background:#213d31}
h1{font-size:clamp(23px,6vw,30px);line-height:1.2;margin:0 0 14px}
p{margin:0 0 18px;color:var(--muted);overflow-wrap:anywhere}
a{display:block;border-radius:13px;background:var(--gold);color:#17130b;
text-decoration:none;font-weight:750;padding:13px 16px;margin-top:22px}
a:focus-visible{outline:3px solid white;outline-offset:4px}
.hint{font-size:13px;margin:15px 0 0}
footer{border-top:1px solid #ffffff12;margin-top:28px;padding-top:18px;
font-size:12px;color:var(--muted)}
"""


def page(text, *, status=200, link=None):
    body = '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
    body += '<meta name="viewport" content="width=device-width, initial-scale=1">'
    body += '<title>Michael Swarm · Привязка Roblox</title>'
    if link:
        # Navigate only after the existing verified, owner-bound ticket was issued.
        body += f'<meta http-equiv="refresh" content="1;url={html.escape(link, quote=True)}">'
    body += f'<style>{PAGE_CSS}</style></head><body>'
    body += '<main class="success">' if link else '<main class="error">'
    body += '<div class="brand"><span class="mark" aria-hidden="true">🐝</span>MICHAEL SWARM</div>'
    body += '<div class="icon" aria-hidden="true">✓</div>' if link else '<div class="icon" aria-hidden="true">!</div>'
    body += '<h1>Вход в Roblox выполнен</h1>' if link else '<h1>Не удалось завершить вход</h1>'
    body += f'<p>{html.escape(text)}</p>'
    if link:
        body += f'<a href="{html.escape(link, quote=True)}" rel="noreferrer">Вернуться в Telegram →</a>'
        body += '<p class="hint">Если переход не произошёл автоматически, нажмите кнопку.</p>'
    body += '<footer>Безопасная привязка аккаунта · Roblox OAuth 2.0</footer></main></body></html>'
    return web.Response(text=body, content_type="text/html", status=status, headers={
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        "X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex, nofollow",
    })

class OAuthError(Exception):
    def __init__(self, status=0):
        self.status = status


class Provider:
    def __init__(self, session, links, secret):
        self.session, self.links, self.secret = session, links, secret
        self.keys = {}
        self.keys_expire = self.next_fetch = 0
        self.keys_lock = asyncio.Lock()
        self.starts = deque()
        self.active = 0
        self.retry_at = 0

    def admit(self):
        now = time.monotonic()
        while self.starts and self.starts[0] <= now - 60:
            self.starts.popleft()
        if self.active >= 8 or len(self.starts) >= 60 or self.retry_at > now:
            return False
        self.starts.append(now)
        self.active += 1
        return True

    async def request(self, method, path, **kwargs):
        async with method(f"{OAUTH_BASE}/{path}", allow_redirects=False, **kwargs) as response:
            if response.status != 200:
                raise OAuthError(response.status)
            data = await response.json()
            if not isinstance(data, dict):
                raise OAuthError()
            return data

    async def validate_id_token(self, value, nonce):
        if not isinstance(value, str) or len(value) > 8192:
            raise OAuthError()
        header = jwt.get_unverified_header(value)
        kid = header.get("kid")
        if header.get("alg") != "ES256" or not isinstance(kid, str) or not 1 <= len(kid) <= 128:
            raise OAuthError()
        async with self.keys_lock:
            now = time.monotonic()
            if (self.keys_expire <= now or kid not in self.keys) and self.next_fetch <= now:
                self.next_fetch = now + 15
                claims = await self.request(self.session.get, "certs")
                keys = claims.get("keys")
                if not isinstance(keys, list) or len(keys) > 32:
                    raise OAuthError()
                self.keys = {jwk["kid"]: jwk for jwk in keys if isinstance(jwk, dict)
                             and jwk.get("kty") == "EC" and jwk.get("crv") == "P-256"
                             and isinstance(jwk.get("kid"), str) and jwk.get("use", "sig") == "sig"}
                self.keys_expire = now + 300
            key = self.keys.get(kid) if self.keys_expire > now else None
        if not key:
            raise OAuthError()
        claims = jwt.decode(value, jwt.PyJWK.from_dict(key, algorithm="ES256").key, algorithms=["ES256"],
                            audience=self.links.client_id, issuer=ISSUER, leeway=30,
                            options={"require": ["sub", "iss", "aud", "exp", "iat", "nonce"]})
        audience = claims["aud"]
        if (claims["nonce"] != nonce or ("azp" in claims and claims["azp"] != self.links.client_id)
                or (isinstance(audience, list) and len(audience) > 1 and claims.get("azp") != self.links.client_id)):
            raise OAuthError()
        return claims["sub"]

    async def identify(self, code, attempt):
        data = await self.request(self.session.post, "token", data={
            "grant_type": "authorization_code", "client_id": self.links.client_id,
            "client_secret": self.secret, "code": code, "code_verifier": attempt.verifier,
            "redirect_uri": self.links.redirect_uri,
        })
        token = data.get("access_token")
        if not isinstance(token, str) or not token or len(token) > 8192:
            raise OAuthError()
        # Roblox's documented bearer/UserInfo flow can omit id_token. If issued,
        # validate it as OIDC and require the same subject in UserInfo.
        id_subject = await self.validate_id_token(data["id_token"], attempt.nonce) if "id_token" in data else None
        user = await self.request(self.session.get, "userinfo", headers={"Authorization": f"Bearer {token}"})
        subject = user.get("sub")
        if (not isinstance(subject, str) or not re.fullmatch(ID_PATTERN, subject)
                or (id_subject is not None and subject != id_subject)):
            raise OAuthError()
        return subject


async def health(_request):
    return web.Response(text="OK")


def login_app(links, secret, session, bot_username):
    provider = Provider(session, links, secret)

    async def callback(request):
        states = request.query.getall("state", [])
        codes = request.query.getall("code", [])
        if len(states) != 1 or not re.fullmatch(TICKET_PATTERN, states[0]) or len(codes) > 1:
            return page("Некорректная ссылка. Начни привязку заново в боте.", status=400)
        state = states[0]
        attempt = links.take_state(state)
        if not attempt:
            return page("Ссылка истекла или уже использована. Начни привязку заново в боте.", status=400)
        try:
            if "error" in request.query or not codes or not 1 <= len(codes[0]) <= 2048:
                return page("Вход в Roblox не завершён. Начни привязку заново в боте.", status=400)
            if not provider.admit():
                return page("Слишком много запросов. Попробуй начать привязку позже.", status=429)
            try:
                subject = await provider.identify(codes[0], attempt)
            finally:
                provider.active -= 1
            ticket = links.stage_confirmation(state, subject)
            if not ticket:
                return page("Не удалось завершить вход. Начни привязку заново в боте.", status=400)
            return page("Вход завершён. Проверь аккаунт и подтверди привязку в Telegram.",
                        link=f"https://t.me/{bot_username}?start=link_{ticket}")
        except (OAuthError, aiohttp.ClientError, TimeoutError, ValueError, TypeError, jwt.PyJWTError) as exc:
            if isinstance(exc, OAuthError) and exc.status == 429:
                provider.retry_at = time.monotonic() + 30
            logging.getLogger(__name__).warning("Вход Roblox не завершён; данные запроса не записаны.")
            return page("Не удалось подтвердить вход в Roblox. Попробуй ещё раз из бота.", status=502)
        finally:
            if links.attempts.get(state) is attempt:
                links.attempts.pop(state, None)

    app = web.Application(client_max_size=MAX_REQUEST_BYTES)
    app.router.add_get("/", health)
    app.router.add_get(OAUTH_PATH, callback, allow_head=False)
    return app


def health_app():
    """Health-only app used when Konturnaya Karta is enabled without OAuth."""
    app = web.Application(client_max_size=MAX_REQUEST_BYTES)
    app.router.add_get("/", health)
    return app


async def start_web_server(app, port):
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", port).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner


async def start_login_server(links, secret, session, bot_username, port):
    return await start_web_server(login_app(links, secret, session, bot_username), port)
