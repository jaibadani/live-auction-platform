"""Proxy (automatic) bidding.

A user names a private maximum. The system bids for them, only as high as it has to.

Rules:

* The highest limit wins. Equal limits go to whoever set theirs first (lowest priority).
* The winner pays one increment over the runner-up, capped at their own limit. A capped
  proxy bid may therefore beat the previous bid by less than a full increment. It is
  still strictly higher.
* Nobody ever sees a limit. They only see the bids it produced.

Visible bids for one auction always have strictly increasing amounts, so there can never
be two "highest" bids of the same amount.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from app.domain.bidding import Standing


@dataclass(frozen=True, slots=True)
class Proxy:
    bidder_id: int
    max_amount: int
    priority: int  # lower = set earlier


@dataclass(frozen=True, slots=True)
class PlannedBid:
    bidder_id: int
    amount: int
    is_proxy: bool


@dataclass(frozen=True, slots=True)
class _Contender:
    bidder_id: int
    limit: int  # the most they will pay
    floor: int  # the least they must show if they lead (an explicit bid is never lowered)
    order: tuple[int, int]  # (group, priority): lower wins a tie


# On a tie the standing bid beats any proxy, and any proxy beats a bid arriving now.
_STANDING, _PROXY, _INCOMING = 0, 1, 2


def resolve(
    *,
    standing: Standing | None,
    proxies: Iterable[Proxy],
    starting_price: int,
    min_increment: int,
    incoming: Standing | None = None,
) -> list[PlannedBid]:
    """Return the visible bids to record, lowest first. The last one is the new leader.

    `incoming` is a manual bid that has already passed validation. An empty list means the
    leader and price do not change. When an incoming bid ties an earlier proxy, the proxy
    wins at that amount and the incoming bid is absent from the result.
    """
    contenders = _contenders(standing, proxies, incoming)
    if not contenders:
        return []
    ranked = sorted(contenders, key=lambda c: (-c.limit, c.order))
    winner, runner_up = ranked[0], ranked[1] if len(ranked) > 1 else None

    alone = max(winner.floor, starting_price)  # what the winner pays with no competition
    price = alone
    if runner_up is not None:
        price = max(alone, min(winner.limit, runner_up.limit + min_increment))

    shown = standing.amount if standing else None
    if standing and winner.bidder_id == standing.bidder_id and runner_up is not None:
        # An old proxy that is already beaten must not push the leader's price up again.
        if runner_up.limit <= standing.amount:
            price = max(winner.floor, standing.amount)

    plan: list[PlannedBid] = []
    # Show the losing bid only when it is what set the price. A manual bid that jumps far
    # over a proxy needs no answer from it.
    if runner_up is not None and price > alone and (shown is None or runner_up.limit > shown):
        if starting_price <= runner_up.limit < price:
            plan.append(_planned(runner_up, runner_up.limit, incoming))
            shown = runner_up.limit
    if shown is None or price > shown:
        plan.append(_planned(winner, price, incoming))
    return plan


def _contenders(
    standing: Standing | None, proxies: Iterable[Proxy], incoming: Standing | None
) -> list[_Contender]:
    """Merge each bidder's standing bid, proxy and incoming bid into one entry."""
    found: dict[int, _Contender] = {}

    def merge(bidder_id: int, limit: int, floor: int, order: tuple[int, int]) -> None:
        old = found.get(bidder_id)
        if old is not None:
            # The order that counts is the one attached to the higher limit.
            order = old.order if old.limit >= limit else order
            limit, floor = max(old.limit, limit), max(old.floor, floor)
        found[bidder_id] = _Contender(bidder_id, limit, floor, order)

    if standing:
        merge(standing.bidder_id, standing.amount, standing.amount, (_STANDING, 0))
    for proxy in proxies:
        merge(proxy.bidder_id, proxy.max_amount, 0, (_PROXY, proxy.priority))
    if incoming:
        merge(incoming.bidder_id, incoming.amount, incoming.amount, (_INCOMING, 0))
    return list(found.values())


def _planned(who: _Contender, amount: int, incoming: Standing | None) -> PlannedBid:
    typed = incoming and incoming.bidder_id == who.bidder_id and incoming.amount == amount
    return PlannedBid(who.bidder_id, amount, is_proxy=not typed)
