"""Format game-session updates for Telegram."""

from html import escape


def format_session_stats(stats):
    """Return an HTML message from a validated session-statistics mapping."""
    def display(key, fallback="—"):
        value = stats.get(key)
        return escape(str(value if value is not None and value != "" else fallback))

    lines = [
        "<b>🍯 KONTURNAYA KARTA</b>",
        "",
        f"👤 <b>Игрок:</b> {display('player')}",
        f"💰 <b>Мёд:</b> {display('honey')}",
        f"🍯 <b>За сессию:</b> {display('session_honey')}",
        f"📈 <b>Мёд в час:</b> {display('honey_per_hour')}",
        f"⏱ <b>Время сессии:</b> {display('uptime')}",
    ]
    if stats.get("field"):
        lines.append(f"🌻 <b>Поле:</b> {display('field')}")
    planters = stats.get("planters") or []
    if planters:
        lines.extend(["", "<b>🪴 Плантеры</b>"])
        for planter in planters:
            name = escape(str(planter.get("name") or "Плантер"))
            field = escape(str(planter.get("field") or "—"))
            growth = escape(str(planter.get("growth") or "—"))
            lines.append(f"• <b>{name}</b> · {field} · {growth}")
    nectars = stats.get("nectars") or {}
    if nectars:
        lines.extend(["", "<b>🌿 Нектары</b>"])
        for name, duration in nectars.items():
            lines.append(f"• {escape(str(name))}: {escape(str(duration))}")
    return "\n".join(lines)
