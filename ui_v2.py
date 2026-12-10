"""Rich Telegram screens and private, theme-aware profile widgets."""
import asyncio
import base64
import logging
import re
import zlib
from html import escape
from io import BytesIO

import aiohttp
from PIL import Image, ImageOps
from aiogram.exceptions import TelegramBadRequest, TelegramNotFound
from aiogram.types import InputRichMessage

from roblox_profile import avatar_url

logger = logging.getLogger(__name__)
MAX_AVATAR_BYTES = 256 * 1024
MAX_HTML = 32768
MAX_COMPRESSED = 4096
REJECTED = (TelegramBadRequest, TelegramNotFound)


def rich_html(name, text):
    """Build rich HTML only from the already escaped, trusted menu text."""
    sections = text.split("\n\n")
    title = sections[0].replace("<b>", "").replace("</b>", "").replace("\n", " ")
    result = [f"<h3>{title}</h3>"]
    for index, part in enumerate(sections[1:]):
        if (name == "shop" and index == 1) or (name == "profile" and index == len(sections) - 2) or (name == "faq" and index):
            result.append("<hr/>")
        if name in {"shop", "profile"} and index == len(sections) - 2:
            result.append(f"<footer>{part}</footer>")
        elif name in {"stats_game", "stats_macro"} and index == len(sections) - 2:
            result.append(f"<footer>{part}</footer>")
        else:
            result.append("<p>" + part.replace("\n", "<br>") + "</p>")
    return "".join(result)


def widget_fits(html):
    raw = html.encode("utf-8")
    return len(raw) <= MAX_HTML and len(zlib.compress(raw, 9)) <= MAX_COMPRESSED


def encode_avatar(raw):
    """Decode bounded image data and produce a small, metadata-free JPEG."""
    if not raw or len(raw) > MAX_AVATAR_BYTES:
        return None
    try:
        with Image.open(BytesIO(raw)) as source:
            if source.format not in {"PNG", "JPEG", "WEBP"} or max(source.size) > 512:
                return None
            rgba = source.convert("RGBA")
            for size, quality in ((64, 60), (48, 48), (32, 38)):
                square = ImageOps.fit(rgba, (size, size))
                canvas = Image.new("RGB", square.size, "#f1f1f1")
                canvas.paste(square, mask=square.getchannel("A"))
                out = BytesIO()
                canvas.save(out, format="JPEG", quality=quality, optimize=True)
                if out.tell() <= 2100:
                    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    return None


async def compact_avatar(session, url):
    """Only download a validated Roblox CDN URL, with no redirects."""
    if not avatar_url(url):
        return None
    try:
        async with session.get(url, allow_redirects=False,
                               timeout=aiohttp.ClientTimeout(total=4)) as response:
            if response.status != 200 or (response.content_length or 0) > MAX_AVATAR_BYTES:
                return None
            raw = bytearray()
            async for chunk in response.content.iter_chunked(8192):
                raw.extend(chunk)
                if len(raw) > MAX_AVATAR_BYTES:
                    return None
        return await asyncio.to_thread(encode_avatar, bytes(raw))
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return None


PROFILE_CSS = """<style>
h3{margin:0 0 8px;font-size:1.08em}
.identity{display:flex;align-items:center;gap:10px}
.avatar{width:64px;height:64px;border-radius:12px;object-fit:cover;flex-shrink:0;background:var(--tg-theme-secondary-bg-color)}
.placeholder{display:flex;align-items:center;justify-content:center;font-size:28px}
.info{flex:1;min-width:0;overflow-wrap:anywhere}
.hint{color:var(--tg-theme-hint-color);font-size:.88em}
.status{color:var(--tg-theme-accent-text-color);font-size:.88em;margin-top:4px}
hr{border:0;border-top:1px solid var(--tg-theme-section-separator-color);margin:10px 0}
.line{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap}
</style>"""


def profile_widget(profile, avatar=None):
    display = escape((getattr(profile, "display_name", None) or
                      getattr(profile, "username", None) or "Игрок")[:100])
    username = getattr(profile, "username", None)
    handle = f"@{escape(username[:100])}" if username else "Имя пока недоступно"
    placeholder = '<div class="avatar placeholder">👤</div>'
    image = placeholder
    if avatar and avatar.startswith("data:image/jpeg;base64,"):
        image = f'<img class="avatar" src="{escape(avatar, quote=True)}" alt="Roblox">'
    body = (f'<h3>👤 Мой профиль</h3><div class="identity">{image}'
            f'<div class="info"><b>{display}</b><div class="hint">{handle}</div>'
            '<div class="status">✓ Аккаунт Roblox привязан</div></div></div>'
            '<hr><div class="line"><span>Пропуск в игру</span>'
            '<span class="hint">Продажи закрыты</span></div>')
    html = PROFILE_CSS + body
    if not widget_fits(html):
        html = PROFILE_CSS + body.replace(image, placeholder, 1)
    return html if widget_fits(html) else None


def media_panel(message):
    return bool(getattr(message, "photo", None) or getattr(message, "widget", None))


async def retire_panel(message):
    """Only remove old navigation after a replacement was sent successfully."""
    try:
        await message.delete()
    except REJECTED:
        try:
            await message.edit_reply_markup(reply_markup=None)
        except REJECTED:
            pass


async def try_rich(message, html, markup, *, edit=False):
    rich = InputRichMessage(html=html)
    try:
        if edit and not media_panel(message):
            await message.edit_text(rich_message=rich, parse_mode=None, reply_markup=markup)
        else:
            await message.answer_rich(rich_message=rich, reply_markup=markup)
            if edit:
                await retire_panel(message)
        return True
    except REJECTED as exc:
        if edit and "message is not modified" in str(exc).lower():
            return True
        logger.info("Rich message unavailable; using classic screen.")
        return False


def widget_error(exc):
    """Emit only allowlisted error categories; never log API payloads or user data."""
    raw = str(getattr(exc, "message", ""))
    # Telegram sometimes provides a stable uppercase API error identifier.
    code = re.search(r"\b(?:INPUT_MEDIA_WIDGET|WIDGET|BOT_WIDGET|CHAT_WIDGET|MEDIA_WIDGET)_[A-Z_]{2,64}\b", raw)
    if code:
        return code.group(0)
    detail = raw.lower()
    for words, label in (
        (("too_large", "too large", "too long"), "size_limit"),
        (("not supported", "unsupported", "not available", "not enabled", "not allowed",
          "forbidden", "unknown method", "method not found"), "feature_unavailable"),
        (("html", "parse", "invalid widget", "widget_invalid"), "invalid_widget"),
        (("reply markup", "reply_markup", "keyboard"), "invalid_keyboard"),
        (("width", "height"), "invalid_dimensions"),
    ):
        if any(word in detail for word in words):
            return label
    return type(exc).__name__


def simple_profile_widget(profile, avatar=None):
    """Second attempt with fewer CSS rules, retaining the actual avatar."""
    display = escape((getattr(profile, "display_name", None) or
                      getattr(profile, "username", None) or "Игрок")[:100])
    username = getattr(profile, "username", None)
    handle = f"@{escape(username[:100])}" if username else "Имя пока недоступно"
    icon = '<div style="width:56px;font-size:30px;text-align:center">👤</div>'
    if avatar and avatar.startswith("data:image/jpeg;base64,"):
        icon = f'<img src="{escape(avatar, quote=True)}" style="width:56px;height:56px;border-radius:10px">'
    html = ('<b>👤 Мой профиль</b><div style="display:flex;align-items:center;gap:8px;margin-top:8px">'
            f'{icon}<div style="flex:1;min-width:0;overflow-wrap:anywhere"><b>{display}</b>'
            f'<br><span style="color:var(--tg-theme-hint-color)">{handle}</span>'
            '<br>✓ Roblox привязан</div></div><hr>'
            '<span style="color:var(--tg-theme-hint-color)">Пропуск: продажи закрыты</span>')
    return html if widget_fits(html) else None


async def try_profile_widget(message, html, caption, markup, *, edit=False, retry_html=None):
    if not html:
        return False
    # Request a consistent logical width. The Telegram client may clamp it.
    # Caption is plain text; omit redundant flags on the retry.
    for index, candidate in enumerate((html, retry_html)):
        if not candidate:
            continue
        try:
            options = dict(chat_id=message.chat.id, html=candidate, width=340,
                           caption=caption, parse_mode=None, reply_markup=markup)
            if index == 0:
                options.update(allow_queries=False, is_shared=False, protect_content=True)
            sent = await message.bot.send_widget(**options)
            if not getattr(sent, "widget", None):
                # Successful method response should contain a Widget. Avoid sending a
                # second card before retiring a returned non-widget message.
                await retire_panel(sent)
                print("[MichaelSwarm/UI] sendWidget returned no widget", flush=True)
                continue
        except REJECTED as exc:
            print(f"[MichaelSwarm/UI] sendWidget attempt {index + 1}: {widget_error(exc)}", flush=True)
            continue
        if edit:
            await retire_panel(message)
        return True
    return False
