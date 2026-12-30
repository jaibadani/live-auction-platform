"""The single entry point in front of the modules.

Clients see one API. Each module keeps its own routes, and the gateway decides which modules
this process serves. Today that is all of them. `MODULES` can narrow it down, for example to
run bidding on machines of its own, without a change in the modules or in the clients.
"""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import APIRouter, FastAPI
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
from app.infra.settings import get_settings
from app.services.bidding import create_ingest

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

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        await self._app(scope, receive, send_with_id)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.hub = live.create_hub()
    app.state.ingest = create_ingest()
    yield
    await app.state.ingest.close()
    await app.state.hub.close()


def create_app() -> FastAPI:
    app = FastAPI(title="Live Auction Platform", lifespan=_lifespan)
    app.add_middleware(RequestId)
    errors.install(app)
    for name in get_settings().modules or MODULES:
        app.include_router(MODULES[name])

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app
