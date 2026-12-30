"""The background work of a small installation, in one thread of the API process.

It does what the scheduler, the relay, the notifier and the escrow worker do, without Kafka.
Events still go through the outbox: they are handed to the same handlers, in order, at least
once. The handlers accept repeats, so running this in several processes is safe too.

The thread works while somebody uses the process and rests otherwise. A resting process sends
nothing over the network, which lets a host put it to sleep. Whatever became due in the
meantime is done after waking up.
"""

import logging
import threading
import time
from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.domain.events import AUCTION_EVENTS
from app.infra.clock import Clock, utcnow
from app.infra.consumer import Handler, Received
from app.infra.db import get_sessionmaker
from app.infra.models import OutboxEvent
from app.services import auctions, escrow
from app.workers import escrow as escrow_worker
from app.workers import notifier

log = logging.getLogger(__name__)
HANDLERS: tuple[Handler, ...] = (escrow_worker.handle, notifier.handle)


class LocalWorkers:
    def __init__(
        self,
        awake_seconds: float = 180,
        *,
        poll_seconds: float = 0.25,
        attempts: int = 5,
        handlers: tuple[Handler, ...] = HANDLERS,
        clock: Clock = utcnow,
    ) -> None:
        self._sessions: sessionmaker[Session] = get_sessionmaker()
        self._awake_seconds, self._poll_seconds = awake_seconds, poll_seconds
        self._attempts, self._handlers, self._clock = attempts, handlers, clock
        self._failures: Counter[int] = Counter()  # by event
        self._payer = escrow.EscrowRunner(
            self._sessions, escrow.WalletPayments(self._sessions), clock
        )
        self._awake_until = 0.0
        self._awake, self._stop = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._run, name="local-workers", daemon=True)
        self._thread.start()

    def wake(self) -> None:
        self._awake_until = time.monotonic() + self._awake_seconds
        self._awake.set()

    def close(self) -> None:
        self._stop.set()
        self._awake.set()
        self._thread.join(10)

    def run_once(self) -> bool:
        """Returns whether there was anything to do."""
        with self._sessions() as session:
            changed = auctions.run_schedule(session, self._clock())
        delivered = self._deliver()
        paid = self._payer.run_once()
        return bool(changed or delivered or paid)

    def _run(self) -> None:
        while not self._stop.is_set():
            if time.monotonic() >= self._awake_until:
                self._awake.clear()
                if time.monotonic() >= self._awake_until:  # nobody woke us just now
                    self._awake.wait()
                continue
            try:
                worked = self.run_once()
            except Exception:
                log.exception("background work failed; trying again")
                self._stop.wait(2)
                continue
            if not worked:
                self._stop.wait(self._poll_seconds)

    def _deliver(self, limit: int = 100) -> int:
        """Hand out unpublished events, oldest first. Stops at one that fails, so that later
        events cannot overtake it."""
        with self._sessions() as session:
            waiting = session.scalars(
                select(OutboxEvent)
                .where(OutboxEvent.published_at.is_(None))
                .order_by(OutboxEvent.id)
                .limit(limit)
            ).all()
            for done, row in enumerate(waiting):
                if row.topic == AUCTION_EVENTS and not self._handle(row):
                    return done
                row.published_at = func.now()
                session.commit()
        return len(waiting)

    def _handle(self, row: OutboxEvent) -> bool:
        event = Received(str(row.event_id), row.type, row.created_at.isoformat(), row.payload)
        try:
            for handle in self._handlers:
                handle(event)
        except Exception as exc:
            self._failures[row.id] += 1
            log.warning("%s %s: %r", event.type, event.event_id, exc)
            if self._failures[row.id] < self._attempts:
                return False
            log.error("gave up on %s %s", event.type, event.event_id)
        self._failures.pop(row.id, None)
        return True
