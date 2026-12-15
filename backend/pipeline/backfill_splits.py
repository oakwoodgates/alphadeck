"""``pipeline.backfill_splits`` — split plan S1: fill the split list from Massive.com's split reference, every
split checked against the company's own SEC filing.

WHAT IT DOES, for the ACTIVE basket union (``pipeline/split_basis.py``'s ``_UNION`` — every resolved member of
every non-archived thesis):

1. **Massive.com** — one whole-market pull of the split reference since ``--since`` (default 2024-10-01, the
   stored two-year tape), paced on the shared free-tier budget (``ingest/polygon_splits.py``). The request
   carries a date only. Rows are matched to members by ticker or vendor price symbol.
2. **SEC** — for each matched split, the filings in ``[execution - 120 days, execution + 10 days]``:
   - 8-K filers: the ``fact_corporate_event`` rows the nightly already stores, with item 3.03, 5.03, 7.01
     or 8.01 (``SPLIT_8K_ITEMS`` — the charter-amendment items, and since 2026-10-23 the press-release items a
     split with no charter amendment is announced under);
   - 6-K / Reg A / any filer: the company's submissions index (through the EDGAR client's cache) for
     6-K, 1-A, 1-U and 8-K (with those items) filings in the window.
   Each is read ONCE as its full submission (``forms/<accession>/<accession>.txt`` — immutable, cached
   forever) through the existing EDGAR client — its rate limit (``SEC_RATE_PER_SEC``, well under SEC's 10/s),
   its declared User-Agent, its cache — and the pure extractor (``ingest/edgar/split_filing.py``) reads the
   ratio, the first session and the located passage, as ``screen_of`` says (a 6-K or a charter 8-K through the
   RESTATEMENT screen, a catch-all 8-K through the catch-all screen). The request carries a CIK and an
   accession only. Each is read KNOWING the company's splits already confirmed on the list (``known_for``): a
   ratio equal to one of them, stated as done, is that past split's whatever its age (GCTK, PBM, GPUS, TRT).
3. **Match** — ``domain.splits.decide``: confirmed (``auto:sec+polygon``) only when both sources agree
   exactly on the ratio and on the date; announced when that agreement points to a future session; every
   other case ``needs_review`` with both sources' evidence on the row. Never a guessed value. A split whose
   window holds no agreeing filing gets ONE more look (the TARGETED WIDE-FORM READER, ``WIDE_FORMS``): the
   company's periodic reports, ADR registrations, prospectuses and information statements filed
   ``[first session - 60, + 120]`` days — a periodic report from its primary document alone — each through the
   restatement screen; one that agrees exactly confirms it by the same rule, otherwise the note names them.
   A forward split under x1.5 that Massive.com alone lists, with no SEC filing in its window stating it or
   mentioning a split, is SET ASIDE as a distribution (D2, ``distribution_cap``: the settings
   ``split_distribution_*``) — after the wide forms had their look, which can still confirm it. So is one
   Massive.com labels a stock dividend whose filing mentions a split without a ratio (W6-2,
   ``distribution_label_overrides_abstain``). F10 (off: ``calloff_demote_forms``): a split a filing read for it
   calls off (``domain.split_calloffs.refuse_called_off``) is ``needs_review``, never announced or confirmed.
4. **Plan** against the stored list: a split not on it yet is APPENDED; one whose newest version the
   backfill wrote and whose content is unchanged is left alone (``unchanged``); one whose evidence changed
   gets a new backfill version; one whose newest version the OPERATOR wrote is never touched
   (``operator decision stands``). Stored splits this run did not produce stay exactly as they are.

SAFETY (the ``pipeline/repair_benchmark_bars.py`` conventions):

- **Dry-run is the DEFAULT**: a READ-ONLY connection, no lock, no DB row. It prints every split with both
  sources, the verdict, a passage snippet and what ``--apply`` would append. (It does fill the shared
  caches: immutable filing documents, today's Massive.com pages — so the ``--apply`` that follows reads the same
  inputs.)
- ``--apply`` holds the call-of-record lock (``pipeline/run_lock.py``; exit 75 when held), appends every
  planned version in ONE transaction, and verifies the TABLE grew by exactly the plan (``count(*)`` before
  and after) before it commits.
- **Idempotent**: a re-run on the same inputs plans 0 appends.
- **The off switch**: with no ``MASSIVE_API_KEY`` it fetches nothing and writes nothing.
- **The split-history marker**: an ``--apply`` from ``DEFAULT_SINCE`` (or earlier) records every member it
  covered in ``security_split_history`` (migration 0067), so the newcomer fill (``pipeline/split_history.py``,
  which runs this same backfill for a company that joins a basket) never re-fills them.

    python -m pipeline.backfill_splits                      # dry run (default)
    python -m pipeline.backfill_splits --apply              # append the planned versions
    python -m pipeline.backfill_splits --ticker BTOC --ticker SMX   # only these members
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from domain import trading_days
from domain.market_time import market_today, market_tz
from domain.settings import get_settings
from domain.split_calloffs import refuse_called_off
from domain.splits import (
    AUTO_VIA_LABELS,
    SOURCE_POLYGON,
    STATUS_CONFIRMED,
    STATUS_NEEDS_REVIEW,
    STATUS_REJECTED,
    STATUSES,
    AdrTerminationEvidence,
    CallOff,
    PolygonEvidence,
    SecEvidence,
    SplitDecision,
    TapeEvidence,
    adr_termination_reason,
    decide,
    price_factor,
    ratio_label,
    related,
    same_ratio,
    tape_can_tell,
)
from ingest import CacheMiss
from ingest.edgar import ads_ratio, split_calloff, split_filing, submission
from ingest.edgar.client import EdgarClient
from ingest.edgar.form8k import filing_index_url
from ingest.edgar.split_filing import (
    CallOffReading,
    FilingDocument,
    KnownSplit,
    SplitExtraction,
    extract_split,
    extract_split_screened,
    submission_documents,
)
from ingest.edgar.submissions import fetch_submissions, parse_item_codes
from ingest.polygon_splits import PolygonSplitsError, PolygonSplitSource, default_split_source
from pipeline.run_lock import EXIT_ALREADY_RUNNING, PassAlreadyRunning, acquire_pass_lock
from pipeline.split_basis import _UNION
from repositories import data_repair_repo, split_history_repo, split_repo
from repositories.split_repo import AUTHOR_BACKFILL, SplitVersion, content_of, decision_values

_log = logging.getLogger("alphadeck.backfill_splits")

DEFAULT_SINCE = date(2024, 10, 1)
WINDOW_BEFORE_DAYS = 120
WINDOW_AFTER_DAYS = 10
# the 8-K items a split is reported under: 3.03 (material modification to rights of security holders) and
# 5.03 (amendments to articles) — the charter amendment — and, since 2026-10-23, 8.01 (other events) and 7.01
# (Reg FD), where a company announces a split it files no charter amendment for: one paid as a stock dividend
# (SNEX's three 3-for-2s, two of them inside an earnings 8-K), a trust's share split (Grayscale's ETH / BTC /
# ZCSH), a board-set ratio (ENHA, OFAL) — the eight 8-Ks the operator's 2026-10-22 review found the list missing.
CHARTER_8K_ITEMS = frozenset({"3.03", "5.03"})
CATCH_ALL_8K_ITEMS = frozenset({"7.01", "8.01"})
SPLIT_8K_ITEMS = CHARTER_8K_ITEMS | CATCH_ALL_8K_ITEMS
_8K_FORMS = frozenset({"8-K", "8-K/A"})
_6K_FORMS = frozenset({"6-K", "6-K/A"})
SEC_FORMS = frozenset({*_6K_FORMS, "1-A", "1-A/A", "1-A POS", "1-U", *_8K_FORMS})
SEC_RATE_PER_SEC = 4.0

# THE TARGETED WIDE-FORM READER (2026-10-24). A split whose S1 window holds no agreeing filing (Massive.com only, or
# a filing that disagrees) gets ONE more look for its second source, in the company's periodic reports, ADR
# registrations, prospectuses and information statements filed ``[first session - 60, + 120]`` days: MEASURED on
# prod's list 2026-10-24, 7 operator-confirmed splits are stated ONLY there (LGHL x3 in F-6 POS / 424B3 filings,
# OPTH's 424B4, HTHIY's F-6, MVNC's DEF 14C, SDCO's 10-K) and DFNS's 10-Q states its 1-for-125 and first session.
# Only for such a split, never nightly for every company: MEASURED, reading these forms for every company would
# cost ~1.7 GB of documents a month; targeted, the whole list's 48 splits lacking agreement select 108 filings
# (``PRIMARY_ONLY_FORMS`` keeps the periodic reports' share small), and a few a month after.
# A wide form is a CONFIRMATION SEARCH: it settles the split when it agrees exactly (S1's rule, unchanged); when
# none does, the split's decision stays what its own window gave and the note names what the wide forms state.
# Every wide form is read through the restatement screen (``split_filing.extract_split_screened``).
WIDE_FORMS = frozenset(
    {
        "10-Q",
        "10-Q/A",
        "10-K",
        "10-K/A",
        "20-F",
        "20-F/A",
        "40-F",
        "40-F/A",
        "F-6",
        "F-6/A",
        "F-6 POS",
        "F-6EF",
        "424B3",
        "424B4",
        "DEF 14C",
        "PRE 14C",
    }
)
WIDE_WINDOW_BEFORE_DAYS = 60
WIDE_WINDOW_AFTER_DAYS = 120
# A periodic report is read from its PRIMARY document alone (the notes state a split; the rest of the submission
# is XBRL and exhibits): MEASURED 2026-10-24 on the 7 cached ones, the full submission is 5x to 65x the primary
# document (DGNX's 20-F: 224.6 MB vs 3.5 MB). Over the list's 48 splits lacking agreement the reader selects 108
# wide filings, 952 MB as full submissions — 864 MB of it the 53 periodic reports. The other wide forms (F-6 /
# F-6 POS, 424B3 / 424B4, DEF / PRE 14C) are small and may state the ratio in an exhibit, so they are read whole.
PRIMARY_ONLY_FORMS = frozenset(
    {"10-Q", "10-Q/A", "10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}
)


def distribution_cap() -> Decimal | None:
    """D2 (2026-11-25): the bound under which ``domain.splits.decide`` sets a forward split Massive.com alone lists
    aside as a distribution (the setting ``split_distribution_max_factor``), or ``None`` when
    ``split_distribution_auto_set_aside`` is off. Read once per run by its edges — this backfill, the newcomer fill
    (``pipeline/split_history.py``), the nightly detector — and passed down: the pure rule reads no settings.
    """
    s = get_settings()
    return (
        Decimal(str(s.split_distribution_max_factor))
        if s.split_distribution_auto_set_aside
        else None
    )


def distribution_label_overrides_abstain() -> bool:
    """W6-2 (decision W6-a): whether Massive.com's ``stock_dividend`` label settles a distribution whose filing
    mentions a split but states no ratio (the setting ``split_distribution_label_overrides_abstain``). Read beside
    ``distribution_cap`` by the same three edges and passed down with it."""
    return get_settings().split_distribution_label_overrides_abstain


def calloff_demote_forms() -> tuple[str, ...] | None:
    """F10 (shipped off): the forms whose call-off demotes a split (``domain.split_calloffs.refuse_called_off``: the
    same stated ratio, filed from its announcement to its first session; the forms are the warning's,
    ``split_calloff_forms``), or ``None`` while the switch ``split_calloff_demote`` is off. Read beside
    ``distribution_cap`` by the same three edges and passed down with it."""
    s = get_settings()
    return tuple(s.split_calloff_forms.split(",")) if s.split_calloff_demote else None


# How each filing is read (``screen_of``): the catch-all 8-K screen (8.01 / 7.01 only, 2026-10-23), the
# RESTATEMENT screen (6-Ks, charter 8-Ks, an 8-K whose items are not resolved, every wide form — 2026-10-24), or
# no screen (Reg A).
SCREEN_NONE = "none"
SCREEN_CATCH_ALL = "catch_all"
SCREEN_RESTATED = "restated"
SCREEN_WIDE = "wide"

APPEND = "append"
UNCHANGED = "unchanged"
OPERATOR_KEPT = "operator_kept"

EXIT_REFUSED = 2


@dataclass(frozen=True)
class Member:
    """One security of the active basket union, with the identity the two sources key on."""

    tenant_id: UUID
    security_id: UUID
    ticker: str | None
    price_symbol: str | None
    cik: str | None
    # the security's FORMER tickers (``security_ticker_history``, migration 0066): Massive.com lists a split under the
    # ticker the company traded as then (SDCO's 2025 split under HLLK, DFSC's under KWE)
    former_tickers: tuple[str, ...] = ()

    @property
    def symbols(self) -> frozenset[str]:
        """Every symbol a Massive.com row about this security can carry: its ticker, its vendor price symbol, and its
        own former tickers (per security, so a ticker another company once used never matches here).
        """
        return frozenset(
            s.upper() for s in (self.ticker, self.price_symbol, *self.former_tickers) if s
        )


# each member's former tickers, read in the SAME query that loads the members (never one query per company)
FORMER_TICKERS_SQL = (
    "COALESCE((SELECT array_agg(DISTINCT h.old_ticker ORDER BY h.old_ticker) "
    "FROM security_ticker_history h "
    "WHERE h.tenant_id = u.tenant_id AND h.security_id = u.security_id), '{}') AS former_tickers"
)


@dataclass(frozen=True)
class FilingRef:
    accession: str
    form: str
    filed: date
    items: tuple[str, ...] | None
    primary: str | None = (
        None  # the primary document's file name (a wide periodic report reads it alone)
    )


# THE KNOWN SPLITS (2026-11-25): a filing restating a split the list already CONFIRMED for the company is no news,
# however recent — GCTK's 8-K of 2026-10-22 restated its 1-for-15 of 08-31 beside its new 1-for-2 and abstained on
# the two; GPUS's of 2024-11-26 restated the 1-for-35 of the day before, and its abstain kept a distribution in
# review. So each filing is read knowing those splits (``split_filing.KnownSplit``; the rule is the extractor's).
@dataclass(frozen=True)
class ConfirmedSplit:
    """A split CONFIRMED on the list for one security (its newest version), with the SEC filing it rests on."""

    ratio_from: Decimal
    ratio_to: Decimal
    first_session: date
    sec_accession: str | None = None


def confirmed_of(versions: Iterable[SplitVersion]) -> tuple[ConfirmedSplit, ...]:
    """The CONFIRMED splits among a security's newest versions (announced, open, rejected or revoked ones are
    not known splits). Pure."""
    return tuple(
        ConfirmedSplit(v.ratio_from, v.ratio_to, v.effective_date, v.sec_accession)
        for v in versions
        if v.status == STATUS_CONFIRMED
    )


def confirmed_splits(conn: psycopg.Connection, m: Member) -> tuple[ConfirmedSplit, ...]:
    """The member's splits CONFIRMED on the list now (``confirmed_of`` over its newest versions). Reads only."""
    return confirmed_of(
        split_repo.latest_versions(conn, tenant_id=m.tenant_id, security_ids=[m.security_id])
    )


def known_for(ref: FilingRef, confirmed: Iterable[ConfirmedSplit]) -> tuple[KnownSplit, ...]:
    """The confirmed splits a filing may restate as PAST: in effect by its filing date (first session on or
    before it) — and never the split whose own SEC evidence this filing is (re-reading it changes nothing). Sorted,
    so one filing read with the same list is one reading (``_known_tag``). Pure."""
    out = {
        KnownSplit(c.ratio_from, c.ratio_to, c.first_session)
        for c in confirmed
        if c.first_session <= ref.filed and c.sec_accession != ref.accession
    }
    return tuple(
        sorted(out, key=lambda k: (k.first_session, Decimal(k.ratio_from), Decimal(k.ratio_to)))
    )


@dataclass
class PlannedSplit:
    """One split this run produced, the stored newest version it was compared to, and the outcome."""

    member: Member
    decision: SplitDecision
    stored: SplitVersion | None
    action: str
    changed: tuple[str, ...] = ()
    filings_read: int = 0
    filings_unread: int = 0
    wide_read: int = 0
    wide_unread: int = 0

    @property
    def values(self) -> dict[str, Any]:
        return decision_values(self.decision)


@dataclass
class BackfillResult:
    since: date
    asof: date
    members: int = 0
    polygon_rows: int = 0
    polygon_pages: int = 0
    polygon_skipped: int = 0
    polygon_unlabeled: int = (
        0  # W6-1: rows with no known Massive.com label (kept; 0 on the v3 fallback)
    )
    polygon_matched: int = 0
    planned: list[PlannedSplit] = field(default_factory=list)
    stored_not_seen: int = 0
    sec_live_fetches: int = 0
    submissions_failed: dict[str, str] = field(default_factory=dict)
    applied: bool = False
    appended: int = 0
    rows_before: int | None = None
    rows_after: int | None = None
    recorded_at: datetime | None = None

    def count(self, action: str) -> int:
        return sum(1 for p in self.planned if p.action == action)

    def by_status(self) -> dict[str, int]:
        out = {s: 0 for s in STATUSES}
        for p in self.planned:
            out[p.decision.status] += 1
        return out


# --- scope ---------------------------------------------------------------------------------------------------


def union_members(
    conn: psycopg.Connection, *, tickers: Iterable[str] | None = None
) -> list[Member]:
    """The active basket union (the split-basis monitor's own query), with each security's identity (its former
    tickers included). ``tickers`` matches any of a member's symbols (``Member.symbols``)."""
    with conn.cursor() as cur:
        cur.execute(
            f"WITH u AS ({_UNION}) "  # noqa: S608 — module literals
            f"SELECT u.tenant_id, u.security_id, sm.ticker, sm.price_symbol, sm.cik, {FORMER_TICKERS_SQL} "
            "FROM u JOIN security_master sm ON sm.id = u.security_id ORDER BY sm.ticker, u.security_id"
        )
        rows = cur.fetchall()
    want = {t.strip().upper() for t in tickers} if tickers else None
    out = []
    for r in rows:
        m = member_of(r)
        if want is not None and not (m.symbols & want):
            continue
        out.append(m)
    return out


def member_of(r: Any) -> Member:
    """A ``Member`` from a row carrying ``tenant_id, security_id, ticker, price_symbol, cik, former_tickers``."""
    return Member(
        tenant_id=r["tenant_id"],
        security_id=r["security_id"],
        ticker=r["ticker"],
        price_symbol=r["price_symbol"],
        cik=r["cik"],
        former_tickers=tuple(r.get("former_tickers") or ()),
    )


def match_polygon(
    rows: Iterable[PolygonEvidence], members: Iterable[Member]
) -> dict[Member, list[PolygonEvidence]]:
    """Massive.com rows per member, matched by the member's ticker, its vendor price symbol (GGRP prices as BTLN,
    and Massive.com lists the split under BTLN) or one of ITS OWN former tickers (SDCO, renamed from HLLK: Massive.com
    lists its 2025 split under HLLK) — ``Member.symbols``."""
    by_symbol: dict[str, list[Member]] = defaultdict(list)
    for m in members:
        for sym in m.symbols:
            by_symbol[sym].append(m)
    out: dict[Member, list[PolygonEvidence]] = defaultdict(list)
    for r in rows:
        for m in by_symbol.get(r.ticker.upper(), []):
            out[m].append(r)
    return dict(out)


# --- the SEC side --------------------------------------------------------------------------------------------


def _window(execution: date) -> tuple[date, date]:
    return execution - timedelta(days=WINDOW_BEFORE_DAYS), execution + timedelta(
        days=WINDOW_AFTER_DAYS
    )


def wide_window(execution: date) -> tuple[date, date]:
    """The targeted reader's filing-date window around a split's first session."""
    return execution - timedelta(days=WIDE_WINDOW_BEFORE_DAYS), execution + timedelta(
        days=WIDE_WINDOW_AFTER_DAYS
    )


def _wide_filings(submissions: dict[str, Any], lo: date, hi: date) -> list[FilingRef]:
    """The company's WIDE forms (``WIDE_FORMS``) filed in ``[lo, hi]``, from its submissions index."""
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    accns = recent.get("accessionNumber", [])
    dates = recent.get("filingDate", [])
    primaries = recent.get("primaryDocument", [])
    out = []
    for i, f in enumerate(forms):
        if f not in WIDE_FORMS:
            continue
        try:
            filed = date.fromisoformat(dates[i])
        except (IndexError, ValueError):
            continue
        if lo <= filed <= hi:
            primary = primaries[i] if i < len(primaries) and primaries[i] else None
            out.append(
                FilingRef(accession=accns[i], form=f, filed=filed, items=None, primary=primary)
            )
    return out


def _corporate_events(conn: psycopg.Connection, m: Member, lo: date, hi: date) -> list[FilingRef]:
    """The 8-Ks the nightly stored for this security in the window, newest version per accession, carrying a
    split item."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (accession) accession, form, items, filed FROM fact_corporate_event "
            "WHERE tenant_id = %s AND security_id = %s AND filed BETWEEN %s AND %s "
            "ORDER BY accession, recorded_at DESC, id DESC",
            (m.tenant_id, m.security_id, lo, hi),
        )
        rows = cur.fetchall()
    return [
        FilingRef(
            accession=r["accession"],
            form=r["form"],
            filed=r["filed"],
            items=tuple(r["items"]) if r["items"] is not None else None,
        )
        for r in rows
        if r["items"] and SPLIT_8K_ITEMS & set(r["items"])
    ]


def _submission_filings(submissions: dict[str, Any], lo: date, hi: date) -> list[FilingRef]:
    """The company's own filings in the window that can announce a split (``SEC_FORMS``; an 8-K only with a
    split item, or with its items not resolved yet)."""
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    accns = recent.get("accessionNumber", [])
    dates = recent.get("filingDate", [])
    items = recent.get("items", [])
    out = []
    for i, f in enumerate(forms):
        if f not in SEC_FORMS:
            continue
        try:
            filed = date.fromisoformat(dates[i])
        except (IndexError, ValueError):
            continue
        if not lo <= filed <= hi:
            continue
        codes = parse_item_codes(items[i] if i < len(items) else None)
        if f in _8K_FORMS and codes is not None and not (SPLIT_8K_ITEMS & set(codes)):
            continue
        out.append(
            FilingRef(
                accession=accns[i], form=f, filed=filed, items=tuple(codes) if codes else None
            )
        )
    return out


def _tolerable(e: Exception) -> bool:
    """One filing's (or one company's index) failure, skip-and-count: not cached under ``--no-live``, a fetch
    that still fails after the polite retries, an unreadable document. Anything else (a missing User-Agent, a
    DB error) is systemic and aborts."""
    if isinstance(e, (CacheMiss, ValueError, UnicodeDecodeError)):
        return True
    try:
        import httpx
    except ImportError:  # pragma: no cover
        return False
    return isinstance(e, httpx.HTTPError)


def _filing_url(cik: str, accession: str) -> str:
    nodash = accession.replace("-", "")
    return f"{get_settings().sec_archives_base}/{int(cik)}/{nodash}/{accession}.txt"


def _document_url(cik: str, accession: str, filename: str) -> str:
    nodash = accession.replace("-", "")
    return f"{get_settings().sec_archives_base}/{int(cik)}/{nodash}/{filename}"


# The reader's identity for the extraction MEMO (``read_filing(memo_dir=...)``): a hash of the source of every module
# a reading runs (``READER_MODULES``: the reader, the complete-submission splitter it parses with, the call-off reader
# it asks, and the session calendar it dates by),
# so any change to them re-reads every filing instead of serving a stale reading. ``READER_CONSTANTS_ONLY``: the one
# other first-party module the reader imports from, for a constant only (``domain.splits.PAST_RATIO_ONLY``, an abstain
# reason); ``tests/pipeline/test_backfill_splits.py`` holds the reader to the two lists.
READER_MODULES = (split_filing, submission, split_calloff, trading_days)
READER_CONSTANTS_ONLY = ("domain.splits",)


def reader_version(sources: Iterable[bytes]) -> str:
    """The memo key's version: the first 12 hex digits of the sha1 of the reader modules' bytes, concatenated."""
    return hashlib.sha1(b"".join(sources)).hexdigest()[:12]


EXTRACTOR_VERSION = reader_version(Path(m.__file__).read_bytes() for m in READER_MODULES)


def _dec(v: Any) -> Decimal | None:
    return None if v is None else Decimal(v)


def _text(v: Decimal | None) -> str | None:
    return None if v is None else str(v)


def _memo_load(path: Path) -> SplitExtraction | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    c = raw.get("calloff")
    return SplitExtraction(
        ratio_from=_dec(raw["ratio_from"]),
        ratio_to=_dec(raw["ratio_to"]),
        effective_date=date.fromisoformat(raw["effective_date"]) if raw["effective_date"] else None,
        date_kind=raw["date_kind"],
        passage=raw["passage"],
        document=raw["document"],
        abstain_reason=raw["abstain_reason"],
        date_note=raw["date_note"],
        mentions=tuple(raw["mentions"]),
        calloff=(
            None
            if c is None
            else CallOffReading(
                kind=c["kind"],
                ratio_from=_dec(c["ratio_from"]),
                ratio_to=_dec(c["ratio_to"]),
                passage=c["passage"],
                document=c["document"],
            )
        ),
    )


def _memo_save(path: Path, x: SplitExtraction) -> None:
    c = x.calloff
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "ratio_from": _text(x.ratio_from),
                    "ratio_to": _text(x.ratio_to),
                    "effective_date": x.effective_date.isoformat() if x.effective_date else None,
                    "date_kind": x.date_kind,
                    "passage": x.passage,
                    "document": x.document,
                    "abstain_reason": x.abstain_reason,
                    "date_note": x.date_note,
                    "mentions": list(x.mentions),
                    "calloff": (
                        None
                        if c is None
                        else {
                            "kind": c.kind,
                            "ratio_from": _text(c.ratio_from),
                            "ratio_to": _text(c.ratio_to),
                            "passage": c.passage,
                            "document": c.document,
                        }
                    ),
                }
            ),
            encoding="utf-8",
        )
        tmp.replace(path)
    except OSError:  # a memo that cannot be written only costs the next read its speed
        _log.warning("split extraction memo not written: %s", path)


def catch_all(ref: FilingRef) -> bool:
    """Is this an 8-K read only for its Item 8.01 / 7.01 — a catch-all filing (its RESOLVED items carry no
    3.03 / 5.03)? Its dates are then screened against its filing date (``extract_split(filed=...)``): MEASURED
    2026-10-23 on the basket, of the 852 such 8-Ks the wider item set reads, 47 mention a split ratio and four
    of those state a PAST split with its old date (AIRE, ASST, NAKA, CURLD — 123 to 266 days before the filing);
    AIRE's would have been listed as a new split."""
    return (
        ref.form in _8K_FORMS and bool(ref.items) and not (CHARTER_8K_ITEMS & set(ref.items or ()))
    )


def screen_of(ref: FilingRef) -> str:
    """How a filing is read (the ``SCREEN_*`` constants):

    - a WIDE form -> the restatement screen with the wide forms' own documents kept (``SCREEN_WIDE``);
    - a catch-all 8-K (``catch_all``) -> the catch-all screen, unchanged since 2026-10-23;
    - a 6-K, a charter 8-K (3.03 / 5.03) or an 8-K whose items are not resolved -> the RESTATEMENT screen
      (2026-10-24, ``split_filing.extract_split_screened``): it only ever REMOVES — a date more than 90 days
      before the filing, or a ratio the text dates there — and leaves a reading with a current date exactly as
      it was. MEASURED over all 1,139 cached basket 6-Ks: applying the catch-all screen to 6-Ks unchanged gave
      five a wrong date or ratio (CMND, CPOP, PBM, KXIN, RDY); this one changes none of the 39 splits
      auto-confirmed from a 6-K. It fixes WSHP's and LGHL's restated old splits, and MEDS's mistyped date;
    - a Reg A form -> no screen (as before)."""
    if ref.form in WIDE_FORMS:
        return SCREEN_WIDE
    if catch_all(ref):
        return SCREEN_CATCH_ALL
    if ref.form in _6K_FORMS or ref.form in _8K_FORMS:
        return SCREEN_RESTATED
    return SCREEN_NONE


def extract_for(
    documents: list[FilingDocument], ref: FilingRef, *, known: tuple[KnownSplit, ...] = ()
) -> SplitExtraction:
    """The extraction of one filing's documents, read as ``screen_of`` says, knowing the company's confirmed
    splits in effect by then (``known``, ``known_for``). Pure."""
    screen = screen_of(ref)
    if screen == SCREEN_CATCH_ALL:
        return extract_split(documents, filed=ref.filed, known=known)
    if screen in (SCREEN_RESTATED, SCREEN_WIDE):
        return extract_split_screened(
            documents, filed=ref.filed, wide=screen == SCREEN_WIDE, known=known
        )
    return extract_split(documents, known=known)


# the extraction memo's tag per screen (a catch-all reading is keyed apart: its items may resolve after a first
# read without them, and a 6-K read before the restatement screen is never served for one read with it)
_MEMO_TAG = {
    SCREEN_NONE: "",
    SCREEN_CATCH_ALL: ".catchall",
    SCREEN_RESTATED: ".restated",
    SCREEN_WIDE: ".wide",
}


def _known_tag(known: tuple[KnownSplit, ...]) -> str:
    """The memo / reader key's part for the known splits a filing is read with (``""`` with none: the key is
    then what it always was)."""
    if not known:
        return ""
    key = ";".join(
        f"{Decimal(k.ratio_from).normalize()}:{Decimal(k.ratio_to).normalize()}@{k.first_session.isoformat()}"
        for k in known
    )
    return ".known-" + hashlib.sha1(key.encode()).hexdigest()[:10]


def read_filing(
    client: EdgarClient,
    cik: str,
    ref: FilingRef,
    *,
    memo_dir: Path | None = None,
    known: tuple[KnownSplit, ...] = (),
) -> SecEvidence:
    """Fetch one filing's full submission through the EDGAR client and extract its split statement, read as
    ``screen_of`` says (``extract_for``).

    ``memo_dir`` (the nightly, S4): the extraction of an immutable filing by this exact extractor
    (``EXTRACTOR_VERSION``) is kept as a small JSON there and served instead of re-reading the document —
    MEASURED 2026-10-22: re-reading 953 cached filings took ~150 s of a pass. Each screen's reading is keyed
    apart (``_MEMO_TAG``), and a reading with known splits by them (``_known_tag``): a split confirmed later
    re-reads the filing."""
    tag = _MEMO_TAG[screen_of(ref)] + _known_tag(known)
    memo = memo_dir / f"{ref.accession}.{EXTRACTOR_VERSION}{tag}.json" if memo_dir else None
    x = _memo_load(memo) if memo is not None and memo.exists() else None
    if x is None:
        if ref.form in PRIMARY_ONLY_FORMS and ref.primary:
            # a wide periodic report: its primary document alone, typed as its form
            raw = client.get_text(
                _document_url(cik, ref.accession, ref.primary),
                f"forms/{ref.accession}/{ref.primary}",
            )
            docs = [FilingDocument(type=ref.form, filename=ref.primary, raw=raw)]
        else:
            raw = client.get_text(
                _filing_url(cik, ref.accession), f"forms/{ref.accession}/{ref.accession}.txt"
            )
            docs = submission_documents(raw)
        x = extract_for(docs, ref, known=known)
        if memo is not None:
            _memo_save(memo, x)
    return evidence_of(x, ref, url=filing_index_url(cik, ref.accession))


def evidence_of(x: SplitExtraction, ref: FilingRef, *, url: str) -> SecEvidence:
    """THE evidence one filing's reading gives the split list (``read_filing``; the tests' fixtures build theirs here
    too): what the extractor read, the call-off with it (``domain.splits.CallOff``)."""
    c = x.calloff
    return SecEvidence(
        accession=ref.accession,
        form=ref.form,
        filed=ref.filed,
        url=url,
        ratio_from=x.ratio_from,
        ratio_to=x.ratio_to,
        effective_date=x.effective_date,
        date_kind=x.date_kind,
        passage=x.passage,
        document=x.document,
        abstain_reason=x.abstain_reason,
        date_note=x.date_note,
        about_a_split=x.about_a_split,
        calloff=(
            None
            if c is None
            else CallOff(
                kind=c.kind,
                ratio_from=c.ratio_from,
                ratio_to=c.ratio_to,
                passage=c.passage,
                document=c.document,
            )
        ),
    )


class SecReader:
    """The SEC side of one run (the backfill, or one nightly pass — S4): each company's submissions index read
    once, each filing read once (``evidence`` = accession -> what the extractor read, ``None`` = unread; the
    accession carries ``_known_tag`` when the filing was read knowing confirmed splits), every read through the
    run's EDGAR client (its rate limit, User-Agent and cache). A failure that is one filing's or one index's own
    (``_tolerable``) is skipped and counted; anything else raises."""

    def __init__(self, edgar: EdgarClient, *, memo_dir: Path | None = None) -> None:
        self.edgar = edgar
        self.memo_dir = memo_dir
        self.submissions: dict[str, dict[str, Any] | None] = {}
        self.submissions_failed: dict[str, str] = {}
        self.evidence: dict[str, SecEvidence | None] = {}
        # the accessions THIS reader was asked for (``evidence`` may be a memo shared across companies)
        self.read_here: set[str] = set()
        # W4: each filing's ADR-termination reading (``adr_reading``), read once a run; ``None`` = unreadable
        self.adr: dict[str, AdrReading | None] = {}

    def index(self, m: Member) -> dict[str, Any] | None:
        """The company's submissions index (``None`` when it has no CIK or the read failed)."""
        if not m.cik:
            return None
        if m.cik not in self.submissions:
            try:
                self.submissions[m.cik] = fetch_submissions(self.edgar, m.cik)
            except Exception as e:
                if not _tolerable(e):
                    raise
                self.submissions[m.cik] = None
                self.submissions_failed[m.ticker or str(m.security_id)] = (
                    f"{type(e).__name__}: {e}"[:200]
                )
        return self.submissions[m.cik]

    def refs(self, conn: psycopg.Connection, m: Member, lo: date, hi: date) -> dict[str, FilingRef]:
        """The filings in ``[lo, hi]`` that can announce a split: the stored 8-Ks with a split item
        (``SPLIT_8K_ITEMS``), then the index's (``SEC_FORMS``)."""
        refs: dict[str, FilingRef] = {}
        if not m.cik:
            return refs
        for r in _corporate_events(conn, m, lo, hi):
            refs[r.accession] = r
        subs = self.index(m)
        if subs is not None:
            for r in _submission_filings(subs, lo, hi):
                refs.setdefault(r.accession, r)
        return refs

    def wide_refs(self, m: Member, lo: date, hi: date) -> dict[str, FilingRef]:
        """The company's WIDE forms filed in ``[lo, hi]`` (the targeted reader, ``WIDE_FORMS``), from its
        submissions index (``{}`` with no CIK or no readable index)."""
        subs = self.index(m) if m.cik else None
        if subs is None:
            return {}
        return {r.accession: r for r in _wide_filings(subs, lo, hi)}

    def read(
        self,
        m: Member,
        refs: dict[str, FilingRef],
        *,
        confirmed: tuple[ConfirmedSplit, ...] = (),
    ) -> tuple[list[SecEvidence], int]:
        """``(read, unread)`` over ``refs`` in accession order, each read knowing the member's ``confirmed``
        splits (``known_for``)."""
        read: list[SecEvidence] = []
        unread = 0
        for acc in sorted(refs):
            known = known_for(refs[acc], confirmed)
            key = acc + _known_tag(known)
            self.read_here.add(key)
            if key not in self.evidence:
                try:
                    self.evidence[key] = read_filing(
                        self.edgar,
                        m.cik,  # type: ignore[arg-type]
                        refs[acc],
                        memo_dir=self.memo_dir,
                        known=known,
                    )
                except Exception as e:
                    if not _tolerable(e):
                        raise
                    _log.warning("split filing: %s %s unread (%s)", m.ticker, acc, type(e).__name__)
                    self.evidence[key] = None
            ev = self.evidence[key]
            if ev is None:
                unread += 1
            else:
                read.append(ev)
        return read, unread

    def adr_readings(self, m: Member, refs: dict[str, FilingRef]) -> list[AdrReading]:
        """W4: each filing's ADR-termination reading (``adr_reading``) over ``refs``, the same documents
        ``read_filing`` reads through the same EDGAR client and cache keys. A filing that cannot be read is
        skipped (it reads no termination: the row then stays in review)."""
        out: list[AdrReading] = []
        for acc in sorted(refs):
            if acc not in self.adr:
                try:
                    self.adr[acc] = adr_reading(self.edgar, m.cik, refs[acc])  # type: ignore[arg-type]
                except Exception as e:
                    if not _tolerable(e):
                        raise
                    self.adr[acc] = None
            got = self.adr[acc]
            if got is not None:
                out.append(got)
        return out


@dataclass(frozen=True)
class AdrReading:
    """One filing's W4 reading for the split list's ADR-termination rule: its termination sentences and the ADS
    ratios it states (``ingest/edgar/ads_ratio``)."""

    terminations: tuple[AdrTerminationEvidence, ...]
    ratios: tuple[Fraction, ...]
    pairs: tuple[frozenset[int], ...]


def adr_reading(client: EdgarClient, cik: str, ref: FilingRef) -> AdrReading:
    """Fetch one filing as ``read_filing`` does (a wide periodic report's primary document, else the full
    submission) and read its ADR-termination sentences and stated ADS ratios. Reads only."""
    if ref.form in PRIMARY_ONLY_FORMS and ref.primary:
        raw = client.get_text(
            _document_url(cik, ref.accession, ref.primary),
            f"forms/{ref.accession}/{ref.primary}",
        )
        texts = [split_filing.document_text(raw)]
    else:
        raw = client.get_text(
            _filing_url(cik, ref.accession), f"forms/{ref.accession}/{ref.accession}.txt"
        )
        texts = [split_filing.document_text(d.raw) for d in submission_documents(raw)]
    terms: list[AdrTerminationEvidence] = []
    ratios: set[Fraction] = set()
    pairs: set[frozenset[int]] = set()
    for text in texts:
        for t in ads_ratio.read_terminations(text):
            terms.append(
                AdrTerminationEvidence(
                    accession=ref.accession,
                    form=ref.form,
                    filed=ref.filed,
                    effective_date=t.effective,
                    passage=t.sentence,
                )
            )
        exact, basis = ads_ratio.stated_magnitudes(text)
        ratios |= exact
        pairs |= basis
    return AdrReading(tuple(terms), tuple(sorted(ratios)), tuple(pairs))


# the tape around a candidate session: the farthest prior bar, as ``detect_splits.tape_at`` reads it
_TAPE_PRIOR_MAX_DAYS = 14


def tapes_at(
    conn: psycopg.Connection, *, tenant_id: UUID, security_id: UUID, session: date
) -> tuple[TapeEvidence | None, TapeEvidence | None]:
    """W4: the stored tape at ``session`` read two ways — (each bar as FIRST served, never a Massive.com fill: what
    ``detect_splits.tape_at`` reads; each bar as STORED now, its newest version: the scale the store serves). Each
    is ``None`` when the bar or the prior bar (within ``_TAPE_PRIOR_MAX_DAYS``) is missing or not positive. A READ.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT p.d, p.close, p.volume, p.recorded_at, EXISTS (SELECT 1 FROM price_bar_fill f "
            "WHERE f.tenant_id = p.tenant_id AND f.security_id = p.security_id AND f.d = p.d "
            "AND f.bar_recorded_at = p.recorded_at) AS filled FROM fact_price_eod p "
            "WHERE p.tenant_id = %s AND p.security_id = %s AND p.d BETWEEN %s AND %s "
            "ORDER BY p.d, p.recorded_at, p.id",
            (tenant_id, security_id, session - timedelta(days=_TAPE_PRIOR_MAX_DAYS), session),
        )
        rows = cur.fetchall()
    first: dict[date, dict[str, Any]] = {}
    newest: dict[date, dict[str, Any]] = {}
    for r in rows:
        if not r["filled"] and r["d"] not in first:
            first[r["d"]] = r
        newest[r["d"]] = r

    def tape(by_day: dict[date, dict[str, Any]]) -> TapeEvidence | None:
        bar = by_day.get(session)
        prior_days = [d for d in by_day if d < session]
        if bar is None or not prior_days:
            return None
        prior = by_day[max(prior_days)]
        if not bar["close"] or not prior["close"] or bar["close"] <= 0 or prior["close"] <= 0:
            return None
        return TapeEvidence(
            session=session,
            prior=prior["d"],
            prior_close=float(prior["close"]),
            close=float(bar["close"]),
            prior_volume=None if prior["volume"] is None else float(prior["volume"]),
            volume=None if bar["volume"] is None else float(bar["volume"]),
            prior_served_before=prior["recorded_at"].astimezone(market_tz()).date() < session,
        )

    return tape(first), tape(newest)


def with_adr_termination(
    conn: psycopg.Connection,
    reader: SecReader,
    m: Member,
    d: SplitDecision,
    poly: PolygonEvidence,
    sec: list[SecEvidence],
    refs: dict[str, FilingRef],
) -> SplitDecision:
    """W4 (S4): a needs-review Massive.com-only row set aside as an ADR termination when
    ``domain.splits.adr_termination_reason`` says so (``rejected``, the reason first on its note); any other
    decision comes back unchanged. The filings are read only for a factor the tape can tell (cheap check first).
    """
    if d.status != STATUS_NEEDS_REVIEW or d.value_source != SOURCE_POLYGON or not m.cik:
        return d
    k = price_factor(poly.split_from, poly.split_to)
    if not tape_can_tell(k):
        return d
    readings = reader.adr_readings(m, refs)
    terms = [t for r in readings for t in r.terminations]
    if not terms:
        return d
    first, stored = tapes_at(
        conn, tenant_id=m.tenant_id, security_id=m.security_id, session=poly.execution_date
    )
    why = adr_termination_reason(
        poly,
        sec,
        terms,
        [x for r in readings for x in r.ratios],
        [x for r in readings for x in r.pairs],
        first_served=first,
        stored=stored,
    )
    if why is None:
        return d
    return replace(d, status=STATUS_REJECTED, note=f"{why} {d.note}")


@dataclass(frozen=True)
class GroupDecision:
    """S1's verdict for one Massive.com date (``decide_polygon_group``): the decision, the filings read in the S1
    window (``read`` / ``unread`` — what the tape rule and the counts weigh) and, apart, the WIDE forms the
    targeted reader read (``wide_read`` / ``wide_unread``; empty unless the window held no agreement).
    """

    decision: SplitDecision
    read: list[SecEvidence]
    unread: int
    wide_read: list[SecEvidence] = field(default_factory=list)
    wide_unread: int = 0


def _wide_said(s: SecEvidence) -> str:
    what = (
        ratio_label(s.ratio_from, s.ratio_to)  # type: ignore[arg-type]
        if s.has_ratio
        else f"no ratio ({s.abstain_reason})"
    )
    when = (
        f"{'first session' if s.date_kind == 'trading' else 'effective'} {s.effective_date.isoformat()}"
        if s.effective_date
        else "no date"
    )
    return f"{s.form} {s.accession} (filed {s.filed.isoformat()}): {what}, {when}"


def _wide_note(read: list[SecEvidence], unread: int) -> str:
    """What the wide forms stated when none agreed — the located evidence for the operator, in the note only
    (the decision keeps its own window's evidence: a restated or undated wide reading is never attached).
    """
    if not read:
        return f" Wide forms: {unread} could not be read."
    talk = [s for s in read if s.about_a_split]
    parts = [f" Wide forms read: {len(read)}" + (f" ({unread} unread)" if unread else "")]
    if talk:
        shown = "; ".join(_wide_said(s) for s in talk[:3])
        more = f"; +{len(talk) - 3} more" if len(talk) > 3 else ""
        parts.append(f", none agrees — {shown}{more}.")
    else:
        parts.append(", none states a split.")
    return "".join(parts)


def with_wide(
    d: SplitDecision,
    poly: PolygonEvidence,
    read: list[SecEvidence],
    unread: int,
    wide_read: list[SecEvidence],
    wide_unread: int,
    *,
    asof: date,
) -> SplitDecision:
    """THE CONFIRMATION SEARCH (pure): a needs-review decision — or one set aside as a distribution (D2) —
    re-decided with the wide forms added — kept when a wide form now agrees exactly (confirmed / announced by S1's
    own ``decide``); otherwise the decision its own window gave, with the wide forms' readings named in the note.
    A set-aside whose wide forms state its ratio or a date that agrees (``domain.splits.related``) without
    agreeing exactly goes back to review instead: a filing states it, so it is not Massive.com's alone.
    """
    if d.status not in (STATUS_NEEDS_REVIEW, STATUS_REJECTED) or not (wide_read or wide_unread):
        return d
    settled = decide(poly, read + wide_read, asof=asof, unread=unread)
    if settled.status != STATUS_NEEDS_REVIEW:
        return settled
    if d.status == STATUS_REJECTED and any(related(s, poly) for s in wide_read):
        # the window's own verdict without the set-aside: needs review
        d = decide(poly, read, asof=asof, unread=unread)
    return replace(d, note=d.note + _wide_note(wide_read, wide_unread))


def decide_polygon_group(
    conn: psycopg.Connection,
    reader: SecReader,
    m: Member,
    group: list[PolygonEvidence],
    *,
    asof: date,
    distribution_max_factor: Decimal | None,
    label_overrides_abstain: bool,
    confirmed: tuple[ConfirmedSplit, ...] = (),
    demote_forms: tuple[str, ...] | None = None,
) -> GroupDecision:
    """S1's verdict for one member's Massive.com rows on one date: every SEC filing in the row's window read
    (knowing the member's ``confirmed`` splits: ``known_for``), ``domain.splits.decide`` (with D2's
    ``distribution_max_factor``, ``distribution_cap``, and W6-2's ``label_overrides_abstain``), and the notes for
    a missing index / CIK and for Massive.com listing different ratios on the date. When the window holds no
    agreeing filing, the TARGETED WIDE-FORM READER looks once more (``WIDE_FORMS`` filed in ``wide_window``): a
    wide form that agrees exactly settles it by the same rule; otherwise the decision stands and its note names
    what the wide forms said (``with_wide``). ``demote_forms`` (F10, ``calloff_demote_forms``; ``None`` = off): the
    verdict last goes through ``refuse_called_off`` over every filing read for it."""
    poly = group[0]
    lo, hi = _window(poly.execution_date)
    refs = reader.refs(conn, m, lo, hi)
    read, unread = reader.read(m, refs, confirmed=confirmed)
    d = decide(
        poly,
        read,
        asof=asof,
        unread=unread,
        distribution_max_factor=distribution_max_factor,
        label_overrides_abstain=label_overrides_abstain,
    )
    wide_read: list[SecEvidence] = []
    wide_unread = 0
    wide: dict[str, FilingRef] = {}
    if d.status in (STATUS_NEEDS_REVIEW, STATUS_REJECTED) and m.cik:
        wide = reader.wide_refs(m, *wide_window(poly.execution_date))
        if wide:
            wide_read, wide_unread = reader.read(m, wide, confirmed=confirmed)
            d = with_wide(d, poly, read, unread, wide_read, wide_unread, asof=asof)
    if (
        m.cik
        and reader.submissions.get(m.cik) is not None
        and unread == 0
        and wide_unread == 0
        and not (len(group) > 1 and _conflicting(group))
    ):
        # W4 (S4): every filing read, one Massive.com ratio — an ADR termination may set it aside
        d = with_adr_termination(conn, reader, m, d, poly, [*read, *wide_read], {**refs, **wide})
    if m.cik and reader.submissions.get(m.cik) is None:
        d = replace(d, note=d.note + " The company's SEC filing index could not be read.")
    if not m.cik:
        d = replace(d, note=d.note + " No CIK on the security master — no SEC side.")
    if len(group) > 1 and _conflicting(group):
        listed = "; ".join(f"{r.id}: {ratio_label(r.split_from, r.split_to)}" for r in group)
        d = replace(
            d,
            status=STATUS_NEEDS_REVIEW,
            confirmed_via=None,
            value_source=SOURCE_POLYGON,
            note=d.note
            + f" Massive.com lists {len(group)} different ratios on this date ({listed}).",
        )
    if demote_forms is not None:
        d = refuse_called_off(d, [*read, *wide_read], demote_forms)
    return GroupDecision(d, read, unread, wide_read, wide_unread)


# how far apart (calendar days) two listings of the same ratio on one security are still ONE split
MATCH_WINDOW_DAYS = 45


def match_stored(d: SplitDecision, stored: Iterable[SplitVersion]) -> SplitVersion | None:
    """The stored split (newest versions of ONE security) a decision is about, or ``None`` for a new split:
    the same key date; else the same Massive.com row; else the same exact ratio within ``MATCH_WINDOW_DAYS``
    (nearest first) — a split first listed under an SEC filing's date and later under Massive.com's, or one whose
    sources state dates a few sessions apart, stays ONE logical split; else the same SEC filing."""
    vs = list(stored)
    for v in vs:
        if v.key_date == d.key_date:
            return v
    if d.polygon is not None:
        for v in vs:
            if v.polygon_id and v.polygon_id == d.polygon.id:
                return v
    near = [
        v
        for v in vs
        if same_ratio(v.ratio_from, v.ratio_to, d.ratio_from, d.ratio_to)
        and abs((v.effective_date - d.effective_date).days) <= MATCH_WINDOW_DAYS
    ]
    if near:
        return min(
            near, key=lambda v: (abs((v.effective_date - d.effective_date).days), v.key_date)
        )
    if d.sec is not None:
        for v in vs:
            if v.sec_accession and v.sec_accession == d.sec.accession:
                return v
    return None


# --- the run -------------------------------------------------------------------------------------------------


def _group(rows: list[PolygonEvidence]) -> list[list[PolygonEvidence]]:
    by_day: dict[date, list[PolygonEvidence]] = defaultdict(list)
    for r in sorted(rows, key=lambda r: (r.execution_date, r.id)):
        by_day[r.execution_date].append(r)
    return [by_day[d] for d in sorted(by_day)]


def _conflicting(group: list[PolygonEvidence]) -> bool:
    first = group[0]
    return any(
        not same_ratio(r.split_from, r.split_to, first.split_from, first.split_to)
        for r in group[1:]
    )


def plan_members(
    conn: psycopg.Connection,
    reader: SecReader,
    matched: dict[Member, list[PolygonEvidence]],
    *,
    asof: date,
    distribution_max_factor: Decimal | None,
    label_overrides_abstain: bool,
    demote_forms: tuple[str, ...] | None = None,
) -> list[PlannedSplit]:
    """S1's decision for every Massive.com date of every member in ``matched`` (``decide_polygon_group``, each
    member's filings read knowing its splits confirmed on the list: ``confirmed_splits``; F10's ``demote_forms``
    passed to it), each a ``PlannedSplit`` still to be planned against the stored list (``plan_against_stored``).
    Reads only.
    """
    planned: list[PlannedSplit] = []
    for m in sorted(matched, key=lambda m: ((m.ticker or ""), str(m.security_id))):
        if m.cik:
            reader.index(m)
        confirmed = confirmed_splits(conn, m)
        for group in _group(matched[m]):
            g = decide_polygon_group(
                conn,
                reader,
                m,
                group,
                asof=asof,
                distribution_max_factor=distribution_max_factor,
                label_overrides_abstain=label_overrides_abstain,
                confirmed=confirmed,
                demote_forms=demote_forms,
            )
            planned.append(
                PlannedSplit(
                    member=m,
                    decision=g.decision,
                    stored=None,
                    action=APPEND,
                    filings_read=len(g.read),
                    filings_unread=g.unread,
                    wide_read=len(g.wide_read),
                    wide_unread=g.wide_unread,
                )
            )
    return planned


def plan_against_stored(
    planned: list[PlannedSplit], stored_by_sec: dict[UUID, list[SplitVersion]]
) -> set[tuple[UUID, date]]:
    """Each planned split against the stored list (the newest version of each split): a split not on it is
    APPENDED; one whose newest version the backfill wrote is UNCHANGED or re-versioned when its content
    changed; one the operator (or the nightly detector) wrote is kept. A split is found by ``match_stored`` —
    its key date, else the same Massive.com row / SEC filing / ratio within days — so a split the nightly detector
    (S4) listed first under the SEC filing's date is never listed a second time. Sets each plan's ``stored`` /
    ``action`` / ``changed`` in place; returns the stored ``(security, key date)`` pairs it matched. Pure.
    """
    seen: set[tuple[UUID, date]] = set()
    for p in planned:
        v = match_stored(p.decision, stored_by_sec.get(p.member.security_id, []))
        p.stored = v
        if v is not None:
            seen.add((v.security_id, v.key_date))
            p.decision = replace(p.decision, key_date=v.key_date)
        if v is None:
            p.action = APPEND
        elif v.author != AUTHOR_BACKFILL:
            p.action = OPERATOR_KEPT
        else:
            new = content_of(p.values)
            old = v.content()
            if new == old:
                p.action = UNCHANGED
            else:
                p.action = APPEND
                p.changed = tuple(
                    c
                    for c, a, b in zip(split_repo.CONTENT_COLUMNS, new, old, strict=True)
                    if a != b
                )
    return seen


def append_planned(
    conn: psycopg.Connection, todo: list[PlannedSplit], *, count_of: Any = None
) -> tuple[int, int, datetime | None]:
    """Append every planned version as the backfill's (``split_repo.append_version``) and verify the TABLE
    grew by exactly the plan — ``count_of(conn)`` before and after (default: the whole table). Raises (the
    caller rolls back) on a mismatch; the CALLER commits. ``(rows before, rows after, recorded_at)``.
    """
    count = count_of or split_repo.count_rows
    before = count(conn)
    stamp: datetime | None = None
    for p in todo:
        v = split_repo.append_version(
            conn,
            tenant_id=p.member.tenant_id,
            security_id=p.member.security_id,
            key_date=p.decision.key_date,
            values=p.values,
            action=split_repo.ACTION_BACKFILL,
            author=AUTHOR_BACKFILL,
        )
        stamp = v.recorded_at
    after = count(conn)
    if after - before != len(todo):
        raise RuntimeError(
            f"the split list grew by {after - before} rows, the plan was {len(todo)} — rolled back"
        )
    return before, after, stamp


def backfill_splits(
    conn: psycopg.Connection,
    *,
    polygon: PolygonSplitSource,
    edgar: EdgarClient,
    since: date = DEFAULT_SINCE,
    asof: date | None = None,
    apply: bool = False,
    allow_live: bool = True,
    tickers: Iterable[str] | None = None,
) -> BackfillResult:
    """Plan (and with ``apply`` append) the split list — the module docstring. With ``apply`` the caller
    holds the run lock; this function commits its one transaction (or rolls it back and raises) and, in it,
    records the split history of every member it covered as filled (``security_split_history``, source
    ``cli`` — a run from ``DEFAULT_SINCE`` or earlier only)."""
    asof = asof or market_today()
    result = BackfillResult(since=since, asof=asof)
    members = union_members(conn, tickers=tickers)
    result.members = len(members)
    pull = polygon.splits_since(since, allow_live=allow_live)
    result.polygon_rows, result.polygon_pages, result.polygon_skipped = (
        len(pull.rows),
        pull.pages,
        pull.skipped,
    )
    result.polygon_unlabeled = pull.unlabeled
    matched = match_polygon(pull.rows, members)
    result.polygon_matched = sum(len(v) for v in matched.values())

    fetches_before = edgar.live_fetches
    reader = SecReader(edgar)
    planned = plan_members(
        conn,
        reader,
        matched,
        asof=asof,
        distribution_max_factor=distribution_cap(),
        label_overrides_abstain=distribution_label_overrides_abstain(),
        demote_forms=calloff_demote_forms(),
    )
    result.submissions_failed = dict(reader.submissions_failed)
    result.sec_live_fetches = edgar.live_fetches - fetches_before

    stored_by_sec: dict[UUID, list[SplitVersion]] = defaultdict(list)
    for tenant in {m.tenant_id for m in members}:
        for v in split_repo.latest_versions(conn, tenant_id=tenant):
            stored_by_sec[v.security_id].append(v)
    member_ids = {m.security_id for m in members}
    seen = plan_against_stored(planned, stored_by_sec)
    stored = {(v.security_id, v.key_date): v for vs in stored_by_sec.values() for v in vs}
    result.stored_not_seen = sum(
        1 for k in stored if k not in seen and (tickers is None or k[0] in member_ids)
    )
    result.planned = planned

    if not apply:
        return result
    todo = [p for p in planned if p.action == APPEND]
    try:
        before, after, stamp = append_planned(conn, todo)
        if since <= DEFAULT_SINCE:
            # the split history of every member this run covered is filled (``pipeline/split_history.py``
            # never re-fills it); a run from a later ``--since`` is a partial history and marks nothing
            split_history_repo.mark_many(
                conn,
                ((m.tenant_id, m.security_id) for m in members),
                since=since,
                source=split_history_repo.SOURCE_CLI,
                polygon_splits=_count_by_member(planned),
                appended=_count_by_member(todo),
            )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    result.applied = True
    result.appended = len(todo)
    result.rows_before, result.rows_after = before, after
    result.recorded_at = stamp
    return result


def _count_by_member(planned: Iterable[PlannedSplit]) -> dict[UUID, int]:
    out: dict[UUID, int] = defaultdict(int)
    for p in planned:
        out[p.member.security_id] += 1
    return dict(out)


# --- the report ----------------------------------------------------------------------------------------------


def _snippet(s: str | None, n: int = 260) -> str:
    if not s:
        return "—"
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def report(result: BackfillResult, *, out: Any = None) -> None:
    w = (out or sys.stdout).write
    for p in sorted(
        result.planned,
        key=lambda p: (
            p.decision.status != STATUS_NEEDS_REVIEW,
            p.member.ticker or "",
            p.decision.key_date,
        ),
    ):
        d = p.decision
        confirmation = AUTO_VIA_LABELS.get(d.confirmed_via or "", d.confirmed_via)
        via = f" ({confirmation})" if confirmation else ""
        verb = {
            APPEND: "APPEND" + (f" (changed: {', '.join(p.changed)})" if p.changed else " (new)"),
            UNCHANGED: "unchanged — nothing to append",
            OPERATOR_KEPT: (
                f"{'operator decision' if p.stored and p.stored.author == split_repo.AUTHOR_OPERATOR else 'the nightly detector'}"
                f" stands ({p.stored.status if p.stored else '?'}) — untouched"
            ),
        }[p.action]
        w(
            f"  {p.member.ticker or p.member.security_id}  {ratio_label(d.ratio_from, d.ratio_to)}  first "
            f"session {d.effective_date.isoformat()}  {d.status.upper()}{via}  -> {verb}\n"
        )
        poly = d.polygon
        label = f" ({poly.adjustment_type})" if poly.adjustment_type else ""
        w(
            f"      Massive.com {poly.ticker} {poly.id[:14]}…: {poly.split_from} -> {poly.split_to} on "
            f"{poly.execution_date.isoformat()}{label}\n"
        )
        s = d.sec
        if s is not None:
            ratio = (
                f"{s.ratio_from} -> {s.ratio_to}"
                if s.has_ratio
                else f"ABSTAIN ({s.abstain_reason})"
            )
            when = (
                f"{s.date_kind} {s.effective_date.isoformat()}" if s.effective_date else "no date"
            )
            w(f"      SEC {s.form} {s.accession} filed {s.filed.isoformat()}: {ratio}, {when}\n")
            w(f"      passage: {_snippet(s.passage)}\n")
        else:
            w("      SEC: —\n")
        w(
            f"      filings read {p.filings_read}"
            + (f", unread {p.filings_unread}" if p.filings_unread else "")
            + f" · note: {_snippet(d.note, 400)}\n"
        )
    for who, err in result.submissions_failed.items():
        w(f"  {who}: SEC filing index unread — {err}\n")
    st = result.by_status()
    w(
        f"MASSIVE.COM: {result.polygon_rows} rows in {result.polygon_pages} page(s) since "
        f"{result.since.isoformat()} ({result.polygon_skipped} unreadable"
        + (f", {result.polygon_unlabeled} unlabeled" if result.polygon_unlabeled else "")
        + f") · {result.polygon_matched} on the "
        f"{result.members} union member(s) -> {len(result.planned)} split(s)\n"
    )
    w(
        "STATUS: "
        + " · ".join(f"{k} {v}" for k, v in st.items())
        + f" · SEC live fetches {result.sec_live_fetches}\n"
    )
    verb = "appended" if result.applied else "would append"
    n = result.appended if result.applied else result.count(APPEND)
    tail = ""
    if result.applied:
        tail = f" · table {result.rows_before} -> {result.rows_after} rows" + (
            f" · recorded_at {result.recorded_at.isoformat()}" if result.recorded_at else ""
        )
    w(
        f"SUMMARY: {verb} {n} · unchanged {result.count(UNCHANGED)} · operator decisions kept "
        f"{result.count(OPERATOR_KEPT)} · stored splits not seen this run {result.stored_not_seen}{tail}\n"
    )


# --- the CLI -------------------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    from db.session import connect

    p = argparse.ArgumentParser(
        description="Split plan S1: fill the split list from Massive.com's split reference, each split checked "
        "against its SEC filing (auto-confirmed only when both agree). Dry-run by default."
    )
    p.add_argument(
        "--since",
        type=date.fromisoformat,
        default=DEFAULT_SINCE,
        help=f"splits with an execution date on/after this day (default {DEFAULT_SINCE.isoformat()})",
    )
    p.add_argument(
        "--asof",
        type=date.fromisoformat,
        default=None,
        help="the market day 'announced' is judged against (default: today in market time)",
    )
    p.add_argument("--ticker", action="append", default=None, help="only this member (repeatable)")
    p.add_argument("--apply", action="store_true", help="append (default: dry run, read-only)")
    p.add_argument(
        "--no-live", action="store_true", help="read the caches only (no SEC / Massive.com request)"
    )
    args = p.parse_args(argv)

    polygon = default_split_source()
    if polygon is None:
        print("backfill_splits: OFF — no MASSIVE_API_KEY is set, so nothing was fetched or written")
        return
    if args.since > market_today():
        print(f"REFUSED: --since {args.since.isoformat()} is in the future (nothing was written)")
        raise SystemExit(EXIT_REFUSED)
    mode = "APPLY" if args.apply else "DRY-RUN (read-only connection; nothing written)"
    print(
        f"backfill_splits · {mode} · since {args.since.isoformat()} · "
        f"{'cache only' if args.no_live else 'live SEC + Massive.com'}"
    )
    try:
        lock = acquire_pass_lock(holder="backfill_splits") if args.apply else None
    except PassAlreadyRunning as exc:
        print(
            f"backfill_splits: ALREADY RUNNING — {exc}. Nothing was written (exit {EXIT_ALREADY_RUNNING})"
        )
        raise SystemExit(EXIT_ALREADY_RUNNING) from None
    try:
        conn = connect()
        try:
            conn.read_only = not args.apply  # a dry run PHYSICALLY cannot write
            edgar = EdgarClient(allow_live=not args.no_live, max_per_sec=SEC_RATE_PER_SEC)
            try:
                result = backfill_splits(
                    conn,
                    polygon=polygon,
                    edgar=edgar,
                    since=args.since,
                    asof=args.asof,
                    apply=args.apply,
                    allow_live=not args.no_live,
                    tickers=args.ticker,
                )
            except PolygonSplitsError as exc:
                print(f"ABORTED: {exc} — nothing was written")
                raise SystemExit(1) from None
            if args.apply:  # S7 — the data-repair journal: one row per --apply, under the lock
                data_repair_repo.journal(
                    conn,
                    tool="backfill_splits",
                    summary=f"appended {result.appended} split-list version(s) checked against SEC",
                    rows_changed=result.appended,
                    counts={"appended": result.appended},
                )
        finally:
            conn.close()
    finally:
        if lock is not None:
            lock.release()
    report(result)


if __name__ == "__main__":
    main()
