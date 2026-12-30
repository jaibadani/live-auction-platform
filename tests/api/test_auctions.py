from datetime import timedelta

import pytest

from app.infra.models import Role
from tests.conftest import NOW


def amounts(client, auction):
    return [b["amount"] for b in client.get(f"/auctions/{auction}/bids").json()["items"]]


def test_bid_moves_the_price(client, buyer, make_auction):
    auction = make_auction()
    result = buyer.post(f"/auctions/{auction}/bids", {"amount": 1000})
    assert result.status_code == 201
    assert result.json()["leading"] is True
    state = client.get(f"/auctions/{auction}").json()
    assert (state["current_price"], state["high_bidder_id"]) == (1000, buyer.id)


def test_low_bid_reports_the_minimum(buyer, make_auction):
    auction = make_auction()
    buyer.post(f"/auctions/{auction}/bids", {"amount": 1000})
    response = buyer.post(f"/auctions/{auction}/bids", {"amount": 1099})
    assert response.status_code == 409
    assert response.json()["error"] == "bid_too_low"
    assert response.json()["minimum"] == 1100


@pytest.mark.parametrize("amount", [0, -1, 1.5, "abc", None, 2**63])
def test_malformed_amounts(buyer, make_auction, amount):
    auction = make_auction()
    assert buyer.post(f"/auctions/{auction}/bids", {"amount": amount}).status_code == 422


def test_proxy_defends_the_lead(client, make_actor, make_auction):
    auction = make_auction()
    alice, bob = make_actor(Role.BUYER), make_actor(Role.BUYER)
    alice.put(f"/auctions/{auction}/proxy-bid", {"max_amount": 5000})
    assert amounts(client, auction) == [1000]

    response = bob.post(f"/auctions/{auction}/bids", {"amount": 2000}).json()
    assert response["bid_id"] is not None and response["leading"] is False
    assert amounts(client, auction) == [2100, 2000, 1000]


def test_bid_that_ties_a_proxy_is_refused_but_moves_the_price(client, make_actor, make_auction):
    auction = make_auction()
    alice, bob = make_actor(Role.BUYER), make_actor(Role.BUYER)
    alice.put(f"/auctions/{auction}/proxy-bid", {"max_amount": 5000})
    response = bob.post(f"/auctions/{auction}/bids", {"amount": 5000})
    assert response.status_code == 409
    assert response.json()["error"] == "outbid_by_proxy"
    state = client.get(f"/auctions/{auction}").json()
    assert (state["current_price"], state["high_bidder_id"]) == (5000, alice.id)


def test_proxy_maximum_is_never_exposed(client, buyer, make_auction):
    auction = make_auction()
    buyer.put(f"/auctions/{auction}/proxy-bid", {"max_amount": 987654})
    for path in ("/auctions", f"/auctions/{auction}", f"/auctions/{auction}/bids"):
        assert "987654" not in client.get(path).text


def test_auction_opens_itself_at_the_start_time(buyer, make_auction, clock):
    start = (NOW + timedelta(minutes=10)).isoformat()
    auction = make_auction(live=False, start_time=start)
    assert buyer.post(f"/auctions/{auction}/bids", {"amount": 1000}).status_code == 409
    clock.advance(minutes=10)
    assert buyer.post(f"/auctions/{auction}/bids", {"amount": 1000}).status_code == 201


def test_bids_stop_at_the_end_time_and_then_it_closes(buyer, seller, make_auction, clock):
    auction = make_auction()
    assert seller.post(f"/auctions/{auction}/close").status_code == 409
    clock.advance(hours=1)
    assert buyer.post(f"/auctions/{auction}/bids", {"amount": 1000}).status_code == 409
    assert seller.post(f"/auctions/{auction}/close").json()["status"] == "closed"
    response = seller.post(f"/auctions/{auction}/start")
    assert (response.status_code, response.json()["error"]) == (409, "illegal_transition")


def test_seller_cannot_cancel_once_there_are_bids(buyer, seller, admin, make_auction):
    auction = make_auction()
    buyer.post(f"/auctions/{auction}/bids", {"amount": 1000})
    assert seller.post(f"/auctions/{auction}/cancel").status_code == 409
    assert admin.post(f"/auctions/{auction}/cancel").json()["status"] == "cancelled"


def test_item_can_be_listed_again_only_after_cancelling(seller, client, make_auction):
    auction = make_auction()
    body = client.get(f"/auctions/{auction}").json()
    assert seller.post("/auctions", body).status_code == 409
    seller.post(f"/auctions/{auction}/cancel")
    assert seller.post("/auctions", body).status_code == 201


def test_listing_filters(client, make_auction):
    cameras, books = make_auction(), make_auction(category="Books", live=False)

    def ids(query):
        return [a["id"] for a in client.get(f"/auctions?{query}").json()["items"]]

    assert ids("") == [cameras, books]
    assert ids("category=books") == [books]
    assert ids("status=live") == [cameras]


def test_missing_auction_is_404(client, buyer):
    assert client.get("/auctions/999").status_code == 404
    assert buyer.post("/auctions/999/bids", {"amount": 1000}).status_code == 404
