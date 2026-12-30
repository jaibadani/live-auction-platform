"""Run a request at most once per (user, key) and replay its stored reply afterwards.

The key row, the reply and the effects of the request commit in one transaction, so there is
no moment at which the bid exists but the key does not.
"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, func, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.infra.models import IdempotencyKey
from app.services.errors import ServiceError


class KeyReused(ServiceError):
    code = "idempotency_key_reused"

    def __init__(self) -> None:
        super().__init__("this Idempotency-Key was already used for a different request")


@dataclass(frozen=True, slots=True)
class Reply:
    status_code: int
    body: dict
    replayed: bool = False


def run(
    session: Session,
    user_id: int,
    key: str | None,
    request: dict,
    handle: Callable[[], tuple[int, dict]],
) -> Reply:
    """Call `handle` and commit, or return what it answered last time.

    If `handle` raises, nothing is stored and the client may retry with the same key.
    """
    if key is None:
        reply = Reply(*handle())
        session.commit()
        return reply

    fingerprint = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    # If another request with this key is still running, Postgres waits here for it to finish.
    claimed = session.scalar(
        insert(IdempotencyKey)
        .values(user_id=user_id, key=key, fingerprint=fingerprint)
        .on_conflict_do_nothing()
        .returning(IdempotencyKey.key)
    )
    if claimed is None:
        stored = session.get_one(IdempotencyKey, (user_id, key))
        if stored.fingerprint != fingerprint:
            raise KeyReused
        return Reply(stored.status_code, stored.body, replayed=True)

    status_code, body = handle()
    session.execute(
        update(IdempotencyKey)
        .where(IdempotencyKey.user_id == user_id, IdempotencyKey.key == key)
        .values(status_code=status_code, body=body)
    )
    session.commit()
    return Reply(status_code, body)


def purge(session: Session, older_than: timedelta) -> int:
    """Delete old keys. After this a very late retry would count as a new request."""
    result = session.execute(
        delete(IdempotencyKey).where(IdempotencyKey.created_at < func.now() - older_than)
    )
    session.commit()
    return result.rowcount
