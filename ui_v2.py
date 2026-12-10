"""Rich Telegram screens and private, theme-aware profile widgets."""
import asyncio
import base64
import logging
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
        if index and name in {"shop", "profile", "faq", "stats_game", "stats_macro"}:
            result.append("<hr/>")
        if name == "shop" and index == len(sections) - 2:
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
h3{margin:0 0 12px;font-size:1.08em}
.identity{display:flex;align-items:center;gap:12px}
.avatar{width:64px;height:64px;border-radius:12px;object-fit:cover;flex-shrink:0;background:var(--tg-theme-secondary-bg-color)}
.placeholder{display:flex;align-items:center;justify-content:center;font-size:28px}
.info{flex:1;min-width:0;overflow-wrap:anywhere}
.hint{color:var(--tg-theme-hint-color);font-size:.88em}
.status{color:var(--tg-theme-accent-text-color);font-size:.88em;margin-top:4px}
hr{border:0;border-top:1px solid var(--tg-theme-section-separator-color);margin:14px 0}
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


async def try_profile_widget(message, html, caption, markup, *, edit=False):
    if not html:
        return False
    try:
        await message.bot.send_widget(chat_id=message.chat.id, html=html,
                                      caption=caption, parse_mode="HTML",
                                      reply_markup=markup, allow_queries=False,
                                      is_shared=False, protect_content=True)
    except REJECTED:
        logger.info("Profile widget unavailable; using text profile.")
        return False
    if edit:
        await retire_panel(message)
    return True
