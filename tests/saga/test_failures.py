"""Every way the escrow can go wrong. The `sale` fixture also checks after each test that no
money appeared or disappeared."""

import random
import threading
from datetime import timedelta

import pytest

from app.infra.db import get_sessionmaker
from app.services.escrow import EscrowRunner, WalletPayments
from app.services.escrow.payments import Payment, PaymentDeclined
from tests.saga.conftest import FlakyPayments


def test_buyer_without_money(sale):
    from app.services import accounts

    accounts.withdraw(sale.db, sale.buyer.id, 4000)
    sale.db.commit()
    sale.total = sale.money()
    sale.begin()
    sale.settle(sale.runner())
    assert (sale.state, sale.auction_status) == ("failed", "cancelled")
    assert sale.balances() == (4000, 0)
    # The item is free again.
    item = sale.seller.get(f"/auctions/{sale.id}").json()["item_id"]
    body = {
        "item_id": item,
        "category": "cameras",
        "starting_price": 1,
        "min_increment": 1,
        "start_time": sale.clock().isoformat(),
        "end_time": (sale.clock() + timedelta(hours=1)).isoformat(),
    }
    assert sale.seller.post("/auctions", body).status_code == 201


@pytest.mark.parametrize("fault", ["before", "after"])
@pytest.mark.parametrize("times", [1, 4])
def test_hold_recovers(sale, fault, times):
    """With "after", the money was already taken. The retry must not take it again."""
    sale.begin()
    sale.settle(sale.runner(hold=[fault] * times))
    assert sale.state == "awaiting_delivery"
    assert sale.payments.calls == ["hold"] * (times + 1)
    assert sale.balances() == (3000, 0)


@pytest.mark.parametrize("fault", ["before", "after"])
def test_hold_given_up_is_compensated(sale, fault):
    """Nobody knows if the money was taken, so it is refunded either way."""
    sale.begin()
    sale.settle(sale.runner(hold=[fault] * 5))
    assert (sale.state, sale.auction_status) == ("refunded", "cancelled")
    assert sale.payments.calls == ["hold"] * 5 + ["refund"]
    assert sale.balances() == (8000, 0)


def test_a_hold_that_arrives_after_its_refund_is_refused(sale):
    payments = WalletPayments(get_sessionmaker())
    payment = Payment(sale.id, sale.buyer.id, sale.seller.id, sale.price)
    payments.refund(payment)
    with pytest.raises(PaymentDeclined):
        payments.hold(payment)
    assert sale.balances() == (8000, 0)


@pytest.mark.parametrize("shipped", [False, True])
def test_dispute_refunds(sale, shipped):
    sale.begin()
    runner = sale.runner(refund=["before", "after"])
    sale.settle(runner)
    if shipped:
        sale.seller.post(f"/auctions/{sale.id}/ship")
    reply = sale.buyer.post(f"/auctions/{sale.id}/dispute", {"reason": "it is broken"})
    assert (reply.status_code, reply.json()["state"]) == (202, "refunding")
    assert sale.seller.post(f"/auctions/{sale.id}/ship").status_code == 409
    sale.settle(runner)
    assert (sale.state, sale.auction_status) == ("refunded", "cancelled")
    assert sale.balances() == (8000, 0)


def delivered(sale, **faults):
    sale.begin()
    runner = sale.runner(**faults)
    sale.settle(runner)
    sale.seller.post(f"/auctions/{sale.id}/ship")
    assert sale.buyer.post(f"/auctions/{sale.id}/confirm-delivery").status_code == 202
    return runner


def test_dispute_after_confirming_is_too_late(sale):
    delivered(sale)
    reply = sale.buyer.post(f"/auctions/{sale.id}/dispute", {"reason": "changed my mind"})
    assert (reply.status_code, reply.json()["error"]) == (409, "illegal_escrow_step")


@pytest.mark.parametrize("fault", ["before", "after"])
def test_release_is_never_given_up(sale, fault):
    """The buyer confirmed, so a refund would be wrong. Ask for a person and keep trying."""
    runner = delivered(sale, release=[fault] * 8)
    for _ in range(6):
        runner.run_once()
        sale.clock.now = sale.saga().due_at
    assert sale.saga().needs_attention
    sale.settle(runner)
    assert (sale.state, sale.saga().needs_attention) == ("completed", False)
    assert sale.balances() == (3000, 5000)


def test_release_refused_for_good_is_refunded(sale, monkeypatch):
    runner = delivered(sale)

    def refuse(_):
        raise PaymentDeclined("the seller's account is closed")

    monkeypatch.setattr(sale.payments, "release", refuse)
    sale.settle(runner)
    assert (sale.state, sale.auction_status) == ("refunded", "cancelled")
    assert sale.balances() == (8000, 0)
    reasons = [entry.get("reason") for entry in sale.saga().history]
    assert "the seller's account is closed" in reasons


class Crash(BaseException):
    """Not an Exception, so nothing in the runner can catch it."""


@pytest.mark.parametrize("step", ["hold", "release", "refund"])
def test_worker_dies_between_the_payment_and_saving_it(sale, monkeypatch, step):
    if step == "release":
        delivered(sale)
    else:
        sale.begin()
        if step == "refund":
            sale.settle(sale.runner())
            sale.buyer.post(f"/auctions/{sale.id}/dispute", {"reason": "broken"})
    dying = sale.runner()

    def crash(*_):
        raise Crash

    monkeypatch.setattr(dying, "_save", crash)
    with pytest.raises(Crash):
        dying.run_once()
    assert sale.payments.calls == [step]  # the money moved, but the saga does not know

    healthy = sale.runner()
    assert not healthy.run_once(), "the claim of the dead worker must run out first"
    sale.clock.advance(seconds=61)
    sale.settle(healthy)
    assert sale.payments.calls == [step]
    expected = {"hold": (3000, 0), "release": (3000, 5000), "refund": (8000, 0)}
    assert sale.balances() == expected[step]


def test_an_overtaken_worker_cannot_save(sale, monkeypatch):
    """Worker A is so slow that its claim runs out. B finishes the step and the buyer disputes.
    A's late result must not bring the old state back."""
    sale.begin()
    slow, fast = sale.runner(), sale.runner()
    save = slow._save
    late = []
    monkeypatch.setattr(slow, "_save", lambda *args: late.append(args))
    slow.run_once()
    sale.clock.advance(seconds=61)
    sale.settle(fast)
    sale.buyer.post(f"/auctions/{sale.id}/dispute", {"reason": "broken"})
    save(*late[0])
    assert sale.state == "refunding"
    sale.settle(fast)
    assert sale.balances() == (8000, 0)


def test_seller_never_ships(sale):
    sale.begin()
    runner = sale.runner()
    sale.settle(runner)
    sale.clock.advance(days=6, hours=23)
    assert not runner.run_once()
    sale.clock.advance(hours=1)
    sale.settle(runner)
    assert sale.state == "refunded"
    assert sale.balances() == (8000, 0)


def test_buyer_never_answers(sale):
    sale.begin()
    runner = sale.runner()
    sale.settle(runner)
    sale.seller.post(f"/auctions/{sale.id}/ship")
    sale.clock.advance(days=13, hours=23)
    assert not runner.run_once()
    sale.clock.advance(hours=1)
    sale.settle(runner)
    assert sale.state == "completed"
    assert sale.balances() == (3000, 5000)


@pytest.mark.parametrize("seed", range(20))
def test_random_faults_never_lose_money(sale, seed):
    rng = random.Random(seed)

    def faults():
        return [rng.choice(["before", "after", None]) for _ in range(12)]

    sale.begin()
    runner = sale.runner(hold=faults(), release=faults(), refund=faults())
    sale.settle(runner)
    if sale.state == "awaiting_delivery":
        sale.seller.post(f"/auctions/{sale.id}/ship")
        action = rng.choice(["confirm-delivery", "dispute"])
        sale.buyer.post(f"/auctions/{sale.id}/{action}", {"reason": "x"})
        assert sale.money() == sale.total
        sale.settle(runner)
    final = {"completed": (3000, 5000), "refunded": (8000, 0)}
    assert sale.balances() == final[sale.state]


def test_many_runners_at_once(sale):
    sale.begin()
    payments = [FlakyPayments() for _ in range(8)]
    barrier = threading.Barrier(8)

    def work(mine):
        runner = EscrowRunner(get_sessionmaker(), mine, sale.clock)
        barrier.wait()
        while runner.run_once():
            pass

    threads = [threading.Thread(target=work, args=(mine,)) for mine in payments]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert sum(len(mine.calls) for mine in payments) == 1
    assert sale.balances() == (3000, 0)
