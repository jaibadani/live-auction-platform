from typing import Annotated

from fastapi import APIRouter, Header
from fastapi.responses import JSONResponse

from app.api.deps import ClockDep, Cursor, IngestDep, Limit, LimitedBuyer, ReadDb
from app.api.schemas import BidIn, BidPage, BidResultOut, ProxyIn
from app.domain.placement import BidCommand
from app.services import bidding
from app.services.replies import Reply

router = APIRouter(prefix="/auctions", tags=["bidding"])
IdempotencyKey = Annotated[str | None, Header(min_length=1, max_length=255)]


@router.post("/{auction_id}/bids", status_code=201, response_model=BidResultOut)
async def bid(
    auction_id: int,
    body: BidIn,
    user: LimitedBuyer,
    ingest: IngestDep,
    clock: ClockDep,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Send an Idempotency-Key to make a retry safe: the same key gives the same reply."""
    command = BidCommand(auction_id, user.user_id, body.amount)
    return _respond(await ingest.submit(command, clock, idempotency_key))


@router.put("/{auction_id}/proxy-bid", response_model=BidResultOut)
async def proxy_bid(
    auction_id: int,
    body: ProxyIn,
    user: LimitedBuyer,
    ingest: IngestDep,
    clock: ClockDep,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    command = BidCommand(auction_id, user.user_id, body.max_amount, is_proxy=True)
    return _respond(await ingest.submit(command, clock, idempotency_key))


def _respond(reply: Reply) -> JSONResponse:
    headers = {"Idempotent-Replayed": "true"} if reply.replayed else None
    return JSONResponse(reply.body, reply.status_code, headers)


@router.get("/{auction_id}/bids")
def history(auction_id: int, db: ReadDb, limit: Limit = 20, cursor: Cursor = None) -> BidPage:
    return bidding.bid_history(db, auction_id, limit, cursor)
