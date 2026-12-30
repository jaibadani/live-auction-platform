"""Auction lifecycle state machine. Pure: no I/O, no clock, no database."""

from enum import StrEnum

from app.domain.errors import IllegalTransition


class AuctionStatus(StrEnum):
    SCHEDULED = "scheduled"
    LIVE = "live"
    EXTENDED = "extended"
    CLOSED = "closed"
    PAID = "paid"
    SHIPPED = "shipped"
    SETTLED = "settled"
    CANCELLED = "cancelled"


S = AuctionStatus

# EXTENDED -> EXTENDED is legal: every late bid may extend the auction again.
# CLOSED, PAID and SHIPPED may be cancelled because payment can fail, a paid order
# can be refunded, and a shipped order can be disputed.
TRANSITIONS: dict[AuctionStatus, frozenset[AuctionStatus]] = {
    S.SCHEDULED: frozenset({S.LIVE, S.CANCELLED}),
    S.LIVE: frozenset({S.EXTENDED, S.CLOSED, S.CANCELLED}),
    S.EXTENDED: frozenset({S.EXTENDED, S.CLOSED, S.CANCELLED}),
    S.CLOSED: frozenset({S.PAID, S.CANCELLED}),
    S.PAID: frozenset({S.SHIPPED, S.CANCELLED}),
    S.SHIPPED: frozenset({S.SETTLED, S.CANCELLED}),
    S.SETTLED: frozenset(),
    S.CANCELLED: frozenset(),
}

BIDDABLE = frozenset({S.LIVE, S.EXTENDED})


def can_transition(current: AuctionStatus, target: AuctionStatus) -> bool:
    return target in TRANSITIONS[current]


def transition(current: AuctionStatus, target: AuctionStatus) -> AuctionStatus:
    """Return `target`, or raise IllegalTransition."""
    if not can_transition(current, target):
        raise IllegalTransition(current, target)
    return target
