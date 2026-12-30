import logging
import time
from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.infra.settings import get_settings

log = logging.getLogger(__name__)
_REPLICA_PAUSE = 5  # seconds to leave a replica alone after it failed


def _create(url: str, **connect_args) -> Engine:
    settings = get_settings()
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        connect_args=connect_args,
    )


@lru_cache
def get_engine() -> Engine:
    return _create(get_settings().database_url)


@lru_cache
def get_replica_engine() -> Engine:
    return _create(get_settings().replica_url, connect_timeout=1)


@lru_cache
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(get_engine(), expire_on_commit=False)


def get_session() -> Iterator[Session]:
    """One session per request. Services commit; anything uncommitted is rolled back."""
    with get_sessionmaker()() as session:
        yield session


_replica_paused_until = 0.0


def get_read_session() -> Iterator[Session]:
    """For lists that may be a moment old. Uses the replica, or the main database if there is
    no replica or it does not answer."""
    global _replica_paused_until
    if get_settings().replica_url and time.monotonic() >= _replica_paused_until:
        with Session(get_replica_engine(), expire_on_commit=False) as session:
            try:
                session.connection()
            except OperationalError as exc:
                _replica_paused_until = time.monotonic() + _REPLICA_PAUSE
                log.warning("using the main database, because the replica failed: %s", exc)
            else:
                yield session
                return
    yield from get_session()
