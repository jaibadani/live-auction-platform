"""Reading and writing the bidding state of an auction in Postgres."""

from datetime import datetime

from sqlalchemy import insert, select
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.orm import Session

from app.domain import events
from app.domain.bidding import AuctionTerms, Standing
from app.domain.placement import AuctionState, BidCommand, Decision
from app.infra.models import Auction, Bid, Item, ProxyBid
from app.services import live, outbox
from app.services.errors import NotFound


def read_state(session: Session, auction_id: int, *, lock: bool = False) -> AuctionState:
    """Read one consistent snapshot. With `lock`, other writers wait until we finish."""
    if lock:
        # The lock needs a statement of its own. After a wait, SELECT ... FOR UPDATE returns
        # the newest version of the locked row, but joined tables still show the data from
        # before the wait. A new statement gets a new snapshot of everything.
        session.execute(select(Auction.id).where(Auction.id == auction_id).with_for_update())
    query = (
        select(Auction, Item.seller_id, ProxyBid.max_amount)
        .join(Item, Item.id == Auction.item_id)
        .outerjoin(
            ProxyBid,
            (ProxyBid.auction_id == Auction.id) & (ProxyBid.bidder_id == Auction.high_bidder_id),
        )
        .where(Auction.id == auction_id)
        .execution_options(populate_existing=True)
    )
    row = session.execute(query).one_or_none()
    if row is None:
        raise NotFound("auction")
    auction, seller_id, leader_max = row
    standing = None
    if auction.high_bidder_id is not None:
        standing = Standing(auction.high_bidder_id, auction.current_price)
    return AuctionState(
        terms=AuctionTerms(
            seller_id=seller_id,
            status=auction.status,
            start_time=auction.start_time,
            end_time=auction.end_time,
            starting_price=auction.starting_price,
            min_increment=auction.min_increment,
            standing=standing,
        ),
        version=auction.version,
        original_end=auction.original_end_time,
        last_sequence=auction.last_sequence,
        leader_max=leader_max,
    )


def auction_values(state: AuctionState) -> dict:
    """The auction columns that a decision may change."""
    standing = state.terms.standing
    return {
        "status": state.terms.status,
        "end_time": state.terms.end_time,
        "version": state.version,
        "last_sequence": state.last_sequence,
        "current_price": standing.amount if standing else None,
        "high_bidder_id": standing.bidder_id if standing else None,
    }


def write_bids(
    session: Session, command: BidCommand, decision: Decision, now: datetime
) -> dict[int, int]:
    """Insert the visible bids and the private maximum. Returns bid ids by sequence."""
    if decision.new_max is not None:
        row = upsert(ProxyBid).values(
            auction_id=command.auction_id,
            bidder_id=command.bidder_id,
            max_amount=decision.new_max,
            priority=decision.state.version,
        )
        session.execute(
            row.on_conflict_do_update(
                index_elements=["auction_id", "bidder_id"],
                set_={"max_amount": row.excluded.max_amount, "priority": row.excluded.priority},
                # Never let an older change overwrite a newer one.
                where=ProxyBid.priority < row.excluded.priority,
            )
        )
    if not decision.bids:
        return {}
    rows = session.execute(
        insert(Bid).returning(Bid.sequence, Bid.id),
        [
            {
                "auction_id": command.auction_id,
                "bidder_id": bid.bidder_id,
                "amount": bid.amount,
                "is_proxy": bid.is_proxy,
                "sequence": bid.sequence,
                "created_at": now,
            }
            for bid in decision.bids
        ],
    )
    return {sequence: bid_id for sequence, bid_id in rows}


def write_events(session: Session, command: BidCommand, decision: Decision, now: datetime) -> None:
    """Announce the visible bids. Runs while the auction row is locked, so the events of one
    auction get their ids in the order in which they are committed."""
    end = decision.state.terms.end_time
    for bid in decision.bids:
        newest = bid is decision.bids[-1]
        outbox.add(
            session,
            events.bid_placed(
                auction_id=command.auction_id,
                sequence=bid.sequence,
                bidder_id=bid.bidder_id,
                amount=bid.amount,
                is_proxy=bid.is_proxy,
                end_time=end,
                outbid_user_id=decision.outbid_user if newest else None,
                at=now,
            ),
        )
    live.announce(session, live.of_state(command.auction_id, decision.state))
    if decision.extended:
        outbox.add(session, events.auction_extended(command.auction_id, end, now))
