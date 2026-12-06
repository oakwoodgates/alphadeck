"""THE VENDOR SHARE EVIDENCE: a company's latest stored vendor reading beside its share count, for the steward.

The steward's screens read this; nothing else does. It reads stored rows only: it never asks the vendor and never
writes. The comparison is ``platform_values.vendor_check``'s (one rule); this module gathers its inputs in a FIXED
number of queries whatever the number of companies and shapes the answer.

- ``load``: the listed splits, the latest readings and the stored filing searches of a set of companies, one
  query each.
- ``for_companies`` / ``for_page``: the evidence of a set of companies whose states are in hand, or of a page whose
  states are read here (once).
- ``evidence``: one company's reading with its two comparisons, against the count SHOWN (``vendor_check.compare``)
  and against the candidate awaiting the steward when it has one with a count (``compare_row(candidate_row(...))``).
  No stored reading = ``None``: an object is never made up for a company that was never read. ``filing_search``
  is the stored search of that reading's own count in the company's SEC filings
  (``pipeline/vendor_share_filing_search.py``), ``None`` when that count was never searched; ``filing_hits`` shapes
  its hits with a link to each document. A hit says the number appears there, never that it is a share count.
- ``disagreements``: every company with a count shown, compared at request time (``read_states`` once, never a loop
  of ``read_state``). No cache, no flag row, no write: a company leaves the list the moment its value changes.

Steward evidence only (``docs/VENDOR_SHARE_CHECK.md``): never a platform value, never on a call card, a data flag,
replay or editions, never shown to a plain user.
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
    """One comparison: ``check`` is ``vendor_check``'s answer, with the terms of its conversion (``count``,
    ``ads_divisor``, ``split_factor``) when the two were compared. Nothing is computed a second time here.
    """

    check: VendorCheck

    @property
    def shares_per_ads(self) -> Fraction | None:
        """The ordinary shares per ADS the count was divided by; ``None`` when not compared or not an ADS (a
        divisor of 1), so a set value says the vendor's count is in ADS units."""
        d = self.check.ads_divisor
        return d if d is not None and d != 1 else None


@dataclass(frozen=True)
class Evidence:
    """One company's latest ``reading`` (a ``vendor_share_reading`` row) with its comparisons: ``shown`` against the
    count the meters show, ``candidate`` against the candidate awaiting the steward (``None`` = none with a count).
    ``filing_search``: the stored search of the reading's own count in the company's SEC filings (a
    ``vendor_share_filing_search`` row), ``None`` when that count was never searched.
    """

    reading: Mapping[str, Any]
    shown: Comparison
    candidate: Comparison | None
    filing_search: Mapping[str, Any] | None = None

    @property
    def vendor_name(self) -> str:
        return VENDOR_NAMES.get(self.reading["vendor"], self.reading["vendor"])


def waiting_candidate(state: DerivedState) -> Mapping[str, Any] | None:
    """The share-count candidate that waits for the steward: awaiting with no value shown, or pending beside one
    (``platform_values.state.awaiting``'s rule)."""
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
    """One company's evidence, or ``None`` when no reading is stored. ``searches`` = the company's stored filing
    searches; the one of the reading's own count rides the evidence (``vendor_share_repo.search_of``). PURE.
    """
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
    """One document the vendor's number appears in: the filing's ``form``, the day it was ``filed``, its
    ``accession`` and the ``url`` of the document itself (the filing's index when the document is not named;
    ``None`` when no link can be built)."""

    form: str | None
    filed: str | None
    accession: str
    url: str | None


def filing_hits(search: Mapping[str, Any]) -> list[FilingHit]:
    """The stored hits of one search, each with its link:
    ``<sec_archives_base>/<cik>/<accession, no dashes>/<document>``. PURE apart from the Settings base.
    """
    base = get_settings().sec_archives_base
    cik = str(search.get("cik") or "")
    out: list[FilingHit] = []
    for h in search.get("hits") or []:
        accession = str(h.get("accession") or "")
        if not accession:
            continue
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
    """``(listed splits, latest readings, stored filing searches)`` of the companies, each by company. THREE
    queries whatever the number of companies (none for an empty set). Read-only."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}, {}, {}
    readings = vendor_share_repo.latest_readings(conn, ids)
    searches = vendor_share_repo.filing_searches(conn, ids)
    splits: dict[UUID, list[ListedSplit]] = {}
    for v in split_repo.latest_versions(conn, tenant_id=DATA_TENANT_ID, security_ids=ids):
        splits.setdefault(v.security_id, []).append(listed_from_row(v.model_dump()))
    return splits, readings, searches


# No company has this id. A page with no company still makes the reads (for this id, finding nothing), so a
# route's statement count is the same for an empty page as for a full one.
_NOBODY = UUID(int=0)


def for_page(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    today: date,
    threshold_pct: float,
) -> dict[UUID, Evidence]:
    """The evidence of a page of companies whose share-count states are not in hand: their states (``read_states``,
    once) and then ``for_companies``. The same number of statements for any page, an empty one included.
    """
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
    """The evidence of every company in ``states`` that has a stored reading (a company with none is absent).
    Three queries (``load``)."""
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
    largest absolute gap first. The five counts add up to ``shown``: ``agrees`` / ``differs`` / ``not_comparable``
    the compared outcomes, ``no_vendor_count`` a reading in which the vendor does not list the symbol or states no
    count, ``never_read`` no stored reading. ``oldest_read_on`` / ``newest_read_on`` span the latest readings of
    those companies (``None`` = none was ever read)."""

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
    """Compare every company whose share count the meters show on ``today`` with its latest stored reading. A FIXED
    number of queries whatever the number of companies: the companies with a stored count (one), their states
    (``read_states``, once), the splits, readings and filing searches (``load``, three) and the tickers and names
    of those that differ (one). Read-only; nothing is cached or written."""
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
