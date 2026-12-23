"""A polite HTTP GET shared by the live ingest fetchers, and the rate limiters in front of it.

``polite_get`` retries 429, transient 5xx and transport errors with capped exponential backoff
(a numeric ``Retry-After`` wins), then raises the last error so callers stay fail-visible. For
threads sharing one vendor, ``jitter`` spreads retries and ``on_throttle`` pushes back the shared
limiter. Every non-2xx status is counted per host. ``httpx`` is imported lazily.
"""

from __future__ import annotations

import math
import random
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from ingest.instrument import note


class RateLimiter:
    """A thread-safe gate of at most ``max_per_sec`` requests a second, shared by concurrent callers
    (pair with ``polite_get``'s ``pre``). ``acquire`` reserves a slot under the lock and sleeps
    outside it. Process-local: the cross-process SEC limit is ``ingest.sec_budget``.
    """

    def __init__(self, max_per_sec: float = 8.0) -> None:
        self._min_interval = 1.0 / max_per_sec
        self._lock = threading.Lock()
        self._next = 0.0  # earliest monotonic time the next request may fire

    @property
    def max_per_sec(self) -> float:
        return 1.0 / self._min_interval

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)  # this caller's reserved slot
            self._next = (
                start + self._min_interval
            )  # the following caller waits a full interval past it
            wait = start - now
        if (
            wait > 0
        ):  # sleep OUTSIDE the lock — the slot is already reserved, so others don't block on it
            note("rate_wait_s", wait)  # the proactive throttle's share of the leg's time
            time.sleep(wait)

    def penalize(self, seconds: float) -> None:
        """Hand out no slot for ``seconds`` from now, so every thread sharing this limiter backs off
        after a 429 / 503. Never shortens a wait already queued.
        """
        if not math.isfinite(seconds) or seconds <= 0:
            return
        with self._lock:
            self._next = max(self._next, time.monotonic() + seconds)


# The Yahoo gate: one process-wide limiter in front of every Yahoo chart / search request, created
# lazily so ``Settings.yahoo_rate_per_sec`` is read at first use. Process-local on purpose: Yahoo
# has no cross-process fair-access rule like SEC's, and a 429 is answered by backoff plus
# ``penalize``.
_YAHOO: RateLimiter | None = None
_YAHOO_LOCK = threading.Lock()


def yahoo_limiter() -> RateLimiter:
    """The process-wide Yahoo request gate (``Settings.yahoo_rate_per_sec``)."""
    global _YAHOO
    with _YAHOO_LOCK:
        if _YAHOO is None:
            from domain.settings import get_settings  # lazy: this module imports nothing app-level

            _YAHOO = RateLimiter(get_settings().yahoo_rate_per_sec)
        return _YAHOO


def reset_yahoo_limiter() -> None:
    """Forget the process-wide Yahoo gate (the next ``yahoo_limiter()`` re-reads the setting). Tests only."""
    global _YAHOO
    with _YAHOO_LOCK:
        _YAHOO = None


# Transient statuses worth a retry: rate-limit (429) + the standard transient 5xx. A 4xx other than 429
# (e.g. 404) is NOT retried — it won't fix itself, so it raises straight through to the fail-visible caller.
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
# The statuses that mean "you are sending too much" (429 Too Many Requests, 503 Service Unavailable): the
# shared limiter is pushed back (``on_throttle``) so the whole pool pauses, not just the caller that got it.
_THROTTLE_STATUS = frozenset({429, 503})


def _jittered(delay: float) -> float:
    """``delay`` scaled by a uniform factor in [1.0, 1.5]: never shorter than the plain backoff, and
    spread so threads that hit the same 429 do not retry in lock-step."""
    return delay * (1.0 + 0.5 * random.random())


def _retry_after_seconds(resp: Any) -> float | None:
    """A finite, non-negative numeric ``Retry-After`` (seconds) when present, else ``None`` (we fall back to
    exponential backoff; negative / non-finite values and the rare HTTP-date form are ignored)."""
    raw = resp.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None  # quiet: the HTTP-date form; the exponential backoff applies instead
    if not math.isfinite(val) or val < 0:
        return None
    return val


def _host(url: str) -> str:
    """The URL's host for the request counters (never the path or query — no ticker, no CIK)."""
    try:
        return urlsplit(url).hostname or "unknown"
    except Exception:  # noqa: BLE001  # quiet: only a counter's label; the request itself goes on
        return "unknown"


def polite_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
    max_retries: int = 3,
    backoff_base: float = 1.0,
    backoff_cap: float = 30.0,
    pre: Callable[[], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    jitter: bool = False,
    on_throttle: Callable[[float], None] | None = None,
):
    """GET ``url`` politely and return the 2xx httpx ``Response``; raise on a non-retryable status
    or once retries are spent.

    ``pre`` runs before each attempt (a limiter's ``acquire``). ``jitter`` spreads the exponential
    backoff, not a ``Retry-After``. ``on_throttle(delay)`` runs on a 429 / 503 before the sleep,
    typically the shared limiter's ``penalize``. ``sleep`` is injectable for tests."""
    import httpx

    host = _host(url)
    attempt = 0
    while True:
        if attempt:
            note(f"http_retry:{host}")  # a retry after a 429 / 5xx / transport blip
        if pre is not None:
            pre()  # the shared rate-limiter runs before EVERY attempt (incl. retries) — never per-call/bypassed
        note(
            f"http:{host}"
        )  # X5 — every request that goes out, by host (`pipeline/pass_timings.py`)
        try:
            resp = httpx.get(url, headers=headers, timeout=timeout)
        except httpx.TransportError:
            # A transient network blip (connect / read-timeout / protocol): retry with backoff like
            # a 5xx, so one flaky request cannot fail a parallel fan-out; re-raise once retries are
            # spent.
            if attempt < max_retries:
                backoff = min(backoff_base * (2**attempt), backoff_cap)
                if jitter:
                    backoff = _jittered(backoff)
                note("backoff_s", backoff)  # time lost to a retry's backoff
                sleep(backoff)
                attempt += 1
                continue
            raise
        status = resp.status_code
        if status >= 400:
            note(f"http_{status}:{host}")  # the vendor's refusals by status (the 429 rate)
        if status in _RETRY_STATUS and attempt < max_retries:
            delay = _retry_after_seconds(resp)
            if delay is None:
                delay = min(backoff_base * (2**attempt), backoff_cap)
                if jitter:
                    delay = _jittered(delay)
            else:
                delay = min(delay, backoff_cap)
            if on_throttle is not None and status in _THROTTLE_STATUS:
                on_throttle(delay)  # the whole pool pauses with this caller
            note("backoff_s", delay)  # time lost to a retry's backoff
            sleep(delay)
            attempt += 1
            continue
        resp.raise_for_status()
        return resp
