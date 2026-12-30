from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.domain.errors import DomainError
from app.services.errors import (
    Conflict,
    Forbidden,
    InvalidCredentials,
    NotFound,
    ServiceError,
)
from app.services.idempotency import KeyReused

STATUS: dict[type[Exception], int] = {
    DomainError: 409,
    NotFound: 404,
    Forbidden: 403,
    Conflict: 409,
    InvalidCredentials: 401,
    KeyReused: 422,
    ServiceError: 400,
}


def status_for(exc: Exception) -> int:
    return next(STATUS[kind] for kind in type(exc).__mro__ if kind in STATUS)


def error_body(exc: DomainError | ServiceError) -> dict:
    # The attributes of a domain error (minimum, status, ...) are safe and useful to clients.
    return {"error": exc.code, "detail": str(exc), **vars(exc)}


async def _handle(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(error_body(exc), status_for(exc))


def install(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, _handle)
    app.add_exception_handler(ServiceError, _handle)
