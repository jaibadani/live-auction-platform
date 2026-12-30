import pytest
from sqlalchemy import func, select

from app.infra.db import get_sessionmaker
from app.infra.models import EscrowHold, EscrowSaga, HoldStatus, Wallet
from app.services import accounts, escrow
from app.services.escrow import EscrowRunner, PaymentUnavailable, WalletPayments


class FlakyPayments(WalletPayments):
    """Real payments with faults. `faults` maps a step to a list of what goes wrong, in order.

    "before": it fails and nothing moved. "after": the money moved but the answer was lost.
    """

    def __init__(self, **faults):
        super().__init__(get_sessionmaker())
        self.faults = {step: list(kinds) for step, kinds in faults.items()}
        self.calls = []

    def _call(self, step, payment):
        self.calls.append(step)
        fault = self.faults[step].pop(0) if self.faults.get(step) else None
        if fault == "before":
            raise PaymentUnavailable("no connection")
        getattr(super(), step)(payment)
        if fault == "after":
            raise PaymentUnavailable("the answer was lost")

    def hold(self, payment):
        self._call("hold", payment)

    def release(self, payment):
        self._call("release", payment)

    def refund(self, payment):
        self._call("refund", payment)


class Sale:
    """An auction that `buyer` won for 5000."""

    price = 5000

    def __init__(self, db, clock, seller, buyer, auction_id):
        self.db, self.clock = db, clock
        self.seller, self.buyer, self.id = seller, buyer, auction_id
        self.total = self.money()

    def begin(self):
        event = {
            "auction_id": self.id,
            "winner_id": self.buyer.id,
            "seller_id": self.seller.id,
            "amount": self.price,
        }
        return escrow.begin(self.db, event, self.clock())

    def runner(self, **faults):
        self.payments = FlakyPayments(**faults)
        return EscrowRunner(get_sessionmaker(), self.payments, self.clock)

    def settle(self, runner, steps=60):
        """Run until nothing is due within the next five minutes, then stop."""
        for _ in range(steps):
            if not runner.run_once():
                saga = self.saga()
                if saga.state in ("completed", "refunded", "failed", "awaiting_delivery"):
                    return
                self.clock.now = saga.due_at
        raise AssertionError(f"still {self.saga().state} after {steps} steps")

    def saga(self) -> EscrowSaga:
        self.db.rollback()
        return self.db.get(EscrowSaga, self.id, populate_existing=True)

    @property
    def state(self):
        return self.saga().state

    @property
    def auction_status(self):
        return self.buyer.get(f"/auctions/{self.id}").json()["status"]

    def balances(self):
        self.db.rollback()
        return tuple(accounts.balance(self.db, u.id) for u in (self.buyer, self.seller))

    def money(self):
        """All money there is: in wallets and in escrow. It must never change."""
        self.db.rollback()
        held = select(func.coalesce(func.sum(EscrowHold.amount), 0)).where(
            EscrowHold.status == HoldStatus.HELD
        )
        return self.db.scalar(select(func.sum(Wallet.balance))) + self.db.scalar(held)


@pytest.fixture
def sale(db, clock, seller, buyer, admin, make_auction):
    admin.post(f"/admin/wallets/{buyer.id}/credit", {"amount": 8000})
    auction_id = make_auction()
    assert buyer.post(f"/auctions/{auction_id}/bids", {"amount": Sale.price}).status_code == 201
    clock.advance(hours=1)
    assert seller.post(f"/auctions/{auction_id}/close").status_code == 200
    sale = Sale(db, clock, seller, buyer, auction_id)
    yield sale
    assert sale.money() == sale.total, "money appeared or disappeared"
