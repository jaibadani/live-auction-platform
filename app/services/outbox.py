"""Transactional outbox: an event is saved in the same transaction as the change it describes.

Either both are committed or neither is. Publishing is the job of `app.workers.relay`.
"""

from sqlalchemy.orm import Session

from app.domain.events import Event
from app.infra import telemetry
from app.infra.models import OutboxEvent


def add(session: Session, event: Event) -> None:
    """The caller commits."""
    session.add(
        OutboxEvent(
            event_id=event.event_id,
            topic=event.topic,
            key=event.key,
            type=event.type,
            payload=event.data,
            created_at=event.occurred_at,
            trace=telemetry.current().get("traceparent"),
        )
    )
    # Take the id now, while the caller holds the lock that orders the events.
    session.flush()
