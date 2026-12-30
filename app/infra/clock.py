from collections.abc import Callable
from datetime import UTC, datetime

Clock = Callable[[], datetime]


def utcnow() -> datetime:
    return datetime.now(UTC)


async def get_clock() -> Clock:
    """FastAPI dependency, overridden in tests to control time."""
    return utcnow
