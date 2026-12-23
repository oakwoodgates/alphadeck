"""The filing-gated freshness class: when a recurring pass must re-pull a company's companyfacts.

companyfacts is the largest document the cron reads and changes only when the company files XBRL
facts. A recurring client re-pulls it only when not cached, when the cached submissions
index lists an ``XBRL_FORMS`` filing accepted since the fetch (less ``ACCEPTANCE_GRACE_S``), or
after ``BACKSTOP_S``. A missing index or an undated row is due (invariant #9). The gate also
times a cached 404's retry. Pure.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ingest.edgar.acceptance import request_free_acceptance

_MEASURED_FORMS = (
    "10-Q",
    "10-K",
    "20-F",
    "6-K",
    "10-Q/A",
    "10-K/A",
    "8-K",
    "40-F",
    "20-F/A",
    "S-1",
    "10-KT",
    "S-1/A",
    "6-K/A",
    "40-F/A",
    "DEF 14A",
    "S-4",
    "POS AM",
    "S-4/A",
    "8-K/A",
    "10-QT",
    "PRE 14A",
    "S-8",
    "424B5",
    "424B2",
    "S-3",
    "424B7",
    "F-1",
    "S-3ASR",
    "F-3",
    "PRER14A",
    "PREC14A",
    "DEFC14A",
    "PREM14A",
    "S-1MEF",
    "POSASR",
    "F-10",
    "424I",
    "F-1/A",
    "DEF 14C",
    "S-3/A",
    "424B3",
    "DEFA14A",
    "SC TO-T",
    "F-10EF",
    "S-3MEF",
    "F-3/A",
    "F-3ASR",
    "SC14D1F",
    "SC14D1F/A",
    "2.01 SD",
    "10-KT/A",
)

# The forms whose acceptance makes a cached companyfacts DUE: every form seen on a cached
# companyfacts fact, plus an amendment of every base form in it (an amendment can carry restated
# facts). The whole set, not only the forms behind the fundamentals leg's concepts: a missing form
# is a silently stale quarter.
XBRL_FORMS: frozenset[str] = frozenset(_MEASURED_FORMS) | frozenset(
    f"{f}/A" for f in _MEASURED_FORMS if not f.endswith("/A")
)

# (c) THE WEEKLY BACKSTOP — 6.5 days, not 7: a pass takes up to an hour and reaches a company at a slightly
# different minute each night, so at exactly 7 days a name fetched by last Monday's pass could read a few
# seconds short of due at this Monday's and slip to Tuesday. 6.5 days makes "the same weekday next week" the
# due pass however the order shifts, and no weekday pass sees it due early.
BACKSTOP_S = 6.5 * 24 * 3600

# (b)'s slack: a qualifying filing accepted up to this long BEFORE the cached companyfacts was fetched still
# makes it due. It absorbs SEC's XBRL processing delay (a fetch that landed after the acceptance but before
# the facts were processed must not be trusted to hold them) and any clock skew between SEC's acceptance
# stamp and this host's file mtime.
ACCEPTANCE_GRACE_S = 24 * 3600


@dataclass(frozen=True)
class GateDecision:
    """Whether a cached companyfacts (or its negative-cache marker) is DUE for a re-pull, and why — the
    reason is for a log line and a test, never a value anything computes on."""

    due: bool
    reason: str


def _row_instant(accepted: str | None, filing_date: str | None) -> datetime | None:
    """The instant a submissions row became public, with no request
    (``acceptance.request_free_acceptance``: the earlier of the listed acceptance and the end of the
    filing date in ET); ``None`` when neither is readable.
    """
    return request_free_acceptance(accepted, filing_date)


def companyfacts_due(
    *,
    fetched_at: float,
    now: float,
    submissions: Mapping[str, Any] | None,
) -> GateDecision:
    """The gate. ``fetched_at`` is the cached companyfacts (or 404 marker) file's mtime in epoch
    seconds; ``submissions`` the cached submissions JSON, or ``None`` when missing or unreadable.

    Order: the backstop, then no index, then any qualifying filing accepted after
    ``fetched_at - ACCEPTANCE_GRACE_S``. Only the ``recent`` window is read: it reaches further back
    than ``BACKSTOP_S``."""
    if now - fetched_at >= BACKSTOP_S:
        return GateDecision(True, "weekly backstop")
    if submissions is None:
        return GateDecision(True, "no cached filing index to vouch for it")
    recent = (submissions.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    accns = recent.get("accessionNumber") or []
    accepts = recent.get("acceptanceDateTime") or []
    dates = recent.get("filingDate") or []
    since = fetched_at - ACCEPTANCE_GRACE_S
    for i, form in enumerate(forms):
        if form not in XBRL_FORMS:
            continue  # quiet: this form carries no XBRL facts
        at = _row_instant(
            accepts[i] if i < len(accepts) else None, dates[i] if i < len(dates) else None
        )
        accession = accns[i] if i < len(accns) else "?"
        if at is None:
            return GateDecision(True, f"{form} {accession} has no readable date")
        if at.timestamp() > since:
            return GateDecision(True, f"new {form} {accession} accepted {at.isoformat()}")
    return GateDecision(False, "no new XBRL-bearing filing since the last fetch")


__all__ = [
    "XBRL_FORMS",
    "BACKSTOP_S",
    "ACCEPTANCE_GRACE_S",
    "GateDecision",
    "companyfacts_due",
]
