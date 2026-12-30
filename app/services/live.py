"""Tell everybody who watches an auction what it looks like now.

Each update holds the whole public state, not a difference. So a lost update does no lasting
harm, and a slow watcher can skip to the newest one. `version` grows with every change;
an update with a lower version than one already seen is old and must be ignored.
"""

import json
import logging
import time
from dataclasses import asdict, dataclass

from redis import RedisError
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.domain.placement import AuctionState
from app.infra.models import Auction
from app.infra.redis import get_redis
from app.infra.settings import get_settings

log = logging.getLogger(__name__)
_PENDING = "live_updates"


@dataclass(frozen=True, slots=True)
class LiveUpdate:
    auction_id: int
    version: int
    status: str
    price: int | None
    leader_id: int | None
    sequence: int  # number of visible bids so far
    end_time: str

    def encode(self) -> str:
        return json.dumps(asdict(self) | {"sent_at": time.time()}, separators=(",", ":"))


def channel(auction_id: int) -> str:
    # Pub/Sub ignores the database number of Redis. Without the prefix, two installations on
    # one server would see each other's updates.
    return f"{get_settings().kafka_prefix}live:{auction_id}"


def of_state(auction_id: int, state: AuctionState) -> LiveUpdate:
    standing = state.terms.standing
    return LiveUpdate(
        auction_id=auction_id,
        version=state.version,
        status=state.terms.status.value,
        price=standing.amount if standing else None,
        leader_id=standing.bidder_id if standing else None,
        sequence=state.last_sequence,
        end_time=state.terms.end_time.isoformat(),
    )


def of_auction(auction: Auction) -> LiveUpdate:
    return LiveUpdate(
        auction_id=auction.id,
        version=auction.version,
        status=auction.status.value,
        price=auction.current_price,
        leader_id=auction.high_bidder_id,
        sequence=auction.last_sequence,
        end_time=auction.end_time.isoformat(),
    )


def read(session: Session, auction_id: int) -> LiveUpdate | None:
    auction = session.get(Auction, auction_id)
    return of_auction(auction) if auction else None


def announce(session: Session, update: LiveUpdate) -> None:
    """Send the update once this transaction is committed, and never if it is not."""
    session.info.setdefault(_PENDING, []).append(update)


@event.listens_for(Session, "after_commit")
def _send(session: Session) -> None:
    for update in session.info.pop(_PENDING, ()):
        try:
            get_redis().publish(channel(update.auction_id), update.encode())
        except RedisError as exc:
            # The change itself is saved. Watchers catch up with the next update or resync.
            log.warning("live update of auction %s was not sent: %s", update.auction_id, exc)


@event.listens_for(Session, "after_rollback")
def _drop(session: Session) -> None:
    session.info.pop(_PENDING, None)
