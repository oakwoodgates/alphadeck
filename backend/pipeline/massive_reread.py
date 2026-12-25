"""What re-reading the previous session's Massive.com file did this pass: the run record and one line.

The read is ``tape_crosscheck.fetch_reread``; the price legs apply it (``ingest_security.plan_reread`` and the
gap fill). This module only counts. Counts and fixed phrases: no company, no error text.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ingest.prices.gap_fill import (
    REREAD_FILLED,
    REREAD_NO_BAR,
    REREAD_SKIPPED,
    REREAD_SPLIT,
    REREAD_UNCHANGED,
    REREAD_UPDATED,
)
from pipeline.missing_closes import fmt_day
from pipeline.tape_crosscheck import (
    STATUS_NOT_RUN,
    STATUS_OFF,
    STATUS_ON,
    GroupedFetch,
    TapeCrossCheck,
)

KEY = "massive_reread"
# the outcomes, the one that wins first when two legs report one company
_OUTCOMES = (
    REREAD_UPDATED,
    REREAD_FILLED,
    REREAD_SPLIT,
    REREAD_NO_BAR,
    REREAD_UNCHANGED,
    REREAD_SKIPPED,
)
_HEAD = "Massive.com re-read \u00b7"


@dataclass
class RereadRun:
    """One pass's re-read. ``status`` is the read's; ``first_read`` = that session's file had never been read
    before; ``counts`` = companies per ``gap_fill.REREAD_*``; ``findings_changed`` / ``findings_closed`` = the
    cross-check's open disagreements it re-judged on a changed close, and those that closed."""

    status: str = STATUS_NOT_RUN
    session: date | None = None
    first_read: bool = False
    counts: dict[str, int] = field(default_factory=dict)
    findings_changed: int = 0
    findings_closed: int = 0

    def payload(self) -> dict:
        return {
            KEY: {
                "status": self.status,
                "session": self.session.isoformat() if self.session else None,
                "first_read": self.first_read,
                **{k: self.counts.get(k, 0) for k in _OUTCOMES},
                "findings_changed": self.findings_changed,
                "findings_closed": self.findings_closed,
            }
        }


def reread_run(
    fetch: GroupedFetch,
    results: Iterable[Any],
    bench_results: Iterable[Any],
    crosscheck: TapeCrossCheck,
) -> RereadRun:
    """Count the pass's outcomes, each company once whichever leg and thesis reported it."""
    best: dict[Any, str] = {}
    outcomes = [
        (x.security_id, getattr(x, "price_reread", None))
        for r in results
        for x in getattr(r, "ingested", ()) or ()
    ] + [(b.security_id, getattr(b, "reread", None)) for b in bench_results]
    for sid, got in outcomes:
        if got in _OUTCOMES and _OUTCOMES.index(got) < _OUTCOMES.index(
            best.get(sid, _OUTCOMES[-1])
        ):
            best[sid] = got
        elif got in _OUTCOMES:
            best.setdefault(sid, got)
    return RereadRun(
        status=fetch.status,
        session=fetch.session,
        first_read=fetch.day is not None and fetch.day.first_read,
        counts=dict(Counter(best.values())),
        findings_changed=crosscheck.reread_changed,
        findings_closed=crosscheck.reread_closed,
    )


def reread_line(block: object) -> str | None:
    """The one quiet line, from the run record's block; ``None`` when the read is off, did not run, or the
    record predates it. One builder for the cron log and Admin."""
    if not isinstance(block, Mapping):
        return None
    status = block.get("status")
    if status in (None, STATUS_OFF, STATUS_NOT_RUN):
        return None
    try:
        day = fmt_day(date.fromisoformat(str(block.get("session"))))
    except ValueError:  # quiet: the line then says "the previous session"
        day = "the previous session"
    if status != STATUS_ON:
        return (
            f"{_HEAD} the file for {day} could not be read again; no stored close was changed by it"
        )

    def n(key: str) -> int:
        v = block.get(key)
        return v if isinstance(v, int) else 0

    head = f"{_HEAD} the file for {day} was " + (
        "read for the first time (it was not read on its own night)"
        if block.get("first_read")
        else "read again"
    )
    parts = [
        f"{n(REREAD_UPDATED)} stored bar(s) updated",
        f"{n(REREAD_FILLED)} late close(s) filled",
    ]
    if k := n(REREAD_SPLIT):
        parts.append(f"{k} left alone (a split since, or a move no listed split explains)")
    if k := n(REREAD_NO_BAR):
        parts.append(f"{k} left alone (no usable bar in the file)")
    if k := n(REREAD_SKIPPED):
        parts.append(f"{k} skipped (the company's price step failed)")
    if k := n("findings_changed"):
        parts.append(
            f"{k} open disagreement(s) judged on a changed close, {n('findings_closed')} closed"
        )
    return f"{head}: " + ", ".join(parts)
