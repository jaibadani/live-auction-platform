from typing import Annotated

from fastapi import APIRouter, Query

from app.api.schemas import FoundItems
from app.services import search

router = APIRouter(prefix="/search", tags=["search"])


@router.get("/items")
def items(
    q: Annotated[str, Query(min_length=1, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> FoundItems:
    """New and changed items show up after a second or two."""
    return FoundItems(items=search.find_items(q, limit))
