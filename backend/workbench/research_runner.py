"""Cost-safety for the narrative-to-chain research pass: an in-flight guard and a TTL cache around
the slow, expensive web-search call.

At most one research pass per thesis: the check-and-claim is atomic and the key is released in a
``finally``, so a failure never strands a thesis. The synthesis is cached by ``(thesis_id, narrative
hash)``; ``ttl_s == 0`` disables it, and only a non-None result is cached. Single-process, guarded
by ``draft_jobs.assert_single_worker``. The cached text is discovery context, never a fact."""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable
from time import monotonic
from uuid import UUID

_lock = threading.Lock()
_inflight: set[str] = set()  # thesis_ids with a research pass running RIGHT NOW
_cache: dict[tuple[str, str], tuple[float, str]] = (
    {}
)  # (thesis_id, narrative-hash) -> (stored_at, synthesis)


class ResearchInFlight(RuntimeError):
    """A research pass for this thesis is already running — the endpoint maps it to HTTP 409. A double-click or a
    stray retry must NEVER launch a parallel (expensive) Opus call."""


def _narrative_hash(narrative: str) -> str:
    return hashlib.sha256(narrative.strip().encode("utf-8")).hexdigest()


def reset_state() -> None:
    """Clear the in-process registry + cache. For TESTS only (the state persists across tests in one process,
    like ``get_settings``'s singleton) — never called on the request path."""
    with _lock:
        _inflight.clear()
        _cache.clear()


def run_research(
    thesis_id: UUID,
    narrative: str,
    *,
    ttl_s: float,
    run: Callable[[], str | None],
    should_cache: Callable[[], bool] | None = None,
) -> str | None:
    """Run the research pass for ``thesis_id`` behind the in-flight guard and the TTL cache; return
    the synthesis or ``None``. ``ResearchInFlight`` when a pass for this thesis runs. ``run``
    executes outside the lock. ``should_cache`` can refuse the cache for a result that is not whole,
    so a cache hit is always complete."""
    tid = str(thesis_id)
    ckey = (tid, _narrative_hash(narrative))

    # ATOMIC: the cache-check AND the in-flight check-and-claim happen in ONE lock acquisition — never two — so
    # two concurrent drafts for the same thesis can't both pass the check and launch two Opus calls.
    with _lock:
        if ttl_s > 0:
            hit = _cache.get(ckey)
            if hit is not None and (monotonic() - hit[0]) < ttl_s:
                return hit[1]
        if tid in _inflight:
            raise ResearchInFlight(tid)
        _inflight.add(tid)

    try:
        result = run()  # the slow research call — OUTSIDE the lock
        if (
            ttl_s > 0 and result is not None and (should_cache is None or should_cache())
        ):  # cache only a real, whole synthesis; never a failed/empty/truncated result
            with _lock:
                _cache[ckey] = (monotonic(), result)
        return result
    finally:
        # ALWAYS free the key — even when run() times out or raises — so a failed draft can't leave the thesis
        # permanently in-flight (every future draft would 409 forever).
        with _lock:
            _inflight.discard(tid)
