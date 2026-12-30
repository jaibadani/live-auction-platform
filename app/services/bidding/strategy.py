"""The interface that every way of handling concurrent bids implements."""

from functools import lru_cache
from typing import Protocol

from app.domain.placement import BidCommand
from app.infra.clock import Clock
from app.infra.db import get_sessionmaker
from app.infra.settings import get_settings
from app.services.replies import Reply


class BidStrategy(Protocol):
    name: str

    def execute(self, command: BidCommand, clock: Clock, key: str | None = None) -> Reply:
        """Apply the command once. The strategy owns its transactions.

        `key` is the client's Idempotency-Key. Rule violations come back as a 409 reply.
        Raises NotFound or BidConflict, in which case nothing was saved.
        """
        ...


@lru_cache
def get_strategy(name: str | None = None) -> BidStrategy:
    """All processes that share a database must use the same strategy."""
    from app.services.bidding.optimistic import OptimisticStrategy
    from app.services.bidding.pessimistic import PessimisticStrategy

    strategies = {"pessimistic": PessimisticStrategy, "optimistic": OptimisticStrategy}
    return strategies[name or get_settings().bid_strategy](get_sessionmaker())
