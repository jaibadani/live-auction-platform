import time

import httpx
import pytest
from prometheus_client import REGISTRY

from app.infra import health, metrics
from app.infra.models import Role
from load.server import serve
from tests.kafka_tools import eventually, start_worker


def value(name: str, **labels) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0


def bids(outcome: str) -> float:
    return value("auction_bid_duration_seconds_count", outcome=outcome)


def test_bids_are_counted_by_outcome(client, make_auction, buyer):
    auction = make_auction()
    before = {name: bids(name) for name in ("accepted", "rejected")}
    buyer.post(f"/auctions/{auction}/bids", {"amount": 1000})
    buyer.post(f"/auctions/{auction}/bids", {"amount": 1})  # too low
    client.post(f"/auctions/{auction}/bids", json={"amount": 5000})  # no token
    buyer.get(f"/auctions/{auction}/bids")  # not a bid
    assert bids("accepted") - before["accepted"] == 1
    assert bids("rejected") - before["rejected"] == 2
    assert value("auction_bids_active") == 0


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        (201, "accepted"),
        (409, "rejected"),
        (429, "rejected"),
        (500, "failed"),
        (503, "overloaded"),
        (504, "unknown"),
    ],
)
def test_outcomes(status, outcome):
    assert metrics.outcome_of(status) == outcome


def test_the_limit_of_the_slo_is_the_edge_of_a_bucket():
    """Otherwise Prometheus could only guess how many bids took less than 200 ms."""
    metrics.BID_SECONDS.labels("accepted").observe(0.1)
    assert value("auction_bid_duration_seconds_bucket", outcome="accepted", le="0.2") >= 1


def test_broadcast_delay_and_watchers(client, make_auction, buyer):
    auction = make_auction()
    before = value("auction_broadcast_delay_seconds_count")
    with client.websocket_connect(f"/auctions/{auction}/live") as socket:
        socket.receive_json()
        assert value("auction_watchers") == 1
        assert value("auction_broadcast_delay_seconds_count") == before, "the first is not a change"
        buyer.post(f"/auctions/{auction}/bids", {"amount": 1000})
        assert socket.receive_json()["price"] == 1000
        eventually(lambda: value("auction_broadcast_delay_seconds_count") == before + 1)
    eventually(lambda: value("auction_watchers") == 0)


def test_ready_and_alive(client):
    assert client.get("/healthz").status_code == client.get("/readyz").status_code == 200


def test_not_ready_without_a_database_but_alive(db):
    nowhere = "postgresql+psycopg://auction:auction@localhost:1/auction"
    with serve(8141, DATABASE_URL=nowhere) as base:
        assert httpx.get(f"{base}/healthz").status_code == 200
        assert httpx.get(f"{base}/readyz").status_code >= 500


def test_a_loop_that_hangs_is_noticed(monkeypatch):
    monkeypatch.setattr(health, "_beats", {})
    assert health.stuck() == []
    health.beat("payer")
    health.beat("consumer")
    assert health.stuck() == []
    health._beats["payer"] = time.monotonic() - 61
    assert health.stuck() == ["payer"]


def test_a_failed_measurement_hides_only_itself():
    def broken() -> float:
        raise RuntimeError("no database")

    metrics.measure(metrics.OUTBOX_AGE, broken)
    metrics.measure(metrics.OUTBOX_WAITING, lambda: 7)
    text = metrics.generate_latest().decode()
    assert "auction_outbox_oldest_seconds NaN" in text
    assert "auction_outbox_unpublished 7.0" in text


def test_workers_report_from_their_own_port(db, redis, make_auction, make_actor):
    """The real processes: the backlog appears while no relay runs, and goes away with one."""
    bidder, auction = make_actor(Role.BUYER), make_auction()
    bidder.post(f"/auctions/{auction}/bids", {"amount": 1000})

    def read(port: int, path: str = "metrics") -> str:
        try:
            return httpx.get(f"http://localhost:{port}/{path}").text
        except httpx.TransportError:
            return ""

    ports = {"escrow": 9151, "relay": 9152, "scheduler": 9153}
    workers = [start_worker(name, METRICS_PORT=str(port)) for name, port in ports.items()]
    try:
        eventually(lambda: "auction_escrow_needs_attention 0.0" in read(9151))
        eventually(lambda: "auction_outbox_unpublished 0.0" in read(9152))
        eventually(lambda: "auction_outbox_published_total 0.0" not in read(9152))
        for port in ports.values():
            eventually(lambda port=port: read(port, "healthz") == "ok\n")
    finally:
        for worker in workers:
            worker.terminate()
        for worker in workers:
            assert worker.wait(15) == 0
