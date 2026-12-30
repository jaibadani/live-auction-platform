import pytest
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from app.infra.cache import Cache


@pytest.fixture
def cache(redis):
    return Cache(redis, 60)


def test_second_read_comes_from_the_cache(cache, redis):
    assert cache.get_or_load("k", lambda: {"v": 1}) == {"v": 1}
    assert cache.get_or_load("k", lambda: pytest.fail("should not load")) == {"v": 1}
    assert 60 <= redis.ttl("k") <= 66


def test_reader_that_raced_a_writer_does_not_store_the_old_value(cache):
    def load_while_a_writer_commits():
        cache.invalidate("k")  # the write lands after our database read, before our store
        return {"v": "old"}

    cache.get_or_load("k", load_while_a_writer_commits)
    assert cache.get_or_load("k", lambda: {"v": "new"}) == {"v": "new"}


def test_works_without_redis():
    dead = Redis(port=1, socket_connect_timeout=0.1, retry=Retry(NoBackoff(), 0))
    cache = Cache(dead, 60)
    assert cache.get_or_load("k", lambda: {"v": 1}) == {"v": 1}
    cache.invalidate("k")


def test_item_page_is_cached_and_updates_are_visible_at_once(client, seller, redis):
    item = seller.post("/items", {"title": "Lamp"}).json()
    path = f"/items/{item['id']}"
    first = client.get(path).json()
    assert redis.exists(f"item:{item['id']}")
    assert client.get(path).json() == first == item

    seller.patch(path, {"title": "Brass lamp"})
    assert client.get(path).json()["title"] == "Brass lamp"


def test_missing_items_are_not_cached(client, redis):
    assert client.get("/items/42").status_code == 404
    assert not redis.exists("item:42")
