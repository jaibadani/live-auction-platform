"""The reply to a bid command: an HTTP status and a JSON body.

The same reply is stored for idempotent retries, so it is built in one place.
"""

from dataclasses import dataclass

from app.domain.errors import BidRejected, DomainError, OutbidByProxy
from app.domain.placement import BidCommand, Decision
from app.services.errors import ServiceError


@dataclass(frozen=True, slots=True)
class Reply:
    status_code: int
    body: dict
    replayed: bool = False


def error_body(exc: DomainError | ServiceError) -> dict:
    # The attributes of a domain error (minimum, status, ...) are safe and useful to clients.
    return {"error": exc.code, "detail": str(exc), **vars(exc)}


def rejected(exc: BidRejected) -> Reply:
    return Reply(409, error_body(exc))


def decided(command: BidCommand, decision: Decision, bid_ids: dict[int, int]) -> Reply:
    """`bid_ids` maps a sequence number to the id of the stored bid."""
    standing = decision.state.terms.standing
    own = decision.own_bid(command.bidder_id)
    if own is None and not command.is_proxy:
        # The bid only matched an earlier maximum. It moved the price but did not count.
        return rejected(OutbidByProxy(standing.amount))
    body = {
        "auction_id": command.auction_id,
        "bid_id": bid_ids[own.sequence] if own else None,
        "sequence": own.sequence if own else None,
        "leading": standing.bidder_id == command.bidder_id,
        "current_price": standing.amount,
        "end_time": decision.state.terms.end_time.isoformat(),
    }
    return Reply(200 if command.is_proxy else 201, body)
