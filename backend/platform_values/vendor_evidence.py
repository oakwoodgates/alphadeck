"""The vendor share evidence: a company's latest stored vendor reading beside its share count, for the steward.

Reads stored rows only: it never asks the vendor and never writes. The comparison rule is
``platform_values.vendor_check``'s; this module gathers its inputs in a fixed number of queries whatever the number
of companies. Steward evidence only, never a platform value or a call input. A filing-search hit says the number
appears in a document, never that it is a share count.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from fractions import Fraction
from typing import Any
from uuid import UUID

import psycopg

from domain.platform_values import DerivedState
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from domain.splits import ListedSplit, listed_from_row
from platform_values import state as value_state
from platform_values.vendor_check import (
    AGREES,
    DIFFERS,
    KIND_NOT_READ,
    NO_READING,
    NOT_COMPARABLE,
    VendorCheck,
    candidate_row,
    compare,
    compare_row,
)
from repositories import platform_value_repo, split_repo, vendor_share_repo

# the vendor as a person reads it (the stored key is ``vendor_share_repo.VENDOR_MASSIVE``)
VENDOR_NAMES = {vendor_share_repo.VENDOR_MASSIVE: "Massive.com"}


@dataclass(frozen=True)
class Comparison:
    """One comparison: ``check`` is ``vendor_check``'s answer, with the terms of its conversion when the two were
    compared."""

    check: VendorCheck

    @property
    def shares_per_ads(self) -> Fraction | None:
        """The ordinary shares per ADS the count was divided by; ``None`` when not compared or the divisor is 1, so
        a set value says the vendor's count is in ADS units."""
        d = self.check.ads_divisor
        return d if d is not None and d != 1 else None


@dataclass(frozen=True)
class Evidence:
    """One company's latest ``reading`` with its comparisons: ``shown`` against the count the meters show,
    ``candidate`` against the candidate awaiting the steward (``None`` = none with a count). ``filing_search`` is
    the stored search of the reading's own count, ``None`` when that count was never searched.
    """

    reading: Mapping[str, Any]
    shown: Comparison
    candidate: Comparison | None
    filing_search: Mapping[str, Any] | None = None

    @property
    def vendor_name(self) -> str:
        return VENDOR_NAMES.get(self.reading["vendor"], self.reading["vendor"])


def waiting_candidate(state: DerivedState) -> Mapping[str, Any] | None:
    """The share-count candidate that waits for the steward: awaiting with no value shown, or pending beside one."""
    return state.awaiting or state.pending


def evidence(
    state: DerivedState,
    splits: Sequence[ListedSplit],
    reading: Mapping[str, Any] | None,
    *,
    today: date,
    threshold_pct: float,
    searches: Sequence[Mapping[str, Any]] = (),
) -> Evidence | None:
    """One company's evidence, or ``None`` when no reading is stored. ``searches``: the company's stored filing
    searches. Pure."""
    if reading is None:
        return None
    shown = compare(state, splits, reading, today=today, threshold_pct=threshold_pct)
    cand = waiting_candidate(state)
    candidate: Comparison | None = None
    if cand is not None and cand.get("shares") is not None:
        candidate = Comparison(
            compare_row(
                candidate_row(cand), splits, reading, today=today, threshold_pct=threshold_pct
            )
        )
    return Evidence(
        reading, Comparison(shown), candidate, vendor_share_repo.search_of(reading, searches)
    )


@dataclass(frozen=True)
class FilingHit:
    """One document the vendor's number appears in. ``url`` is the document, the filing's index when the document
    is not named, ``None`` when the CIK is not numeric."""

    form: str | None
    filed: str | None
    accession: str
    url: str | None


def filing_hits(search: Mapping[str, Any]) -> list[FilingHit]:
    """The stored hits of one search, each with its link. A hit with no accession is skipped."""
    base = get_settings().sec_archives_base
    cik = str(search.get("cik") or "")
    out: list[FilingHit] = []
    for h in search.get("hits") or []:
        accession = str(h.get("accession") or "")
        if not accession:
            continue  # quiet: every stored hit has an accession, so this cannot happen
        url: str | None = None
        if cik.isdigit():
            folder = f"{base}/{int(cik)}/{accession.replace('-', '')}"
            url = (
                f"{folder}/{h['document']}"
                if h.get("document")
                else f"{folder}/{accession}-index.htm"
            )
        out.append(FilingHit(h.get("form"), h.get("filed"), accession, url))
    return out


def load(conn: psycopg.Connection, security_ids: Iterable[UUID]) -> tuple[
    dict[UUID, list[ListedSplit]],
    dict[UUID, dict[str, Any]],
    dict[UUID, list[dict[str, Any]]],
]:
    """``(listed splits, latest readings, stored filing searches)`` by company: three queries whatever the number
    of companies, none for an empty set."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}, {}, {}
    readings = vendor_share_repo.latest_readings(conn, ids)
    searches = vendor_share_repo.filing_searches(conn, ids)
    splits: dict[UUID, list[ListedSplit]] = {}
    for v in split_repo.latest_versions(conn, tenant_id=DATA_TENANT_ID, security_ids=ids):
        splits.setdefault(v.security_id, []).append(listed_from_row(v.model_dump()))
    return splits, readings, searches


# No company has this id. An empty page still makes the reads, so a route's statement count never varies.
_NOBODY = UUID(int=0)


def for_page(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    today: date,
    threshold_pct: float,
) -> dict[UUID, Evidence]:
    """``for_companies`` for a page whose share-count states are not in hand. The same number of statements for
    any page, an empty one included."""
    ids = list(dict.fromkeys(security_ids)) or [_NOBODY]
    states = value_state.read_states(conn, ids, "shares_outstanding", asof=today)
    return for_companies(conn, states, today=today, threshold_pct=threshold_pct)


def for_companies(
    conn: psycopg.Connection,
    states: Mapping[UUID, DerivedState],
    *,
    today: date,
    threshold_pct: float,
) -> dict[UUID, Evidence]:
    """The evidence of every company in ``states`` that has a stored reading; a company with none is absent."""
    splits, readings, searches = load(conn, states)
    out: dict[UUID, Evidence] = {}
    for sid, st in states.items():
        ev = evidence(
            st,
            splits.get(sid, []),
            readings.get(sid),
            today=today,
            threshold_pct=threshold_pct,
            searches=searches.get(sid, ()),
        )
        if ev is not None:
            out[sid] = ev
    return out


@dataclass(frozen=True)
class Disagreement:
    """One company whose count shown ``differs`` from its latest reading."""

    security_id: UUID
    ticker: str | None
    name: str | None
    evidence: Evidence


@dataclass
class Disagreements:
    """Every company with a share count shown, compared with its latest reading. ``rows``: those that differ,
    largest absolute gap first. The five counts add up to ``shown``; ``no_vendor_count`` is a reading with no
    vendor count, ``never_read`` no stored reading. ``oldest_read_on`` / ``newest_read_on`` are ``None`` when
    none was read."""

    threshold_pct: float
    shown: int = 0
    agrees: int = 0
    differs: int = 0
    not_comparable: int = 0
    no_vendor_count: int = 0
    never_read: int = 0
    oldest_read_on: date | None = None
    newest_read_on: date | None = None
    rows: list[Disagreement] = field(default_factory=list)


def disagreements(conn: psycopg.Connection, *, today: date, threshold_pct: float) -> Disagreements:
    """Compare every company whose share count the meters show on ``today`` with its latest stored reading, in a
    fixed number of queries. Nothing is cached or written, so a company leaves the list once its value changes.
    """
    stored = platform_value_repo.share_counts_dated_before(
        conn, today + timedelta(days=1), asof=today
    )
    states = {
        sid: st
        for sid, st in value_state.read_states(
            conn, stored, "shares_outstanding", asof=today
        ).items()
        if st.meter_value is not None
    }
    splits, readings, searches = load(conn, states)
    out = Disagreements(threshold_pct=threshold_pct, shown=len(states))
    by: Counter[str] = Counter()
    found: list[tuple[UUID, Evidence]] = []
    days = [r["read_on"] for sid, r in readings.items() if sid in states]
    for sid, st in states.items():
        reading = readings.get(sid)
        ev = evidence(
            st,
            splits.get(sid, []),
            reading,
            today=today,
            threshold_pct=threshold_pct,
            searches=searches.get(sid, ()),
        )
        if ev is None:
            by[KIND_NOT_READ] += 1
            continue
        by[ev.shown.check.outcome] += 1
        if ev.shown.check.outcome == DIFFERS:
            found.append((sid, ev))
    out.agrees, out.differs = by[AGREES], by[DIFFERS]
    out.not_comparable, out.no_vendor_count = by[NOT_COMPARABLE], by[NO_READING]
    out.never_read = by[KIND_NOT_READ]
    out.oldest_read_on, out.newest_read_on = (min(days), max(days)) if days else (None, None)
    names = platform_value_repo.companies(conn, [sid for sid, _ in found])
    out.rows = sorted(
        (
            Disagreement(
                sid, (names.get(sid) or {}).get("ticker"), (names.get(sid) or {}).get("name"), ev
            )
            for sid, ev in found
        ),
        key=lambda d: (
            -abs(d.evidence.shown.check.gap_pct or 0.0),
            (d.ticker or "").upper(),
            str(d.security_id),
        ),
    )
    return out
