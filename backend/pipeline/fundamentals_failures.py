"""The nightly fundamentals refresh's outcomes, made visible. Pure: no database, no network.

The refresh never withholds or fails a call. Each live pass's artifact lists, per company, failures,
clean and absent (no companyfacts: a fact, not a failure). The walk reads those lists, one pass per
distinct as-of: the page fires once when a failure reaches two running, the data flags read the
newest. A company another job held is on its own list, read only by its flag (``last_skips``).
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
SKIPPED_KEY = "fundamentals_skipped"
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
    """``(failures, clean, absent)`` for one pass, deduped by security across theses (a later result
    replaces an earlier one; lock-busy results are left out). ``results`` are
    ``pipeline.daily.ThesisRunResult``. A failure row's ``first`` and ``paged`` are set by
    ``assess``."""
    outcome: dict[UUID, Any] = {}
    ciks: dict[UUID, str | None] = {}
    for r in results:
        ciks.update(getattr(r, "fundamentals_ciks", None) or {})
        for f in getattr(r, "fundamentals", ()) or ():
            if _lock_busy(f):
                continue  # quiet: listed with the names another writer held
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


def pass_skips(results: Sequence[Any], listed: Collection[str]) -> list[dict]:
    """One row per company the pass did not refresh because another job held its write lock, at the
    refresh or at the ingest walk before it. ``listed`` = the ids with an outcome this pass (a retry
    reached them). A company known to have no CIK has nothing to refresh: no row."""
    ciks: dict[UUID, str | None] = {}
    held: dict[UUID, tuple[str | None, str]] = {}
    for r in results:
        ciks.update(getattr(r, "fundamentals_ciks", None) or {})
        for x in getattr(r, "ingested", ()) or ():
            if getattr(x, "lock_busy", None) and not getattr(x, "error", None):
                held[x.security_id] = (x.ticker, x.lock_busy)
        for f in getattr(r, "fundamentals", ()) or ():
            if _lock_busy(f):
                held[f.security_id] = (f.ticker, f.error[len(LOCK_BUSY_PREFIX) :])
    return [
        {
            "security_id": str(sid),
            "ticker": ticker,
            "cik": ciks.get(sid),
            "held_by": flat_error(why),
        }
        for sid, (ticker, why) in held.items()
        if str(sid) not in listed and (sid not in ciks or ciks[sid])
    ]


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
    except (KeyError, ValueError):  # quiet: the pass still counts; its listings carry no date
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
    """Per security id, its listings ``(state, row, as-of)`` on its newest ``depth`` distinct as-of
    dates, newest first, over the evaluated passes in ``payloads`` (newest first). For an as-of
    several passes listed, the newest decides. ``skip_asof`` leaves out every pass of that as-of."""
    out: dict[str, list[tuple[str, Mapping[str, Any] | None, date | None]]] = {}
    for doc in payloads:
        if not isinstance(doc, Mapping) or not evaluated_pass(doc):
            continue  # quiet: a killed, cache-only or older pass says nothing about the refresh
        on = _asof(doc)
        if skip_asof is not None and on == skip_asof:
            continue  # quiet: the caller leaves this as-of out on purpose
        for key, (state, row) in _listings(doc).items():
            seen = out.setdefault(key, [])
            if len(seen) >= depth or any(x[2] == on for x in seen):
                continue  # quiet: a newer pass of this as-of already decided it, or the depth is reached
            seen.append((state, row, on))
    return out


def last_failures(
    payloads: Iterable[Mapping[str, Any]], *, unread: list[str] | None = None
) -> dict[UUID, RefreshFailure]:
    """``security_id -> RefreshFailure`` for every security whose newest listing pass lists it as failing (the
    data flag's rule). ``unread`` collects each listed id that is not one."""
    out: dict[UUID, RefreshFailure] = {}
    for key, seen in histories(payloads, depth=1).items():
        state, row, on = seen[0]
        if state != FAILED or row is None:
            continue  # quiet: its newest listing is not a failure
        try:
            out[UUID(key)] = RefreshFailure(
                error=str(row.get("error") or ""),
                asof=on,
                ticker=row.get("ticker") if isinstance(row.get("ticker"), str) else None,
            )
        except ValueError:
            if unread is not None:
                unread.append(key)
            continue
    return out


@dataclass(frozen=True)
class RefreshSkip:
    """A company the refresh last skipped because another job held it: who held it, and that pass's as-of."""

    held_by: str
    asof: date | None
    ticker: str | None = None


def last_skips(
    payloads: Iterable[Mapping[str, Any]], *, unread: list[str] | None = None
) -> dict[UUID, RefreshSkip]:
    """``security_id -> RefreshSkip`` for every security skipped with no outcome since (``payloads``
    newest first). Any outcome on a later pass, or on another pass of the same as-of, ends the skip.
    ``unread`` collects each skipped id that is not one."""
    skips: dict[str, RefreshSkip] = {}
    reached: set[str] = set()
    for doc in payloads:
        if not isinstance(doc, Mapping) or not evaluated_pass(doc):
            continue  # quiet: a killed, cache-only or older pass says nothing about the refresh
        on = _asof(doc)
        listed = _listings(doc)
        reached.update(listed)
        for key in listed:
            if on is not None and key in skips and skips[key].asof == on:
                del skips[key]
        rows = doc.get(SKIPPED_KEY)
        for row in rows if isinstance(rows, list) else []:
            key = str(row.get("security_id") or "") if isinstance(row, Mapping) else ""
            if key and key not in reached:
                ticker = row.get("ticker")
                skips.setdefault(
                    key,
                    RefreshSkip(
                        held_by=str(row.get("held_by") or ""),
                        asof=on,
                        ticker=ticker if isinstance(ticker, str) else None,
                    ),
                )
    out: dict[UUID, RefreshSkip] = {}
    for key, skip in skips.items():
        try:
            out[UUID(key)] = skip
        except ValueError:  # quiet: reported to the caller as unread
            if unread is not None:
                unread.append(key)
    return out


@dataclass(frozen=True)
class NewlyMissing:
    """A company whose newest listing is a 404 although it had companyfacts before. ``since``: the
    first 404 of its current run; ``last_clean``: the as-of it last read clean in the walk.
    ``beyond_walk``: no clean listing in the walk, but stored fundamentals rows show it had
    companyfacts (``last_clean`` is then None)."""

    since: date | None
    last_clean: date | None
    beyond_walk: bool = False


def missing_walk(
    payloads: Iterable[Mapping[str, Any]], *, unread: list[str] | None = None
) -> tuple[dict[UUID, NewlyMissing], dict[UUID, date | None]]:
    """``(found, unproven)`` over securities whose newest listing is ABSENT (``payloads`` newest
    first). ``found``: a CLEAN listing is older in the walk (FAILED listings between are passed
    over). ``unproven``: no clean listing in the walk; id -> the first 404 of its current run.
    ``unread`` collects each listed id that is not one.
    """
    docs = list(payloads)
    found: dict[UUID, NewlyMissing] = {}
    unproven: dict[UUID, date | None] = {}
    for key, seen in histories(docs, depth=len(docs) + 1).items():
        if seen[0][0] != ABSENT:
            continue  # quiet: its newest listing is not a 404
        try:
            sid = UUID(key)
        except ValueError:
            if unread is not None:
                unread.append(key)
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
    """``security_id -> NewlyMissing``, the ``fundamentals_newly_missing`` flag's rule: the newest
    listing is ABSENT and the company had companyfacts before, by an older CLEAN listing in the walk
    or by stored fundamentals rows (``stored``, the ids the caller read)."""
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
            except ValueError:  # quiet: missing_walk lists the same id as unread for the data flags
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
    skipped: tuple[dict, ...] = ()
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
            SKIPPED_KEY: [dict(s) for s in self.skipped],
            PAGED_KEY: list(self.paged),
            THESIS_ERRORS_NEW_KEY: self.thesis_errors_new,
            MISSING_KEY: list(self.missing),
            MISSING_IDS_KEY: list(self.missing_ids),
        }


def _thesis_errors_new(results: Sequence[Any], earlier: Sequence[Mapping[str, Any]]) -> int:
    """How many theses' whole fundamentals step raised tonight and NOT on the newest earlier evaluated pass that
    covered that thesis (a thesis no earlier pass covered counts as new)."""
    from pipeline.cron_run_log import thesis_covered  # lazy: cron_run_log imports this module

    count = 0
    for r in results:
        if not getattr(r, "fundamentals_error", None):
            continue  # quiet: this thesis's step did not raise
        tid = str(getattr(r, "thesis_id", ""))
        before = None
        for doc in earlier:
            if not evaluated_pass(doc):
                continue  # quiet: that pass did not evaluate the refresh, so an older one decides
            entry = next(
                (
                    t
                    for t in doc.get("theses") or []
                    if isinstance(t, Mapping) and t.get("id") == tid and thesis_covered(t)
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
    """Tonight's outcome against the earlier artifacts (``payloads`` newest first, minus this pass).
    A ``--no-live`` pass evaluates nothing. A failure pages when it also failed on the previous
    listed as-of but not the one before, and no earlier pass of tonight's as-of paged it. A company
    ABSENT tonight and CLEAN on its previous listed as-of goes on the newly-missing item, once."""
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
        skipped=tuple(
            pass_skips(results, {*clean, *absent, *(str(f["security_id"]) for f in failures)})
        ),
        paged=tuple(paged),
        thesis_errors_new=_thesis_errors_new(results, earlier),
        missing=tuple(
            page_label({"security_id": sid, "ticker": tickers.get(sid)}) for sid in missing_ids
        ),
        missing_ids=tuple(missing_ids),
    )
