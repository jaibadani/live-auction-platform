"""Keep the search index up to date. Run: python -m app.workers.indexer

--rebuild              copy every item from the database, for a new or a damaged index
--replay-dead-letters  handle failed events again
"""

import sys

from app.domain.events import CATALOG_EVENTS, ITEM_SAVED
from app.infra.consumer import OUTAGES, EventConsumer, Received, replay_dead_letters
from app.infra.db import get_sessionmaker
from app.services import search
from app.workers import runtime

GROUP = "indexer"


def handle(event: Received) -> None:
    if event.type == ITEM_SAVED:
        search.index_item(event.data)


def main() -> None:
    stop = runtime.start(GROUP)
    if "--rebuild" in sys.argv:
        with get_sessionmaker()() as session:
            print(search.rebuild(session), "items written")
        return
    if "--replay-dead-letters" in sys.argv:
        print(replay_dead_letters(GROUP, CATALOG_EVENTS, handle), "handled")
        return
    search.ensure_index()
    outages = (*OUTAGES, search.SearchUnavailable)
    EventConsumer(GROUP, CATALOG_EVENTS, handle, outages=outages).run(stop)


if __name__ == "__main__":
    main()
