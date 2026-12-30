import threading
import time
from collections import defaultdict

import pytest

from app.infra.lanes import Full, Lanes


@pytest.fixture
def make():
    made = []

    def build(workers=4, capacity=1000, lane_capacity=1000, width=1):
        made.append(Lanes(workers, capacity, lane_capacity, width))
        return made[-1]

    yield build
    for lanes in made:
        lanes.close()


@pytest.mark.parametrize("width", [1, 3])
def test_order_and_width(make, width):
    lanes = make(workers=8, width=width)
    order, running, most = defaultdict(list), defaultdict(int), defaultdict(int)
    lock = threading.Lock()

    def job(key, n):
        with lock:
            order[key].append(n)
            running[key] += 1
            most[key] = max(most[key], running[key])
        time.sleep(0.0005)
        with lock:
            running[key] -= 1
        return key, n

    futures = [lanes.submit(n % 5, lambda n=n: job(n % 5, n)) for n in range(300)]
    assert [future.result(10) for future in futures] == [(n % 5, n) for n in range(300)]
    assert max(most.values()) == width
    if width == 1:
        assert all(numbers == sorted(numbers) for numbers in order.values())
    assert not lanes._lanes, "idle lanes are removed"


def test_a_stuck_lane_does_not_block_others(make):
    lanes, gate = make(workers=2), threading.Event()
    stuck = [lanes.submit("hot", gate.wait) for _ in range(100)]
    assert lanes.submit("quiet", lambda: "done").result(1) == "done"
    gate.set()
    assert all(future.result(5) for future in stuck)


def test_lanes_take_turns(make):
    """With one worker, a new lane waits for one job of the busy lane, not for all of them."""
    lanes, gate, done = make(workers=1), threading.Event(), []
    first = lanes.submit("hot", gate.wait)
    for n in range(50):
        lanes.submit("hot", lambda n=n: done.append(n))
    last = lanes.submit("quiet", lambda: done.append("quiet"))
    gate.set()
    first.result(5)
    last.result(5)
    assert done.index("quiet") <= 1


def test_limits(make):
    lanes, gate = make(workers=1, capacity=5, lane_capacity=3), threading.Event()
    running = lanes.submit("busy", gate.wait)
    while lanes.waiting:
        time.sleep(0.001)
    accepted = [lanes.submit("a", lambda: 1) for _ in range(3)]
    with pytest.raises(Full):
        lanes.submit("a", lambda: 1)  # this lane is full
    accepted += [lanes.submit("b", lambda: 1) for _ in range(2)]
    with pytest.raises(Full):
        lanes.submit("c", lambda: 1)  # the whole queue is full
    gate.set()
    assert running.result(5)
    assert [future.result(5) for future in accepted] == [1] * 5
    assert lanes.submit("a", lambda: 2).result(5) == 2


def test_a_failing_job_hurts_only_itself(make):
    lanes = make(workers=1)

    def fail():
        raise ValueError("no")

    bad, good = lanes.submit("a", fail), lanes.submit("a", lambda: 1)
    with pytest.raises(ValueError):
        bad.result(5)
    assert good.result(5) == 1


def test_a_cancelled_job_is_skipped(make):
    lanes, gate, done = make(workers=1), threading.Event(), []
    lanes.submit("a", gate.wait)
    dropped = lanes.submit("a", lambda: done.append("dropped"))
    kept = lanes.submit("a", lambda: done.append("kept"))
    assert dropped.cancel()
    gate.set()
    kept.result(5)
    assert done == ["kept"]


def test_close_finishes_accepted_jobs():
    lanes = Lanes(workers=2, capacity=100, lane_capacity=100)
    futures = [lanes.submit(n % 3, lambda n=n: n) for n in range(50)]
    lanes.close()
    assert [future.result(0) for future in futures] == list(range(50))
    with pytest.raises(Full):
        lanes.submit("a", lambda: 1)
