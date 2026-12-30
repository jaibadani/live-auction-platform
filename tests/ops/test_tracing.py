"""One bid gives one trace, through five processes: API, sequencer, relay, notifier, and Kafka
and Redis in between. A small collector in this test receives the spans, as Jaeger would."""

import gzip
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from app.infra.models import Role
from load.server import serve
from tests.kafka_tools import eventually, start_worker

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"


@pytest.fixture
def collector():
    """Received spans as (trace, id, parent, service, name)."""
    spans: list[tuple[str, str, str, str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            for group in ExportTraceServiceRequest.FromString(body).resource_spans:
                names = {a.key: a.value.string_value for a in group.resource.attributes}
                for scope in group.scope_spans:
                    for s in scope.spans:
                        ids = (s.trace_id.hex(), s.span_id.hex(), s.parent_span_id.hex())
                        spans.append((*ids, names["service.name"], s.name))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {
        "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{server.server_port}",
        "OTEL_BSP_SCHEDULE_DELAY": "200",
    }
    yield spans, env
    server.shutdown()


def test_one_trace_from_the_request_to_the_alert(collector, db, redis, make_auction, make_actor):
    spans, env = collector
    alice, bob = make_actor(Role.BUYER), make_actor(Role.BUYER)
    auction = make_auction(end_time=(datetime.now(UTC) + timedelta(hours=1)).isoformat())
    workers = [start_worker(name, **env) for name in ("sequencer", "relay", "notifier")]
    kafka = {"INGEST_MODE": "kafka", "INGEST_REPLY_SECONDS": "15"}
    try:
        with serve(8131, **env, **kafka) as base:
            path = f"{base}/auctions/{auction}/bids"
            alice_bid = {"json": {"amount": 1000}, "headers": alice.headers, "timeout": 30}
            assert httpx.post(path, **alice_bid).status_code == 201
            headers = bob.headers | {"traceparent": f"00-{TRACE}-00f067aa0ba902b7-01"}
            reply = httpx.post(path, json={"amount": 2000}, headers=headers, timeout=30)
            assert reply.status_code == 201
            httpx.get(f"{base}/healthz")

            def names():
                return {(service, name) for trace, *_, service, name in spans if trace == TRACE}

            eventually(lambda: ("auction-notifier", "notifier BidPlaced") in names(), 40)
            eventually(lambda: any(service == "auction-api" for service, _ in names()))
    finally:
        for worker in workers:
            worker.terminate()
        for worker in workers:
            worker.wait(15)

    assert {
        ("auction-api", "POST /auctions/{auction_id}/bids"),
        ("auction-api", "EVALSHA"),  # the rate limit in Redis
        ("auction-api", "send bid"),
        ("auction-sequencer", "handle bid"),
        ("auction-sequencer", "PUBLISH"),  # the answer, and the live update
        ("auction-relay", "publish BidPlaced"),
        ("auction-notifier", "notifier BidPlaced"),
    } <= names()
    mine = [span for span in spans if span[0] == TRACE]
    known = {span[1] for span in mine} | {"00f067aa0ba902b7"}
    assert all(span[2] in known for span in mine), "every span hangs on another one"
    # Listening for messages is not part of a bid, and neither are health checks.
    assert len({span[0] for span in spans}) == 2, [s[3:] for s in spans if s[0] != TRACE]
    assert not [span for span in spans if "healthz" in span[4]]


def test_an_event_without_a_trace(db, redis, make_auction):
    from sqlalchemy import select

    from app.infra.models import OutboxEvent

    make_auction()
    assert set(db.scalars(select(OutboxEvent.trace))) == {None}
