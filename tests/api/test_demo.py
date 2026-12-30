"""The hosted demo: guests with play money, and all background work inside the API process."""

import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.gateway import create_app
from app.infra.clock import utcnow
from app.infra.models import Notification
from app.infra.settings import get_settings
from app.workers.local import LocalWorkers

MODULES = ["auctions", "bidding", "escrow", "live", "notifications", "demo"]


@pytest.fixture
def web(db, redis, clock, monkeypatch):
    from app.infra.clock import get_clock

    monkeypatch.setattr(get_settings(), "modules", MODULES)
    app = create_app()
    app.dependency_overrides[get_clock] = lambda: clock
    with TestClient(app) as client:
        yield client


@pytest.fixture
def workers(db, clock):
    found = LocalWorkers(clock=clock)  # asleep: the tests call run_once themselves
    yield found
    found.close()


def settle(workers):
    for _ in range(20):
        if not workers.run_once():
            return
    raise AssertionError("the background work never ends")


def play(web, path="/demo/auctions"):
    reply = web.post(path)
    assert reply.status_code == 201, reply.text
    return reply.json(), {"Authorization": f"Bearer {reply.json()['token']}"}


def test_a_whole_game(web, workers, clock, db):
    clock.now = utcnow()  # the escrow handler looks at the real clock
    game, me = play(web)
    auction = f"/auctions/{game['auction']['id']}"
    low = web.post(f"{auction}/bids", json={"amount": 100_000}, headers=me)
    assert low.status_code == 409
    beaten = web.post(f"{auction}/bids", json={"amount": 110_000}, headers=me).json()
    assert beaten["leading"] is False
    won = web.post(f"{auction}/bids", json={"amount": 400_000}, headers=me).json()
    assert won["leading"] is True

    clock.advance(minutes=5)
    settle(workers)
    assert web.get(f"{auction}/escrow", headers=me).json()["state"] == "awaiting_delivery"
    assert web.get("/demo/me", headers=me).json()["balance"] == 600_000
    assert web.post(f"/demo{auction}/ship", headers=me).status_code == 200
    assert web.post(f"{auction}/confirm-delivery", headers=me).status_code == 202
    settle(workers)
    assert web.get(f"{auction}/escrow", headers=me).json()["state"] == "completed"
    told = db.scalars(select(Notification.kind).where(Notification.user_id != game["player_id"]))
    assert told.all() == ["outbid"]  # the rival, once


def test_a_friend_can_join(web):
    game, _ = play(web)
    path = f"/demo/auctions/{game['auction']['id']}/join"
    friend, them = play(web, path)
    assert friend["player_id"] != game["player_id"]
    bid = web.post(
        f"/auctions/{game['auction']['id']}/bids", json={"amount": 500_000}, headers=them
    )
    assert bid.json()["leading"] is True


def test_guests_cannot_do_more_than_bid(web):
    game, me = play(web)
    auction = game["auction"]["id"]
    assert web.post(f"/auctions/{auction}/cancel", headers=me).status_code == 403
    assert web.post(f"/demo/auctions/{auction}/ship", headers=me).status_code == 404
    for path in ("/auth/register", "/auth/login", "/admin/wallets/1/credit", "/items"):
        assert web.post(path, json={}, headers=me).status_code in (404, 405)


def test_only_the_winner_can_make_the_seller_ship(web, workers, clock):
    game, me = play(web)
    path = f"/auctions/{game['auction']['id']}"
    _, them = play(web, f"/demo{path}/join")
    web.post(f"{path}/bids", json={"amount": 500_000}, headers=me)
    clock.advance(minutes=5)
    settle(workers)
    assert web.post(f"/demo{path}/ship", headers=them).status_code == 403


def test_new_games_are_limited_by_the_address_from_the_proxy(web, monkeypatch):
    monkeypatch.setattr(get_settings(), "client_ip_header", "X-Real-IP")
    codes = [
        web.post("/demo/auctions", headers={"X-Real-IP": "1.1.1.1"}).status_code for _ in range(9)
    ]
    assert codes == [201] * 8 + [429]
    assert web.post("/demo/auctions", headers={"X-Real-IP": "2.2.2.2"}).status_code == 201


def test_the_demo_is_off_by_default(client):
    assert client.post("/demo/auctions").status_code == 404
    assert client.get("/").status_code == 404


def test_the_page_is_served(web):
    assert "text/html" in web.get("/").headers["content-type"]
    assert web.get("/healthz").json() == {"status": "ok"}


def test_a_failing_handler_is_retried_in_order_and_then_given_up(web, clock):
    seen = []

    def handle(event):
        seen.append(event.type)
        if event.type == "BidPlaced":
            raise ValueError("broken")

    play(web)
    workers = LocalWorkers(clock=clock, handlers=(handle,), attempts=3)
    try:
        for _ in range(5):
            workers.run_once()
    finally:
        workers.close()
    assert seen == ["BidPlaced"] * 3


def test_workers_rest_until_somebody_comes(db, clock):
    calls = []
    workers = LocalWorkers(awake_seconds=0.3, poll_seconds=0.01, clock=clock)
    workers.run_once = lambda: calls.append(1)
    try:
        time.sleep(0.1)
        assert not calls
        workers.wake()
        time.sleep(0.5)
        worked = len(calls)
        assert worked
        time.sleep(0.2)
        assert len(calls) == worked
    finally:
        workers.close()
