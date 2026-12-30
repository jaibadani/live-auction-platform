import pytest

from app.infra.models import Role

ITEM = {"title": "Lamp"}


@pytest.mark.parametrize(
    ("role", "expected"), [(Role.BUYER, 403), (Role.SELLER, 201), (Role.ADMIN, 201)]
)
def test_who_can_create_items(make_actor, role, expected):
    assert make_actor(role).post("/items", ITEM).status_code == expected


@pytest.mark.parametrize(
    ("role", "expected"), [(Role.BUYER, 201), (Role.SELLER, 403), (Role.ADMIN, 403)]
)
def test_who_can_bid(make_actor, make_auction, role, expected):
    auction = make_auction()
    response = make_actor(role).post(f"/auctions/{auction}/bids", {"amount": 1000})
    assert response.status_code == expected


@pytest.mark.parametrize(
    ("role", "expected"), [(Role.BUYER, 403), (Role.SELLER, 403), (Role.ADMIN, 200)]
)
def test_who_can_credit_wallets(make_actor, buyer, role, expected):
    response = make_actor(role).post(f"/admin/wallets/{buyer.id}/credit", {"amount": 500})
    assert response.status_code == expected


def test_a_seller_cannot_touch_another_sellers_things(make_actor, make_auction, client):
    auction = make_auction(live=False)
    item = client.get(f"/auctions/{auction}").json()["item_id"]
    other = make_actor(Role.SELLER)
    assert other.patch(f"/items/{item}", {"title": "Mine"}).status_code == 403
    assert other.post(f"/auctions/{auction}/start").status_code == 403
    assert other.post(f"/auctions/{auction}/cancel").status_code == 403


def test_reading_needs_no_account(client, make_auction):
    auction = make_auction()
    for path in ("/auctions", f"/auctions/{auction}", f"/auctions/{auction}/bids"):
        assert client.get(path).status_code == 200


def test_anonymous_cannot_write(client, make_auction):
    auction = make_auction()
    assert client.post("/items", json=ITEM).status_code == 401
    assert client.post(f"/auctions/{auction}/bids", json={"amount": 1000}).status_code == 401
