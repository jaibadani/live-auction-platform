"""All metrics in one place, and the port where Prometheus reads them.

METRICS_PORT=9100 opens a second port with /metrics and /healthz. It is not for the public.
"""

import logging
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

from app.infra import health
from app.infra.settings import get_settings

log = logging.getLogger(__name__)

# 0.2 is the limit in docs/slo.md, so it must be the edge of a bucket.
_SECONDS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1, 2.5, 5, 10)

BID_SECONDS = Histogram(
    "auction_bid_duration_seconds",
    "Time from the arrival of a bid to its answer",
    ["outcome"],  # accepted, rejected, overloaded, unknown, failed
    buckets=_SECONDS,
)
BIDS_ACTIVE = Gauge("auction_bids_active", "Bids that this process is working on")
BROADCAST_SECONDS = Histogram(
    "auction_broadcast_delay_seconds",
    "Time from the commit of a change to sending it to a watcher",
    buckets=_SECONDS,
)
WATCHERS = Gauge("auction_watchers", "Open live connections")
ESCROW_STEPS = Counter(
    "auction_escrow_steps_total",
    "Attempts to move money",
    ["step", "outcome"],  # holding, releasing, refunding; succeeded, declined, unknown
)
ESCROW_FINISHED = Counter("auction_escrow_finished_total", "Finished sales", ["result"])
ESCROW_STUCK = Gauge("auction_escrow_needs_attention", "Sales that wait for a person")
ESCROW_LATE = Gauge("auction_escrow_overdue_seconds", "How late the most overdue escrow step is")
OUTBOX_WAITING = Gauge("auction_outbox_unpublished", "Events that are not in Kafka yet")
OUTBOX_AGE = Gauge("auction_outbox_oldest_seconds", "Age of the oldest event not in Kafka yet")
PUBLISHED = Counter("auction_outbox_published_total", "Events sent to Kafka")
EVENTS = Counter(
    "auction_events_total",
    "Events that a consumer has read",
    ["group", "outcome"],  # handled, retried, dead_lettered
)


def outcome_of(status: int) -> str:
    """What the answer to a bid says about it."""
    if status < 300:
        return "accepted"
    if status < 500:
        return "rejected"  # too low, too late, too many, not allowed
    return {503: "overloaded", 504: "unknown"}.get(status, "failed")


def measure(gauge: Gauge, read: Callable[[], float]) -> None:
    """Ask when Prometheus asks. If that fails, this value is missing, but not the others."""

    def value() -> float:
        try:
            return read()
        except Exception as exc:
            log.warning("cannot measure %s: %s", gauge, exc)
            return float("nan")

    gauge.set_function(value)


def serve() -> None:
    port = get_settings().metrics_port
    if not port:
        return
    server = ThreadingHTTPServer(("", port), _Handler)
    threading.Thread(target=server.serve_forever, name="metrics", daemon=True).start()


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/metrics":
            self._reply(200, generate_latest(), CONTENT_TYPE_LATEST)
        elif self.path == "/healthz":
            stuck = health.stuck()
            text = f"stuck: {', '.join(stuck)}\n" if stuck else "ok\n"
            self._reply(503 if stuck else 200, text.encode(), "text/plain")
        else:
            self._reply(404, b"", "text/plain")

    def _reply(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_) -> None:
        pass
