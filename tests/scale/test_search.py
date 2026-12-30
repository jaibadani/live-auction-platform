"""The search index follows the catalog through events."""

from uuid import uuid4

import pytest
from sqlalchemy import select

from app.infra.models import Item, OutboxEvent
from app.infra.settings import get_settings
from app.services import search
from tests.kafka_tools import eventually, start_worker


@pytest.fixture
def index(monkeypatch):
    name = f"test-items-{uuid4().hex[:8]}"
    monkeypatch.setattr(get_settings(), "search_index", name)
    # For the workers. The topics are new too: item ids start at 1 again in every test, so
    # events from an earlier test would look like other versions of the same items.
    monkeypatch.setenv("SEARCH_INDEX", name)
    monkeypatch.setenv("KAFKA_PREFIX", f"{name}-")
    search.ensure_index()
    yield name
    search._client().indices.delete(index=name)


def refresh(index):
    search._client().indices.refresh(index=index)


def document(item_id, version, title, description=""):
    return {
        "item_id": item_id,
        "version": version,
        "seller_id": 1,
        "title": title,
        "description": description,
    }


def titles(client, q):
    reply = client.get("/search/items", params={"q": q})
    assert reply.status_code == 200, reply.text
    return [item["title"] for item in reply.json()["items"]]


def test_matching(client, index):
    search.index_item(document(1, 1, "Vintage camera", "A Leica from 1954"))
    search.index_item(document(2, 1, "Camera bag", "Fits vintage cameras too"))
    search.index_item(document(3, 1, "Wooden chair"))
    refresh(index)
    assert set(titles(client, "camera")) == {"Camera bag", "Vintage camera"}
    assert titles(client, "leica") == ["Vintage camera"]
    assert titles(client, "vintge camera")  # a typing mistake
    assert titles(client, "wooden camera") == []  # every word must match
    assert titles(client, "chairs") == ["Wooden chair"]  # plural
    assert titles(client, "') OR 1=1 {}") == []


def test_an_older_version_never_wins(client, index):
    assert search.index_item(document(1, 3, "Third"))
    assert not search.index_item(document(1, 2, "Second"))
    assert not search.index_item(document(1, 3, "Third"))
    refresh(index)
    assert titles(client, "third") == ["Third"]
    assert titles(client, "second") == []


def test_from_the_api_to_the_index(client, index, seller):
    workers = [start_worker("relay"), start_worker("indexer")]
    try:
        item = seller.post("/items", {"title": "Brass telescope"}).json()
        eventually(lambda: titles(client, "telescope") == ["Brass telescope"], timeout=40)
        seller.patch(f"/items/{item['id']}", {"title": "Brass microscope"})
        eventually(lambda: titles(client, "microscope") == ["Brass microscope"])
        assert titles(client, "telescope") == []
    finally:
        for worker in workers:
            worker.terminate()
        assert [worker.wait(15) for worker in workers] == [0, 0]


def test_versions_count_up_and_events_hold_the_whole_item(db, seller):
    item = seller.post("/items", {"title": "One", "description": "text"}).json()["id"]
    seller.patch(f"/items/{item}", {"title": "Two"})
    seller.patch(f"/items/{item}", {"description": "new"})
    payloads = [e.payload for e in db.scalars(select(OutboxEvent).order_by(OutboxEvent.id))]
    assert [(p["version"], p["title"], p["description"]) for p in payloads] == [
        (1, "One", "text"),
        (2, "Two", "text"),
        (3, "Two", "new"),
    ]


def test_rebuild(client, index, db, seller):
    for n in range(7):
        seller.post("/items", {"title": f"Clock number {n}"})
    newest = db.scalar(select(Item).order_by(Item.id.desc()))
    search.index_item(document(newest.id, 50, "Newer than the database"))
    assert search.rebuild(db, batch=3) == 6  # the newer document is left alone
    refresh(index)
    assert len(titles(client, "clock")) == 6
    assert titles(client, "newer database") == ["Newer than the database"]
    assert search.rebuild(db) == 0


def test_search_is_away(client, monkeypatch):
    search._client.cache_clear()
    monkeypatch.setattr(get_settings(), "search_url", "http://localhost:1")
    try:
        reply = client.get("/search/items", params={"q": "camera"})
        assert (reply.status_code, reply.json()["error"]) == (503, "search_unavailable")
    finally:
        search._client.cache_clear()
