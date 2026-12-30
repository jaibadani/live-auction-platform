from itertools import pairwise, product

import pytest

from app.domain.auction import BIDDABLE, TRANSITIONS, can_transition, transition
from app.domain.auction import AuctionStatus as S
from app.domain.errors import DomainError, IllegalTransition

# Written out by hand, not derived from TRANSITIONS, so a wrong edit to the table fails here.
LEGAL = {
    (S.SCHEDULED, S.LIVE),
    (S.SCHEDULED, S.CANCELLED),
    (S.LIVE, S.EXTENDED),
    (S.LIVE, S.CLOSED),
    (S.LIVE, S.CANCELLED),
    (S.EXTENDED, S.EXTENDED),
    (S.EXTENDED, S.CLOSED),
    (S.EXTENDED, S.CANCELLED),
    (S.CLOSED, S.PAID),
    (S.CLOSED, S.CANCELLED),
    (S.PAID, S.SHIPPED),
    (S.PAID, S.CANCELLED),
    (S.SHIPPED, S.SETTLED),
    (S.SHIPPED, S.CANCELLED),
}
ILLEGAL = sorted(set(product(S, S)) - LEGAL)


@pytest.mark.parametrize(("current", "target"), sorted(LEGAL))
def test_legal_transition(current, target):
    assert transition(current, target) is target


@pytest.mark.parametrize(("current", "target"), ILLEGAL)
def test_illegal_transition_is_rejected(current, target):
    assert not can_transition(current, target)
    with pytest.raises(IllegalTransition) as err:
        transition(current, target)
    assert (err.value.current, err.value.target) == (current, target)
    assert isinstance(err.value, DomainError)


def test_every_status_has_an_entry():
    assert set(TRANSITIONS) == set(S)


def test_happy_path_reaches_settled():
    path = [S.SCHEDULED, S.LIVE, S.EXTENDED, S.CLOSED, S.PAID, S.SHIPPED, S.SETTLED]
    for current, target in pairwise(path):
        transition(current, target)


def test_only_live_and_extended_accept_bids():
    assert BIDDABLE == {S.LIVE, S.EXTENDED}
