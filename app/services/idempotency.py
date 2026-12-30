"""Run a request at most once per (user, key) and replay its stored reply afterwards.

The key row, the reply and the effects of the request commit in one transaction, so there is
no moment at which the bid exists but the key does not.
"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict
from datetime import timedelta

from sqlalchemy import delete, func, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.domain.placement import BidCommand
from app.infra.models import IdempotencyKey
from app.services.errors import ServiceError
from app.services.replies import Reply


class KeyReused(ServiceError):
    code = "idempotency_key_reused"

    def __init__(self) -> None:
        super().__init__("this Idempotency-Key was already used for a different request")


def run(
    session: Session, command: BidCommand, key: str | None, handle: Callable[[], Reply]
) -> Reply:
    """Call `handle` and commit, or return what it answered last time.

    If `handle` raises, nothing is stored and the client may retry with the same key.
    """
    if key is None:
        reply = handle()
        session.commit()
        return reply

    user_id = command.bidder_id
    request = json.dumps(asdict(command), sort_keys=True)
    fingerprint = hashlib.sha256(request.encode()).hexdigest()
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

    reply = handle()
    session.execute(
        update(IdempotencyKey)
        .where(IdempotencyKey.user_id == user_id, IdempotencyKey.key == key)
        .values(status_code=reply.status_code, body=reply.body)
    )
    session.commit()
    return reply


def purge(session: Session, older_than: timedelta) -> int:
    """Delete old keys. After this a very late retry would count as a new request."""
    result = session.execute(
        delete(IdempotencyKey).where(IdempotencyKey.created_at < func.now() - older_than)
    )
    session.commit()
    return result.rowcount
