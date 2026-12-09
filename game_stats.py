"""Integration boundary for future first-party, read-only game statistics."""
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class GameStats:
    level: int | None = None
    experience: int | None = None
    achievements: tuple[str, ...] = ()
    wins: int | None = None


class GameStatsProvider(Protocol):
    async def read(self, roblox_id: str) -> GameStats | None:
        """Read data only from the configured first-party universe, if it exists."""
        ...
