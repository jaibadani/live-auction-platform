from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select

from app.infra.models import Bid, IdempotencyKey, Role


@pytest.fixture
def count(db):
    def run(model) -> int:
        db.rollback()  # a new transaction, so we see what the requests committed
        return db.scalar(select(func.count()).select_from(model))

    return run


def bid(actor, auction, amount=1000, key="k1"):
    return actor.post(
        f"/auctions/{auction}/bids", {"amount": amount}, headers={"Idempotency-Key": key}
    )


def test_same_key_twice_places_one_bid(buyer, make_auction, count):
    auction = make_auction()
    first, second = bid(buyer, auction), bid(buyer, auction)
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    assert "idempotent-replayed" not in first.headers
    assert second.headers["idempotent-replayed"] == "true"
    assert count(Bid) == 1


def test_parallel_retries_place_one_bid(buyer, make_auction, count):
    auction = make_auction()
    with ThreadPoolExecutor(10) as pool:
        replies = list(pool.map(lambda _: bid(buyer, auction), range(20)))
    assert {r.status_code for r in replies} == {201}
    assert len({r.text for r in replies}) == 1
    assert sum("idempotent-replayed" not in r.headers for r in replies) == 1
    assert count(Bid) == 1


def test_refusals_are_replayed(make_actor, make_auction):
    """The first answer stands, even if the same bid would be judged differently now."""
    auction = make_auction()
    alice, bob = make_actor(Role.BUYER), make_actor(Role.BUYER)
    first = bid(alice, auction, amount=500)
    bid(bob, auction, amount=1000)
    second = bid(alice, auction, amount=500)
    assert first.status_code == second.status_code == 409
    assert first.json()["minimum"] == second.json()["minimum"] == 1000


def test_same_key_for_a_different_request_is_an_error(buyer, make_auction, count):
    auction = make_auction()
    bid(buyer, auction, amount=1000)
    response = bid(buyer, auction, amount=2000)
    assert response.status_code == 422
    assert response.json()["error"] == "idempotency_key_reused"
    assert count(Bid) == 1


def test_users_do_not_share_keys(make_actor, make_auction, count):
    auction = make_auction()
    assert bid(make_actor(Role.BUYER), auction, 1000).status_code == 201
    assert bid(make_actor(Role.BUYER), auction, 2000).status_code == 201
    assert count(Bid) == 2


def test_a_failed_request_does_not_use_up_the_key(buyer, make_auction, count):
    assert bid(buyer, 999).status_code == 404
    assert count(IdempotencyKey) == 0
    assert bid(buyer, make_auction()).status_code == 201


def test_proxy_bids_accept_a_key(buyer, make_auction):
    path, headers = f"/auctions/{make_auction()}/proxy-bid", {"Idempotency-Key": "p"}
    first = buyer.put(path, {"max_amount": 5000}, headers=headers)
    second = buyer.put(path, {"max_amount": 5000}, headers=headers)
    assert first.json() == second.json()
    assert second.headers["idempotent-replayed"] == "true"
