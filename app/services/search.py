"""Full-text search for items, in OpenSearch.

The index is a copy. It is fed by `ItemSaved` events and can be built again from the database
at any time, also while events arrive: each document carries the version of its item, and
OpenSearch refuses a version that is not newer.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from opensearchpy import OpenSearch, helpers
from opensearchpy.exceptions import ConflictError, OpenSearchException, RequestError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.infra.models import Item
from app.infra.settings import get_settings
from app.services.errors import ServiceError

log = logging.getLogger(__name__)

_MAPPING = {
    "mappings": {
        "dynamic": "strict",
        "properties": {
            "item_id": {"type": "long"},
            "seller_id": {"type": "long"},
            "title": {"type": "text", "analyzer": "english"},
            "description": {"type": "text", "analyzer": "english"},
        },
    }
}


class SearchUnavailable(ServiceError):
    code = "search_unavailable"

    def __init__(self) -> None:
        super().__init__("search is temporarily unavailable; please retry")


@lru_cache
def _client() -> OpenSearch:
    return OpenSearch(get_settings().search_url, timeout=3, max_retries=0)


@contextmanager
def _available() -> Iterator[None]:
    """Turn "it does not answer" into one kind of error. Other mistakes stay visible."""
    try:
        yield
    except OpenSearchException as exc:
        status = getattr(exc, "status_code", "N/A")
        if status == "N/A" or status == 429 or status >= 500:
            raise SearchUnavailable from exc
        raise


def ensure_index() -> None:
    with _available():
        try:
            _client().indices.create(index=get_settings().search_index, body=_MAPPING)
        except RequestError as exc:
            if exc.error != "resource_already_exists_exception":
                raise


def index_item(item: dict) -> bool:
    """Returns False if the index already has this version or a newer one."""
    with _available():
        try:
            _client().index(
                index=get_settings().search_index,
                id=item["item_id"],
                body={key: item[key] for key in _MAPPING["mappings"]["properties"]},
                params={"version": item["version"], "version_type": "external"},
            )
            return True
        except ConflictError:
            return False


def rebuild(session: Session, batch: int = 500) -> int:
    """Copy every item from the database. Returns how many documents were written."""
    ensure_index()
    written, last = 0, 0
    query = select(Item).order_by(Item.id).limit(batch)
    while items := session.scalars(query.where(Item.id > last)).all():
        actions = [
            {
                "_index": get_settings().search_index,
                "_id": item.id,
                "_version": item.version,
                "_version_type": "external",
                "item_id": item.id,
                "seller_id": item.seller_id,
                "title": item.title,
                "description": item.description,
            }
            for item in items
        ]
        with _available():
            done, errors = helpers.bulk(_client(), actions, raise_on_error=False)
        failed = [error for error in errors if error["index"]["status"] != 409]
        if failed:
            raise RuntimeError(f"{len(failed)} items were not indexed, first: {failed[0]}")
        written += done
        last = items[-1].id
        session.expunge_all()
    return written


def find_items(text: str, limit: int) -> list[dict]:
    """Best matches first. Every word must match, small typing mistakes are forgiven."""
    query = {
        "size": limit,
        "query": {
            "multi_match": {
                "query": text,
                "fields": ["title^3", "description"],
                "type": "best_fields",
                "operator": "and",
                "fuzziness": "AUTO",
            }
        },
    }
    with _available():
        found = _client().search(
            index=get_settings().search_index,
            body=query,
            params={"ignore_unavailable": "true"},  # nothing was indexed yet
        )
    return [hit["_source"] for hit in found["hits"]["hits"]]
