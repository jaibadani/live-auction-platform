"""Run the escrow saga and keep its state in Postgres.

A payment and the saga's own row cannot change in one transaction, because the payment may
be made by another system. So each step is: claim the saga, make the payment, save the result.
A worker that dies in between leaves a claim that runs out, and then the step is repeated.
Payments are idempotent, so repeating one is safe.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.domain.auction import AuctionStatus
from app.domain.saga import FINAL, PAYMENT_STEPS, SagaState, Signal, advance
from app.infra import metrics
from app.infra.clock import Clock
from app.infra.models import EscrowSaga, Role
from app.infra.security import Principal
from app.services import auctions
from app.services.errors import Conflict, Forbidden, NotFound
from app.services.escrow.payments import Payment, PaymentDeclined, Payments

log = logging.getLogger(__name__)

# What the auction shows once the saga has reached a state.
_AUCTION_STATUS = {
    SagaState.AWAITING_DELIVERY: AuctionStatus.PAID,
    SagaState.COMPLETED: AuctionStatus.SETTLED,
    SagaState.REFUNDED: AuctionStatus.CANCELLED,
    SagaState.FAILED: AuctionStatus.CANCELLED,
}


@dataclass(frozen=True, slots=True)
class Limits:
    max_attempts: int = 5  # then a hold is given up, and other steps ask for a person
    claim: timedelta = timedelta(seconds=60)  # must be longer than a payment call can take
    longest_pause: timedelta = timedelta(minutes=5)
    time_to_ship: timedelta = timedelta(days=7)  # then the buyer gets the money back
    time_to_complain: timedelta = timedelta(days=14)  # then the seller gets the money


def begin(session: Session, closed: dict, now: datetime) -> bool:
    """Start the saga of a closed auction. Returns False if there is nothing to start."""
    if closed["winner_id"] is None:
        return False
    started = session.scalar(
        insert(EscrowSaga)
        .values(
            auction_id=closed["auction_id"],
            buyer_id=closed["winner_id"],
            seller_id=closed["seller_id"],
            amount=closed["amount"],
            state=SagaState.HOLDING,
            version=0,
            attempts=0,
            due_at=now,
            needs_attention=False,
            history=[],
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing()  # the event may be delivered twice
        .returning(EscrowSaga.auction_id)
    )
    session.commit()
    return started is not None


def get_for(session: Session, auction_id: int, who: Principal) -> EscrowSaga:
    saga = session.get(EscrowSaga, auction_id)
    if saga is None:
        raise NotFound("escrow")
    if who.role is not Role.ADMIN and who.user_id not in (saga.buyer_id, saga.seller_id):
        raise Forbidden("this sale belongs to other people")
    return saga


def ship(
    session: Session, auction_id: int, who: Principal, now: datetime, limits: Limits
) -> EscrowSaga:
    saga = _locked(session, auction_id, who, seller=True)
    if saga.state is not SagaState.AWAITING_DELIVERY:
        raise Conflict(f"escrow is {saga.state}; do not ship")
    auctions.move(session, auction_id, AuctionStatus.SHIPPED)
    saga.due_at = now + limits.time_to_complain
    _note(saga, now, "shipped")
    session.commit()
    return saga


def confirm_delivery(
    session: Session, auction_id: int, who: Principal, now: datetime
) -> EscrowSaga:
    saga = _locked(session, auction_id, who, seller=False)
    if auctions.get_auction(session, auction_id).status is AuctionStatus.PAID:
        raise Conflict("the seller has not shipped this item yet")
    _apply(session, saga, Signal.DELIVERED, now, "the buyer confirmed the delivery")
    session.commit()
    return saga


def dispute(
    session: Session, auction_id: int, who: Principal, now: datetime, reason: str
) -> EscrowSaga:
    saga = _locked(session, auction_id, who, seller=False)
    _apply(session, saga, Signal.DISPUTED, now, f"disputed: {reason}")
    session.commit()
    return saga


def count_stuck(session: Session, now: datetime) -> float:
    """Sales that somebody has to look at."""
    return session.scalar(select(func.count()).where(EscrowSaga.needs_attention))


def overdue_seconds(session: Session, now: datetime) -> float:
    """How long ago the oldest step that is still to be done was due."""
    oldest = session.scalar(
        select(func.min(EscrowSaga.due_at)).where(EscrowSaga.state.not_in(FINAL))
    )
    return max(0.0, (now - oldest).total_seconds()) if oldest else 0.0


class EscrowRunner:
    """Does the payments. Any number of runners may work side by side."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        payments: Payments,
        clock: Clock,
        limits: Limits | None = None,
    ) -> None:
        self._sessions, self._payments, self._clock = sessions, payments, clock
        self._limits = limits or Limits()

    def run_once(self) -> bool:
        """Do one step of one saga that is due. Returns False if none is due."""
        claimed = self._claim()
        if claimed is None:
            return False
        payment, state, version = claimed
        if state in PAYMENT_STEPS:
            signal, error = self._pay(state, payment)
        else:
            signal, error = None, None  # a deadline has passed
        if state in PAYMENT_STEPS:
            metrics.ESCROW_STEPS.labels(state.value, signal.value if signal else "unknown").inc()
        self._save(payment.auction_id, version, signal, error)
        return True

    def _claim(self) -> tuple[Payment, SagaState, int] | None:
        now = self._clock()
        with self._sessions() as session:
            saga = session.scalar(
                select(EscrowSaga)
                .where(EscrowSaga.state.not_in(FINAL), EscrowSaga.due_at <= now)
                .order_by(EscrowSaga.due_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if saga is None:
                return None
            saga.version += 1
            saga.due_at = now + self._limits.claim
            payment = Payment(saga.auction_id, saga.buyer_id, saga.seller_id, saga.amount)
            claimed = payment, saga.state, saga.version
            session.commit()
            return claimed

    def _pay(self, state: SagaState, payment: Payment) -> tuple[Signal | None, str | None]:
        """Returns no signal when the outcome is unknown."""
        step = {
            SagaState.HOLDING: self._payments.hold,
            SagaState.RELEASING: self._payments.release,
            SagaState.REFUNDING: self._payments.refund,
        }[state]
        try:
            step(payment)
            return Signal.SUCCEEDED, None
        except PaymentDeclined as exc:
            return Signal.DECLINED, str(exc)
        except Exception as exc:  # a timeout or a bug: both leave the outcome unknown
            log.warning("auction %s, %s: %r", payment.auction_id, state, exc)
            return None, repr(exc)

    def _save(
        self, auction_id: int, version: int, signal: Signal | None, error: str | None
    ) -> None:
        now = self._clock()
        with self._sessions() as session:
            saga = _lock(session, auction_id)
            if saga.version != version:
                log.warning("auction %s: another worker took over", auction_id)
                return
            if saga.state is SagaState.AWAITING_DELIVERY:
                self._deadline(session, saga, now)
            elif signal is Signal.SUCCEEDED:
                _apply(session, saga, signal, now)
                if saga.state is SagaState.AWAITING_DELIVERY:
                    saga.due_at = now + self._limits.time_to_ship
            elif signal is Signal.DECLINED and saga.state is not SagaState.REFUNDING:
                _apply(session, saga, signal, now, error)
            else:
                self._retry_later(session, saga, now, error)
            session.commit()
            if saga.state in FINAL:
                metrics.ESCROW_FINISHED.labels(saga.state.value).inc()

    def _deadline(self, session: Session, saga: EscrowSaga, now: datetime) -> None:
        if auctions.get_auction(session, saga.auction_id).status is AuctionStatus.PAID:
            _apply(session, saga, Signal.DISPUTED, now, "the seller did not ship in time")
        else:
            _apply(session, saga, Signal.DELIVERED, now, "no complaint in time")

    def _retry_later(
        self, session: Session, saga: EscrowSaga, now: datetime, error: str | None
    ) -> None:
        saga.attempts += 1
        saga.last_error = error
        if saga.attempts >= self._limits.max_attempts:
            if saga.state is SagaState.HOLDING:
                _apply(session, saga, Signal.GAVE_UP, now, error)
                return
            # A release or a refund is owed to somebody, so it is never given up.
            if not saga.needs_attention:
                log.error("auction %s is stuck in %s: %s", saga.auction_id, saga.state, error)
                saga.needs_attention = True
        pause = timedelta(seconds=2 ** min(saga.attempts, 20))
        saga.due_at = now + min(pause, self._limits.longest_pause)


def _lock(session: Session, auction_id: int) -> EscrowSaga | None:
    query = select(EscrowSaga).where(EscrowSaga.auction_id == auction_id)
    return session.scalar(query.with_for_update())


def _locked(session: Session, auction_id: int, who: Principal, *, seller: bool) -> EscrowSaga:
    saga = _lock(session, auction_id)
    if saga is None:
        raise NotFound("escrow")
    allowed = saga.seller_id if seller else saga.buyer_id
    if who.role is not Role.ADMIN and who.user_id != allowed:
        raise Forbidden(f"only the {'seller' if seller else 'buyer'} can do this")
    return saga


def _apply(
    session: Session, saga: EscrowSaga, signal: Signal, now: datetime, reason: str | None = None
) -> None:
    """Move to the next state, together with the auction. The caller commits."""
    saga.state = advance(saga.state, signal)
    saga.version += 1
    saga.attempts = 0
    saga.needs_attention = False
    saga.last_error = reason if signal in (Signal.DECLINED, Signal.GAVE_UP) else None
    saga.due_at = now
    _note(saga, now, saga.state, reason)
    if status := _AUCTION_STATUS.get(saga.state):
        auctions.move(session, saga.auction_id, status)


def _note(saga: EscrowSaga, now: datetime, what: str, reason: str | None = None) -> None:
    entry = {"at": now.isoformat(), "what": str(what)} | ({"reason": reason} if reason else {})
    saga.history = [*saga.history, entry]
    saga.updated_at = now
