"""The nightly fundamentals refresh's FAILURES, made visible (step 1b, ``pipeline.daily._refresh_fundamentals``).

The refresh is a passenger: a failing company never withholds or fails a call, and the card-wide ``ingest_fresh``
stamp is not touched. Until this module its failures reached stdout only. Now they ride three surfaces, all built
from the pass's own results and the run artifacts on disk (pure: no database, no network):

- **The run artifact** (``cron_run_log.build_run_payload``): a finished live pass writes ``fundamentals_evaluated:
  true``, ``fundamentals_failures`` (one row per security, deduped across theses: ``security_id``, ``ticker``,
  ``cik``, the error flattened to one line and bounded) and ``fundamentals_clean`` (the security ids whose refresh
  ran clean). Two outcomes are in NEITHER list: a ``known_absent`` result (the cached 404, already reported quietly
  as a count) and a lock-busy "not refreshed" result (another writer held the company; a later thesis retries it in
  the same pass). A thesis whose whole step raised carries its text on its own entry (``fundamentals_error``): a
  count and a text, never a per-company flag.
- **The health page** (``newly_failing``): only the companies failing tonight that the artifacts did not already
  show failing (the walk below), so a company failing every night pages once.
- **The data flag** ``fundamentals_refresh_failed`` (``pipeline/data_flags.py``, through ``last_failures``).

THE WALK (``last_failures``): per security, over the artifacts newest first, finished live passes that evaluated the
refresh only, the FIRST pass that lists the security decides: in its failures = failing (with that error and that
pass's as-of), in its clean list = not failing. A pass that lists it in neither (it did not walk the company: a
catch-up that skipped its theses, a lock-busy night, a known 404) says nothing, and the walk goes on. No pass lists
it = not failing.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from notify.escape import one_line

EVALUATED_KEY = "fundamentals_evaluated"
FAILURES_KEY = "fundamentals_failures"
CLEAN_KEY = "fundamentals_clean"
# the most characters of one error text the artifact keeps (one line; the full text was printed by the pass)
ERROR_CHARS = 300
# ``pipeline.ingest_fundamentals``'s text for a company whose write lock another writer held past the wait (the
# CompanyLockBusy branch); pinned against that module's source by test
LOCK_BUSY_PREFIX = "not refreshed: "


def flat_error(text: object) -> str:
    """One error text as the artifact stores it: one line, at most ``ERROR_CHARS`` characters."""
    return one_line(text, ERROR_CHARS)


def _excluded(f: Any) -> bool:
    """In neither list: the cached 404 (``known_absent``) and the lock-busy "not refreshed" result."""
    err = getattr(f, "error", None)
    return bool(getattr(f, "known_absent", False)) or (
        isinstance(err, str) and err.startswith(LOCK_BUSY_PREFIX)
    )


def pass_outcomes(results: Sequence[Any]) -> tuple[list[dict], list[str]]:
    """``(failures, clean)`` for one pass, deduped by security across theses (thesis order; a later result for
    the same security replaces an earlier one, which only a lock-busy retry produces and that one is excluded).
    ``results`` are ``pipeline.daily.ThesisRunResult``: each carries ``fundamentals`` (the per-name results of
    ``pipeline.ingest_fundamentals``) and ``fundamentals_ciks`` (the CIK of every security the step read from the
    master, no extra query)."""
    outcome: dict[UUID, Any] = {}
    ciks: dict[UUID, str | None] = {}
    for r in results:
        ciks.update(getattr(r, "fundamentals_ciks", None) or {})
        for f in getattr(r, "fundamentals", ()) or ():
            if _excluded(f):
                continue
            outcome[f.security_id] = f
    failures = [
        {
            "security_id": str(sid),
            "ticker": f.ticker,
            "cik": ciks.get(sid),
            "error": flat_error(f.error),
        }
        for sid, f in outcome.items()
        if f.error
    ]
    clean = [str(sid) for sid, f in outcome.items() if not f.error]
    return failures, clean


def evaluated_pass(doc: Mapping[str, Any]) -> bool:
    """Can ``doc`` speak about the refresh? A FINISHED, LIVE pass that EVALUATED it (an artifact written before
    the keys existed, a ``--no-live`` pass and a killed pass's start file all say nothing)."""
    from pipeline.cron_run_log import is_finished  # lazy: cron_run_log imports this module

    return (
        doc.get("mode") == "live" and bool(doc.get(EVALUATED_KEY, False)) and is_finished(dict(doc))
    )


@dataclass(frozen=True)
class RefreshFailure:
    """A company the walk ends on a failure for: the error the deciding pass recorded and that pass's as-of."""

    error: str
    asof: date | None
    ticker: str | None = None


def _asof(doc: Mapping[str, Any]) -> date | None:
    try:
        return date.fromisoformat(str(doc["asof"])[:10])
    except (KeyError, ValueError):
        return None


def last_failures(payloads: Iterable[Mapping[str, Any]]) -> dict[UUID, RefreshFailure]:
    """THE WALK (module docstring): ``security_id -> RefreshFailure`` for every security whose newest deciding
    pass lists it as failing. ``payloads`` NEWEST FIRST (``cron_run_log.list_run_logs``). Fail-open per artifact
    and per row: a malformed row is skipped, never a raise."""
    decided: set[str] = set()
    out: dict[UUID, RefreshFailure] = {}
    for doc in payloads:
        if not isinstance(doc, Mapping) or not evaluated_pass(doc):
            continue
        on = _asof(doc)
        failed_here: list[tuple[str, Mapping[str, Any]]] = []
        for row in doc.get(FAILURES_KEY) or []:
            if isinstance(row, Mapping) and row.get("security_id"):
                failed_here.append((str(row["security_id"]), row))
        clean_here = {str(s) for s in (doc.get(CLEAN_KEY) or []) if s}
        for key, row in failed_here:
            if key in decided:
                continue
            decided.add(key)
            try:
                out[UUID(key)] = RefreshFailure(
                    error=str(row.get("error") or ""),
                    asof=on,
                    ticker=row.get("ticker") if isinstance(row.get("ticker"), str) else None,
                )
            except ValueError:
                continue
        decided |= clean_here
    return out


def newly_failing(
    failures: Sequence[Mapping[str, Any]],
    payloads: Iterable[Mapping[str, Any]],
    *,
    exclude_started_at: str | None = None,
) -> list[Mapping[str, Any]]:
    """The rows of tonight's ``failures`` the earlier artifacts did not already show failing (the walk over
    ``payloads``, newest first, leaving out this pass's own artifact by its ``started_at``). A company failing
    every night is known after its first and never pages again; one that ran clean in between pages again (a
    clear-and-return). No earlier evaluated artifact = every failure is news, once."""
    earlier = [
        d
        for d in payloads
        if isinstance(d, Mapping)
        and (exclude_started_at is None or d.get("started_at") != exclude_started_at)
    ]
    known = {str(k) for k in last_failures(earlier)}
    return [f for f in failures if str(f.get("security_id")) not in known]


def page_label(row: Mapping[str, Any]) -> str:
    """One newly failing company on the page: its ticker, else its security id (never dropped, #9)."""
    return str(row.get("ticker") or row.get("security_id"))
