"""Prepare a load test and check its result.

python -m load.flood_data prepare MINUTES BIDDERS [AUCTIONS] > data.json
python -m load.flood_data check AUCTION_ID
python -m load.flood_data check-sales AUCTION_ID...
"""

import json
import sys
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, insert, select

from app.domain.auction import AuctionStatus
from app.domain.saga import SagaState
from app.infra.db import get_sessionmaker
from app.infra.models import Auction, Bid, EscrowSaga, Item, OutboxEvent, Role, User, Wallet
from app.infra.security import create_token


def prepare(minutes: float, bidders: int, auctions: int = 1) -> dict:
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
        session.execute(insert(Wallet), [{"user_id": user, "balance": 10**9} for user in ids])
        end = now + timedelta(minutes=minutes)
        made = [
            Auction(
                item=Item(seller_id=ids[0], title=f"Load test {n + 1}"),
                category="load",
                status=AuctionStatus.LIVE,
                starting_price=1000,
                min_increment=100,
                start_time=now,
                end_time=end,
                original_end_time=end,
            )
            for n in range(auctions)
        ]
        session.add_all(made)
        session.commit()
        return {
            "auction": made[0].id,
            "auctions": [auction.id for auction in made],
            "tokens": [create_token(user, Role.BUYER) for user in ids[1:]],
        }


def check(auction_id: int) -> dict:
    """The rules that must hold whatever happened during the test."""
    with get_sessionmaker()() as session:
        auction = session.get_one(Auction, auction_id)
        query = select(Bid.sequence, Bid.amount).where(Bid.auction_id == auction_id)
        bids = session.execute(query.order_by(Bid.sequence)).all()
        amounts = [bid.amount for bid in bids]
        assert auction.status in (AuctionStatus.CLOSED, AuctionStatus.PAID), auction.status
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


def check_sales(auction_ids: list[int], patience: float = 60) -> dict:
    """After the bids: every event is published, and every winner's money is held."""
    deadline = time.monotonic() + patience
    with get_sessionmaker()() as session:
        while True:
            waiting = session.scalar(select(func.count()).where(OutboxEvent.published_at.is_(None)))
            held = select(EscrowSaga.auction_id, EscrowSaga.amount).where(
                EscrowSaga.auction_id.in_(auction_ids),
                EscrowSaga.state == SagaState.AWAITING_DELIVERY,
            )
            sales = {auction: amount for auction, amount in session.execute(held)}
            session.rollback()
            if not waiting and len(sales) == len(auction_ids):
                break
            assert time.monotonic() < deadline, (waiting, len(sales))
            time.sleep(0.2)
    results = [check(auction_id) for auction_id in auction_ids]
    assert list(sales[a] for a in auction_ids) == [result["final_price"] for result in results]
    return {
        "auctions": len(results),
        "accepted_bids": sum(result["accepted_bids"] for result in results),
        "sales_with_money_held": len(sales),
        "events_not_published": waiting,
    }


if __name__ == "__main__":
    command, *numbers = sys.argv[1:]
    if command == "prepare":
        minutes, *counts = numbers
        print(json.dumps(prepare(float(minutes), *map(int, counts))))
    elif command == "check":
        print(json.dumps(check(int(numbers[0]))))
    else:
        print(json.dumps(check_sales([int(number) for number in numbers])))
