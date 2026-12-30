from itertools import product

import pytest

from app.domain.saga import FINAL, NEXT, IllegalSignal, SagaState, Signal, advance


@pytest.mark.parametrize(("state", "signal"), list(product(SagaState, Signal)))
def test_every_combination(state, signal):
    if (state, signal) in NEXT:
        assert advance(state, signal) is NEXT[state, signal]
    else:
        with pytest.raises(IllegalSignal):
            advance(state, signal)


def test_final_states_are_final():
    assert not [key for key in NEXT if key[0] in FINAL]


@pytest.mark.parametrize("state", set(SagaState) - FINAL)
def test_every_state_can_end(state):
    reached, frontier = set(), {state}
    while frontier:
        reached |= frontier
        frontier = {end for (start, _), end in NEXT.items() if start in frontier} - reached
    assert reached & FINAL


def test_money_that_was_released_cannot_be_refunded():
    assert not [key for key in NEXT if key[0] is SagaState.COMPLETED]
