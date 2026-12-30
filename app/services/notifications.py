"""Tell users what happened to their bids."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.infra.models import Notification
from app.services.pagination import Page, decode, to_page

OUTBID = "outbid"


def notify_outbid(session: Session, event_id: str, occurred_at: str, bid: dict) -> bool:
    """Returns whether a notification was added. A repeated event adds none."""
    if bid["outbid_user_id"] is None:
        return False
    added = session.scalar(
        insert(Notification)
        .values(
            event_id=UUID(event_id),
            user_id=bid["outbid_user_id"],
            kind=OUTBID,
            data={"auction_id": bid["auction_id"], "price": bid["amount"]},
            created_at=datetime.fromisoformat(occurred_at),
        )
        .on_conflict_do_nothing()
        .returning(Notification.id)
    )
    session.commit()
    return added is not None


def list_for(session: Session, user_id: int, limit: int, cursor: str | None) -> Page[Notification]:
    """Newest first."""
    query = (
        select(Notification)
        .where(Notification.user_id == user_id)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(limit + 1)
    )
    if cursor:
        query = query.where(tuple_(Notification.created_at, Notification.id) < decode(cursor))
    return to_page(session.scalars(query).all(), limit, "created_at")
