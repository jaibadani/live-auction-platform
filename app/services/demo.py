"""Auctions with play money for people who only want to try the platform.

A visitor gets a guest account with a filled wallet and an auction of their own. Everything
after that is the real thing: the same bids, the same clock, the same escrow.
"""

import random
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.auction import BIDDABLE
from app.infra.models import Auction, Item, Role
from app.infra.security import Principal
from app.services import accounts, auctions, catalog
from app.services.errors import Busy, Conflict, NotFound

CATEGORY = "demo"
WALLET = 1_000_000  # paise
STARTING_PRICE, STEP = 100_000, 5_000
LENGTH = timedelta(seconds=90)
MAX_LIVE = 50
ITEMS = (
    ("Rolleiflex 2.8F camera", "Twin-lens, 1960. Recently serviced, with its leather case."),
    ("Omega Seamaster watch", "Automatic, 1962. Original dial, new strap."),
    ("Hermes 3000 typewriter", "Portable, 1958. Sea-green shell, types cleanly."),
    ("Garrard 301 turntable", "Grease bearing, 1955. Restored plinth."),
)


@dataclass(frozen=True, slots=True)
class Round:
    auction: Auction
    item: Item
    player: Principal
    rival: Principal | None = None
    rival_max: int = 0  # still secret: only for placing the rival's bid


def open_round(session: Session, now: datetime) -> Round:
    live = session.scalar(
        select(func.count()).where(Auction.category == CATEGORY, Auction.status.in_(BIDDABLE))
    )
    if live >= MAX_LIVE:
        raise Busy("too many auctions are running; try again in a minute")
    seller = accounts.add_guest(session, Role.SELLER)
    player = accounts.add_guest(session, Role.BUYER, WALLET)
    rival = accounts.add_guest(session, Role.BUYER, WALLET)
    item = catalog.create_item(session, seller.user_id, *random.choice(ITEMS))
    auction = auctions.create_auction(
        session,
        seller,
        item_id=item.id,
        category=CATEGORY,
        starting_price=STARTING_PRICE,
        min_increment=STEP,
        start_time=now,
        end_time=now + LENGTH,
    )
    try:
        auction = auctions.start(session, auction.id, seller, now)
    except Exception:
        session.rollback()
        auction = _demo_auction(session, auction.id)
        if auction.status not in BIDDABLE:  # else the scheduler was faster
            raise
    return Round(auction, item, player, rival, random.randrange(150_000, 300_000, STEP))


def join(session: Session, auction_id: int) -> Round:
    auction = _demo_auction(session, auction_id)
    if auction.status not in BIDDABLE:
        raise Conflict("this auction is over")
    player = accounts.add_guest(session, Role.BUYER, WALLET)
    session.commit()
    return Round(auction, auction.item, player)


def seller_of(session: Session, auction_id: int) -> Principal:
    return Principal(_demo_auction(session, auction_id).item.seller_id, Role.SELLER)


def _demo_auction(session: Session, auction_id: int) -> Auction:
    auction = auctions.get_auction(session, auction_id)
    if auction.category != CATEGORY:
        raise NotFound("auction")
    return auction
