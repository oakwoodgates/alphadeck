"""The one in-process sliding-window counter (``app/throttle.py``, security PR 5 step 4).

The login throttle and the OAuth throttles (registration, ``/authorize``) all count with it, so window aging,
the limit and the memory bound are tested once here. The guard below keeps a second deque-based counter from
growing elsewhere under ``app/``.
"""

from __future__ import annotations

import re
from pathlib import Path

from app.throttle import FailureLockout, SlidingWindow

_APP = Path(__file__).resolve().parents[2] / "app"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_the_limit_counts_events_inside_the_window():
    clock = Clock()
    w = SlidingWindow(limit=3, window_s=60, clock=clock)
    for _ in range(3):
        assert w.allowed("a")
        w.record("a")
    assert not w.allowed("a")
    assert w.allowed("b")  # keys are independent
    assert w.count("a") == 3


def test_events_age_out_of_the_window():
    clock = Clock()
    w = SlidingWindow(limit=2, window_s=60, clock=clock)
    w.record("a")
    clock.now += 30
    w.record("a")
    assert not w.allowed("a")
    clock.now += 31  # the first event is now 61 s old
    assert w.allowed("a") and w.count("a") == 1
    clock.now += 60
    assert w.count("a") == 0


def test_record_returns_the_count_inside_the_window():
    clock = Clock()
    w = SlidingWindow(limit=5, window_s=10, clock=clock)
    assert [w.record("a") for _ in range(3)] == [1, 2, 3]
    clock.now += 11
    assert w.record("a") == 1


def test_a_limit_of_zero_means_no_limit():
    w = SlidingWindow(limit=0, window_s=60, clock=Clock())
    for _ in range(1000):
        w.record("a")
    assert w.allowed("a")


def test_the_limit_and_window_can_be_given_per_call():
    clock = Clock()
    w = SlidingWindow(limit=100, window_s=3600, clock=clock)
    w.record("a")
    w.record("a")
    assert not w.allowed("a", limit=2)
    assert w.allowed("a", limit=3)
    clock.now += 11
    assert (
        w.count("a", window_s=10) == 0
    )  # the window in force now decides (a setting read at call time)


def test_memory_stays_bounded_when_keys_age_out():
    clock = Clock()
    w = SlidingWindow(limit=5, window_s=60, clock=clock, max_keys=10_000)
    for i in range(20_000):
        w.record(f"10.0.{i // 256}.{i % 256}")
        clock.now += 0.01  # 200 s in all: most keys age out along the way
    assert len(w) < 10_000


def test_an_emptied_key_is_dropped_when_read():
    clock = Clock()
    w = SlidingWindow(limit=5, window_s=60, clock=clock)
    w.record("a")
    clock.now += 61
    assert w.allowed("a")
    assert len(w) == 0


def test_reset_forgets_everything():
    w = SlidingWindow(limit=1, window_s=60, clock=Clock())
    w.record("a")
    w.reset()
    assert w.allowed("a") and len(w) == 0


# The deque-based structures under app/ that are NOT throttles (job registries keep jobs, not counts).
_EXEMPT = {"throttle.py"}


def test_no_other_module_under_app_grows_its_own_deque_counter():
    offenders = [
        str(p.relative_to(_APP))
        for p in sorted(_APP.rglob("*.py"))
        if p.name not in _EXEMPT and re.search(r"\bdeque\(", p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


# --- reserve: the check and the count are one step ---------------------------------------------------------------


def test_reserve_holds_a_place_and_refuses_at_the_limit():
    w = SlidingWindow(limit=2, window_s=60, clock=Clock())
    first, second = w.reserve("a"), w.reserve("a")
    assert first is not None and second is not None
    assert w.reserve("a") is None  # two held places are the limit, though nothing is counted yet
    assert w.count("a") == 0 and w.held("a") == 2
    assert w.reserve("b") is not None  # another key is unaffected


def test_commit_counts_the_place_and_release_gives_it_back():
    clock = Clock()
    w = SlidingWindow(limit=2, window_s=60, clock=clock)
    kept, returned = w.reserve("a"), w.reserve("a")
    assert kept.commit() == 1
    returned.release()
    assert (w.count("a"), w.held("a")) == (1, 0)
    assert w.reserve("a") is not None  # one counted, one free
    clock.now += 61
    assert w.count("a") == 0  # a committed place ages like any event


def test_a_reservation_ends_once():
    w = SlidingWindow(limit=1, window_s=60, clock=Clock())
    place = w.reserve("a")
    place.release()
    place.release()
    assert place.commit() == 0  # already given back: nothing is counted
    assert (w.count("a"), w.held("a")) == (0, 0)
    place = w.reserve("a")
    assert place.commit() == 1
    place.release()  # a no-op after the commit
    assert (w.count("a"), w.held("a")) == (1, 0)


def test_an_exception_gives_the_place_back_and_a_commit_survives_the_block():
    w = SlidingWindow(limit=1, window_s=60, clock=Clock())
    try:
        with w.reserve("a"):
            raise RuntimeError("the work failed")
    except RuntimeError:
        pass
    assert (w.count("a"), w.held("a")) == (0, 0)
    with w.reserve("a") as place:
        place.commit()
    assert (w.count("a"), w.held("a")) == (1, 0)
    assert w.reserve("a") is None


def test_a_limit_of_zero_always_reserves():
    w = SlidingWindow(limit=0, window_s=60, clock=Clock())
    places = [w.reserve("a") for _ in range(50)]
    assert all(p is not None for p in places)


def test_many_threads_never_reserve_more_than_the_limit():
    import threading

    w = SlidingWindow(limit=7, window_s=60, clock=Clock())
    start = threading.Barrier(64)
    got: list[object] = []

    def run() -> None:
        start.wait(10)
        for _ in range(16):
            place = w.reserve("a")
            if place is not None:
                got.append(place)

    threads = [threading.Thread(target=run) for _ in range(64)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(got) == 7 and w.held("a") == 7


# --- FailureLockout: failed attempts with a pause ----------------------------------------------------------------

_LIMITS = {"max_failures": 3, "window_s": 60.0}


def test_attempts_in_flight_count_toward_the_limit_but_only_failures_pause():
    clock = Clock()
    lock = FailureLockout(clock=clock)
    attempts = [lock.begin("a", **_LIMITS) for _ in range(3)]
    assert all(a is not None for a in attempts)
    assert lock.begin("a", **_LIMITS) is None  # three in flight: no fourth guess
    assert not lock.is_locked_out("a")  # nothing has failed yet, so nothing is paused
    lock.fail("a", attempts[0], lockout_s=30, **_LIMITS)
    attempts[1].release()  # a success gives its attempt back
    attempts[2].release()
    assert not lock.is_locked_out("a")  # one counted failure, two successes: no pause
    assert lock.begin("a", **_LIMITS) is not None


def test_the_limit_of_counted_failures_pauses_the_key_then_the_count_starts_over():
    clock = Clock()
    lock = FailureLockout(clock=clock)
    for _ in range(3):
        lock.fail("a", lock.begin("a", **_LIMITS), lockout_s=30, **_LIMITS)
    assert lock.is_locked_out("a") and lock.begin("a", **_LIMITS) is None
    assert lock.begin("b", **_LIMITS) is not None
    clock.now += 31
    assert not lock.is_locked_out("a")
    again = lock.begin("a", **_LIMITS)
    assert again is not None
    lock.fail("a", again, lockout_s=30, **_LIMITS)
    assert not lock.is_locked_out("a")  # one failure after the pause, not four


def test_a_failure_that_lands_after_the_pause_began_does_not_extend_it():
    clock = Clock()
    lock = FailureLockout(clock=clock)
    in_flight = lock.begin("a", **_LIMITS)
    for _ in range(3):  # three failures counted while that attempt is still being checked
        lock.fail("a", lockout_s=30, **_LIMITS)
    assert lock.is_locked_out("a")
    clock.now += 20
    lock.fail(
        "a", in_flight, lockout_s=30, **_LIMITS
    )  # it fails now: counted, but the pause keeps its end
    clock.now += 11
    assert not lock.is_locked_out("a")
