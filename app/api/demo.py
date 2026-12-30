"""Lets anybody play an auction with play money. Off unless MODULES names it.

There is no sign-up and no admin here. A visitor gets a guest account that can bid, and
nothing else.
"""

import math
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.api.deps import Buyer, ClockDep, Db, IngestDep, Now, client_address
from app.api.schemas import AuctionOut, EscrowOut
from app.domain.placement import BidCommand
from app.infra.ratelimit import Bucket, RateLimiter
from app.infra.redis import get_redis
from app.infra.security import create_token
from app.services import accounts, demo, escrow

router = APIRouter(prefix="/demo", tags=["demo"])


class RoundOut(BaseModel):
    auction: AuctionOut
    title: str
    description: str
    player_id: int
    balance: int
    token: str


class PlayerOut(BaseModel):
    balance: int


def _limited(request: Request) -> None:
    """New guests cost rows in the database, so each address gets only so many."""
    address = client_address(request)
    wait_ms = RateLimiter(get_redis()).wait_ms(
        Bucket(f"rl:demo:{address}", 8, 0.1), Bucket("rl:demo:all", 60, 1)
    )
    if wait_ms:
        seconds = math.ceil(wait_ms / 1000)
        raise HTTPException(
            429, f"too many new games; wait {seconds} s", headers={"Retry-After": str(seconds)}
        )


Limited = Annotated[None, Depends(_limited)]


def _out(found: demo.Round) -> RoundOut:
    return RoundOut(
        auction=AuctionOut.model_validate(found.auction),
        title=found.item.title,
        description=found.item.description,
        player_id=found.player.user_id,
        balance=demo.WALLET,
        token=create_token(found.player.user_id, found.player.role),
    )


@router.post("/auctions", status_code=201)
async def play(_: Limited, db: Db, clock: ClockDep, ingest: IngestDep) -> RoundOut:
    """A new auction with a rival who already bids up to a secret maximum."""
    found = await run_in_threadpool(demo.open_round, db, clock())
    out = _out(found)
    bid = BidCommand(found.auction.id, found.rival.user_id, found.rival_max, is_proxy=True)
    await ingest.submit(bid, clock, None)
    return out


@router.post("/auctions/{auction_id}/join", status_code=201)
def join(auction_id: int, _: Limited, db: Db) -> RoundOut:
    """Bid in an auction that somebody else has opened."""
    return _out(demo.join(db, auction_id))


@router.get("/me")
def me(user: Buyer, db: Db) -> PlayerOut:
    return PlayerOut(balance=accounts.balance(db, user.user_id))


@router.post("/auctions/{auction_id}/ship")
def ship(auction_id: int, user: Buyer, db: Db, now: Now) -> EscrowOut:
    """The seller is a robot, which ships as soon as the winner asks."""
    escrow.get_for(db, auction_id, user)  # refuses everybody but the winner
    return escrow.ship(db, auction_id, demo.seller_of(db, auction_id), now, escrow.Limits())
