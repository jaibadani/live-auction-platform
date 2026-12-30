import time

import pytest

from app.infra.models import Role
from app.infra.ratelimit import Bucket, RateLimiter
from app.infra.settings import get_settings


@pytest.fixture
def limits(monkeypatch):
    def set_limits(**values):
        for name, value in values.items():
            monkeypatch.setattr(get_settings(), name, value)

    return set_limits


def spam(actor, auction, times):
    """Send low bids: a refused bid costs a token just like an accepted one."""
    path = f"/auctions/{auction}/bids"
    return [actor.post(path, {"amount": 1}).status_code for _ in range(times)]


def test_a_user_over_the_burst_gets_429(make_actor, make_auction, limits):
    limits(bid_user_burst=3, bid_user_per_second=0.1)
    auction, alice, bob = make_auction(), make_actor(Role.BUYER), make_actor(Role.BUYER)
    assert spam(alice, auction, 5) == [409, 409, 409, 429, 429]
    assert spam(bob, auction, 1) == [409], "another user is not affected"

    refused = alice.post(f"/auctions/{auction}/bids", {"amount": 1})
    assert 1 <= int(refused.headers["retry-after"]) <= 10


def test_one_address_is_limited_across_users(make_actor, make_auction, limits):
    limits(bid_ip_burst=3, bid_ip_per_second=0.1)
    auction = make_auction()
    codes = [spam(make_actor(Role.BUYER), auction, 1)[0] for _ in range(5)]
    assert codes == [409, 409, 409, 429, 429]


def test_a_refused_request_places_no_bid(client, buyer, make_auction, limits):
    limits(bid_user_burst=1, bid_user_per_second=0.1)
    auction = make_auction()
    path = f"/auctions/{auction}/bids"
    assert buyer.post(path, {"amount": 1000}).status_code == 201
    assert buyer.post(path, {"amount": 2000}).status_code == 429
    assert client.get(f"/auctions/{auction}").json()["current_price"] == 1000


def test_the_bucket_refills(redis):
    limiter, bucket = RateLimiter(redis), Bucket("b", 2, 20)
    assert [limiter.wait_ms(bucket) for _ in range(2)] == [0, 0]
    wait = limiter.wait_ms(bucket)
    assert 0 < wait <= 50
    time.sleep(wait / 1000 + 0.005)
    assert limiter.wait_ms(bucket) == 0


def test_a_refusal_does_not_charge_the_other_bucket(redis):
    limiter = RateLimiter(redis)
    user, address = Bucket("user", 1, 0.01), Bucket("ip", 5, 0.01)
    limiter.wait_ms(user, address)
    for _ in range(10):
        assert limiter.wait_ms(user, address) > 0
    assert float(redis.hget("ip", "tokens")) == pytest.approx(4, abs=0.1)
