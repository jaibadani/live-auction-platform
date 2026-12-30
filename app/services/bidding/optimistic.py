import random
import time
from contextlib import AbstractContextManager, nullcontext

from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from app.domain.errors import BidRejected
from app.domain.placement import AntiSniping, BidCommand, decide
from app.infra.clock import Clock
from app.infra.models import Auction
from app.services import idempotency
from app.services.bidding.errors import BidConflict
from app.services.bidding.store import auction_values, read_state, write_bids, write_events
from app.services.replies import Reply, decided, rejected


class _LostRace(Exception):
    """Another writer changed the auction after we read it."""


class OptimisticStrategy:
    """Read without a lock, then write only if the version has not changed.

    A lost race starts again with fresh data, up to `max_attempts` times.
    """

    name = "optimistic"
    width = 1  # more would only wait for each other

    def __init__(
        self,
        sessions: sessionmaker[Session],
        sniping: AntiSniping = AntiSniping(),
        max_attempts: int = 10,
        base_delay: float = 0.002,
        max_delay: float = 0.05,
    ) -> None:
        self._sessions = sessions
        self._sniping = sniping
        self._max_attempts = max_attempts
        self._base_delay = base_delay
        self._max_delay = max_delay

    def exclusive(self, auction_id: int) -> AbstractContextManager[None]:
        return nullcontext()  # the row lock taken by the change is enough

    def execute(self, command: BidCommand, clock: Clock, key: str | None = None) -> Reply:
        for attempt in range(self._max_attempts):
            try:
                return self._attempt(command, clock, key)
            except _LostRace:
                # A random wait, longer each time, so the losers do not collide again.
                time.sleep(random.uniform(0, min(self._max_delay, self._base_delay * 2**attempt)))
        raise BidConflict

    def _attempt(self, command: BidCommand, clock: Clock, key: str | None) -> Reply:
        with self._sessions() as session:

            def handle() -> Reply:
                state = read_state(session, command.auction_id)
                now = clock()
                try:
                    decision = decide(state, command, now, self._sniping)
                except BidRejected as exc:
                    # Correct for the version we read, and nothing is written.
                    return rejected(exc)
                # The guarded update comes first. If it matches no row, nothing else has been
                # written; if it matches, it holds the row lock until the commit.
                won = session.execute(
                    update(Auction)
                    .where(Auction.id == command.auction_id, Auction.version == state.version)
                    .values(auction_values(decision.state))
                )
                if won.rowcount == 0:
                    raise _LostRace
                ids = write_bids(session, command, decision, now)
                write_events(session, command, decision, now)
                return decided(command, decision, ids)

            return idempotency.run(session, command, key, handle)
