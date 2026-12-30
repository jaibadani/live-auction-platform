"""Keyset pagination. A cursor is the sort key of the last row already sent.

Unlike OFFSET, the cost does not grow with the page number, and rows inserted or removed
elsewhere do not shift later pages.
"""

import base64
import binascii
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from app.services.errors import ServiceError


class InvalidCursor(ServiceError):
    code = "invalid_cursor"

    def __init__(self) -> None:
        super().__init__("the cursor is not valid; start again without one")


@dataclass(frozen=True, slots=True)
class Page[T]:
    items: Sequence[T]
    next_cursor: str | None


def encode(at: datetime, row_id: int) -> str:
    return base64.urlsafe_b64encode(f"{at.isoformat()}|{row_id}".encode()).decode()


def decode(cursor: str) -> tuple[datetime, int]:
    try:
        at, row_id = base64.b64decode(cursor, altchars=b"-_", validate=True).decode().split("|")
        parsed = datetime.fromisoformat(at), int(row_id)
    except (binascii.Error, ValueError) as exc:
        raise InvalidCursor from exc
    if parsed[0].tzinfo is None or not 0 <= parsed[1] < 2**63:
        raise InvalidCursor
    return parsed


def to_page[T](rows: Sequence[T], limit: int, time_field: str) -> Page[T]:
    """`rows` must hold up to limit + 1 rows: the extra one only shows that more exist."""
    items = rows[:limit]
    if len(rows) <= limit:
        return Page(items, None)
    return Page(items, encode(getattr(items[-1], time_field), items[-1].id))
