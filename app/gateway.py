"""The single entry point in front of the modules.

Clients see one API. Each module keeps its own routes, and the gateway decides which modules
this process serves. Today that is all of them. `MODULES` can narrow it down, for example to
run bidding on machines of its own, without a change in the modules or in the clients.
"""

import json
import re
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import APIRouter, FastAPI
from opentelemetry import trace
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api import (
    accounts,
    auctions,
    bidding,
    catalog,
    errors,
    escrow,
    live,
    notifications,
    search,
)
from app.infra import telemetry
from app.infra.settings import get_settings
from app.services.bidding import Overloaded, create_ingest
from app.services.replies import error_body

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
        auction = bid[1]
        if self._total >= self._limit or self._active[auction] >= self._auction_limit:
            headers = [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(self._BODY)).encode()),
                (b"retry-after", b"1"),
            ]
            await send({"type": "http.response.start", "status": 503, "headers": headers})
            return await send({"type": "http.response.body", "body": self._BODY})
        self._total += 1
        self._active[auction] += 1
        try:
            await self._app(scope, receive, send)
        finally:
            self._total -= 1
            self._active[auction] -= 1
            if not self._active[auction]:
                del self._active[auction]


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.hub = live.create_hub()
    app.state.ingest = create_ingest()
    yield
    await app.state.ingest.close()
    await app.state.hub.close()


def create_app() -> FastAPI:
    telemetry.setup("api")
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
    errors.install(app)
    for name in get_settings().modules or MODULES:
        app.include_router(MODULES[name])

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app
