import pytest

from app.infra.db import get_sessionmaker
from app.services.bidding import get_strategy

STRATEGIES = ["pessimistic", "optimistic"]


@pytest.fixture(params=STRATEGIES)
def strategy(request, db, redis):
    return get_strategy(request.param)


@pytest.fixture
def sessions(db):
    return get_sessionmaker()
