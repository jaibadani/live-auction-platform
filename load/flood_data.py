"""Prepare a load test and check its result.

python -m load.flood_data prepare MINUTES BIDDERS > data.json
python -m load.flood_data check AUCTION_ID
"""

import json
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, insert, select

from app.domain.auction import AuctionStatus
from app.infra.db import get_sessionmaker
from app.infra.models import Auction, Bid, Item, OutboxEvent, Role, User, Wallet
from app.infra.security import create_token


def prepare(minutes: float, bidders: int) -> dict:
    now = datetime.now(UTC)
    mark = now.strftime("%H%M%S%f")
    with get_sessionmaker()() as session:
        roles = [Role.SELLER] + [Role.BUYER] * bidders
        rows = [
            {"email": f"load-{mark}-{n}@example.com", "password_hash": "x", "role": role}
            for n, role in enumerate(roles)
        ]
        ids = session.scalars(
            insert(User).returning(User.id, sort_by_parameter_order=True), rows
        ).all()
        session.execute(insert(Wallet), [{"user_id": user, "balance": 0} for user in ids])
        item = Item(seller_id=ids[0], title="Load test")
        end = now + timedelta(minutes=minutes)
        auction = Auction(
            item=item,
            category="load",
            status=AuctionStatus.LIVE,
            starting_price=1000,
            min_increment=100,
            start_time=now,
            end_time=end,
            original_end_time=end,
        )
        session.add(auction)
        session.commit()
        return {
            "auction": auction.id,
            "tokens": [create_token(user, Role.BUYER) for user in ids[1:]],
        }


def check(auction_id: int) -> dict:
    """The rules that must hold whatever happened during the test."""
    with get_sessionmaker()() as session:
        auction = session.get_one(Auction, auction_id)
        query = select(Bid.sequence, Bid.amount).where(Bid.auction_id == auction_id)
        bids = session.execute(query.order_by(Bid.sequence)).all()
        amounts = [bid.amount for bid in bids]
        assert auction.status is AuctionStatus.CLOSED, auction.status
        assert [bid.sequence for bid in bids] == list(range(1, len(bids) + 1)), "a gap"
        assert all(low < high for low, high in zip(amounts, amounts[1:], strict=False)), "order"
        assert auction.current_price == amounts[-1], "wrong winner"
        events = session.scalar(
            select(func.count())
            .select_from(OutboxEvent)
            .where(OutboxEvent.key == str(auction_id), OutboxEvent.type == "BidPlaced")
        )
        assert events == len(bids), "a bid without an event"
        extended = auction.end_time - auction.original_end_time
        return {
            "accepted_bids": len(bids),
            "final_price": auction.current_price,
            "extended_seconds": extended.total_seconds(),
        }


if __name__ == "__main__":
    if sys.argv[1] == "prepare":
        print(json.dumps(prepare(float(sys.argv[2]), int(sys.argv[3]))))
    else:
        print(json.dumps(check(int(sys.argv[2]))))
