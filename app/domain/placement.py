"""Decide what one bid command does to an auction. Pure: same input, same answer.

Every concurrency strategy calls `decide` with a snapshot and then makes sure, in its own
way, that the snapshot was still current when the decision is saved.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from app.domain.auction import AuctionStatus, transition
from app.domain.bidding import AuctionTerms, Standing, validate_bid, validate_proxy
from app.domain.proxy import Proxy, resolve


@dataclass(frozen=True, slots=True)
class BidCommand:
    """A bid by hand, or a new private maximum when `is_proxy` is set."""

    auction_id: int
    bidder_id: int
    amount: int
    is_proxy: bool = False


@dataclass(frozen=True, slots=True)
class AuctionState:
    """The part of an auction that bidding reads and changes."""

    terms: AuctionTerms
    version: int  # raised by every change
    original_end: datetime  # before any extension
    last_sequence: int  # position of the newest visible bid; 0 when there is none
    # The leader's own maximum, if they set one. Other maximums never matter: a maximum that
    # is above the current price would have made its owner the leader.
    leader_max: int | None = None


@dataclass(frozen=True, slots=True)
class AntiSniping:
    """A visible bid in the last `window` moves the end back by `extension`.

    All extensions together never add more than `max_total` to the original end time.
    """

    window: timedelta = timedelta(seconds=30)
    extension: timedelta = timedelta(seconds=30)
    max_total: timedelta = timedelta(minutes=10)

    def extended_end(self, end: datetime, original_end: datetime, now: datetime) -> datetime:
        if end - now > self.window:
            return end
        return max(end, min(end + self.extension, original_end + self.max_total))


@dataclass(frozen=True, slots=True)
class SequencedBid:
    sequence: int
    bidder_id: int
    amount: int
    is_proxy: bool


@dataclass(frozen=True, slots=True)
class Decision:
    state: AuctionState  # after the command
    bids: tuple[SequencedBid, ...]  # visible bids to record, oldest first
    new_max: int | None  # the bidder's private maximum to store, if it changed
    previous_leader: int | None = None
    extended: bool = False  # the end time moved

    @property
    def outbid_user(self) -> int | None:
        """Who lost the lead. A leader whose proxy answered at once did not lose it."""
        leader = self.state.terms.standing.bidder_id
        return self.previous_leader if self.previous_leader != leader else None

    def own_bid(self, bidder_id: int) -> SequencedBid | None:
        return next((bid for bid in reversed(self.bids) if bid.bidder_id == bidder_id), None)


def decide(
    state: AuctionState, command: BidCommand, now: datetime, sniping: AntiSniping
) -> Decision:
    """Apply a command, or raise a BidRejected subclass."""
    terms = open_if_due(state.terms, now)
    bidder, amount = command.bidder_id, command.amount

    limits = {}
    if terms.standing and state.leader_max:
        limits[terms.standing.bidder_id] = Proxy(terms.standing.bidder_id, state.leader_max, 0)
    incoming, new_max = None, None
    if command.is_proxy:
        validate_proxy(terms, bidder, amount, now)
        if bidder not in limits or limits[bidder].max_amount != amount:
            new_max = amount
            limits[bidder] = Proxy(bidder, amount, 1)  # later than the maximum already there
    else:
        validate_bid(terms, bidder, amount, now)
        incoming = Standing(bidder, amount)

    planned = resolve(
        standing=terms.standing,
        proxies=limits.values(),
        starting_price=terms.starting_price,
        min_increment=terms.min_increment,
        incoming=incoming,
    )
    bids = tuple(
        SequencedBid(state.last_sequence + n, bid.bidder_id, bid.amount, bid.is_proxy)
        for n, bid in enumerate(planned, start=1)
    )
    if bids:
        terms = replace(terms, standing=Standing(bids[-1].bidder_id, bids[-1].amount))
        end = sniping.extended_end(terms.end_time, state.original_end, now)
        if end > terms.end_time:
            status = transition(terms.status, AuctionStatus.EXTENDED)
            terms = replace(terms, end_time=end, status=status)
    leader = limits.get(terms.standing.bidder_id)
    after = replace(
        state,
        terms=terms,
        version=state.version + 1,
        last_sequence=state.last_sequence + len(bids),
        leader_max=leader.max_amount if leader else None,
    )
    return Decision(
        after,
        bids,
        new_max,
        previous_leader=state.terms.standing.bidder_id if state.terms.standing else None,
        extended=terms.end_time > state.terms.end_time,
    )


def open_if_due(terms: AuctionTerms, now: datetime) -> AuctionTerms:
    if terms.status is AuctionStatus.SCHEDULED and now >= terms.start_time:
        return replace(terms, status=transition(terms.status, AuctionStatus.LIVE))
    return terms
