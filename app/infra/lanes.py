"""Run jobs in parallel, but jobs with the same key one after another.

Each auction gets a lane of its own. A worker takes one job from a lane and then puts the lane
at the back of the line. So an auction with a thousand waiting bids cannot keep the bids of
other auctions waiting, and it ties up only one worker and one database connection instead of
one for each bid.

Both the whole queue and each lane are bounded. A full queue refuses new jobs at once: a quick
"try again" is better for a bidder than an answer that comes after the auction has ended.
"""

import threading
from collections import deque
from collections.abc import Callable, Hashable
from concurrent.futures import Future
from dataclasses import dataclass, field


class Full(Exception):
    """Too many jobs are waiting."""


@dataclass(slots=True)
class _Lane:
    jobs: deque = field(default_factory=deque)
    running: int = 0
    listed: bool = False  # in the line of lanes that have something to do


class Lanes:
    def __init__(self, workers: int, capacity: int, lane_capacity: int, width: int = 1) -> None:
        """`width` is how many jobs of one lane may run at the same time."""
        self._capacity, self._lane_capacity, self._width = capacity, lane_capacity, width
        self._lanes: dict[Hashable, _Lane] = {}
        self._line: deque[Hashable] = deque()
        self._changed = threading.Condition()
        self._closing = False
        self.waiting = 0
        self._threads = [
            threading.Thread(target=self._work, name=f"lane-worker-{n}", daemon=True)
            for n in range(workers)
        ]
        for thread in self._threads:
            thread.start()

    def submit[T](self, key: Hashable, job: Callable[[], T]) -> Future[T]:
        """Raises Full if there is no room. Never waits."""
        future: Future[T] = Future()
        with self._changed:
            if self._closing:
                raise Full
            lane = self._lanes.get(key) or _Lane()
            if self.waiting >= self._capacity or len(lane.jobs) >= self._lane_capacity:
                raise Full
            self._lanes[key] = lane
            lane.jobs.append((future, job))
            self.waiting += 1
            self._list(key, lane)
        return future

    def close(self) -> None:
        """Finish everything that was accepted, then stop."""
        with self._changed:
            self._closing = True
            self._changed.notify_all()
        for thread in self._threads:
            thread.join()

    def _list(self, key: Hashable, lane: _Lane) -> None:
        if lane.jobs and lane.running < self._width and not lane.listed:
            lane.listed = True
            self._line.append(key)
            self._changed.notify()

    def _work(self) -> None:
        while True:
            with self._changed:
                while not self._line:
                    if self._closing and self.waiting == 0:
                        self._changed.notify_all()
                        return
                    self._changed.wait()
                key = self._line.popleft()
                lane = self._lanes[key]
                lane.listed = False
                future, job = lane.jobs.popleft()
                self.waiting -= 1
                lane.running += 1
                self._list(key, lane)
            if future.set_running_or_notify_cancel():
                try:
                    result = job()
                except BaseException as exc:
                    future.set_exception(exc)
                else:
                    future.set_result(result)
            with self._changed:
                lane.running -= 1
                self._list(key, lane)
                if not lane.jobs and not lane.running:
                    del self._lanes[key]
