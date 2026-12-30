"""Bidding: one command in, one reply out, safe under concurrency."""

from app.services.bidding.errors import (
    BidConflict,
    BiddingUnavailable,
    OutcomeUnknown,
    Overloaded,
)
from app.services.bidding.history import bid_history
from app.services.bidding.ingest import DirectIngest, Ingest, KafkaIngest, create_ingest
from app.services.bidding.strategy import BidStrategy, get_strategy

__all__ = [
    "BidConflict",
    "BiddingUnavailable",
    "BidStrategy",
    "DirectIngest",
    "Ingest",
    "KafkaIngest",
    "OutcomeUnknown",
    "Overloaded",
    "bid_history",
    "create_ingest",
    "get_strategy",
]
