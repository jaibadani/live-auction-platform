"""The single entry point in front of the modules.

Clients see one API. Each module keeps its own routes, and the gateway decides which modules
this process serves. Today that is all of them. `MODULES` can narrow it down, for example to
run bidding on machines of its own, without a change in the modules or in the clients.
"""

import json
import re
import time
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI
from fastapi.staticfiles import StaticFiles
from opentelemetry import trace
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api import (
    accounts,
    auctions,
    bidding,
    catalog,
    demo,
    errors,
    escrow,
    live,
    notifications,
    search,
)
from app.infra import metrics, telemetry
from app.infra.db import get_session
from app.infra.settings import get_settings
from app.services.bidding import Overloaded, create_ingest
from app.services.replies import error_body
from app.workers.local import LocalWorkers

MODULES: dict[str, APIRouter] = {
    "accounts": accounts.router,
    "catalog": catalog.router,
    "auctions": auctions.router,
    "bidding": bidding.router,
    "escrow": escrow.router,
    "live": live.router,
    "notifications": notifications.router,
    "search": search.router,
}
# Served only when MODULES names them: this one gives play money to anybody who asks.
OPTIONAL: dict[str, APIRouter] = {"demo": demo.router}
_WEB = Path(__file__).parent / "web"

_PROBES = {"/healthz", "/readyz"}
_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")


class RequestId:
    """Give every reply an X-Request-ID. A well-formed one from the client is kept."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self._app(scope, receive, send)
        given = Headers(scope=scope).get("x-request-id", "")
        request_id = given if _REQUEST_ID.fullmatch(given) else uuid4().hex
        trace.get_current_span().set_attribute("request_id", request_id)

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        await self._app(scope, receive, send_with_id)


class WakeWorkers:
    """The workers in this process rest while nobody uses it, so that the host can sleep."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket") and scope["path"] not in _PROBES:
            scope["app"].state.background.wake()
        await self._app(scope, receive, send)


class Admission:
    """Limit how many bids this process works on, before it spends any time on them.

    The queue of the ingest has its own limit, but a bid does work before it gets there:
    reading the token, the rate limit in Redis. In a spike, bids would pile up in front of
    that, where nothing is bounded. This is the first thing a bid meets, and refusing it here
    costs almost nothing. One auction may not take all the places.
    """

    _BID = re.compile(r"/auctions/([^/]+)/(?:bids|proxy-bid)")
    _BODY = json.dumps(error_body(Overloaded())).encode()

    def __init__(self, app: ASGIApp, limit: int, auction_limit: int) -> None:
        self._app, self._limit, self._auction_limit = app, limit, auction_limit
        self._active: Counter[str] = Counter()  # by auction
        self._total = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        bid = None
        if scope["type"] == "http" and scope["method"] in ("POST", "PUT"):
            bid = self._BID.fullmatch(scope["path"])
        if bid is None:
            return await self._app(scope, receive, send)
        auction, started, status = bid[1], time.perf_counter(), 500

        async def send_and_note(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self._limited(auction, scope, receive, send_and_note)
        finally:
            seconds = time.perf_counter() - started
            metrics.BID_SECONDS.labels(metrics.outcome_of(status)).observe(seconds)

    async def _limited(self, auction: str, scope: Scope, receive: Receive, send: Send) -> None:
        if self._total >= self._limit or self._active[auction] >= self._auction_limit:
            headers = [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(self._BODY)).encode()),
                (b"retry-after", b"1"),
            ]
            await send({"type": "http.response.start", "status": 503, "headers": headers})
            return await send({"type": "http.response.body", "body": self._BODY})
        self._total += 1
        metrics.BIDS_ACTIVE.inc()
        self._active[auction] += 1
        try:
            await self._app(scope, receive, send)
        finally:
            self._total -= 1
            metrics.BIDS_ACTIVE.dec()
            self._active[auction] -= 1
            if not self._active[auction]:
                del self._active[auction]


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.hub = live.create_hub()
    app.state.ingest = create_ingest()
    app.state.background = LocalWorkers() if get_settings().local_workers else None
    yield
    if app.state.background:
        app.state.background.close()
    await app.state.ingest.close()
    await app.state.hub.close()


def create_app() -> FastAPI:
    telemetry.setup("api")
    metrics.serve()
    app = FastAPI(
        title="Live Auction Platform",
        lifespan=_lifespan,
        # FastAPI starts the trace of a request itself. A watcher stays for hours, which makes
        # no useful trace.
        telemetry={
            "exclude": lambda scope: scope["type"] != "http" or scope["path"] in _PROBES,
            "operation_spans": False,
            "metrics": False,
            "logs": False,
        },
    )
    # The one added last is the first to see a request.
    settings = get_settings()
    app.add_middleware(
        Admission,
        limit=settings.ingest_max_active,
        auction_limit=settings.ingest_auction_active,
    )
    app.add_middleware(RequestId)
    if settings.local_workers:
        app.add_middleware(WakeWorkers)
    errors.install(app)
    for name in get_settings().modules or MODULES:
        app.include_router((MODULES | OPTIONAL)[name])

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        """The process answers."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["ops"])
    def readyz(db: Annotated[Session, Depends(get_session)]) -> dict[str, str]:
        """The process can do its work. Most requests need no Redis, so it is not checked."""
        db.execute(text("SELECT 1"))
        return {"status": "ready"}

    if "demo" in settings.modules:
        app.mount("/", StaticFiles(directory=_WEB, html=True))  # last: it matches every path
    return app
