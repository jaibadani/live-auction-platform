from datetime import datetime
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.infra.cache import Cache
from app.infra.clock import Clock, get_clock
from app.infra.db import get_session
from app.infra.models import Role
from app.infra.redis import get_redis
from app.infra.security import Principal, read_token
from app.infra.settings import get_settings

_bearer = HTTPBearer(auto_error=False)


def current_user(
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

    def check(user: Annotated[Principal, Depends(current_user)]) -> Principal:
        if user.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "your role cannot do this")
        return user

    return check


def _now(clock: Annotated[Clock, Depends(get_clock)]) -> datetime:
    return clock()


def get_item_cache() -> Cache:
    return Cache(get_redis(), get_settings().item_cache_ttl_seconds)


Db = Annotated[Session, Depends(get_session)]
ItemCache = Annotated[Cache, Depends(get_item_cache)]
Now = Annotated[datetime, Depends(_now)]
AnyUser = Annotated[Principal, Depends(current_user)]
Buyer = Annotated[Principal, Depends(require(Role.BUYER))]
Seller = Annotated[Principal, Depends(require(Role.SELLER, Role.ADMIN))]
Admin = Annotated[Principal, Depends(require(Role.ADMIN))]
