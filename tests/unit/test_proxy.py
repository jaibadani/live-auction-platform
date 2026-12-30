import random

import pytest

from app.domain.bidding import Standing
from app.domain.proxy import PlannedBid, Proxy, resolve

ALICE, BOB, CAROL = 1, 2, 3


def run(standing=None, proxies=(), incoming=None, start=1000, inc=100):
    return resolve(
        standing=standing,
        proxies=proxies,
        starting_price=start,
        min_increment=inc,
        incoming=incoming,
    )


def test_nothing_to_do():
    assert run() == []


def test_single_proxy_opens_at_the_starting_price():
    assert run(proxies=[Proxy(ALICE, 5000, 1)]) == [PlannedBid(ALICE, 1000, True)]


def test_two_proxies_stop_one_increment_above_the_loser():
    plan = run(proxies=[Proxy(ALICE, 5000, 1), Proxy(BOB, 3000, 2)])
    assert plan == [PlannedBid(BOB, 3000, True), PlannedBid(ALICE, 3100, True)]


def test_result_does_not_depend_on_input_order():
    proxies = [Proxy(ALICE, 5000, 1), Proxy(BOB, 3000, 2), Proxy(CAROL, 4000, 3)]
    assert run(proxies=proxies) == run(proxies=proxies[::-1])


def test_tie_between_proxies_goes_to_the_earlier_one():
    plan = run(proxies=[Proxy(BOB, 3000, 2), Proxy(ALICE, 3000, 1)])
    assert plan == [PlannedBid(ALICE, 3000, True)]


def test_winner_is_capped_when_a_full_increment_does_not_fit():
    plan = run(proxies=[Proxy(ALICE, 3050, 1), Proxy(BOB, 3000, 2)])
    assert plan[-1] == PlannedBid(ALICE, 3050, True)


def test_leader_proxy_answers_a_manual_bid():
    plan = run(
        standing=Standing(ALICE, 1000),
        proxies=[Proxy(ALICE, 2000, 1)],
        incoming=Standing(BOB, 1500),
    )
    assert plan == [PlannedBid(BOB, 1500, False), PlannedBid(ALICE, 1600, True)]


def test_manual_bid_equal_to_earlier_proxy_loses():
    plan = run(
        standing=Standing(ALICE, 1000),
        proxies=[Proxy(ALICE, 2000, 1)],
        incoming=Standing(BOB, 2000),
    )
    assert plan == [PlannedBid(ALICE, 2000, True)]


def test_manual_bid_above_the_proxy_wins_at_its_own_amount():
    plan = run(
        standing=Standing(ALICE, 1000),
        proxies=[Proxy(ALICE, 2000, 1)],
        incoming=Standing(BOB, 9000),
    )
    assert plan == [PlannedBid(BOB, 9000, False)]


def test_leader_raising_their_maximum_does_not_raise_the_price():
    assert run(standing=Standing(ALICE, 1500), proxies=[Proxy(ALICE, 9000, 1)]) == []


def test_exhausted_proxy_does_not_push_the_leader_up():
    standing = Standing(ALICE, 3000)
    assert run(standing=standing, proxies=[Proxy(ALICE, 5000, 1), Proxy(BOB, 3000, 2)]) == []


def test_new_proxy_beats_a_manual_leader_by_one_increment():
    plan = run(standing=Standing(ALICE, 1500), proxies=[Proxy(BOB, 9000, 1)])
    assert plan == [PlannedBid(BOB, 1600, True)]


def test_new_proxy_equal_to_the_leaders_loses():
    plan = run(
        standing=Standing(ALICE, 1000),
        proxies=[Proxy(ALICE, 2000, 1), Proxy(BOB, 2000, 2)],
    )
    assert plan == [PlannedBid(ALICE, 2000, True)]


def test_own_manual_bid_above_price_is_honoured_despite_a_proxy():
    plan = run(
        standing=Standing(ALICE, 1000),
        proxies=[Proxy(ALICE, 5000, 1)],
        incoming=Standing(ALICE, 2000),
    )
    assert plan == [PlannedBid(ALICE, 2000, False)]


@pytest.mark.parametrize("seed", range(300))
def test_random_auctions_keep_the_invariants(seed):
    """Play a random auction one event at a time and check the rules after each step."""
    rng = random.Random(seed)
    inc, start = rng.choice([1, 50, 100]), 1000
    standing, proxies = None, {}
    for priority in range(40):
        bidder = rng.randint(1, 5)
        minimum = standing.amount + inc if standing else start
        amount = minimum + rng.randint(0, 6) * rng.choice([1, inc])
        before, incoming = standing, None
        if rng.random() < 0.5:
            proxies[bidder] = Proxy(bidder, amount, priority)
        else:
            incoming = Standing(bidder, amount)
        plan = run(standing, proxies.values(), incoming, start, inc)

        amounts = [before.amount if before else 0] + [bid.amount for bid in plan]
        assert amounts == sorted(set(amounts)), "amounts must strictly increase"
        for bid in plan:
            if bid.is_proxy:
                assert bid.amount <= proxies[bid.bidder_id].max_amount
        if plan:
            standing = Standing(plan[-1].bidder_id, plan[-1].amount)
        # Nobody else would still outbid the leader.
        for proxy in proxies.values():
            if proxy.bidder_id != standing.bidder_id:
                assert proxy.max_amount <= standing.amount
