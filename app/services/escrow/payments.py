"""Moving money. The saga knows only the `Payments` interface.

Every operation is idempotent for its auction, because the saga repeats a step when it does
not know whether the step happened.
"""

from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.infra.models import EscrowHold, HoldStatus, Wallet
from app.services import accounts
from app.services.errors import NotFound


class PaymentDeclined(Exception):
    """Refused for good. Nothing was moved."""


class PaymentUnavailable(Exception):
    """No clear answer. The money may or may not have moved."""


@dataclass(frozen=True, slots=True)
class Payment:
    auction_id: int
    buyer_id: int
    seller_id: int
    amount: int


class Payments(Protocol):
    def hold(self, payment: Payment) -> None: ...

    def release(self, payment: Payment) -> None: ...

    def refund(self, payment: Payment) -> None: ...


class WalletPayments:
    """Payments between the wallets of this platform.

    Each call commits on its own, as a call to an outside payment company would. A company
    can take its place behind the same interface.
    """

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def hold(self, payment: Payment) -> None:
        with self._sessions() as session:
            if self._create(session, payment, HoldStatus.HELD):
                if not accounts.withdraw(session, payment.buyer_id, payment.amount):
                    raise PaymentDeclined("not enough money in the wallet")
                session.commit()
            elif self._locked(session, payment).status is not HoldStatus.HELD:
                raise PaymentDeclined("this payment was already finished")

    def release(self, payment: Payment) -> None:
        with self._sessions() as session:
            hold = self._locked(session, payment)
            if hold is None or hold.status is HoldStatus.REFUNDED:
                raise PaymentDeclined("no money is held for this auction")
            if hold.status is HoldStatus.HELD:
                hold.status = HoldStatus.RELEASED
                try:
                    accounts.deposit(session, payment.seller_id, hold.amount)
                except NotFound as exc:
                    raise PaymentDeclined("the seller has no wallet") from exc
                session.commit()

    def refund(self, payment: Payment) -> None:
        with self._sessions() as session:
            # If there was no hold, leave a mark. A hold that is still on its way and arrives
            # after this refund then finds the mark and is refused.
            if not self._create(session, payment, HoldStatus.REFUNDED):
                hold = self._locked(session, payment)
                if hold.status is HoldStatus.RELEASED:
                    raise PaymentDeclined("the seller already has the money")
                if hold.status is HoldStatus.HELD:
                    hold.status = HoldStatus.REFUNDED
                    accounts.deposit(session, payment.buyer_id, hold.amount)
            session.commit()

    @staticmethod
    def _create(session: Session, payment: Payment, status: HoldStatus) -> bool:
        wallet = select(Wallet.id).where(Wallet.user_id == payment.buyer_id).scalar_subquery()
        created = session.scalar(
            insert(EscrowHold)
            .values(
                auction_id=payment.auction_id,
                wallet_id=wallet,
                amount=payment.amount,
                status=status,
            )
            .on_conflict_do_nothing(index_elements=["auction_id"])
            .returning(EscrowHold.id)
        )
        return created is not None

    @staticmethod
    def _locked(session: Session, payment: Payment) -> EscrowHold | None:
        return session.scalar(
            select(EscrowHold).where(EscrowHold.auction_id == payment.auction_id).with_for_update()
        )
