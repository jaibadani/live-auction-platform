"""Open and close auctions on time. Run: python -m app.workers.scheduler"""

import threading

from app.infra import health
from app.infra.clock import utcnow
from app.infra.db import get_sessionmaker
from app.services import auctions
from app.workers import runtime


def run(stop: threading.Event, poll_seconds: float = 0.5) -> None:
    while not stop.is_set():
        health.beat()
        with get_sessionmaker()() as session:
            changed = auctions.run_schedule(session, utcnow())
        if not changed:
            stop.wait(poll_seconds)


if __name__ == "__main__":
    run(runtime.start("scheduler"))
