from fastapi import APIRouter

from app.api.deps import Db, ItemCache, Seller
from app.api.schemas import ItemIn, ItemOut, ItemPatch
from app.services import catalog

router = APIRouter(prefix="/items", tags=["catalog"])


@router.post("", status_code=201)
def create(body: ItemIn, user: Seller, db: Db) -> ItemOut:
    return catalog.create_item(db, user.user_id, body.title, body.description)


@router.get("/{item_id}")
def detail(item_id: int, db: Db, cache: ItemCache) -> ItemOut:
    def load() -> dict:
        return ItemOut.model_validate(catalog.get_item(db, item_id)).model_dump(mode="json")

    return cache.get_or_load(_key(item_id), load)


@router.patch("/{item_id}")
def update(item_id: int, body: ItemPatch, user: Seller, db: Db, cache: ItemCache) -> ItemOut:
    item = catalog.update_item(db, item_id, user, body.model_dump(exclude_unset=True))
    cache.invalidate(_key(item_id))
    return item


def _key(item_id: int) -> str:
    return f"item:{item_id}"
