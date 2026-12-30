from app.services.errors import ServiceError


class BidConflict(ServiceError):
    """Too many writers at once. Nothing was saved, so the client can safely retry."""

    code = "bid_conflict"

    def __init__(self) -> None:
        super().__init__("too many bids at the same moment; please retry")


class BiddingUnavailable(ServiceError):
    code = "bidding_unavailable"

    def __init__(self) -> None:
        super().__init__("bidding is temporarily unavailable; please retry")


class Overloaded(ServiceError):
    """Refused before it was looked at, so the client can safely retry."""

    code = "overloaded"

    def __init__(self) -> None:
        super().__init__("too many bids are waiting; please retry")


class OutcomeUnknown(ServiceError):
    """The bid was sent on, but no answer came back in time. It may still count."""

    code = "outcome_unknown"

    def __init__(self, key: str) -> None:
        self.idempotency_key = key
        super().__init__("no answer yet; send the same bid with this Idempotency-Key to find out")
