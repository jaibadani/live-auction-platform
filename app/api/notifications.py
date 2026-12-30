from fastapi import APIRouter

from app.api.deps import AnyUser, Cursor, Db, Limit
from app.api.schemas import NotificationPage
from app.services import notifications

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("")
def mine(user: AnyUser, db: Db, limit: Limit = 20, cursor: Cursor = None) -> NotificationPage:
    return notifications.list_for(db, user.user_id, limit, cursor)
