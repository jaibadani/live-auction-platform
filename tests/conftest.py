"""Shared fixtures. Tests that use `db` need a Postgres server at TEST_DATABASE_URL."""

import os
from uuid import uuid4

TEST_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://auction:auction@localhost:5432/auction_test"
)
os.environ["DATABASE_URL"] = TEST_URL
# Database 15 is emptied before every test that uses the client.
os.environ["REDIS_URL"] = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15")
os.environ["JWT_SECRET"] = "test-secret-that-is-at-least-32-bytes-long"

# Topics and groups of one test session share this prefix and are new every time.
os.environ["KAFKA_PREFIX"] = f"test-{uuid4().hex[:8]}-"
# High enough to stay out of the way. The rate limit tests set their own values.
os.environ["BID_USER_BURST"] = os.environ["BID_IP_BURST"] = "100000"

from datetime import UTC, datetime, timedelta  # noqa: E402
from itertools import count  # noqa: E402

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, make_url, text  # noqa: E402

from app.infra.models import Base, Role, User, Wallet  # noqa: E402

NOW = datetime(2026, 6, 1, 12, tzinfo=UTC)


class FakeClock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta) -> None:
        self.now += timedelta(**delta)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(scope="session")
def database() -> str:
    """Create an empty database and build it with the real migrations."""
    url = make_url(TEST_URL)
    if not url.database.endswith("_test"):
        pytest.exit("TEST_DATABASE_URL must name a database that ends in _test", 2)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()
    command.upgrade(Config("alembic.ini"), "head")
    return TEST_URL


@pytest.fixture
def db(database):
    """A session on a clean database."""
    from app.infra.db import get_engine, get_sessionmaker

    tables = ", ".join(table.name for table in Base.metadata.sorted_tables)
    with get_engine().begin() as connection:
        connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    with get_sessionmaker()() as session:
        yield session


@pytest.fixture
def redis():
    from app.infra.redis import get_redis

    connection = get_redis()
    connection.flushdb()
    return connection


@pytest.fixture
def client(db, redis, clock):
    from fastapi.testclient import TestClient

    from app.gateway import create_app
    from app.infra.clock import get_clock

    app = create_app()
    app.dependency_overrides[get_clock] = lambda: clock
    with TestClient(app) as test_client:
        yield test_client


class Actor:
    """A user with a client that sends their token."""

    def __init__(self, client, user_id: int, token: str) -> None:
        self.client, self.id = client, user_id
        self.headers = {"Authorization": f"Bearer {token}"}

    def request(self, method: str, path: str, **kwargs):
        headers = self.headers | kwargs.pop("headers", {})
        return self.client.request(method, path, headers=headers, **kwargs)

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, json=None, **kw):
        return self.request("POST", path, json=json, **kw)

    def put(self, path, json=None, **kw):
        return self.request("PUT", path, json=json, **kw)

    def patch(self, path, json=None, **kw):
        return self.request("PATCH", path, json=json, **kw)


@pytest.fixture
def make_actor(client, db):
    from app.infra.security import create_token

    numbers = count(1)

    def make(role: Role) -> Actor:
        # Inserted directly: hashing a password for every user would slow the suite down.
        user = User(email=f"{role}{next(numbers)}@example.com", password_hash="x", role=role)
        db.add(user)
        db.flush()
        db.add(Wallet(user_id=user.id))
        db.commit()
        return Actor(client, user.id, create_token(user.id, role))

    return make


@pytest.fixture
def seller(make_actor):
    return make_actor(Role.SELLER)


@pytest.fixture
def buyer(make_actor):
    return make_actor(Role.BUYER)


@pytest.fixture
def admin(make_actor):
    return make_actor(Role.ADMIN)


@pytest.fixture
def make_auction(seller):
    """Create an item and an auction for it. The auction is live unless `live=False`."""

    def make(live: bool = True, owner: Actor | None = None, **overrides) -> int:
        owner = owner or seller
        item = owner.post("/items", {"title": "Vintage camera"}).json()
        body = {
            "item_id": item["id"],
            "category": "cameras",
            "starting_price": 1000,
            "min_increment": 100,
            "start_time": NOW.isoformat(),
            "end_time": (NOW + timedelta(hours=1)).isoformat(),
        } | overrides
        response = owner.post("/auctions", body)
        assert response.status_code == 201, response.text
        auction_id = response.json()["id"]
        if live:
            assert owner.post(f"/auctions/{auction_id}/start").status_code == 200
        return auction_id

    return make
