"""The one in-process sliding-window counter every throttle in the API uses (security PR 5).

``SlidingWindow`` counts events per key inside a moving window: the login and change-password throttles (failed
password checks, ``app/auth.py``, through ``FailureLockout``), the registration throttle and the ``/authorize``
per-address limit (``app/oauth/server.py``, ``app/oauth/provider.py``). In-process like the job registries: the
API runs one worker by design (``backend/Dockerfile``), and a restart forgets every count (a throttle, not a
record).

A limit that guards slow or state-changing work is taken with ``reserve`` BEFORE the work, never with ``allowed``
before it and ``record`` after it: the check and the count are then one step under the counter's lock, so a
parallel burst cannot all pass the check before any of them is counted. ``reserve`` holds one place (a
``Reservation``) or refuses; the caller ends it with ``commit`` (the event happened: count it) or ``release``
(give the place back), and a reservation left open by an exception is released. A held place counts toward the
limit for as long as it is held and has no age.

Memory is bounded: a key whose events have all aged out is dropped when it is next read, and when the map passes
``max_keys`` every aged-out key is swept. Keys still inside their window are kept (they are live callers).

A limit or window of 0 means no limit. Both may be passed per call, so a throttle reads its setting when it runs
(tests change settings between calls). The clock is injectable (tests).
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from types import TracebackType

DEFAULT_MAX_KEYS = 10_000


class Reservation:
    """One place held in a ``SlidingWindow`` (``SlidingWindow.reserve``). ``commit`` counts it as an event,
    ``release`` gives it back; the first of the two wins and the other is then a no-op. As a context manager it
    releases on exit unless it was committed, so an exception never leaks a held place."""

    def __init__(self, window: SlidingWindow, key: str, window_s: float) -> None:
        self._window = window
        self.key = key
        self._window_s = window_s
        self._open = True
        self._lock = threading.Lock()

    def _close(self) -> bool:
        with self._lock:
            was_open, self._open = self._open, False
            return was_open

    def commit(self, *, now: float | None = None) -> int:
        """Count the held place as one event; returns the key's count inside the window, this one included (the
        count as it stands when the reservation was already ended)."""
        if not self._close():
            return self._window.count(self.key, window_s=self._window_s, now=now)
        return self._window._settle(self.key, record=True, window_s=self._window_s, now=now)

    def release(self) -> None:
        """Give the held place back: nothing is counted."""
        if self._close():
            self._window._settle(self.key, record=False, window_s=self._window_s, now=None)

    def __enter__(self) -> Reservation:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()


class SlidingWindow:
    """Events per key inside the last ``window_s`` seconds; ``allowed`` while fewer than ``limit``."""

    def __init__(
        self,
        *,
        limit: int,
        window_s: float,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = DEFAULT_MAX_KEYS,
    ) -> None:
        self.limit = limit
        self.window_s = window_s
        self.clock = clock
        self.max_keys = max_keys
        self._lock = threading.Lock()
        self._events: dict[str, deque[float]] = {}
        # places held by open reservations, per key: counted toward a limit, never aged, gone when settled
        self._held: dict[str, int] = {}

    def _trim(self, key: str, now: float, window_s: float) -> deque[float] | None:
        q = self._events.get(key)
        if q is None:
            return None
        while q and now - q[0] > window_s:
            q.popleft()
        if not q:
            del self._events[key]
            return None
        return q

    def _sweep(self, now: float, window_s: float) -> None:
        for key in [k for k, q in self._events.items() if now - q[-1] > window_s]:
            del self._events[key]

    def count(self, key: str, *, window_s: float | None = None, now: float | None = None) -> int:
        """How many events ``key`` has inside the window."""
        now = self.clock() if now is None else now
        with self._lock:
            q = self._trim(key, now, self.window_s if window_s is None else window_s)
            return len(q) if q is not None else 0

    def allowed(
        self,
        key: str,
        *,
        limit: int | None = None,
        window_s: float | None = None,
        now: float | None = None,
    ) -> bool:
        """True while ``key`` has fewer than ``limit`` events inside the window (always True for limit 0)."""
        limit = self.limit if limit is None else limit
        if limit <= 0:
            return True
        return self.count(key, window_s=window_s, now=now) < limit

    def _append(self, key: str, now: float, window_s: float) -> int:
        """Under the lock: count one event for ``key``; returns its count inside the window."""
        q = self._trim(key, now, window_s)
        if q is None:
            if len(self._events) >= self.max_keys:
                self._sweep(now, window_s)
            q = self._events[key] = deque()
        q.append(now)
        return len(q)

    def record(self, key: str, *, window_s: float | None = None, now: float | None = None) -> int:
        """Count one event for ``key``; returns its count inside the window, this one included. For an event that
        already happened; a limit on work still to do is taken with ``reserve``."""
        now = self.clock() if now is None else now
        window_s = self.window_s if window_s is None else window_s
        with self._lock:
            return self._append(key, now, window_s)

    def reserve(
        self,
        key: str,
        *,
        limit: int | None = None,
        window_s: float | None = None,
        now: float | None = None,
    ) -> Reservation | None:
        """Hold one place for ``key`` when its events inside the window plus its held places are fewer than
        ``limit`` (always, for limit 0); None when they are not. The check and the hold are one step under the
        lock. The caller ends the reservation: ``commit`` or ``release``."""
        limit = self.limit if limit is None else limit
        window_s = self.window_s if window_s is None else window_s
        now = self.clock() if now is None else now
        with self._lock:
            q = self._trim(key, now, window_s)
            held = self._held.get(key, 0)
            if limit > 0 and (len(q) if q is not None else 0) + held >= limit:
                return None
            self._held[key] = held + 1
        return Reservation(self, key, window_s)

    def _settle(self, key: str, *, record: bool, window_s: float, now: float | None) -> int:
        """End one reservation of ``key``: drop its held place and, for a commit, count the event."""
        now = self.clock() if now is None else now
        with self._lock:
            held = self._held.get(key, 0) - 1
            if held > 0:
                self._held[key] = held
            else:
                self._held.pop(key, None)
            if record:
                return self._append(key, now, window_s)
            return 0

    def held(self, key: str) -> int:
        """How many places open reservations hold for ``key``."""
        with self._lock:
            return self._held.get(key, 0)

    def forget(self, key: str) -> None:
        """Drop ``key``'s counted events. Places still held stay held until their reservations end."""
        with self._lock:
            self._events.pop(key, None)

    def reset(self) -> None:
        """Forget every count and every held place (tests)."""
        with self._lock:
            self._events.clear()
            self._held.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._events)


class FailureLockout:
    """Failed attempts per key, with a pause: ``max_failures`` inside ``window_s`` pause the key for ``lockout_s``
    (a short pause, not a hard lockout). The sign-in and change-password throttles (``app/auth.py``).

    An attempt is taken with ``begin`` BEFORE the password check: it refuses a paused key, and a key whose counted
    failures plus attempts still in flight already reach ``max_failures``, so a parallel burst gets no more
    guesses than the limit. The caller ends the attempt: ``fail`` counts it (and starts the pause at the limit),
    ``Reservation.release`` gives it back (a success, a busy answer, an error: nothing is counted). Only counted
    failures start a pause; attempts in flight never do. ``max_failures`` 0 means no limit on attempts in flight
    and, as before, a pause on the first counted failure. The limits are passed per call, so a throttle reads its
    settings when it runs."""

    def __init__(
        self, *, clock: Callable[[], float] = time.monotonic, max_keys: int = DEFAULT_MAX_KEYS
    ) -> None:
        self.clock = clock
        self.max_keys = max_keys
        self._lock = threading.Lock()  # taken before the window's own lock, never after it
        self._failures = SlidingWindow(limit=0, window_s=0, clock=clock, max_keys=max_keys)
        self._until: dict[str, float] = {}

    def _paused(self, key: str, now: float) -> bool:
        until = self._until.get(key)
        if until is None:
            return False
        if now >= until:
            del self._until[key]
            return False
        return True

    def is_locked_out(self, key: str, *, now: float | None = None) -> bool:
        now = self.clock() if now is None else now
        with self._lock:
            return self._paused(key, now)

    def begin(
        self, key: str, *, max_failures: int, window_s: float, now: float | None = None
    ) -> Reservation | None:
        """One attempt for ``key``, or None when the key is paused or its limit is reached (the route answers
        429). The pause check and the hold are one step."""
        now = self.clock() if now is None else now
        with self._lock:
            if self._paused(key, now):
                return None
            return self._failures.reserve(key, limit=max_failures, window_s=window_s, now=now)

    def fail(
        self,
        key: str,
        attempt: Reservation | None = None,
        *,
        max_failures: int,
        window_s: float,
        lockout_s: float,
        now: float | None = None,
    ) -> bool:
        """Count one failed attempt for ``key`` (the one ``attempt`` holds, else a new event); at
        ``max_failures`` inside the window the key is paused for ``lockout_s`` and its count starts over.
        Returns True only for the failure that started the pause (the issue log reports a pause once, when it
        trips, never on every refused attempt).
        """
        now = self.clock() if now is None else now
        with self._lock:
            if attempt is not None:
                n = attempt.commit(now=now)
            else:
                n = self._failures.record(key, window_s=window_s, now=now)
            if len(self._until) >= self.max_keys:
                for k in [k for k, until in self._until.items() if now >= until]:
                    del self._until[k]
            if n >= max_failures:
                self._until[key] = now + lockout_s
                self._failures.forget(key)
                return True
            return False

    def reset(self) -> None:
        """Forget every failure, attempt and pause (tests)."""
        self._failures.reset()
        with self._lock:
            self._until.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._failures) + len(self._until)


__all__ = ["DEFAULT_MAX_KEYS", "FailureLockout", "Reservation", "SlidingWindow"]
