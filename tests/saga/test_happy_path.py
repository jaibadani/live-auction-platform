import pytest

from app.domain.events import AUCTION_EVENTS
from app.infra.models import Role
from tests.kafka_tools import eventually, start_worker


def test_sale_from_close_to_settled(sale):
    assert sale.begin()
    runner = sale.runner()
    sale.settle(runner)
    assert (sale.state, sale.auction_status) == ("awaiting_delivery", "paid")
    assert sale.balances() == (3000, 0)

    assert sale.seller.post(f"/auctions/{sale.id}/ship").status_code == 200
    assert sale.auction_status == "shipped"
    reply = sale.buyer.post(f"/auctions/{sale.id}/confirm-delivery")
    assert (reply.status_code, reply.json()["state"]) == (202, "releasing")
    sale.settle(runner)
    assert (sale.state, sale.auction_status) == ("completed", "settled")
    assert sale.balances() == (3000, 5000)
    assert [entry["what"] for entry in sale.saga().history] == [
        "awaiting_delivery",
        "shipped",
        "releasing",
        "completed",
    ]


def test_a_repeated_event_starts_one_saga(sale):
    assert sale.begin()
    assert not sale.begin()
    sale.settle(sale.runner())
    assert not sale.begin()
    assert sale.balances() == (3000, 0)


def test_no_winner_no_saga(db, clock):
    from app.services import escrow

    event = {"auction_id": 1, "winner_id": None, "seller_id": 1, "amount": None}
    assert not escrow.begin(db, event, clock())


@pytest.mark.parametrize(
    ("who", "action", "status"),
    [
        ("buyer", "ship", 403),
        ("other_seller", "ship", 403),
        ("seller", "confirm-delivery", 403),
        ("other_buyer", "confirm-delivery", 403),
        ("buyer", "confirm-delivery", 409),  # not shipped yet
        ("seller", "dispute", 403),
        ("other_buyer", "dispute", 403),
        ("admin", "dispute", 202),
        ("buyer", "dispute", 202),
        ("seller", "ship", 200),
    ],
)
def test_who_may_do_what(sale, make_actor, admin, who, action, status):
    sale.begin()
    sale.settle(sale.runner())
    people = {"buyer": sale.buyer, "seller": sale.seller, "admin": admin}
    if who.startswith("other"):
        people[who] = make_actor(Role(who.removeprefix("other_")))
    reply = people[who].post(f"/auctions/{sale.id}/{action}", {"reason": "broken"})
    assert reply.status_code == status, reply.text


def test_who_may_look(sale, make_actor):
    path = f"/auctions/{sale.id}/escrow"
    assert sale.buyer.get(path).status_code == 404
    sale.begin()
    assert sale.buyer.get(path).json()["state"] == "holding"
    assert sale.seller.get(path).status_code == 200
    assert make_actor(Role.BUYER).get(path).status_code == 403


def test_with_the_real_workers(sale):
    """The close event travels through the outbox, the relay and Kafka to the escrow worker."""
    workers = [start_worker("relay"), start_worker("escrow")]
    try:
        eventually(lambda: sale.auction_status == "paid", timeout=40)
        sale.seller.post(f"/auctions/{sale.id}/ship")
        # The API uses the test clock, the workers use the real one. Both must see it as due.
        sale.buyer.post(f"/auctions/{sale.id}/confirm-delivery")
        eventually(lambda: sale.auction_status == "settled")
        assert sale.balances() == (3000, 5000)
    finally:
        for worker in workers:
            worker.terminate()
        assert [worker.wait(15) for worker in workers] == [0, 0]
    assert AUCTION_EVENTS
