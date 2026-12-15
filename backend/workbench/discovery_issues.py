"""Degraded discovery runs for the steward's issue log (``db/ops_issue.py``, area ``discovery``), decided here.

A chain draft (``app/routers/workbench.py``) and a Build Studio discovery (``app/routers/build_studio.py``) already
name every recall-loss mode on their own run report (docs/DISCOVERY.md "The run report", docs/BUILD_STUDIO.md). When
the run's final state is stored, the caller hands that report here, and a run with any gap is ONE report: the user
who ran it (their id) and what kind of gap, with its counts. A clean run reports nothing.

PRIVACY (invariant 12; the workspace is one user's private tenant): the message is built from integers and fixed
words ONLY. Never a card or thesis name, a thesis id, a term, a seed, a company, a sweep line or a ticker; the
report's term lists are COUNTED, never read. The subject is one of the two fixed run names the registry declares.

What counts as a gap: search pages that still failed after the retry, terms that hit their cap, a tail-sweep that
was cut off, failed or did not run because another run held it (``skipped`` is a chosen or keyless state, never a
gap), sweep lines the parser could not read, a model batch that failed or was cut off (thesis-fit lines, the
organize call, grounding). Empty terms are an answer, not a gap. A run that FAILED on too many search pages
(``DiscoveryDegraded``) is its own kind, with its counts.

``ops_issue.report`` only enqueues and never raises; neither does anything here.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from db import ops_issue

_log = logging.getLogger("alphadeck.discovery")

CHAIN_DRAFT = "chain draft"
BUILD_STUDIO = "Build Studio discovery"
RUNS = frozenset({CHAIN_DRAFT, BUILD_STUDIO})

_SWEEP_GAPS = {
    "truncated": "tail sweep cut off",
    "failed": "tail sweep failed",
    "busy": "tail sweep did not run (another run held it)",
}


def _n(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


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


def chain_draft_gaps(report: Any) -> list[str]:
    """The gaps of a chain draft's ``DraftReportOut`` as count phrases (empty for a clean run)."""
    if report is None:
        return []
    cov = getattr(report, "coverage", None)
    parts = _pages(
        getattr(cov, "pages_ok", 0),
        getattr(cov, "pages_attempted", 0),
        getattr(cov, "failed_terms", None),
    )
    parts += _common(getattr(report, "capped_terms", None), getattr(report, "tail_sweep", None))
    needed, filled = _n(getattr(report, "narration_needed", 0)), _n(
        getattr(report, "narration_filled", 0)
    )
    if needed > filled:
        parts.append(f"thesis-fit lines {filled} of {needed} (a model batch failed or was cut off)")
    if getattr(report, "organize_truncated", False):
        parts.append("organize call cut off")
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
    attempted, grounded = _n(getattr(report, "grounding_attempted", 0)), _n(
        getattr(report, "grounded_count", 0)
    )
    if attempted > grounded:
        parts.append(f"grounding {grounded} of {attempted} (a model batch failed or was cut off)")
    return parts


def report_degraded(run: str, user_id: UUID | None, report: Any) -> None:
    """One report for a run whose stored ``report`` (a chain draft's ``DraftReportOut`` or a Build Studio
    ``MultiNetRunReport``, by ``run``) has any gap; nothing for a clean run. The gaps are read INSIDE the guard,
    so a fault reading them costs the run nothing. Never raises."""
    try:
        if run not in RUNS:
            return
        gaps = chain_draft_gaps(report) if run == CHAIN_DRAFT else build_studio_gaps(report)
        if not gaps:
            return
        ops_issue.report(
            "discovery_degraded", user_id=user_id, subject=run, message=" · ".join(gaps)
        )
    except Exception:  # noqa: BLE001 - a report never costs the run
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
    except Exception:  # noqa: BLE001
        _log.debug("discovery issue report skipped (fail-open)", exc_info=True)


__all__ = [
    "BUILD_STUDIO",
    "CHAIN_DRAFT",
    "RUNS",
    "build_studio_gaps",
    "chain_draft_gaps",
    "report_degraded",
    "report_failed",
]
