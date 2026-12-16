"""Private, synthetic-only preview. Fallback only for rendering failures."""

import asyncio
import logging
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Result:
    caption: str
    png: bytes | None


class MemoryTransport:
    def __init__(self):
        self.items = []

    async def send(self, result):
        self.items.append(result)


def build(lang="ru", renderer=None):
    from .contract import normalize
    from .fixture import encode, example
    from .presentation import caption, view

    model = view(*normalize(encode(example())))
    text = caption(model, lang)
    try:
        if renderer is None:
            from .render import render

            renderer = render
        return Result(text, renderer(model))
    except Exception:
        log.exception("KK Classic demo rendering failed")
        return Result(text, None)


class Preview:
    """One bounded job, including when a caller is cancelled."""

    def __init__(self):
        self.work = None
        self.next_at = 0

    async def send(self, transport, lang):
        loop = asyncio.get_running_loop()
        if (self.work and not self.work.done()) or loop.time() < self.next_at:
            return False
        self.next_at = loop.time() + 10
        self.work = loop.run_in_executor(None, build, lang)
        try:
            result = await asyncio.shield(self.work)
        except Exception:
            log.exception("KK Classic demo unavailable")
            result = Result(
                "Демо недоступно" if lang == "ru" else "Demo unavailable", None
            )
        await transport.send(result)
        return True
