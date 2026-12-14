"""The nightly fundamentals refresh's FAILURES, made visible (step 1b, ``pipeline.daily._refresh_fundamentals``).

The refresh is a passenger: a failing company never withholds or fails a call, and the card-wide ``ingest_fresh``
stamp is not touched. Its failures ride three surfaces, all built from the pass's own results and the run
artifacts on disk (pure: no database, no network):

- **The run artifact** (``FundamentalsPage.payload``, through ``cron_run_log.build_run_payload``): a live pass
  writes ``fundamentals_evaluated: true`` and three per-company lists, deduped across theses:
  ``fundamentals_failures`` (``security_id``, ``ticker``, ``cik``, the error on one bounded line, ``first`` and
  ``paged``), ``fundamentals_clean`` and ``fundamentals_absent`` (a 404, fresh or cached: the company has no
  companyfacts, which is not a refresh failure; a predecessor's 404 only means it adds nothing). A lock-busy "not refreshed" result (another writer held the company; a later thesis retries it) is in
  none of them. A thesis whose whole step raised carries its text on its own entry (``fundamentals_error``).
- **The health page**, saved on the artifact so Admin re-derives exactly what paged: ``fundamentals_failed_new``
  (the companies whose failure became TWO evaluated passes running tonight, ``paged``) and
  ``fundamentals_thesis_errors_new`` (the theses whose whole step raised tonight and not on the previous evaluated
  pass that covered them; a count, never a name), and ``fundamentals_missing_new`` (companies clean on their
  previous listed as-of that 404 tonight, once; ids in ``fundamentals_missing_new_ids``).
- **The data flags** ``fundamentals_refresh_failed`` (``pipeline/data_flags.py``, through ``last_failures``) and
  ``fundamentals_newly_missing`` (through ``newly_missing``).

THE WALK: per security, over the artifacts newest first, finished live passes that evaluated the refresh only, the
passes that LIST the security (in any of the three lists) are its history; a pass that lists it in none (it did not
walk the company: a catch-up that skipped its theses, a lock-busy night) says nothing. The flag reads the newest
listing pass: failures = flagged; clean or absent = not. The page reads the two newest DISTINCT as-of dates
(for an as-of several passes listed, the newest decides): a company pages on the pass where it has failed on two
listed as-ofs running and had not on the one before those, so a one-night blip or a same-night retry never pages,
a chronic failure pages once, and a flapper pages again only after failing twice running again. A company that
was clean and now 404s goes on a "companyfacts newly missing" item once (``missing``); it never raises the
refresh-failed flag. It raises its own flag instead, ``fundamentals_newly_missing`` (``newly_missing``): up while
the newest listing is a 404 and an older listing in the walk was clean (failures between are passed over), or, with
no clean listing in the walk, while the company has stored fundamentals rows (the caller reads them), so it stays
visible for as long as that is true. A company that is a 404 on every listing and has no stored rows (``no_facts``)
is a fact about the company, never a flag: Admin counts it quietly.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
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
MISSING_KEY = "fundamentals_missing_new"
MISSING_IDS_KEY = "fundamentals_missing_new_ids"
THESIS_ERRORS_NEW_KEY = "fundamentals_thesis_errors_new"
# the most characters of one error text the artifact keeps (one line; the full text was printed by the pass)
ERROR_CHARS = 300
# ``pipeline.ingest_fundamentals``'s text for a company whose write lock another writer held past the wait (the
# CompanyLockBusy branch); pinned against that module's source by test
LOCK_BUSY_PREFIX = "not refreshed: "

FAILED = "failed"
CLEAN = "clean"
ABSENT = "absent"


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
    """``security_id -> (FAILED | CLEAN | ABSENT, the failure row or None)`` for every security one artifact
    lists."""
    out: dict[str, tuple[str, Mapping[str, Any] | None]] = {}
    for key, state in ((CLEAN_KEY, CLEAN), (ABSENT_KEY, ABSENT)):
        for s in doc.get(key) or []:
            if s:
                out[str(s)] = (state, None)
    for row in doc.get(FAILURES_KEY) or []:
        if isinstance(row, Mapping) and row.get("security_id"):
            out[str(row["security_id"])] = (FAILED, row)
    return out


def histories(
    payloads: Iterable[Mapping[str, Any]], *, depth: int = 2, skip_asof: date | None = None
) -> dict[str, list[tuple[str, Mapping[str, Any] | None, date | None]]]:
    """THE WALK (module docstring): per security id, its listings on its newest ``depth`` DISTINCT as-of dates
    ``(state, row, as-of)``, newest first, over the evaluated passes in ``payloads`` (NEWEST FIRST,
    ``cron_run_log.list_run_logs``). For an as-of several passes listed (a retry, a manual pass), the newest
    decides. ``skip_asof`` leaves out every pass of that as-of (tonight's, whose newest pass is this one).
    Fail-open per artifact and per row."""
    out: dict[str, list[tuple[str, Mapping[str, Any] | None, date | None]]] = {}
    for doc in payloads:
        if not isinstance(doc, Mapping) or not evaluated_pass(doc):
            continue
        on = _asof(doc)
        if skip_asof is not None and on == skip_asof:
            continue
        for key, (state, row) in _listings(doc).items():
            seen = out.setdefault(key, [])
            if len(seen) >= depth or any(x[2] == on for x in seen):
                continue  # a newer pass of this as-of already decided it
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


@dataclass(frozen=True)
class NewlyMissing:
    """A company whose newest listing is a 404 (no companyfacts) although it had companyfacts before: ``since`` =
    the as-of of the first 404 of its current run of 404s, ``last_clean`` = the as-of it last read clean inside the
    walk. ``beyond_walk`` = no clean listing is inside the walk, but stored fundamentals rows show it had
    companyfacts before the walk's oldest pass (``since`` is then the oldest 404 of that run the walk holds, and
    ``last_clean`` is None)."""

    since: date | None
    last_clean: date | None
    beyond_walk: bool = False


def missing_walk(
    payloads: Iterable[Mapping[str, Any]],
) -> tuple[dict[UUID, NewlyMissing], dict[UUID, date | None]]:
    """Per security whose newest listing is ABSENT, over ``payloads`` (newest first): ``(found, unproven)``.
    ``found`` = a CLEAN listing is older in the walk (FAILED listings between are passed over: clean, failed, 404 is
    still newly missing). ``unproven`` = no clean listing in the walk: id -> the first 404 of its current run. Only
    stored rows can say whether an unproven company had companyfacts before the walk (``newly_missing``).
    """
    docs = list(payloads)
    found: dict[UUID, NewlyMissing] = {}
    unproven: dict[UUID, date | None] = {}
    for key, seen in histories(docs, depth=len(docs) + 1).items():
        if seen[0][0] != ABSENT:
            continue
        try:
            sid = UUID(key)
        except ValueError:
            continue
        first_absent, contiguous, clean = seen[0][2], True, None
        for state, _row, on in seen[1:]:
            if state == CLEAN:
                clean = on
                break
            if state == ABSENT and contiguous:
                first_absent = on
            elif state == FAILED:
                contiguous = False
        if clean is not None:
            found[sid] = NewlyMissing(since=first_absent, last_clean=clean)
        else:
            unproven[sid] = first_absent
    return found, unproven


def newly_missing(
    payloads: Iterable[Mapping[str, Any]], stored: Collection[UUID] = ()
) -> dict[UUID, NewlyMissing]:
    """``security_id -> NewlyMissing`` (the ``fundamentals_newly_missing`` data flag's rule): the newest listing is
    ABSENT and the company had companyfacts before, either a CLEAN listing older in the walk (``missing_walk``) or,
    past the walk, stored fundamentals rows (``stored``: the ids with ``fact_fundamentals`` rows, read by the
    caller). A newest listing that failed is the refresh-failed flag's. A company that is a 404 on every listing
    and has no stored rows is not listed (``no_facts``)."""
    found, unproven = missing_walk(payloads)
    have = set(stored)
    for sid, since in unproven.items():
        if sid in have:
            found[sid] = NewlyMissing(since=since, last_clean=None, beyond_walk=True)
    return found


def no_facts(payloads: Iterable[Mapping[str, Any]], stored: Collection[UUID] = ()) -> list[UUID]:
    """Every security whose EVERY listing inside ``payloads`` (newest first) is ABSENT and that has no stored
    fundamentals rows (``stored``): SEC has no companyfacts for it, as far as anything shows. A fact about the
    company, not a refresh fault (Admin counts it quietly). One with stored rows is newly missing instead.
    """
    docs = list(payloads)
    have = set(stored)
    out: list[UUID] = []
    for key, seen in histories(docs, depth=len(docs) + 1).items():
        if seen and all(state == ABSENT for state, _row, _on in seen):
            try:
                sid = UUID(key)
            except ValueError:
                continue
            if sid not in have:
                out.append(sid)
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
    # companies that had companyfacts on their previous listing (clean) and 404 tonight: labels, and their ids
    missing: tuple[str, ...] = ()
    missing_ids: tuple[str, ...] = ()

    def payload(self) -> dict:
        return {
            EVALUATED_KEY: self.evaluated,
            FAILURES_KEY: [dict(f) for f in self.failures],
            CLEAN_KEY: list(self.clean),
            ABSENT_KEY: list(self.absent),
            PAGED_KEY: list(self.paged),
            THESIS_ERRORS_NEW_KEY: self.thesis_errors_new,
            MISSING_KEY: list(self.missing),
            MISSING_IDS_KEY: list(self.missing_ids),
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
    asof: date | None = None,
    exclude_started_at: str | None = None,
) -> FundamentalsPage:
    """Tonight's outcome against the earlier artifacts (``payloads`` newest first; this pass's own left out by
    ``exclude_started_at``). A ``--no-live`` pass evaluates nothing.

    History is by DISTINCT as-of (``histories``): earlier passes of tonight's ``asof`` (a retry, a manual pass)
    are not history, and what one of them already paged is not paged again. A failure row's ``first`` = the
    previous as-of that listed the company did not show it failing; ``paged`` = it goes on tonight's page (it
    failed on the previous listed as-of too, not on the one before, and no earlier pass of tonight's as-of paged
    it). A company ABSENT tonight whose previous listed as-of was CLEAN goes on the "companyfacts newly missing"
    item, once; absent after absent, or after a failure, says nothing. No earlier evaluated artifact = nothing
    pages."""
    if not allow_live:
        return FundamentalsPage()
    earlier = [
        d
        for d in payloads
        if isinstance(d, Mapping)
        and (exclude_started_at is None or d.get("started_at") != exclude_started_at)
    ]
    same = [d for d in earlier if asof is not None and evaluated_pass(d) and _asof(d) == asof]
    already_paged = {
        str(row.get("security_id"))
        for d in same
        for row in d.get(FAILURES_KEY) or []
        if isinstance(row, Mapping) and row.get("paged")
    }
    already_missing = {str(x) for d in same for x in d.get(MISSING_IDS_KEY) or []}
    failures, clean, absent = pass_outcomes(results)
    tickers = {
        str(f.security_id): f.ticker for r in results for f in getattr(r, "fundamentals", ()) or ()
    }
    past = histories(earlier, depth=2, skip_asof=asof)
    rows: list[dict] = []
    paged: list[str] = []
    for f in failures:
        seen = past.get(f["security_id"], [])
        prev_failed = bool(seen) and seen[0][0] == FAILED
        before_failed = len(seen) > 1 and seen[1][0] == FAILED
        pages = prev_failed and not before_failed and f["security_id"] not in already_paged
        rows.append({**f, "first": not prev_failed, "paged": pages})
        if pages:
            paged.append(page_label(f))
    missing_ids = [
        sid
        for sid in absent
        if (seen := past.get(sid)) and seen[0][0] == CLEAN and sid not in already_missing
    ]
    return FundamentalsPage(
        evaluated=True,
        failures=tuple(rows),
        clean=tuple(clean),
        absent=tuple(absent),
        paged=tuple(paged),
        thesis_errors_new=_thesis_errors_new(results, earlier),
        missing=tuple(
            page_label({"security_id": sid, "ticker": tickers.get(sid)}) for sid in missing_ids
        ),
        missing_ids=tuple(missing_ids),
    )
