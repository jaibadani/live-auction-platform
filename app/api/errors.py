from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.domain.errors import DomainError
from app.services.bidding import (
    BidConflict,
    BiddingUnavailable,
    OutcomeUnknown,
    Overloaded,
)
from app.services.errors import (
    Busy,
    Conflict,
    Forbidden,
    InvalidCredentials,
    NotFound,
    ServiceError,
)
from app.services.idempotency import KeyReused
from app.services.replies import error_body
from app.services.search import SearchUnavailable

STATUS: dict[type[Exception], int] = {
    DomainError: 409,
    NotFound: 404,
    Forbidden: 403,
    Conflict: 409,
    Busy: 503,
    InvalidCredentials: 401,
    KeyReused: 422,
    BidConflict: 503,
    BiddingUnavailable: 503,
    Overloaded: 503,
    SearchUnavailable: 503,
    OutcomeUnknown: 504,
    ServiceError: 400,
}


def status_for(exc: Exception) -> int:
    return next(STATUS[kind] for kind in type(exc).__mro__ if kind in STATUS)


async def _handle(_: Request, exc: Exception) -> JSONResponse:
    code = status_for(exc)
    headers = {"Retry-After": "1"} if code == 503 else None
    return JSONResponse(error_body(exc), code, headers)


def install(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, _handle)
    app.add_exception_handler(ServiceError, _handle)
