from contextlib import AbstractContextManager, nullcontext

from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from app.domain.errors import BidRejected
from app.domain.placement import AntiSniping, BidCommand, decide
from app.infra.clock import Clock
from app.infra.models import Auction
from app.services import idempotency
from app.services.bidding.store import auction_values, read_state, write_bids, write_events
from app.services.replies import Reply, decided, rejected


class PessimisticStrategy:
    """Lock the auction row, then read, decide and write while nobody else can."""

    name = "pessimistic"
    width = 1  # more would only wait for each other

    def __init__(
        self, sessions: sessionmaker[Session], sniping: AntiSniping = AntiSniping()
    ) -> None:
        self._sessions = sessions
        self._sniping = sniping

    def exclusive(self, auction_id: int) -> AbstractContextManager[None]:
        return nullcontext()  # the row lock taken by the change is enough

    def execute(self, command: BidCommand, clock: Clock, key: str | None = None) -> Reply:
        with self._sessions() as session:

            def handle() -> Reply:
                state = read_state(session, command.auction_id, lock=True)
                # Read the clock after the wait for the lock. A bid that was sent in time but
                # reached the front of the queue after the end is too late.
                now = clock()
                try:
                    decision = decide(state, command, now, self._sniping)
                except BidRejected as exc:
                    return rejected(exc)
                session.execute(
                    update(Auction)
                    .where(Auction.id == command.auction_id)
                    .values(auction_values(decision.state))
                )
                ids = write_bids(session, command, decision, now)
                write_events(session, command, decision, now)
                return decided(command, decision, ids)

            return idempotency.run(session, command, key, handle)
