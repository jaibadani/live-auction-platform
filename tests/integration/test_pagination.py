from datetime import timedelta

import pytest

from app.domain.auction import AuctionStatus
from app.infra.models import Auction, Bid, Item
from tests.conftest import NOW


def walk(client, path, limit, **filters):
    """Follow next_cursor to the end and return the ids of every page."""
    pages, cursor = [], None
    while True:
        params = {"limit": limit} | filters | ({"cursor": cursor} if cursor else {})
        page = client.get(path, params=params).json()
        pages.append([row["id"] for row in page["items"]])
        cursor = page["next_cursor"]
        if cursor is None:
            return pages


def add_auctions(db, seller, end_times, category="books"):
    items = [Item(seller_id=seller.id, title=f"Item {n}") for n in range(len(end_times))]
    db.add_all(items)
    db.flush()
    rows = [
        Auction(
            item_id=item.id,
            category=category,
            status=AuctionStatus.LIVE,
            starting_price=1000,
            min_increment=100,
            start_time=NOW - timedelta(days=1),
            end_time=end_time,
            original_end_time=end_time,
        )
        for item, end_time in zip(items, end_times, strict=True)
    ]
    db.add_all(rows)
    db.commit()
    return [row.id for row in rows]


@pytest.fixture
def busy_auction(db, seller, buyer):
    """23 bids in groups of 5 that share a timestamp, so pages split between equal times."""
    [auction] = add_auctions(db, seller, [NOW + timedelta(hours=1)])
    for n in range(23):
        at = NOW + timedelta(seconds=n // 5)
        db.add(
            Bid(
                auction_id=auction,
                bidder_id=buyer.id,
                amount=1000 + n,
                sequence=n + 1,
                created_at=at,
            )
        )
        db.flush()
    db.commit()
    return auction


@pytest.mark.parametrize("limit", [1, 4, 5, 22, 23, 24])
def test_history_has_no_gaps_or_duplicates(client, busy_auction, limit):
    pages = walk(client, f"/auctions/{busy_auction}/bids", limit)
    assert [row for page in pages for row in page] == list(range(23, 0, -1))
    assert all(len(page) == limit for page in pages[:-1])


def test_new_bids_do_not_shift_later_pages(client, db, buyer, busy_auction):
    path = f"/auctions/{busy_auction}/bids"
    first = client.get(path, params={"limit": 10}).json()
    late = NOW + timedelta(minutes=5)
    db.add(
        Bid(auction_id=busy_auction, bidder_id=buyer.id, amount=9999, sequence=24, created_at=late)
    )
    db.commit()
    second = client.get(path, params={"limit": 10, "cursor": first["next_cursor"]}).json()
    assert [row["id"] for row in second["items"]] == list(range(13, 3, -1))


@pytest.mark.parametrize("limit", [1, 3, 7])
def test_listing_has_no_gaps_or_duplicates(client, db, seller, limit):
    # Ids and end times run in different orders, and several auctions end together.
    ends = [NOW + timedelta(hours=1 + (n * 7) % 5) for n in range(17)]
    ids = add_auctions(db, seller, ends)
    add_auctions(db, seller, ends[:4], category="lamps")
    expected = [i for _, i in sorted(zip(ends, ids, strict=True))]
    pages = walk(client, "/auctions", limit, category="books")
    assert [row for page in pages for row in page] == expected


def test_empty_listing(client):
    assert client.get("/auctions").json() == {"items": [], "next_cursor": None}


@pytest.mark.parametrize("cursor", ["x", "!!!", "bm90LWEtY3Vyc29y", "MjAyNi0wMS0wMXwx", "é"])
def test_bad_cursors_are_a_client_error(client, make_auction, cursor):
    path = f"/auctions/{make_auction()}/bids"
    response = client.get(path, params={"cursor": cursor})
    assert (response.status_code, response.json()["error"]) == (400, "invalid_cursor")
