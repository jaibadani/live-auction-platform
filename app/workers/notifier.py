"""Send outbid alerts. Run: python -m app.workers.notifier [--replay-dead-letters]"""

import sys

from app.domain.events import AUCTION_EVENTS, BID_PLACED
from app.infra.consumer import EventConsumer, Received, replay_dead_letters
from app.infra.db import get_sessionmaker
from app.services import notifications
from app.workers import runtime

GROUP = "notifier"


def handle(event: Received) -> None:
    if event.type == BID_PLACED:
        with get_sessionmaker()() as session:
            notifications.notify_outbid(session, event.event_id, event.occurred_at, event.data)


if __name__ == "__main__":
    stop = runtime.start(GROUP)
    if "--replay-dead-letters" in sys.argv:
        print(replay_dead_letters(GROUP, AUCTION_EVENTS, handle), "handled")
    else:
        EventConsumer(GROUP, AUCTION_EVENTS, handle).run(stop)
