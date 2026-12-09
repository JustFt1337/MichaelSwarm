"""OAuth callback for Roblox; Telegram remains on long polling."""
import html
import logging

import aiohttp
from aiohttp import web

from account_link import OAUTH_BASE, OAUTH_PATH


def page(text, *, status=200, link=None):
    body = '<!doctype html><html lang="ru"><meta charset="utf-8">'
    body += '<meta name="viewport" content="width=device-width, initial-scale=1">'
    body += f'<title>Привязка Roblox</title><p>{html.escape(text)}</p>'
    if link:
        body += f'<p><a href="{html.escape(link, quote=True)}">Подтвердить в Telegram</a></p>'
    return web.Response(text=body, content_type="text/html", status=status, headers={
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    })


class OAuthError(Exception):
    pass


async def fetch_roblox_id(session, links, secret, code, verifier):
    async with session.post(f"{OAUTH_BASE}/token", data={
        "grant_type": "authorization_code", "client_id": links.client_id,
        "client_secret": secret, "code": code, "code_verifier": verifier,
        "redirect_uri": links.redirect_uri,
    }, allow_redirects=False) as response:
        if response.status != 200:
            raise OAuthError(f"token HTTP {response.status}")
        data = await response.json()
    token = data.get("access_token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token:
        raise OAuthError("missing access token")
    async with session.get(f"{OAUTH_BASE}/userinfo", headers={"Authorization": f"Bearer {token}"},
                           allow_redirects=False) as response:
        if response.status != 200:
            raise OAuthError(f"userinfo HTTP {response.status}")
        data = await response.json()
    return data.get("sub") if isinstance(data, dict) else None


def login_app(links, secret, session, bot_username):
    async def callback(request):
        states = request.query.getall("state", [])
        codes = request.query.getall("code", [])
        if len(states) != 1 or len(codes) > 1:
            return page("Некорректная ссылка. Начни привязку заново в боте.", status=400)
        state = states[0]
        attempt = links.take_state(state)
        if not attempt:
            return page("Ссылка истекла или уже использована. Начни привязку заново в боте.", status=400)
        if "error" in request.query or not codes or not codes[0]:
            return page("Вход в Roblox не завершён. Начни привязку заново в боте.", status=400)
        try:
            roblox_id = await fetch_roblox_id(session, links, secret, codes[0], attempt.verifier)
        except (OAuthError, aiohttp.ClientError, TimeoutError, ValueError) as exc:
            # Never log a URL with query parameters, tokens, or response bodies.
            reason = str(exc) if isinstance(exc, OAuthError) else type(exc).__name__
            logging.warning("Roblox login failed: %s", reason)
            return page("Не удалось подтвердить вход в Roblox. Попробуй ещё раз из бота.", status=502)
        ticket = links.stage_confirmation(state, roblox_id)
        if not ticket:
            return page("Не удалось завершить вход. Начни привязку заново в боте.", status=400)
        return page(f"Roblox-аккаунт {roblox_id}. Если это твой аккаунт, подтверди привязку в Telegram.",
                    link=f"https://t.me/{bot_username}?start=link_{ticket}")

    async def health(_request):
        return web.Response(text="OK")

    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get(OAUTH_PATH, callback, allow_head=False)
    return app


async def start_login_server(links, secret, session, bot_username, port):
    runner = web.AppRunner(login_app(links, secret, session, bot_username), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", port).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner
