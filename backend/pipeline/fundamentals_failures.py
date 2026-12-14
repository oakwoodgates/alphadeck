"""The nightly fundamentals refresh's FAILURES, made visible (step 1b, ``pipeline.daily._refresh_fundamentals``).

The refresh is a passenger: a failing company never withholds or fails a call, and the card-wide ``ingest_fresh``
stamp is not touched. Its failures ride three surfaces, all built from the pass's own results and the run
artifacts on disk (pure: no database, no network):

- **The run artifact** (``FundamentalsPage.payload``, through ``cron_run_log.build_run_payload``): a live pass
  writes ``fundamentals_evaluated: true`` and three per-company lists, deduped across theses:
  ``fundamentals_failures`` (``security_id``, ``ticker``, ``cik``, the error on one bounded line, and ``first``: no
  earlier pass shows it failing right before), ``fundamentals_clean`` and ``fundamentals_absent`` (a 404, fresh or
  cached, for the company or a predecessor read with it: the company has no companyfacts, which is not a refresh
  failure). A lock-busy "not refreshed" result (another writer held the company; a later thesis retries it) is in
  none of them. A thesis whose whole step raised carries its text on its own entry (``fundamentals_error``).
- **The health page**, saved on the artifact so Admin re-derives exactly what paged: ``fundamentals_failed_new``
  (the companies whose failure became TWO evaluated passes running tonight, ``paged``) and
  ``fundamentals_thesis_errors_new`` (the theses whose whole step raised tonight and not on the previous evaluated
  pass that covered them; a count, never a name).
- **The data flag** ``fundamentals_refresh_failed`` (``pipeline/data_flags.py``, through ``last_failures``).

THE WALK: per security, over the artifacts newest first, finished live passes that evaluated the refresh only, the
passes that LIST the security (in any of the three lists) are its history; a pass that lists it in none (it did not
walk the company: a catch-up that skipped its theses, a lock-busy night) says nothing. The flag reads the newest
listing pass: failures = flagged; clean or absent = not. The page reads the two newest: a company pages on the
pass where it has failed on two listing passes running and had not on the one before those, so a one-night blip
never pages, a chronic failure pages once, and a flapper pages again only after failing twice running again.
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
ABSENT_KEY = "fundamentals_absent"
PAGED_KEY = "fundamentals_failed_new"
THESIS_ERRORS_NEW_KEY = "fundamentals_thesis_errors_new"
# the most characters of one error text the artifact keeps (one line; the full text was printed by the pass)
ERROR_CHARS = 300
# ``pipeline.ingest_fundamentals``'s text for a company whose write lock another writer held past the wait (the
# CompanyLockBusy branch); pinned against that module's source by test
LOCK_BUSY_PREFIX = "not refreshed: "

FAILED = "failed"
OK = "ok"


def flat_error(text: object) -> str:
    """One error text as the artifact stores it: one line, at most ``ERROR_CHARS`` characters."""
    return one_line(text, ERROR_CHARS)


def _lock_busy(f: Any) -> bool:
    err = getattr(f, "error", None)
    return isinstance(err, str) and err.startswith(LOCK_BUSY_PREFIX)


def _no_facts(f: Any) -> bool:
    return bool(getattr(f, "absent", False) or getattr(f, "known_absent", False))


def pass_outcomes(results: Sequence[Any]) -> tuple[list[dict], list[str], list[str]]:
    """``(failures, clean, absent)`` for one pass, deduped by security across theses (thesis order; a later
    result for the same security replaces an earlier one, which only a lock-busy retry produces and that one is
    left out). ``results`` are ``pipeline.daily.ThesisRunResult``: each carries ``fundamentals`` (the per-name
    results of ``pipeline.ingest_fundamentals``) and ``fundamentals_ciks`` (the CIK of every security the step read
    from the master, no extra query). A failure row's ``first`` is set by ``assess``."""
    outcome: dict[UUID, Any] = {}
    ciks: dict[UUID, str | None] = {}
    for r in results:
        ciks.update(getattr(r, "fundamentals_ciks", None) or {})
        for f in getattr(r, "fundamentals", ()) or ():
            if _lock_busy(f):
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
        if f.error and not _no_facts(f)
    ]
    clean = [str(sid) for sid, f in outcome.items() if not f.error]
    absent = [str(sid) for sid, f in outcome.items() if f.error and _no_facts(f)]
    return failures, clean, absent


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


def _listings(doc: Mapping[str, Any]) -> dict[str, tuple[str, Mapping[str, Any] | None]]:
    """``security_id -> (FAILED | OK, the failure row or None)`` for every security one artifact lists."""
    out: dict[str, tuple[str, Mapping[str, Any] | None]] = {}
    for key in (CLEAN_KEY, ABSENT_KEY):
        for s in doc.get(key) or []:
            if s:
                out[str(s)] = (OK, None)
    for row in doc.get(FAILURES_KEY) or []:
        if isinstance(row, Mapping) and row.get("security_id"):
            out[str(row["security_id"])] = (FAILED, row)
    return out


def histories(
    payloads: Iterable[Mapping[str, Any]], *, depth: int = 2
) -> dict[str, list[tuple[str, Mapping[str, Any] | None, date | None]]]:
    """THE WALK (module docstring): per security id, its newest ``depth`` listings ``(state, row, pass as-of)``,
    newest first, over the evaluated passes in ``payloads`` (NEWEST FIRST, ``cron_run_log.list_run_logs``).
    Fail-open per artifact and per row."""
    out: dict[str, list[tuple[str, Mapping[str, Any] | None, date | None]]] = {}
    for doc in payloads:
        if not isinstance(doc, Mapping) or not evaluated_pass(doc):
            continue
        on = _asof(doc)
        for key, (state, row) in _listings(doc).items():
            seen = out.setdefault(key, [])
            if len(seen) < depth:
                seen.append((state, row, on))
    return out


def last_failures(payloads: Iterable[Mapping[str, Any]]) -> dict[UUID, RefreshFailure]:
    """``security_id -> RefreshFailure`` for every security whose newest listing pass lists it as failing (the
    data flag's rule)."""
    out: dict[UUID, RefreshFailure] = {}
    for key, seen in histories(payloads, depth=1).items():
        state, row, on = seen[0]
        if state != FAILED or row is None:
            continue
        try:
            out[UUID(key)] = RefreshFailure(
                error=str(row.get("error") or ""),
                asof=on,
                ticker=row.get("ticker") if isinstance(row.get("ticker"), str) else None,
            )
        except ValueError:
            continue
    return out


def page_label(row: Mapping[str, Any]) -> str:
    """One company on the page: its ticker, else its security id (never dropped, #9)."""
    return str(row.get("ticker") or row.get("security_id"))


@dataclass(frozen=True)
class FundamentalsPage:
    """The pass's fundamentals refresh outcome, computed ONCE before the artifact is written so the artifact, the
    page and the Admin row agree (``assess``)."""

    evaluated: bool = False
    failures: tuple[dict, ...] = ()
    clean: tuple[str, ...] = ()
    absent: tuple[str, ...] = ()
    paged: tuple[str, ...] = ()
    thesis_errors_new: int = 0

    def payload(self) -> dict:
        return {
            EVALUATED_KEY: self.evaluated,
            FAILURES_KEY: [dict(f) for f in self.failures],
            CLEAN_KEY: list(self.clean),
            ABSENT_KEY: list(self.absent),
            PAGED_KEY: list(self.paged),
            THESIS_ERRORS_NEW_KEY: self.thesis_errors_new,
        }


def _thesis_errors_new(results: Sequence[Any], earlier: Sequence[Mapping[str, Any]]) -> int:
    """How many theses' whole fundamentals step raised tonight and NOT on the newest earlier evaluated pass that
    processed that thesis (a thesis no earlier pass processed counts as new)."""
    count = 0
    for r in results:
        if not getattr(r, "fundamentals_error", None):
            continue
        tid = str(getattr(r, "thesis_id", ""))
        before = None
        for doc in earlier:
            if not evaluated_pass(doc):
                continue
            entry = next(
                (
                    t
                    for t in doc.get("theses") or []
                    if isinstance(t, Mapping) and t.get("id") == tid and not t.get("skipped")
                ),
                None,
            )
            if entry is not None:
                before = entry
                break
        if before is None or not before.get("fundamentals_error"):
            count += 1
    return count


def assess(
    results: Sequence[Any],
    payloads: Iterable[Mapping[str, Any]],
    *,
    allow_live: bool,
    exclude_started_at: str | None = None,
) -> FundamentalsPage:
    """Tonight's outcome against the earlier artifacts (``payloads`` newest first; this pass's own left out by
    ``exclude_started_at``). A ``--no-live`` pass evaluates nothing. No earlier evaluated artifact = every
    failure is a first one, and nothing pages (a failure pages only on its second pass running)."""
    if not allow_live:
        return FundamentalsPage()
    earlier = [
        d
        for d in payloads
        if isinstance(d, Mapping)
        and (exclude_started_at is None or d.get("started_at") != exclude_started_at)
    ]
    failures, clean, absent = pass_outcomes(results)
    past = histories(earlier, depth=2)
    rows: list[dict] = []
    paged: list[str] = []
    for f in failures:
        seen = past.get(f["security_id"], [])
        prev_failed = bool(seen) and seen[0][0] == FAILED
        before_failed = len(seen) > 1 and seen[1][0] == FAILED
        rows.append({**f, "first": not prev_failed})
        if prev_failed and not before_failed:
            paged.append(page_label(f))
    return FundamentalsPage(
        evaluated=True,
        failures=tuple(rows),
        clean=tuple(clean),
        absent=tuple(absent),
        paged=tuple(paged),
        thesis_errors_new=_thesis_errors_new(results, earlier),
    )
