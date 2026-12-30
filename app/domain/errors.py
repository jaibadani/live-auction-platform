"""Typed domain errors. The API layer maps each one to an HTTP status."""


class DomainError(Exception):
    """Base class. `code` is a stable, machine-readable identifier."""

    code = "domain_error"


class IllegalTransition(DomainError):
    code = "illegal_transition"

    def __init__(self, current: str, target: str) -> None:
        self.current = current
        self.target = target
        super().__init__(f"cannot move auction from {current} to {target}")


class BidRejected(DomainError):
    """Base for every reason a bid can be refused."""

    code = "bid_rejected"


class AuctionNotLive(BidRejected):
    code = "auction_not_live"

    def __init__(self, status: str) -> None:
        self.status = status
        super().__init__(f"auction is not accepting bids (status: {status})")


class BidTooLow(BidRejected):
    code = "bid_too_low"

    def __init__(self, amount: int, minimum: int) -> None:
        self.amount = amount
        self.minimum = minimum
        super().__init__(f"bid of {amount} is below the minimum of {minimum}")


class SellerCannotBid(BidRejected):
    code = "seller_cannot_bid"

    def __init__(self) -> None:
        super().__init__("sellers cannot bid on their own auction")
