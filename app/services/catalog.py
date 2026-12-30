from sqlalchemy.orm import Session

from app.domain import events
from app.infra.models import Item, Role
from app.infra.security import Principal
from app.services import outbox
from app.services.errors import Forbidden, NotFound


def create_item(session: Session, seller_id: int, title: str, description: str) -> Item:
    item = Item(seller_id=seller_id, title=title, description=description)
    session.add(item)
    session.flush()
    _announce(session, item)
    session.commit()
    return item


def get_item(session: Session, item_id: int) -> Item:
    item = session.get(Item, item_id)
    if item is None:
        raise NotFound("item")
    return item


def owned_item(session: Session, item_id: int, who: Principal) -> Item:
    item = get_item(session, item_id)
    if item.seller_id != who.user_id and who.role is not Role.ADMIN:
        raise Forbidden("this item belongs to another seller")
    return item


def update_item(session: Session, item_id: int, who: Principal, changes: dict) -> Item:
    item = owned_item(session, item_id, who)
    for field, value in changes.items():
        setattr(item, field, value)
    # Counted by the database, so that two changes at once cannot get the same number.
    item.version = Item.version + 1
    session.flush()
    session.refresh(item)  # may include somebody else's change to another field
    _announce(session, item)
    session.commit()
    return item


def _announce(session: Session, item: Item) -> None:
    event = events.item_saved(
        item_id=item.id,
        version=item.version,
        seller_id=item.seller_id,
        title=item.title,
        description=item.description,
        at=item.updated_at,
    )
    outbox.add(session, event)
