"""Stale companies: why a company's share count is old or missing, and the steward's decision on it.

A reason belongs to the company. The machine proposes ``deregistered`` or ``delisted`` from stored filings, never
stored (invariant 10). A standing row applies only while its count is still picked and no share-count version was
written after it, so a newer count ends it with no timer. ``withhold`` applies on a live view only (invariant 1).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID

import psycopg

from domain.market_time import market_today
from domain.platform_values import DerivedState
from domain.text_types import PROSE_MAX
from ingest.edgar.share_age import NO_CURRENT_SEC_COUNT, past_age_limit
from ingest.edgar.submissions import DEREGISTRATION_FORMS
from repositories import stale_company_repo as repo

PERMANENT_REASONS: tuple[str, ...] = ("deregistered", "delisted", "wound_down", "succeeded")
TEMPORARY_REASONS: tuple[str, ...] = ("late_filer", "rare_reporter")
REASONS: tuple[str, ...] = (*PERMANENT_REASONS, *TEMPORARY_REASONS)

DECIDING_ACTIONS: tuple[str, ...] = ("keep", "withhold", "successor")
ACTIONS: tuple[str, ...] = ("reason", *DECIDING_ACTIONS)
REOPEN = "reopen"

# The forms a proposal reads. A Form 25 can name one class only, such as warrants, so the steward reads the form
# before confirming.
DELISTING_FORMS: frozenset[str] = frozenset({"25", "25-NSE"})
ENDING_FORMS: frozenset[str] = frozenset(DEREGISTRATION_FORMS) | DELISTING_FORMS

# The audit's staleness check (``platform_values.audit``): a decision closes an open finding that names only it.
STALE_FINDING_CHECK = "stale-18m"
_FINDING_RE = re.compile(r"^Audit: \[key ([0-9a-f]+)\] (.*)$", re.DOTALL)


@dataclass(frozen=True)
class Proposal:
    """The machine's proposed reason and its evidence: the form, its filing date, accession and EDGAR index URL."""

    reason: str
    form: str
    filed: date
    accession: str
    url: str | None


def is_permanent(reason: str | None) -> bool:
    return reason in PERMANENT_REASONS


def applies(row: Mapping[str, Any], picked: Mapping[str, Any] | None) -> bool:
    """Whether a standing row still applies: the picked fact is the one it was made on (both None counts as the
    same), and no share-count version was written after the row. A later write ends the row for good, even once
    that count is undone."""
    if row["count_fact_id"] != (picked["id"] if picked is not None else None):
        return False
    written = row.get("last_count_write")
    return written is None or written <= row["recorded_at"]


def applying(
    standing: Mapping[str, Any] | None, picked: Mapping[str, Any] | None
) -> Mapping[str, Any] | None:
    """The standing row when it applies to ``picked``, else None."""
    return standing if standing is not None and applies(standing, picked) else None


def withholds(row: Mapping[str, Any] | None, picked: Mapping[str, Any] | None) -> bool:
    """Whether ``row`` withholds ``picked``: a ``withhold`` row that still applies to it, never with no count
    picked. The one withhold rule every reader asks."""
    return (
        row is not None
        and picked is not None
        and row["action"] == "withhold"
        and applying(row, picked) is not None
    )


def withhold_rows(
    conn: psycopg.Connection, security_ids: Iterable[UUID], *, live: bool = True
) -> dict[UUID, Mapping[str, Any]]:
    """``{security_id: standing row}`` for the companies whose standing row is a ``withhold``, in one query; the
    caller asks ``withholds(row, picked)``. ``live=False`` (a history view) returns ``{}`` with no query, so a
    decision made today never rewrites what a past view showed (invariant 1)."""
    ids = list(dict.fromkeys(security_ids))
    if not live or not ids:
        return {}
    return {sid: r for sid, r in repo.standing(conn, ids).items() if r["action"] == "withhold"}


def is_decided(row: Mapping[str, Any] | None) -> bool:
    """Whether ``row``, an applying standing row, is a decision that takes the company out of the queue."""
    return row is not None and row["action"] in DECIDING_ACTIONS


def propose(filings: list[Mapping[str, Any]], count_date: date | None) -> Proposal | None:
    """The proposed reason from a company's ending filings, newest first: ``deregistered`` from the first
    deregistration form, else ``delisted`` from the first Form 25. Only a filing on or after the count's date
    counts; with no count, any. None when there is none."""
    usable = [f for f in filings if count_date is None or f["filed"] >= count_date]
    for forms, reason in ((DEREGISTRATION_FORMS, "deregistered"), (DELISTING_FORMS, "delisted")):
        hit = next((f for f in usable if f["form"] in forms), None)
        if hit is not None:
            return Proposal(
                reason=reason,
                form=hit["form"],
                filed=hit["filed"],
                accession=hit["accession"],
                url=hit.get("source_ref"),
            )
    return None


def stale_only_key(note: str | None) -> str | None:
    """An audit finding's key when its note names ``stale-18m`` and no other check, else None. Only such a finding
    is closed by a stale-company decision."""
    m = _FINDING_RE.match(note or "")
    if m is None:
        return None
    checks = {part.split(":", 1)[0].strip() for part in m.group(2).split(" | ") if part.strip()}
    return m.group(1) if checks == {STALE_FINDING_CHECK} else None


def finding_close_note(action: str, reason: str, note: str, *, limit: int = PROSE_MAX) -> str:
    """The ``kept`` note a decision closes a stale-only finding with, bounded to ``limit`` characters."""
    text = f"Closed by a stale-company decision ({action}, {reason}): {note}"
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass(frozen=True)
class StaleCompany:
    """One company on the Stale companies tab. ``shares.value`` is the picked count, shown or withheld;
    ``age_days`` is None with no count; ``standing`` is the applying standing row or None."""

    security_id: UUID
    ticker: str | None
    name: str | None
    shares: DerivedState
    cash_burn: DerivedState
    age_days: int | None
    limit_days: int
    proposal: Proposal | None
    standing: Mapping[str, Any] | None
    history: list[dict]

    @property
    def kind(self) -> str:
        """``decided`` (a deciding action applies), ``to_decide`` (a permanent reason, or a proposal with no
        standing row) or ``no_reason``."""
        if is_decided(self.standing):
            return "decided"
        if self.standing is not None and is_permanent(self.standing["reason"]):
            return "to_decide"
        if self.standing is None and self.proposal is not None:
            return "to_decide"
        return "no_reason"


def stale_companies(
    conn: psycopg.Connection, *, asof: date | None = None, limit_days: int | None = None
) -> list[StaleCompany]:
    """Every company whose picked share count is past the age limit, or that has no picked count and is listed by
    ``no_current_count_companies``, in id order. A fixed number of queries whatever the count."""
    from domain.config import DEFAULT_EXTRACTOR_CONFIG
    from platform_values.state import read_states
    from repositories import platform_value_repo as pv_repo

    day = asof or market_today()
    limit = DEFAULT_EXTRACTOR_CONFIG.shares_max_age_days if limit_days is None else limit_days
    old = pv_repo.share_counts_dated_before(conn, day - timedelta(days=limit), asof=day)
    none = repo.no_current_count_companies(conn, NO_CURRENT_SEC_COUNT)
    ids = list(dict.fromkeys([*old, *none]))
    shares = read_states(conn, ids, "shares_outstanding", asof=day)
    kept: list[UUID] = []
    for sid in ids:
        picked = shares[sid].value
        if picked is None:
            if sid in none:
                kept.append(sid)
        elif past_age_limit(picked["valid_from"], day, limit):
            kept.append(sid)
    kept.sort()
    cash = read_states(conn, kept, "cash_burn", asof=day)
    rows = repo.standing(conn, kept)
    history = repo.history(conn, kept)
    filings = repo.ending_filings(conn, kept, ENDING_FORMS, today=day)
    names = pv_repo.companies(conn, kept)
    out: list[StaleCompany] = []
    for sid in kept:
        st = shares[sid]
        picked = st.value
        count_date = picked["valid_from"] if picked is not None else None
        master = names.get(sid) or {}
        out.append(
            StaleCompany(
                security_id=sid,
                ticker=master.get("ticker"),
                name=master.get("name"),
                shares=st,
                cash_burn=cash[sid],
                age_days=(day - count_date).days if count_date is not None else None,
                limit_days=limit,
                proposal=propose(filings.get(sid, []), count_date),
                standing=applying(rows.get(sid), picked),
                history=history.get(sid, []),
            )
        )
    return out


__all__ = [
    "ACTIONS",
    "DECIDING_ACTIONS",
    "DELISTING_FORMS",
    "ENDING_FORMS",
    "PERMANENT_REASONS",
    "Proposal",
    "REASONS",
    "REOPEN",
    "STALE_FINDING_CHECK",
    "StaleCompany",
    "TEMPORARY_REASONS",
    "applies",
    "applying",
    "finding_close_note",
    "is_decided",
    "is_permanent",
    "propose",
    "stale_companies",
    "stale_only_key",
    "withhold_rows",
    "withholds",
]
