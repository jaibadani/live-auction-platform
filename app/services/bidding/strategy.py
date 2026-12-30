"""The interface that every way of handling concurrent bids implements."""

from contextlib import AbstractContextManager
from datetime import timedelta
from functools import lru_cache
from typing import Protocol

from app.domain.placement import AntiSniping, BidCommand
from app.infra.clock import Clock
from app.infra.db import get_sessionmaker
from app.infra.redis import get_redis
from app.infra.settings import get_settings
from app.services.replies import Reply


class BidStrategy(Protocol):
    name: str
    # How many bids on one auction are worth running at the same time.
    width: int

    def execute(self, command: BidCommand, clock: Clock, key: str | None = None) -> Reply:
        """Apply the command once. The strategy owns its transactions.

        `key` is the client's Idempotency-Key. Rule violations come back as a 409 reply.
        Raises NotFound or BidConflict, in which case nothing was saved.
        """
        ...

    def exclusive(self, auction_id: int) -> AbstractContextManager[None]:
        """Hold around any other change to an auction, such as closing it."""
        ...


def get_strategy(name: str | None = None) -> BidStrategy:
    """All processes that share a database must use the same strategy."""
    return _build(name or get_settings().bid_strategy)


@lru_cache
def _build(name: str) -> BidStrategy:
    from app.services.bidding.lua import LuaStrategy
    from app.services.bidding.optimistic import OptimisticStrategy
    from app.services.bidding.pessimistic import PessimisticStrategy

    settings, sessions = get_settings(), get_sessionmaker()
    sniping = AntiSniping(
        window=timedelta(seconds=settings.anti_snipe_window_seconds),
        extension=timedelta(seconds=settings.anti_snipe_extension_seconds),
        max_total=timedelta(seconds=settings.anti_snipe_max_total_seconds),
    )
    match name:
        case "pessimistic":
            return PessimisticStrategy(sessions, sniping)
        case "optimistic":
            return OptimisticStrategy(sessions, sniping)
        case "lua":
            return LuaStrategy(sessions, get_redis(), sniping)
        case other:
            raise ValueError(f"unknown bid strategy: {other}")
