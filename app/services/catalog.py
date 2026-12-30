from sqlalchemy.orm import Session

from app.infra.models import Item, Role
from app.infra.security import Principal
from app.services.errors import Forbidden, NotFound


def create_item(session: Session, seller_id: int, title: str, description: str) -> Item:
    item = Item(seller_id=seller_id, title=title, description=description)
    session.add(item)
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
    session.commit()
    session.refresh(item)
    return item
