import math
from datetime import datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.infra.cache import Cache
from app.infra.clock import Clock, get_clock
from app.infra.db import get_read_session, get_session
from app.infra.models import Role
from app.infra.ratelimit import Bucket, RateLimiter
from app.infra.redis import get_redis
from app.infra.security import Principal, read_token
from app.infra.settings import get_settings
from app.services.bidding import Ingest

# Dependencies that do no I/O are `async`: FastAPI would run a plain function in a worker
# thread, and each hop costs more than the work done here.
_bearer = HTTPBearer(auto_error=False)


async def current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    principal = read_token(credentials.credentials) if credentials else None
    if principal is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "missing or invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return principal


def require(*roles: Role):
    """Allow only the given roles. Admin is not implied: list it where it is meant."""

    async def check(user: Annotated[Principal, Depends(current_user)]) -> Principal:
        if user.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "your role cannot do this")
        return user

    return check


async def _now(clock: Annotated[Clock, Depends(get_clock)]) -> datetime:
    return clock()


async def get_item_cache() -> Cache:
    settings = get_settings()
    return Cache(get_redis(), settings.item_cache_ttl_seconds, enabled=settings.item_cache_enabled)


async def _ingest(request: Request) -> Ingest:
    return request.app.state.ingest


Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=200, description="`next_cursor` of a page")]
Db = Annotated[Session, Depends(get_session)]
# May lag behind by a moment. Never use it to decide something.
ReadDb = Annotated[Session, Depends(get_read_session)]
ItemCache = Annotated[Cache, Depends(get_item_cache)]
IngestDep = Annotated[Ingest, Depends(_ingest)]
ClockDep = Annotated[Clock, Depends(get_clock)]
Now = Annotated[datetime, Depends(_now)]
AnyUser = Annotated[Principal, Depends(current_user)]
Buyer = Annotated[Principal, Depends(require(Role.BUYER))]
BuyerOrAdmin = Annotated[Principal, Depends(require(Role.BUYER, Role.ADMIN))]
Seller = Annotated[Principal, Depends(require(Role.SELLER, Role.ADMIN))]
Admin = Annotated[Principal, Depends(require(Role.ADMIN))]


def client_address(request: Request) -> str:
    if header := get_settings().client_ip_header:
        return request.headers.get(header, "unknown")[:64]
    return request.client.host if request.client else "unknown"


def _limited_buyer(user: Buyer, request: Request) -> Principal:
    """A buyer who is within the bidding limits.

    The address is that of the direct peer. Behind a load balancer, start uvicorn with
    --forwarded-allow-ips so that it reads X-Forwarded-For from that balancer only, or set
    CLIENT_IP_HEADER to a header that the balancer always overwrites.
    """
    settings = get_settings()
    address = client_address(request)
    wait_ms = RateLimiter(get_redis()).wait_ms(
        Bucket(f"rl:user:{user.user_id}", settings.bid_user_burst, settings.bid_user_per_second),
        Bucket(f"rl:ip:{address}", settings.bid_ip_burst, settings.bid_ip_per_second),
    )
    if wait_ms:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many bids; slow down",
            headers={"Retry-After": str(math.ceil(wait_ms / 1000))},
        )
    return user


LimitedBuyer = Annotated[Principal, Depends(_limited_buyer)]
