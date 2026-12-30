"""Run the escrow sagas. Run: python -m app.workers.escrow [--replay-dead-letters]"""

import logging
import sys
import threading
from collections.abc import Callable
from datetime import datetime

from sqlalchemy.orm import Session

from app.domain.events import AUCTION_CLOSED, AUCTION_EVENTS
from app.infra import health, metrics
from app.infra.clock import utcnow
from app.infra.consumer import EventConsumer, Received, replay_dead_letters
from app.infra.db import get_sessionmaker
from app.services import escrow
from app.workers import runtime

GROUP = "escrow"
log = logging.getLogger(__name__)


def handle(event: Received) -> None:
    if event.type == AUCTION_CLOSED:
        with get_sessionmaker()() as session:
            escrow.begin(session, event.data, utcnow())


def pay(stop: threading.Event) -> None:
    sessions = get_sessionmaker()
    runner = escrow.EscrowRunner(sessions, escrow.WalletPayments(sessions), utcnow)
    try:
        while not stop.is_set():
            health.beat("payer")
            if not runner.run_once():
                stop.wait(0.2)
    finally:
        stop.set()  # if this thread fails, the whole process ends and is started again


def _measure(query: Callable[[Session, datetime], float]) -> float:
    with get_sessionmaker()() as session:
        return query(session, utcnow())


def main() -> None:
    stop = runtime.start(GROUP)
    if "--replay-dead-letters" in sys.argv:
        print(replay_dead_letters(GROUP, AUCTION_EVENTS, handle), "handled")
        return
    metrics.measure(metrics.ESCROW_STUCK, lambda: _measure(escrow.count_stuck))
    metrics.measure(metrics.ESCROW_LATE, lambda: _measure(escrow.overdue_seconds))
    payer = threading.Thread(target=pay, args=(stop,), name="payer")
    payer.start()
    try:
        EventConsumer(GROUP, AUCTION_EVENTS, handle).run(stop)
    finally:
        stop.set()
        payer.join()


if __name__ == "__main__":
    main()
