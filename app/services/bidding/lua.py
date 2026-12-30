"""Decide in Redis, then record in Postgres.

Redis runs one script at a time, so a check-and-set on the high bid needs no lock. Losing
bids are refused there and never reach Postgres. Postgres stays the source of truth: a bid is
acknowledged only after it is committed there.

* The state in Redis is a copy. It is created from Postgres while holding the row lock, and
  thrown away whenever the two may differ.
* Accepted bids can reach Postgres out of order. Each carries the sequence and version that
  Redis gave it. The auction row only ever moves to a higher version, and the unique
  constraint on (auction_id, sequence) stops two bids from taking one position.
* The script handles a bid by hand when no private maximum is involved and the auction is not
  about to end, which is the common case. Everything else is decided by the domain layer and
  saved with a compare-and-set on the version.
"""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from redis import Redis, RedisError
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.domain.auction import BIDDABLE, AuctionStatus
from app.domain.bidding import AuctionTerms, Standing
from app.domain.errors import AuctionNotLive, BidRejected, BidTooLow
from app.domain.placement import (
    AntiSniping,
    AuctionState,
    BidCommand,
    Decision,
    SequencedBid,
    decide,
    open_if_due,
)
from app.infra.clock import Clock
from app.infra.models import Auction, Bid
from app.services import idempotency
from app.services.bidding.errors import BidConflict, BiddingUnavailable
from app.services.bidding.store import (
    auction_values,
    read_state,
    write_bids,
    write_events,
)
from app.services.replies import Reply, decided, rejected

_STATE_TTL = 86_400  # seconds since the last accepted bid
_FENCE_TTL = 10  # a closing process that dies must not block the auction for longer

# KEYS[1] state. ARGV: bidder, amount, now, anti-sniping window (both in microseconds).
# Returns {'ok', previous leader, field, value, ...}, {'low', minimum}, {'missing'} or {'slow'}.
_PLACE = """
local key, bidder, amount, now = KEYS[1], ARGV[1], tonumber(ARGV[2]), tonumber(ARGV[3])
local s = redis.call('HMGET', key, 'status', 'end', 'seller', 'leader_max', 'price',
                     'starting', 'increment', 'leader')
if not s[1] then return {'missing'} end
if (s[1] ~= 'live' and s[1] ~= 'extended') or bidder == s[3] or s[4] ~= ''
   or now >= tonumber(s[2]) - tonumber(ARGV[4]) then
  return {'slow'}
end
local minimum = tonumber(s[6])
if s[5] ~= '' then minimum = tonumber(s[5]) + tonumber(s[7]) end
if amount < minimum then return {'low', minimum} end
redis.call('HSET', key, 'price', ARGV[2], 'leader', bidder)
redis.call('HINCRBY', key, 'sequence', 1)
redis.call('HINCRBY', key, 'version', 1)
return {'ok', s[8], unpack(redis.call('HGETALL', key))}
"""

# ARGV: expected version ('' for "must not exist"), ttl, then fields and values.
_SWAP = """
if (redis.call('HGET', KEYS[1], 'version') or '') ~= ARGV[1] then return 0 end
redis.call('HSET', KEYS[1], unpack(ARGV, 3))
redis.call('EXPIRE', KEYS[1], ARGV[2])
return 1
"""

# Stop accepting bids. Returns the last sequence given out, or false if there is no state.
_FENCE = """
if redis.call('EXISTS', KEYS[1]) == 0 then return false end
redis.call('HSET', KEYS[1], 'status', 'closed')
redis.call('HINCRBY', KEYS[1], 'version', 1)
redis.call('EXPIRE', KEYS[1], ARGV[1])
return redis.call('HGET', KEYS[1], 'sequence')
"""


class _Reload(Exception):
    """There is no usable state in Redis; load it from Postgres and try again."""


class _Retry(Exception):
    """Another bid got in between; try again."""


class LuaStrategy:
    name = "lua"
    width = 8  # Redis decides at once; only the commits take time

    def __init__(
        self,
        sessions: sessionmaker[Session],
        redis: Redis,
        sniping: AntiSniping = AntiSniping(),
        max_attempts: int = 20,
    ) -> None:
        self._sessions = sessions
        self._redis = redis
        self._sniping = sniping
        self._max_attempts = max_attempts
        self._place = redis.register_script(_PLACE)
        self._swap = redis.register_script(_SWAP)
        self._fence = redis.register_script(_FENCE)

    def execute(self, command: BidCommand, clock: Clock, key: str | None = None) -> Reply:
        try:
            for _ in range(self._max_attempts):
                try:
                    return self._attempt(command, clock, key)
                except _Reload:
                    refusal = self._load(command, clock)
                    if refusal:
                        return refusal
                except _Retry:
                    continue
        except RedisError as exc:
            # No fallback to a row lock: when Redis came back, its state would be out of date.
            raise BiddingUnavailable from exc
        raise BidConflict

    @contextmanager
    def exclusive(self, auction_id: int) -> Iterator[None]:
        """Keep bids out while the caller changes the auction row, then drop our copy."""
        try:
            last = self._fence([_key(auction_id)], [_FENCE_TTL])
            if last is not None:
                self._wait_for_bids(auction_id, int(last))
            try:
                yield
            finally:
                self._forget(auction_id)
        except RedisError as exc:
            raise BiddingUnavailable from exc

    def _attempt(self, command: BidCommand, clock: Clock, key: str | None) -> Reply:
        # The session connects only when it is used. A refused bid without an
        # Idempotency-Key never touches Postgres.
        with self._sessions() as session:

            def handle() -> Reply:
                now = clock()
                try:
                    decision = self._decide(command, now)
                except BidRejected as exc:
                    return rejected(exc)
                try:
                    return self._record(session, command, decision, now)
                except IntegrityError as exc:
                    # Our copy was behind Postgres and gave out a position already taken.
                    self._forget(command.auction_id)
                    raise _Retry from exc
                except Exception:
                    self._forget(command.auction_id)
                    raise

            try:
                return idempotency.run(session, command, key, handle)
            except (_Reload, _Retry, idempotency.KeyReused):
                raise
            except Exception:
                # Redis accepted the bid and the commit may have failed.
                self._forget(command.auction_id)
                raise

    def _decide(self, command: BidCommand, now: datetime) -> Decision:
        """Accept the bid in Redis, or raise a BidRejected subclass."""
        key = _key(command.auction_id)
        if not command.is_proxy:
            window = self._sniping.window // _MICROSECOND
            args = [command.bidder_id, command.amount, _micros(now), window]
            verdict, *rest = self._place([key], args)
            if verdict == "low":
                raise BidTooLow(command.amount, int(rest[0]))
            if verdict == "missing":
                raise _Reload
            if verdict == "ok":
                previous, *fields = rest
                state = _parse(dict(zip(fields[::2], fields[1::2], strict=True)))
                bid = SequencedBid(
                    state.last_sequence, command.bidder_id, command.amount, is_proxy=False
                )
                leader = int(previous) if previous else None
                return Decision(state, (bid,), new_max=None, previous_leader=leader)

        fields = self._redis.hgetall(key)
        if not fields:
            raise _Reload
        state = _parse(fields)
        if state.terms.status not in BIDDABLE:
            raise AuctionNotLive(state.terms.status)
        decision = decide(state, command, now, self._sniping)
        if not self._swap([key], [state.version, _STATE_TTL, *_fields(decision.state)]):
            raise _Retry
        return decision

    def _record(
        self, session: Session, command: BidCommand, decision: Decision, now: datetime
    ) -> Reply:
        ids = write_bids(session, command, decision, now)
        moved = session.execute(
            update(Auction)
            .where(
                Auction.id == command.auction_id,
                Auction.version < decision.state.version,
                Auction.status.in_(BIDDABLE),
            )
            .values(auction_values(decision.state))
        )
        if moved.rowcount == 0:
            # Either a newer bid was saved first, which is fine, or the auction was closed.
            # The shared lock makes a closing process wait until this bid is committed.
            status = session.scalar(
                select(Auction.status)
                .where(Auction.id == command.auction_id)
                .with_for_update(read=True)
            )
            if status not in BIDDABLE:
                raise _Reload
        write_events(session, command, decision, now)
        return decided(command, decision, ids)

    def _load(self, command: BidCommand, clock: Clock) -> Reply | None:
        """Copy the state from Postgres to Redis. Returns a reply if bidding is not open."""
        with self._sessions() as session:
            # The lock keeps the row still between reading it and creating the copy.
            state = read_state(session, command.auction_id, lock=True)
            now = clock()
            terms = open_if_due(state.terms, now)
            if terms.status not in BIDDABLE or now >= terms.end_time:
                try:
                    decide(state, command, now, self._sniping)
                except BidRejected as exc:
                    return rejected(exc)
            if terms.status is not state.terms.status:
                state = replace(state, terms=terms, version=state.version + 1)
                session.execute(
                    update(Auction)
                    .where(Auction.id == command.auction_id)
                    .values(auction_values(state))
                )
            self._swap([_key(command.auction_id)], ["", _STATE_TTL, *_fields(state)])
            session.commit()
        return None

    def _wait_for_bids(self, auction_id: int, expected: int, timeout: float = 1.0) -> None:
        """Wait for bids that Redis accepted to be committed.

        After the timeout we go on. A bid that arrives later finds the auction closed, is
        rolled back, and its bidder is told that it was refused.
        """
        deadline = time.monotonic() + timeout
        query = select(func.count()).select_from(Bid).where(Bid.auction_id == auction_id)
        while time.monotonic() < deadline:
            with self._sessions() as session:
                if session.scalar(query) >= expected:
                    return
            time.sleep(0.01)

    def _forget(self, auction_id: int) -> None:
        self._redis.delete(_key(auction_id))


def _key(auction_id: int) -> str:
    return f"bidding:{auction_id}"


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)


def _micros(at: datetime) -> int:
    return (at - _EPOCH) // _MICROSECOND


def _time(micros: str) -> datetime:
    return _EPOCH + timedelta(microseconds=int(micros))


def _fields(state: AuctionState) -> list[str | int]:
    terms, standing = state.terms, state.terms.standing
    fields = {
        "seller": terms.seller_id,
        "status": terms.status.value,
        "start": _micros(terms.start_time),
        "end": _micros(terms.end_time),
        "original_end": _micros(state.original_end),
        "starting": terms.starting_price,
        "increment": terms.min_increment,
        "price": standing.amount if standing else "",
        "leader": standing.bidder_id if standing else "",
        "leader_max": state.leader_max or "",
        "version": state.version,
        "sequence": state.last_sequence,
    }
    return [part for pair in fields.items() for part in pair]


def _parse(fields: dict[str, str]) -> AuctionState:
    standing = None
    if fields["price"]:
        standing = Standing(int(fields["leader"]), int(fields["price"]))
    return AuctionState(
        terms=AuctionTerms(
            seller_id=int(fields["seller"]),
            status=AuctionStatus(fields["status"]),
            start_time=_time(fields["start"]),
            end_time=_time(fields["end"]),
            starting_price=int(fields["starting"]),
            min_increment=int(fields["increment"]),
            standing=standing,
        ),
        version=int(fields["version"]),
        original_end=_time(fields["original_end"]),
        last_sequence=int(fields["sequence"]),
        leader_max=int(fields["leader_max"]) if fields["leader_max"] else None,
    )
