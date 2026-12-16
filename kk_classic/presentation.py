from datetime import UTC, datetime
from decimal import Decimal

from .metrics import shares

DASH = "—"


def compact(n, places=2, plus=False):
    if n is None:
        return DASH
    for exponent, suffix in [
        (18, "Qi"),
        (15, "Qa"),
        (12, "T"),
        (9, "B"),
        (6, "M"),
        (3, "K"),
        (0, ""),
    ]:
        if abs(n) >= 10**exponent or not exponent:
            value = f"{Decimal(n) / 10**exponent:.{places}f}"
            if "." in value:
                value = value.rstrip("0").rstrip(".")
            return (
                ("+" if plus and n > 0 else "")
                + value
                + (" " + suffix if suffix else "")
            )


def clock(t):
    return datetime.fromtimestamp(t, UTC).strftime("%H:%M:%S" if t % 60 else "%H:%M")


def elapsed(t):
    if t is None:
        return DASH
    return (f"{t // 3600}:" if t >= 3600 else "") + f"{t // 60 % 60:02}:{t % 60:02}"


def view(data, m):
    start = data["start"]
    return dict(
        data,
        **m,
        hour=elapsed(data["width"]),
        duration_text=elapsed(data["duration"]),
        period=clock(start) + "–" + clock(start + data["width"]) + " UTC",
        date=datetime.fromtimestamp(start, UTC).strftime("%d.%m.%Y"),
        split=shares(m["phases"]),
        session_split=shares(data["session"]["phase_s"]),
    )


def caption(v, lang="ru"):
    ru = lang == "ru"

    def num(x, p=2, plus=False):
        result = compact(x, p, plus)
        return result.replace(".", ",") if ru else result

    def tr(a, b):
        return a if ru else b

    c = v["counters"]
    label = tr("ДЕМО", "DEMO")
    if v["partial"]:
        label += tr(" · неполное окно", " · partial window")
    return "\n".join(
        [
            f"🍯 Konturnaya Karta  ·  {label}",
            f"{v['date']}  ·  {v['period']}",
            "",
            f"{tr('Изменение баланса', 'Balance change')}   {num(v['net'], 2, True)}",
            f"{tr('Темп', 'Rate')}   {num(v['rate'])}/{tr('с', 's')}   ·   {tr('Баланс', 'Balance')}   {num(v['balance'], 4)}",
            f"{tr('Покрытие Honey', 'Honey coverage')}   {num(v['coverage'] * 100)}%",
            "",
            "  ·  ".join(
                f"{name} {elapsed(v['phases'][key])}"
                for name, key in zip(
                    tr(
                        ["Сбор", "Конвертация", "Прочее", "Пауза", "Нет данных"],
                        ["Gather", "Convert", "Other", "Paused", "Unknown"],
                    ),
                    v["phases"],
                )
                if v["phases"][key]
            ),
            f"🎟 {tr('Билеты', 'Tickets')} {num(c['tickets_net'], plus=True)}   ·   {tr('Боссы', 'Bosses')} {num(c['boss'])}   ·   {tr('Мобы', 'Bugs')} {num(c['bug'])}",
            tr("Синтетические данные · KK Classic", "Synthetic data · KK Classic"),
        ]
    )
