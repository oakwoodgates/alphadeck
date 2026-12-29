"""Degraded discovery runs for the steward's issue log (``db/ops_issue.py``, area ``discovery``).

When a Build Studio discovery run's final state is stored, the caller hands its run report here;
a run with any gap (``build_studio_gaps``) is one report. A
name dropped for having no master row is not a gap: it rides the run report and Admin's Skipped filings
card (``workbench/discovery_skip_log.py``). Privacy
(invariant #12): the message holds integers and fixed words only, never a name, term or ticker.
Never raises."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from db import ops_issue

_log = logging.getLogger("alphadeck.discovery")

BUILD_STUDIO = "Build Studio discovery"
RUNS = frozenset({BUILD_STUDIO})

_SWEEP_GAPS = {
    "truncated": "tail sweep cut off",
    "failed": "tail sweep failed",
    "busy": "tail sweep did not run (another run held it)",
}


def _n(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0  # quiet: cannot happen: the run report stores these counts as integers


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _pages(ok: Any, attempted: Any, failed_terms: Any) -> list[str]:
    ok, attempted = _n(ok), _n(attempted)
    parts: list[str] = []
    if attempted > ok:
        parts.append(f"{attempted - ok} of {attempted} search pages failed")
    terms = len(failed_terms or [])
    if terms and not parts:  # a term with a lost page but whole page counts: still a gap
        parts.append(f"{_plural(terms, 'term', 'terms')} with a failed search page")
    elif terms:
        parts.append(f"across {_plural(terms, 'term', 'terms')}")
    return parts


def _common(capped: Any, sweep: Any) -> list[str]:
    parts: list[str] = []
    n_capped = len(capped or [])
    if n_capped:
        parts.append(f"{_plural(n_capped, 'term', 'terms')} hit the search cap")
    if isinstance(sweep, str) and sweep in _SWEEP_GAPS:
        parts.append(_SWEEP_GAPS[sweep])
    return parts


def build_studio_gaps(report: Any) -> list[str]:
    """The gaps of a Build Studio ``MultiNetRunReport`` as count phrases (empty for a clean run)."""
    if report is None:
        return []
    parts = _pages(
        getattr(report, "efts_pages_ok", 0),
        getattr(report, "efts_pages_attempted", 0),
        getattr(report, "efts_failed_terms", None),
    )
    parts += _common(
        getattr(report, "capped_terms", None), getattr(report, "tail_sweep_status", None)
    )
    unread = _n(getattr(report, "tail_unparsed_count", 0))
    if unread:
        parts.append(f"{_plural(unread, 'sweep line', 'sweep lines')} not read")
    # each entry is fixed words and counts (``discovery_v2``): never a term, a name or a ticker
    failed_nets = [n for n in (getattr(report, "failed_nets", None) or []) if isinstance(n, str)]
    if failed_nets:
        parts.append("failed: " + ", ".join(failed_nets))
    etf_unread = len(getattr(report, "etf_unread", None) or [])
    if etf_unread:
        etfs = _plural(etf_unread, "attached ETF", "attached ETFs")
        parts.append(f"{etfs} not read, or read from what may be an older filing")
    lookups = len(getattr(report, "etf_lookup_failed", None) or [])
    if lookups:
        parts.append(
            f"ticker lookup failed for {_plural(lookups, 'attached ETF', 'attached ETFs')}"
        )
    no_id = _n(getattr(report, "corpus_no_id_count", 0))
    if no_id:
        parts.append(f"{_plural(no_id, 'business-text hit', 'business-text hits')} with no id")
    nameless = _n(getattr(report, "etf_nameless_count", 0))
    if nameless:
        parts.append(f"{_plural(nameless, 'fund holding', 'fund holdings')} with no name")
    asked, read = _n(getattr(report, "enrich_attempted", 0)), _n(
        getattr(report, "enrich_fetched", 0)
    )
    if asked > read:
        parts.append(f"company details read for {read} of {asked} names")
    if read > _n(getattr(report, "enriched_count", 0)):
        unstored = read - _n(getattr(report, "enriched_count", 0))
        parts.append(f"company details not stored for {_plural(unstored, 'name', 'names')}")
    left_out = _n(getattr(report, "enrich_skipped_count", 0))
    if left_out:
        parts.append(f"company details not looked up for {_plural(left_out, 'name', 'names')}")
    attempted, grounded = _n(getattr(report, "grounding_attempted", 0)), _n(
        getattr(report, "grounded_count", 0)
    )
    if attempted > grounded:
        parts.append(f"grounding {grounded} of {attempted} (a model batch failed or was cut off)")
    past_limit = _n(getattr(report, "grounding_skipped_count", 0))
    if past_limit:
        parts.append(f"{_plural(past_limit, 'name', 'names')} past the grounding limit")
    no_text = _n(getattr(report, "business_text_unread", 0))
    if no_text:
        parts.append(f"business text not read for {_plural(no_text, 'name', 'names')}")
    if getattr(report, "run_not_saved", False):
        parts.append("the run was not saved")
    return parts


def _notes(report: Any) -> list[str]:
    """Counts that are no gap, so they never make a report of their own: each of these lines is a row."""
    unbulleted = _n(getattr(report, "tail_unbulleted_count", 0))
    if not unbulleted:
        return []
    lines = _plural(unbulleted, "sweep line", "sweep lines")
    return [f"{lines} outside the list format, each kept as a row"]


def report_degraded(
    run: str, user_id: UUID | None, report: Any, *, missing_list_saved: bool = True
) -> None:
    """One report for a run whose stored ``report`` (a Build Studio ``MultiNetRunReport``) has any gap, or
    whose list of companies with no company-list entry could not be saved; nothing for a clean run. The gaps
    are read INSIDE the guard, so a fault reading them costs the run nothing. Never raises."""
    try:
        if run not in RUNS:
            return
        gaps = build_studio_gaps(report)
        if not missing_list_saved:
            gaps.insert(0, "the list of companies with no entry was not saved")
        if not gaps:
            return
        ops_issue.report(
            "discovery_degraded",
            user_id=user_id,
            subject=run,
            message=" · ".join([*gaps, *_notes(report)]),
        )
    except Exception:  # noqa: BLE001  # quiet: the run's own stored report still shows every gap
        _log.debug("discovery issue report skipped (fail-open)", exc_info=True)


def report_failed(run: str, user_id: UUID | None, exc: BaseException) -> None:
    """One report for a run that FAILED on too many search pages (``DiscoveryDegraded``: its two counts only).
    Any other exception reports nothing. Never raises."""
    try:
        failed, attempted = getattr(exc, "failed", None), getattr(exc, "attempted", None)
        if run not in RUNS or failed is None or attempted is None:
            return
        ops_issue.report(
            "discovery_failed",
            user_id=user_id,
            subject=run,
            message=f"{_n(failed)} of {_n(attempted)} search pages failed after the retry",
        )
    except Exception:  # noqa: BLE001  # quiet: the job itself is still marked failed for the user
        _log.debug("discovery issue report skipped (fail-open)", exc_info=True)


__all__ = [
    "BUILD_STUDIO",
    "RUNS",
    "build_studio_gaps",
    "report_degraded",
    "report_failed",
]
