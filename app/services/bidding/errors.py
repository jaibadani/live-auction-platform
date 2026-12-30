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
