"""The escrow saga: what happens to the money after an auction closes. Pure, no I/O.

    holding -> awaiting_delivery -> releasing -> completed
       |  \\            |               |
       |   \\           v               |
       |    +-----> refunding <--------+
       v               v
     failed         refunded

Each step has a compensating action. The compensation of "hold" is "refund", which also works
if it is unknown whether the hold happened. "Release" is the last step and is not undone: from
then on the money belongs to the seller.
"""

from enum import StrEnum

from app.domain.errors import DomainError


class SagaState(StrEnum):
    HOLDING = "holding"  # taking the money from the buyer
    AWAITING_DELIVERY = "awaiting_delivery"  # the money is held; people have to act
    RELEASING = "releasing"  # giving the money to the seller
    REFUNDING = "refunding"  # giving the money back to the buyer
    COMPLETED = "completed"
    REFUNDED = "refunded"
    FAILED = "failed"  # the buyer could not pay, so no money moved


class Signal(StrEnum):
    SUCCEEDED = "succeeded"  # the payment step of this state is done
    DECLINED = "declined"  # it was refused, and asking again will not help
    GAVE_UP = "gave_up"  # it kept failing, and it may or may not have happened
    DELIVERED = "delivered"  # the buyer confirmed, or the time to complain is over
    DISPUTED = "disputed"  # the buyer complained, or the seller never shipped


S, X = SagaState, Signal

NEXT: dict[tuple[SagaState, Signal], SagaState] = {
    (S.HOLDING, X.SUCCEEDED): S.AWAITING_DELIVERY,
    (S.HOLDING, X.DECLINED): S.FAILED,
    # The hold may have gone through without an answer, so it must be undone.
    (S.HOLDING, X.GAVE_UP): S.REFUNDING,
    (S.AWAITING_DELIVERY, X.DELIVERED): S.RELEASING,
    (S.AWAITING_DELIVERY, X.DISPUTED): S.REFUNDING,
    (S.RELEASING, X.SUCCEEDED): S.COMPLETED,
    (S.RELEASING, X.DECLINED): S.REFUNDING,
    (S.REFUNDING, X.SUCCEEDED): S.REFUNDED,
}

FINAL = frozenset({S.COMPLETED, S.REFUNDED, S.FAILED})
# States in which the system itself has a payment to make.
PAYMENT_STEPS = frozenset({S.HOLDING, S.RELEASING, S.REFUNDING})


class IllegalSignal(DomainError):
    code = "illegal_escrow_step"

    def __init__(self, state: SagaState, signal: Signal) -> None:
        super().__init__(f"escrow is {state}; it cannot be {signal}")


def advance(state: SagaState, signal: Signal) -> SagaState:
    try:
        return NEXT[state, signal]
    except KeyError:
        raise IllegalSignal(state, signal) from None
