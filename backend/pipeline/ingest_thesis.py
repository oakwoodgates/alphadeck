"""Per-thesis ingest of the facts the detectors read, for each resolved basket member: Form 4, 8-K
items, 13D/G, price EOD, and a fund shares sample for an ETF member.

Incremental: a re-run of a current name appends zero rows. Each leg runs in its own try; a failure
is captured on the name's result. Writes run under the company write lock. ``recorded_at`` is never
backdated. Targets the resolved ``security_id``, never a fuzzy resolve.

    python -m pipeline.ingest_thesis --thesis <uuid> [--no-live]
"""

from __future__ import annotations

import argparse
import logging
import xml.etree.ElementTree as ET
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from time import perf_counter
from typing import TYPE_CHECKING
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

from db.session import connect, name_session
from db.write_lock import CompanyLockBusy, acquire_company_lock
from domain.onboarding import OnboardingWindow
from domain.scopes import DATA_TENANT_ID
from domain.security import Security
from domain.settings import get_settings
from domain.thesis import BasketMember
from ingest.edgar.acceptance import AcceptanceTally, resolve_filing_acceptance
from ingest.edgar.client import EdgarClient
from ingest.edgar.filing_index import FilingIndexResult, ingest_filing_index
from ingest.edgar.form4 import existing_accessions, ingest_form4, other_issuer_cik
from ingest.edgar.form4a import (
    filed_dates,
    form4_leg_filings,
    ingest_amendments,
    report_undated,
)
from ingest.edgar.form8k import ingest_form8k
from ingest.edgar.schedule13 import ingest_schedule13
from ingest.edgar.submissions import (
    DelistingFiling,
    Deregistration,
    FormerName,
    NameChangeFiling,
    delisting_filings,
    deregistration,
    edgar_tickers,
    entity_name,
    fetch_submissions,
    filed_on_or_after,
    form4_doc_url,
    form8k_filings,
    former_names,
    index_filings,
    name_change_filings,
    schedule13_filings,
)
from ingest.edgar.succession import (
    FilingRef,
    SuccessionContext,
    succession_context,
    succession_filings,
)
from ingest.funds.ingest_security import (
    fund_shares_applies,
    ingest_fund_shares_for_security,
    latest_shares_date,
)
from ingest.funds.source import FundSharesSource
from ingest.prices.eod_loader import latest_bar_date
from ingest.prices.gap_fill import GapSource
from ingest.prices.ingest_security import BarsResult, ingest_bars_for_security, reread_skipped
from ingest.prices.refused_close import RefusedRange, report_ranges, report_refused
from ingest.prices.session_plan import SessionOutcome, report_held
from ingest.prices.source import PriceSource, VendorAnswer, YahooPriceSource
from ingest.prices.split_normalize import (
    DIVIDE_BACK_REASONS,
    REASON_HOLE_AS_SERVED,
    UNREAD_FIRST_PULL,
    UNREAD_NO_NEIGHBOR,
    UNREAD_UNPROVEN,
)
from pipeline.fetch_ahead import FetchAhead, Handoff, fetch_workers, thread_completed
from pipeline.pass_timings import timed

if TYPE_CHECKING:  # the nightly passes one in (S4); the unit itself never builds or imports it
    from pipeline.detect_splits import SplitDetector
from domain.scopes import WORKSPACE_ANY
from repositories import thesis_repo
from securities import cik_lineage, master, sec_tickers
from securities.cik_lineage import cik10
from skips.kinds import (
    FILING_LIST_UNREAD,
    FORM4_OTHER_ISSUER,
    FORM4_UNPARSEABLE,
    FUND_SHARES_BACKUP,
    PRICE_FILL_UNREAD,
    PRICE_PROTECTED_SCALE,
    PRICE_SCALE_UNREAD,
)
from skips.tally import Skip, SkipReporter, SkipTally, dedup_skips

_log = logging.getLogger(__name__)


@dataclass
class NameResult:
    """The per-name outcome — what was appended, what was tolerated-and-skipped, and the captured error
    if a leg failed (fail-visible)."""

    ticker: str | None
    security_id: UUID
    form4_appended: int
    price_bars_appended: int
    error: str | None = None
    form4_skipped: int = 0  # filings skipped per-filing (pre-XML era / unfetchable), never appended
    # P1 — TRANSACTIONS the sanity bound refused (`ingest.edgar.form4.implausible_txn_date`) and this pass
    # NEWLY HELD (`insider_txn_hold`, migration 0082): a filer serialized a date that CANNOT be true (a
    # leading-zero year like `0023-03-23`, or a year after the accession's own filing year). A DIFFERENT thing
    # from `form4_skipped`: that is a whole filing we could not read, this is one bad row inside a filing that
    # was read fine. Never clamped, never stored as a fact, never silently absorbed — each one already PRINTED
    # in full at the row level, once; this tally exists only so the cron's per-thesis summary can name the
    # aggregate, and it prints ONLY when nonzero (honest loudness). A row held on an earlier pass counts 0
    # here (its filing is not re-read); the standing inventory is the nightly's `insider_holds` block.
    # The count ACCOMPANIES the loud report; it must never replace it (the skip-counter lesson).
    form4_txn_rejected: int = 0
    # overlap bars re-stored because the source RESTATED them (a split re-base; source-strategy A) —
    # the exceptional path, reported loudly only when nonzero
    price_bars_reversioned: int = 0
    # Fresh bars NOT stored because their session had not settled (today's in-progress bar on a pass
    # before `Settings.price_settle_time`); the next settled pass appends them. Summed into ONE quiet count
    # line per run, never one line per name.
    price_bars_withheld: int = 0
    # Fresh bars NOT stored because they are dated a day with no session (a weekend or an NYSE full-day
    # closure, where the vendor carries flat OTC bars). Never stored by any pass. ONE quiet count line
    # per run (`print_closed_day_line`), never one line per name.
    price_bars_closed_day: int = 0
    # Q11 / T5 — older restated bars NOT stored because they REVERT to a value the store held before (a
    # vendor flipping a history between split bases) and only one pull has said so; stored once a pull on a
    # later market date agrees. Never silent: ONE quiet line per held name (`print_held_lines`) + the run
    # artifact's per-thesis `price_bars_held`.
    price_bars_held: int = 0
    # Fresh bars READ onto the split list's scale this pass, per reason (``BarsResult.split_normalized``:
    # vendor_raw / vendor_doubled / mis_factored / first_night) and the splits applied to the stored history
    # for the first time. Most write nothing (the vendor's unadjusted series absorbed); never silent: one quiet
    # pass-summary line (`print_split_lines`) + the run artifact's per-thesis `price_bars_split_normalized`.
    price_bars_split_normalized: dict[str, int] = field(default_factory=dict)
    price_split_first_night: tuple[str, ...] = ()
    # RULE ZERO (``ingest.prices.split_guard``): a guarded split the vendor re-based itself tonight, the splits
    # whose pre-split writes were REFUSED (nothing before the split written; "<split>: <reason>"), and the stamp,
    # bar count and provenance file of the pre-split bars a split moved (``BarsResult.split_*``)
    price_split_vendor_rebased: tuple[str, ...] = ()
    price_split_refused: tuple[str, ...] = ()
    price_split_stamp: str | None = None
    price_split_stamped: int = 0
    price_split_provenance: str | None = None
    # W6-3b — sessions the vendor served no close for, FILLED from Massive.com's raw bar this pass
    # (``BarsResult.filled_dates``; part of ``price_bars_appended`` / ``price_bars_reversioned``), the newest split in
    # force they follow, a range read deferred past the night's cap, and a failed Massive.com read. One quiet
    # pass line (``print_fill_line``) + the run artifact's per-thesis ``price_bars_filled``.
    price_bars_filled: tuple[date, ...] = ()
    price_fill_split: str | None = None
    price_fill_deferred: bool = False
    price_fill_error: str | None = None
    # what the previous session's re-read did to its bar (``BarsResult.reread``), counted for the pass
    # (``massive_reread``)
    price_reread: str | None = None
    # the price leg's wall time (None = it did not run) and the stored bar versions it read back
    # (``BarsResult.version_rows``), added up for the pass (``pipeline/price_session.py``)
    price_seconds: float | None = None
    price_version_rows: int = 0
    # whose bar tonight's session has, and how the sources compared (``BarsResult.session``)
    price_session: SessionOutcome | None = None
    # what the price vendor itself answered, before any fill (``BarsResult.answer``), for the tape cross-check;
    # None = the leg did not run or failed. Never stored, never on the run artifact
    price_answer: VendorAnswer | None = None
    # the fund-shares leg (ETF net flow): a non-ETF member always contributes 0; a restated
    # same-day count is a new VERSION (reversioned) — loud only when nonzero
    fund_shares_appended: int = 0
    fund_shares_reversioned: int = 0
    # the 8-K corporate-event leg: new filings stored on the item-code tape; a
    # reversion = a stored filing whose items RESOLVED (or surface changed) — loud only when nonzero
    form8k_appended: int = 0
    form8k_reversioned: int = 0
    # the 13D/G activist-stake leg: new ownership schedules stored on the tape; a
    # reversion = a stored filing whose filer identity RESOLVED (or surface changed); an
    # identity_skipped = a filing whose filer read failed THIS run, kept with NULL filer (never a
    # dropped row, #9); an outbound_skipped = a 13D the company filed about another one. All loud
    # only when nonzero
    sched13_appended: int = 0
    sched13_reversioned: int = 0
    sched13_identity_skipped: int = 0
    sched13_outbound_skipped: int = 0
    # THE TAPE EDGE (G5a): the latest stored EOD bar date for this security AFTER this pass, or None when
    # it has no bars at all. A FACT, never a judgment — whether that edge is too old is decided by
    # `pipeline.daily` against the run's `asof` (`pipeline/tape_health.py`), because a tape that silently
    # ENDED (a vendor symbol drift after a rename, a delisting) appends zero bars with NO error, which is
    # byte-identical to a market holiday. Nothing read it before this field existed, so a dead tape was
    # invisible and every price-driven detector for that name went quietly dark.
    tape_edge: date | None = None
    # THE FUND-SHARES EDGE: the price tape's twin for the OTHER per-name feed: the latest stored
    # shares-outstanding sample date for this ETF sleeve AFTER this pass, or None when it has none. Same
    # silent-end class: the sampler is a fallback chain whose legs miss independently, and a source page
    # whose STATED as-of date freezes re-reports the same count, which the incremental compare correctly
    # skips — so the leg reports success while the series stands still. A FACT, judged in `pipeline.daily`.
    fund_shares_edge: date | None = None
    # ...and whether the leg APPLIES to this member at all (an ETF sleeve with a ticker —
    # `ingest.funds.ingest_security.fund_shares_applies`, the leg's own gate). Load-bearing and NOT
    # derivable from the edge: an equity has no samples and must never be judged, while an ETF with no
    # samples has a sampler that has never worked and must be. Nor derivable from the leg's result — an
    # unsamplable fund RAISES, and that is precisely the name to report.
    fund_shares_tracked: bool = False
    # The stop-classification facts: what tells a stopped price tape apart (closed, renamed, or a
    # feed gap). Facts only; ``pipeline/tape_health.classify_stop`` judges. Read from the cached
    # submissions.
    # - `delisting_filings`: every SEC delisting form the company filed, newest first. All of them:
    #   which one explains a stop depends on the tape's last bar.
    # - `edgar_tickers`: EDGAR's current symbol list; `()` = EDGAR lists none, None = not read.
    # - `price_symbol`: the master's vendor-symbol override, so the rename guard sees the priced
    #   symbol.
    delisting_filings: tuple[DelistingFiling, ...] = ()
    edgar_tickers: tuple[str, ...] | None = None
    price_symbol: str | None = None
    # Two more rename-guard inputs:
    # - `sec_map_tickers`: the CIK's tickers in SEC's cached ticker map (a disk read, never a
    #   fetch); `()` = the map lists none, None = not read. The second source when EDGAR's own
    #   list is empty.
    # - `price_symbol_basis`: who set `price_symbol`; `system:rename-pin` means the master ticker is
    #   SEC's new one, which the price leg does not read.
    sec_map_tickers: tuple[str, ...] | None = None
    price_symbol_basis: str | None = None
    # The same failures as ``error``, kept structured: one ``(leg, message)`` pair per leg that
    # raised (``master`` for an id missing from the tenant master). Read by
    # ``pipeline/name_errors.py``.
    leg_errors: tuple[tuple[str, str], ...] = ()
    # The vendor answered 404 Not Found for the symbol. A fact only: whether it is expected is
    # decided by ``pipeline/price_feed.excuse_expected_misses``. Any other price failure leaves this
    # False.
    price_not_found: bool = False
    # Rename evidence from the cached submissions: EDGAR's entity name, its former names, and the
    # 8-Ks with item 5.03. Display evidence for ``pipeline/rename_probe.py``, never a call input.
    edgar_name: str | None = None
    former_names: tuple[FormerName, ...] = ()
    name_change_filings: tuple[NameChangeFiling, ...] = ()
    # Deregistration evidence (``submissions.deregistration``): the newest Form 15 and the 8-K
    # events before it. A fact for the tape monitor; None = no Form 15, or not read.
    deregistration: Deregistration | None = None
    # Succession evidence: the company's own succession 8-K reports, newest first
    # (``succession_filings``), the predecessor-link detector's trigger; ``()`` = none, or not read.
    succession_filings: tuple[FilingRef, ...] = ()
    # What the same submissions say around the newest succession report (``succession_context``);
    # the predecessor-link detector's quiet / wrong-direction evidence. ``None`` = none, or not
    # read.
    succession_context: SuccessionContext | None = None
    # Every filing a leg skipped this pass (``skips.tally``), returned to the edge: the cron diffs them
    # against the last pass and prints only the new.
    ingest_skips: tuple[Skip, ...] = ()
    # The per-company write lock (``db/write_lock.py``). ``lock_waited_s``: the wait for another
    # writer's hold. ``lock_busy``: still held after the bounded wait, so this unit did not run its
    # legs. Not an error (the holder writes the same facts); monitor facts are still read and the
    # name still reported.
    lock_waited_s: float = 0.0
    lock_busy: str | None = None
    # Coverage-floor facts (``pipeline/edgar_coverage.py``). ``edgar_cik``: the CIK the EDGAR legs
    # ran against, None when none ran (keeps the name out of the floor's denominator).
    # ``edgar_completed``: EDGAR fetches that completed while this name's legs ran; 0 on a cache
    # hit.
    edgar_cik: str | None = None
    edgar_completed: int = 0
    # Staged cold ingest (``pipeline/onboarding.py``). ``filed_since``: the per-filing legs read
    # only filings on/after this date and the 4/A leg was skipped. ``onboarding``: the job's state
    # for the name. Both None for every other name. Not an error: the name is listed as onboarding,
    # never dropped.
    filed_since: date | None = None
    onboarding: str | None = None
    # The pass had already reached ``Settings.onboard_nightly_max_names``, so this name was not
    # ingested tonight. Still listed; left out of the feed-recency judgment (no price leg ran).
    onboarding_deferred: bool = False
    # New Form 4 / 4/A filings whose listed SEC acceptance time was set aside, replaced by the
    # filing's header or bounded to the end of the filing date (``ingest.edgar.acceptance``). One
    # quiet line; 0 when the Form 4 leg failed.
    acceptance_header: int = 0
    acceptance_bounded: int = 0
    # The filing index (``_filing_index_leg``), display only. A passenger: its failure is recorded
    # in ``filing_index_error``, never on ``error`` / ``leg_errors``, so it can never cost a name
    # its ingest. ``filing_index_skips`` = ``(accession or "row N", reason)``;
    # ``filing_index_accepted_set_aside`` = appended rows whose listed acceptance time was not
    # trusted (stored NULL).
    filing_index_appended: int = 0
    filing_index_skipped: int = 0
    filing_index_skips: tuple[tuple[str, str], ...] = ()
    filing_index_accepted_set_aside: int = 0
    filing_index_error: str | None = None
    # True = a copy of an earlier thesis's clean walk of the same company this pass
    # (``pipeline/walk_memo.py``): state facts carried, event counts zero, so nothing is counted
    # twice.
    reused: bool = False


def _tolerable_filing_error(e: Exception) -> bool:
    """Is ``e`` ONE filing's fetch/parse failure (skip-and-count) rather than the whole leg's?

    Tolerated: an unparseable document (``ET.ParseError``, ``ValueError``) and a fetch that still
    fails after the polite retries (``httpx.HTTPError``). Anything else is systemic and aborts the
    leg."""
    if isinstance(e, (ET.ParseError, ValueError)):
        return True
    try:
        import httpx  # lazy, mirroring the clients — the package imports without it
    except ImportError:  # pragma: no cover  # quiet: without httpx none of its errors can be raised
        return False
    return isinstance(e, httpx.HTTPError)


def _is_not_found(e: Exception) -> bool:
    """Did the price vendor answer 404 Not Found (no listing under that symbol)? The one price
    failure the nightly may excuse; anything else stays an error."""
    try:
        import httpx  # lazy, mirroring the clients — the package imports without it
    except ImportError:  # pragma: no cover  # quiet: without httpx none of its errors can be raised
        return False
    return isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 404


# each leg's wall time on a metered pass (`pipeline/pass_timings.py`); a no-op anywhere else
@timed("form4")
def _form4_leg(
    conn: psycopg.Connection,
    client: EdgarClient,
    sec: Security,
    *,
    tenant_id: UUID,
    skips: SkipReporter,
    filed_since: date | None = None,
    acceptance: AcceptanceTally | None = None,
) -> tuple[int, int, int]:
    """Ingest the Form 4 accessions not yet stored for this security. Returns ``(appended, skipped,
    txn_rejected)``; each filing not stored goes to ``skips``. Needs the issuer CIK.

    ``filed_since`` reads only Form 4s filed on/after it and skips the 4/A leg. A tolerable
    per-filing failure is skipped, counted and retried next run. ``txn_rejected`` counts rows
    newly held by the date sanity bound."""
    filers = _filers(conn, sec)
    if not filers:
        return 0, 0, 0
    seen = existing_accessions(conn, sec.id, tenant_id=tenant_id)
    own = frozenset(c for c in (cik10(x) for x in filers) if c)
    appended = 0
    skipped = 0
    txn_rejected = 0
    # every CIK of the security's lineage, the current one first; one ``seen`` set across them, so a
    # filing both CIKs list is stored once (the first walk's)
    for filer in filers:
        a, s_, r = _form4_filer(
            conn,
            client,
            sec,
            filer,
            own=own,
            seen=seen,
            skips=skips,
            tenant_id=tenant_id,
            filed_since=filed_since,
            acceptance=acceptance,
        )
        appended += a
        skipped += s_
        txn_rejected += r
    return appended, skipped, txn_rejected


def _filers(conn: psycopg.Connection, sec: Security) -> tuple[str, ...]:
    """The CIKs whose filings are this security's history (``securities/cik_lineage.py``): its
    current CIK first, then each confirmed predecessor. ``()`` for a name with no CIK. Every filing
    leg reads it, so they cannot disagree.
    """
    if not sec.cik:
        return ()
    preds = cik_lineage.predecessor_ciks(conn, [sec.id]).get(sec.id, ())
    return cik_lineage.lineage(sec.cik, preds)


def _form4_filer(
    conn: psycopg.Connection,
    client: EdgarClient,
    sec: Security,
    filer: str,
    *,
    own: frozenset[str],
    seen: set[str],
    skips: SkipReporter,
    tenant_id: UUID,
    filed_since: date | None,
    acceptance: AcceptanceTally | None,
) -> tuple[int, int, int]:
    """The Form 4 leg (``_form4_leg``) over ONE filer CIK's submissions: ``(appended, skipped, txn_rejected)``.
    A filing about an issuer in ``own`` (the lineage) is this security's; any other issuer's is
    skipped. ``seen`` grows with every filing read, so a second filer's copy is not stored twice."""
    appended = 0
    skipped = 0
    txn_rejected = 0
    subs = fetch_submissions(client, filer)
    # THE ONE RULE for which documents this leg reads (``form4_leg_filings`` — the fetch-ahead plans its
    # pre-fetch with the very same call): every Form 4 + every 4/A, or for a name still onboarding
    # only the Form 4s filed since ``filed_since`` and no 4/A
    originals, amendments = form4_leg_filings(subs, filed_since=filed_since)
    filed_by = filed_dates(originals, skips)  # accession -> filing date (evidence on a held row)
    for f in originals:
        if f["accession"] in seen:
            continue  # quiet: this filing's transactions are already stored or read
        url = form4_doc_url(filer, f["accession"], f["primary_doc"])
        doc = f["primary_doc"].rsplit("/", 1)[-1]
        try:
            xml = client.get_text(url, f"forms/{f['accession']}/{doc}")
            # a filing about ANOTHER issuer (the member is its reporting owner) is never stored;
            # it is recorded as a skip, so a known one is counted rather than re-printed nightly
            other = other_issuer_cik(xml, filer)
            member = filer
            if other is not None and cik10(other) in own:
                # a filing about another CIK of this security's LINEAGE is its own history
                member, other = other, None
            if other is not None:
                why = f"Form 4 about issuer CIK {other}, not this security (reporting owner)"
                skips.skip(
                    FORM4_OTHER_ISSUER,
                    f["accession"],
                    why,
                    form=f.get("form") or "4",
                    filed=f.get("filed"),
                    other_cik=cik10(other),
                )
                continue
            # the SEC acceptance (the public instant on history views) — the ownership XML has none, so it
            # comes from the enumeration, checked against the filing date (``ingest.edgar.acceptance``)
            resolved = resolve_filing_acceptance(client, filer, f)
            undated: list[int] = []
            one = ingest_form4(
                conn,
                sec.id,
                xml,
                f["accession"],
                tenant_id=tenant_id,
                accepted=resolved.at,
                member_cik=member,
                filed=filed_by.get(f["accession"]),
                dropped=undated,
            )
            seen.add(f["accession"])
            if acceptance is not None:
                acceptance.add(resolved)  # counted once the filing parsed and stored
            report_undated(
                skips,
                len(undated),
                f["accession"],
                form=f.get("form") or "4",
                filed=f.get("filed"),
            )
            appended += one.appended
            txn_rejected += one.rejected
        except Exception as e:
            # A tolerated error can only fire BEFORE this filing's first row: parse_form4 fully parses
            # the doc before ingest_form4 appends anything (append failures are DB errors → re-raised),
            # so a skipped filing never leaves partial rows behind.
            if not _tolerable_filing_error(e):
                raise
            skipped += 1
            skips.skip(
                FORM4_UNPARSEABLE,
                f["accession"],
                e,
                form=f.get("form") or "4",
                filed=f.get("filed"),
            )
    if not amendments:
        # no 4/A to read: none filed (``ingest_amendments`` would return at once), or the windowed
        # (onboarding) read, which stores no 4/A — its original may not be stored yet (``form4_leg_filings``)
        return appended, skipped, txn_rejected
    # the Form 4/A leg (``ingest.edgar.form4a``): AFTER tonight's originals, from the SAME cached
    # submissions document; stored as filed + linked, never written into fact_insider_txn
    amend = ingest_amendments(
        conn,
        client,
        sec.id,
        filer,
        sec.ticker,
        subs,
        tenant_id=tenant_id,
        skips=skips,
        tolerable=_tolerable_filing_error,
        acceptance=acceptance,
    )
    skipped += len(amend.skipped)
    if amend.stored:
        # a resolvable 4/A is applied by the system as it is stored; an ambiguous one (or an
        # unresolved row match) is not
        applied = sum(1 for a in amend.stored if a.link is not None and a.link.auto_resolved)
        tail = f", {applied} applied by the system" if applied else ""
        tail += f", {amend.pending} for the operator (Admin)" if amend.pending else ""
        print(f"  {sec.ticker or sec.id}: +{len(amend.stored)} form 4/A stored + linked{tail}")
    return appended, skipped, txn_rejected


@timed("form8k")
def _form8k_leg(
    conn: psycopg.Connection, client: EdgarClient, sec: Security, *, tenant_id: UUID
) -> tuple[int, int]:
    """Ingest the security's 8-K item-code tape from its submissions JSON. Returns
    ``(appended, reversioned)``. Needs the issuer CIK. Reads the same cached submissions document as
    the Form 4 leg; append-if-changed inside ``ingest_form8k``."""
    appended = 0
    reversioned = 0
    # every CIK of the lineage, the current one first (``_filers``); the surface compare dedups an
    # accession two filers list, and each filing's source link names its own filer's CIK
    for filer in _filers(conn, sec):
        filings = form8k_filings(fetch_submissions(client, filer))
        # a set-aside listed acceptance is checked against the filing's CACHED header (never
        # fetched)
        res = ingest_form8k(
            conn,
            sec.id,
            filer,
            filings,
            tenant_id=tenant_id,
            cache_dir=getattr(client, "cache_dir", None),
        )
        appended += res.appended
        reversioned += res.reversioned
    return appended, reversioned


@timed("schedule13")
def _schedule13_leg(
    conn: psycopg.Connection,
    client: EdgarClient,
    sec: Security,
    *,
    tenant_id: UUID,
    skips: SkipReporter,
    filed_since: date | None = None,
) -> tuple[int, int, int, int]:
    """Ingest the security's 13D/G tape from its own (subject-indexed) submissions JSON. Returns
    ``(appended, reversioned, identity_skipped, outbound_skipped)``. Needs the issuer CIK.
    ``filed_since`` reads only schedules filed on/after it (a name still onboarding). The outbound and identity-failed filings
    are reported to ``skips``."""
    appended = 0
    reversioned = 0
    identity_skipped = 0
    outbound_skipped = 0
    # every CIK of the lineage, the current one first (``_filers``); each filer is the subject its
    # own schedules are indexed under, so a predecessor's inbound stakes are read as its own
    filers = _filers(conn, sec)
    for filer in filers:
        filings = filed_on_or_after(
            schedule13_filings(fetch_submissions(client, filer)), filed_since
        )
        res = ingest_schedule13(
            conn,
            sec.id,
            filer,
            filings,
            client,
            tenant_id=tenant_id,
            skips=skips,
            cache_dir=getattr(client, "cache_dir", None),
            own_ciks=filers,
        )
        appended += res.appended
        reversioned += res.reversioned
        identity_skipped += res.identity_skipped
        outbound_skipped += res.subject_skipped
    return appended, reversioned, identity_skipped, outbound_skipped


@timed("filing_index")
def _filing_index_leg(
    conn: psycopg.Connection,
    client: EdgarClient,
    sec: Security,
    *,
    tenant_id: UUID,
    skips: SkipReporter | None = None,
) -> FilingIndexResult:
    """Store the security's EDGAR filing index (every form ``filings.recent`` lists), display data
    for the research dashboards; no detector reads it. Needs the issuer CIK. Reads the cached
    submissions; never windowed by ``filed_since``. Insert-only by accession, so a re-run appends
    zero rows.
    """
    out = FilingIndexResult()
    # every CIK of the lineage, the current one first (``_filers``): insert-only by accession, so a
    # filing two filers list is stored once, under the first filer's link
    for filer in _filers(conn, sec):
        rows = index_filings(fetch_submissions(client, filer))
        res = ingest_filing_index(conn, sec.id, filer, rows, tenant_id=tenant_id, skips=skips)
        out = FilingIndexResult(
            appended=out.appended + res.appended,
            skipped=out.skipped + res.skipped,
            accepted_set_aside=out.accepted_set_aside + res.accepted_set_aside,
        )
    return out


# The price leg is ``ingest.prices.ingest_security.ingest_bars_for_security``: ONE implementation
# shared with the Workbench's per-name pull, so the incremental / cache-first / no-lookahead rules
# cannot fork.


# why -> (which bars, for the row's name; the reason a reader gets)
_SCALE_WORDS = {
    UNREAD_FIRST_PULL: (
        "first history",
        "the feed's first history lacks the split, which is under 3 to 1 or has other jumps its size",
    ),
    UNREAD_UNPROVEN: (
        "changed prices",
        "off the stored prices by about the split's ratio, and nothing proves which are right",
    ),
    UNREAD_NO_NEIGHBOR: ("new prices", "no checked price near enough to compare them with"),
}


def price_skips(bars: BarsResult, sec: Security) -> tuple[Skip, ...]:
    """What the price leg refused or could not settle, as skip rows. A row's name holds the
    split, the company or a fixed session, never the dates that slide nightly, so a standing condition stays
    known."""
    name = sec.ticker or str(sec.id)
    tally: SkipTally[Skip] = SkipTally()
    skips = tally.reporter(security_id=sec.id, ticker=sec.ticker)
    report_refused(skips, bars.refused_closes)
    report_ranges(skips, bars.refused_ranges)
    report_held(skips, bars.session, name)
    for u in bars.scale_unread:
        which, why = _SCALE_WORDS[u.why]
        skips.skip(
            PRICE_SCALE_UNREAD,
            f"{which} of {name} before its {u.split.label} split of {u.split.effective_date}",
            f"{u.bars} session(s), {u.first} to {u.last}: {why}",
        )
    for n, which, why in (
        (
            bars.protected_unlisted,
            "kept Massive.com prices, unlisted move",
            "the history moved by a factor no listed split has, so nothing was rescaled",
        ),
        (
            bars.protected_unclear,
            "kept Massive.com prices, scale unclear",
            "they lack a listed split and no observed move says to follow it",
        ),
        (
            bars.protected_revised,
            "kept Massive.com prices, split revised",
            "they carry a split factor the list no longer has",
        ),
        (
            bars.answers_unscaled,
            "Yahoo's answers beside kept prices",
            "not recorded, the scale Yahoo answered on is not settled",
        ),
    ):
        if n:
            skips.skip(PRICE_PROTECTED_SCALE, f"{which}: {name}", f"{n} session(s): {why}")
    if bars.fill_unreadable:
        days = ", ".join(d.isoformat() for d in bars.fill_unreadable)
        skips.skip(
            PRICE_FILL_UNREAD,
            f"missing closes of {name}",
            f"Massive.com's answer had rows that could not be read; no close for {days}",
        )
    return tally.rows()


def ingest_thesis(
    conn: psycopg.Connection,
    thesis_id: UUID,
    *,
    allow_live: bool = True,
    force_refresh: bool = False,
    user_agent: str | None = None,
    price_source: PriceSource | None = None,
    edgar_client: EdgarClient | None = None,
    fund_source: FundSharesSource | None = None,
    only_security_ids: Collection[UUID] | None = None,
    now: datetime | None = None,
    lock_wait_s: float | None = None,
    onboarding: Mapping[UUID, OnboardingWindow] | None = None,
    split_detector: SplitDetector | None = None,
    gap_source: GapSource | None = None,
) -> list[NameResult]:
    """Ingest every resolved basket member of ``thesis_id``; one ``NameResult`` per member, in
    basket order.

    Each member's legs run under its company write lock; a held company is deferred, then waited for
    at most ``lock_wait_s``, else reported ``lock_busy``. ``now`` is the price settle-guard clock.
    ``only_security_ids`` narrows the walk; ``onboarding`` windows or defers a cold name.
    """
    thesis = thesis_repo.get(conn, thesis_id, workspace=WORKSPACE_ANY)
    if thesis is None:
        raise LookupError(f"thesis {thesis_id} not found")
    client = edgar_client or EdgarClient(allow_live=allow_live, user_agent=user_agent)
    source = price_source or YahooPriceSource()
    wait_s = get_settings().ingest_lock_wait_s if lock_wait_s is None else lock_wait_s
    members = [
        m
        for m in thesis.basket
        # an unresolved placement has no exact member to ingest against; a scoped run (the on-promote
        # kick) walks only the requested members
        if m.security_id is not None
        and (only_security_ids is None or m.security_id in only_security_ids)
    ]

    def one(m: BasketMember, handoff: Handoff | None = None) -> NameResult:
        # THE FETCH-AHEAD's handoff (``pipeline/fetch_ahead.py``): this company's vendor reads were already
        # made by a worker; its legs consume each read's outcome in place of their own first network read
        # of the same key — identical inputs, identical writes. ``None`` = the serial walk's own reads.
        c, s, n = client, source, now
        if handoff is not None:
            c, s = handoff.edgar_client(client), handoff.price_source(source)
            if n is None and handoff.price_started_at is not None:
                # the settle guard judges the pull at the instant it was made
                n = handoff.price_started_at
        # the freeze floor's per-company fact: the EDGAR fetches that COMPLETED for THIS name's reads — the
        # ones its legs made on this (the writer's) thread, plus the ones its fetch-ahead tasks made on the
        # workers (per-thread counts: the client is shared, and other companies' fetches complete meanwhile)
        before = thread_completed(client)
        # a name still onboarding: its per-filing legs read only the window (the fetch-ahead planned
        # exactly the same documents — ``ingest.edgar.form4a.form4_leg_filings``, the one rule both use)
        window = onboarding.get(m.security_id) if onboarding and m.security_id else None
        r = _ingest_one(
            conn,
            c,
            s,
            m,
            # every leg writes DATA (the master, the facts, the 4/As, the splits — domain.scopes): the shared
            # data tenant, never the thesis's workspace
            tenant_id=DATA_TENANT_ID,
            allow_live=allow_live,
            force_refresh=force_refresh,
            fund_source=fund_source,
            now=n,
            filed_since=window.filed_since if window else None,
            split_detector=split_detector,
            gap_source=gap_source,
        )
        r.edgar_completed = thread_completed(client) - before
        if handoff is not None:
            r.edgar_completed += handoff.completed
        if window is not None:  # the onboarding treatment, stamped (visible, never an error)
            r.filed_since, r.onboarding = window.filed_since, window.status
        return r

    # THE FETCH-AHEAD: on a live walk with ``Settings.ingest_fetch_concurrency`` > 1, a small pool
    # fetches each upcoming company's submissions, new Form 4 / 4-A documents and price pull AHEAD
    # of this walk. FETCHING only: every write below still happens HERE, on this one connection,
    # under the company's lock, in basket order. ``1`` (or a --no-live walk) = no pool: the serial
    # walk.
    workers = fetch_workers(allow_live)
    ahead = (
        FetchAhead(
            conn,
            client,
            source,
            members,
            tenant_id=DATA_TENANT_ID,  # the fetch-ahead reads + plans DATA rows (domain.scopes)
            allow_live=allow_live,
            force_refresh=force_refresh,
            workers=workers,
            fetch_submissions=fetch_submissions,
            # a deferred name gets no fetch job; a windowed one fetches only its window
            onboarding=onboarding,
        )
        if workers > 1
        else None
    )

    # THE PER-COMPANY WRITE LOCK (``db/write_lock.py``): a company's legs run only while this
    # connection holds its lock, so a concurrent writer (the nightly vs a Workbench ingest vs a CLI run) can
    # never interleave a read-compare-append on the same company. FIRST PASS: every company is TRIED without
    # waiting, in basket order; a held one is DEFERRED, so a busy company never delays the free ones.
    results: list[NameResult | None] = [None] * len(members)
    deferred: list[int] = []
    # a deferred company's worker completions: its handoff is dropped, but what the workers fetched for it
    # this walk is on disk and is what its second-pass legs read — so it still counts as fresh SEC data
    deferred_completed: dict[int, int] = {}
    try:
        for i, m in enumerate(members):
            window = onboarding.get(m.security_id) if onboarding and m.security_id else None
            if window is not None and window.defer:
                # past the pass's onboarding cap: listed, not walked (no lock, no fetch, no
                # write; the fetch-ahead planned no job for it either)
                results[i] = NameResult(
                    m.ticker,
                    m.security_id,
                    0,
                    0,
                    onboarding=window.status,
                    onboarding_deferred=True,
                )
                continue  # quiet: its result lists it as deferred; the onboarding job loads it
            handoff = None
            if ahead is not None:
                # a clean (never an aborted) transaction for the planning reads
                _end_transaction(conn)
                handoff = ahead.take(i)
            _end_transaction(conn)
            try:
                lock = acquire_company_lock(conn, m.security_id, wait_s=0)
            except CompanyLockBusy:  # quiet: the second pass below waits for it
                # deferred: its handed-over reads are dropped — after the wait its legs read for
                # themselves, like the serial walk always did
                deferred.append(i)
                if handoff is not None:
                    deferred_completed[i] = handoff.completed
                continue
            with lock:
                results[i] = one(m, handoff)
    finally:
        if ahead is not None:
            ahead.close()  # no worker outlives the walk; every count is final when we return
    # SECOND PASS: the deferred companies, each with a BOUNDED wait (``Settings.ingest_lock_wait_s``). One
    # still held after it is NOT ingested by this unit — a ``lock_busy`` result carrying the holder and the
    # monitor facts, never an error and never a dropped name (#9): the holder is writing those very facts.
    # A company placed in N segments is N basket rows; once its wait has run out it is not waited for again.
    busy: dict[UUID, CompanyLockBusy] = {}
    for i in deferred:
        m = members[i]
        sid = m.security_id
        assert sid is not None  # filtered above
        _end_transaction(conn)  # never wait "idle in transaction"
        if sid not in busy:
            try:
                lock = timed("company_lock")(acquire_company_lock)(conn, sid, wait_s=wait_s)
            except CompanyLockBusy as exc:  # quiet: its result names the holder as lock_busy
                busy[sid] = exc
        if sid in busy:
            held = _held_result(conn, client, m, busy[sid], tenant_id=DATA_TENANT_ID)
            window = onboarding.get(sid) if onboarding else None
            # still listed as onboarding, even when another writer held it
            if window is not None:
                held.onboarding = window.status
            results[i] = held
            continue  # quiet: the result above lists it as held by another writer
        with lock:
            r = one(m)
            r.edgar_completed += deferred_completed.get(i, 0)
            r.lock_waited_s = round(lock.waited_s, 1)
            results[i] = r
    return [r for r in results if r is not None]


def _end_transaction(conn: psycopg.Connection) -> None:
    """End the open transaction before a company-lock attempt, so a lock wait never sits "idle in
    transaction". Commits (what is open is only reads; every leg committed its own writes); an
    aborted transaction is rolled back.
    """
    if conn.info.transaction_status == TransactionStatus.INERROR:
        conn.rollback()
    else:
        conn.commit()


def _held_result(
    conn: psycopg.Connection,
    client: EdgarClient,
    m: BasketMember,
    busy: CompanyLockBusy,
    *,
    tenant_id: UUID,
) -> NameResult:
    """The result for a company another writer held past the bounded wait: NO leg ran (nothing appended, no
    error), ``lock_busy`` names the holder, and the MONITOR facts are still read — they are reads, and without
    them the tape monitor would judge a missing edge as stale. Visible on the artifact; never dropped (#9).
    """
    assert m.security_id is not None
    note = str(busy)
    print(f"  {m.ticker or m.security_id}: NOT ingested by this writer — {note}")
    sec = master.get(conn, m.security_id, tenant_id=tenant_id)
    if sec is None:
        return NameResult(
            m.ticker,
            m.security_id,
            0,
            0,
            "not in tenant master",
            leg_errors=(("master", "not in tenant master"),),
            lock_waited_s=round(busy.waited_s, 1),
            lock_busy=note,
        )
    skips = SkipTally()
    stop = _stop_facts(client, sec, skips)
    fund_shares_edge, fund_shares_tracked = _fund_edge(conn, sec, tenant_id=tenant_id)
    return NameResult(
        sec.ticker,
        sec.id,
        0,
        0,
        tape_edge=_tape_edge(conn, sec, tenant_id=tenant_id),
        fund_shares_edge=fund_shares_edge,
        fund_shares_tracked=fund_shares_tracked,
        delisting_filings=stop.delisting,
        edgar_tickers=stop.listed,
        price_symbol=sec.price_symbol,
        price_symbol_basis=sec.price_symbol_basis,
        sec_map_tickers=stop.mapped,
        edgar_name=stop.current_name,
        former_names=stop.formers,
        name_change_filings=stop.renames,
        deregistration=stop.deregistration,
        succession_filings=stop.succession,
        succession_context=stop.succession_context,
        ingest_skips=skips.rows(),
        lock_waited_s=round(busy.waited_s, 1),
        lock_busy=note,
    )


@dataclass(frozen=True)
class _StopFacts:
    """The stop-classification + rename evidence read off a name's cached submissions (see ``_stop_facts``)."""

    delisting: tuple[DelistingFiling, ...] = ()
    listed: tuple[str, ...] | None = None
    current_name: str | None = None
    formers: tuple[FormerName, ...] = ()
    renames: tuple[NameChangeFiling, ...] = ()
    mapped: tuple[str, ...] | None = None
    deregistration: Deregistration | None = None
    succession: tuple[FilingRef, ...] = ()
    succession_context: SuccessionContext | None = None


def _tape_edge(conn: psycopg.Connection, sec: Security, *, tenant_id: UUID) -> date | None:
    """The latest stored bar date, or None. A fault degrades to None so a monitor read never blanks
    a name's result. Not judged here: ``pipeline/tape_health.py`` judges it against the run's asof.
    """
    try:
        return latest_bar_date(conn, sec.id, tenant_id=tenant_id)
    except Exception as e:  # noqa: BLE001  # quiet: no edge reads as a stopped tape: loud
        print(f"  warn: {sec.ticker or sec.id} tape-edge read failed: {e}")
        return None


def _stop_facts(client: EdgarClient, sec: Security, tally: SkipTally) -> _StopFacts:
    """The stop-classification, rename, deregistration and succession evidence from the name's
    cached submissions, plus its tickers in SEC's cached ticker map. Reads the current CIK only: a
    predecessor's Form 15 is the succession itself, not a stop of this tape. A fault degrades to
    empty defaults, which keep a stopped tape loud, and goes to ``tally`` with undated filings.
    """
    if not sec.cik:
        return _StopFacts()
    try:
        mapped = sec_tickers.cached_tickers_for_cik(sec.cik)
    except Exception:  # noqa: BLE001  # quiet: not read; the stopped tape stays on the stale list
        mapped = None
    skips = tally.reporter(security_id=sec.id, ticker=sec.ticker)
    try:
        subs = fetch_submissions(client, sec.cik)
        return _StopFacts(
            delisting=delisting_filings(subs, skips),
            listed=edgar_tickers(subs),
            current_name=entity_name(subs),
            formers=former_names(subs),
            renames=name_change_filings(subs, skips),
            mapped=mapped,
            deregistration=deregistration(subs, skips),
            succession=succession_filings(subs, skips),
            succession_context=succession_context(subs, skips=skips),
        )
    except Exception as e:  # noqa: BLE001 — a monitor read never costs a name its result
        print(f"  warn: {sec.ticker or sec.id} delisting read failed: {e}")
        skips.skip(
            FILING_LIST_UNREAD, f"SEC filing list of CIK {sec.cik}", f"{type(e).__name__}: {e}"
        )
        return _StopFacts(mapped=mapped)


def _fund_edge(
    conn: psycopg.Connection, sec: Security, *, tenant_id: UUID
) -> tuple[date | None, bool]:
    """``(edge, tracked)``: the latest stored fund shares sample date, and whether the leg applies.
    Gated on ``fund_shares_applies``: an untracked name is never judged (a None edge would read as
    stale). A fault degrades to None."""
    tracked = fund_shares_applies(sec)
    if not tracked:
        return None, False
    try:
        return latest_shares_date(conn, sec.id, tenant_id=tenant_id), True
    except Exception as e:  # noqa: BLE001  # quiet: no edge reads as a stopped series: loud
        print(f"  warn: {sec.ticker or sec.id} fund-shares-edge read failed: {e}")
        return None, True


def _ingest_one(
    conn: psycopg.Connection,
    client: EdgarClient,
    source: PriceSource,
    m: BasketMember,
    *,
    tenant_id: UUID,
    allow_live: bool,
    force_refresh: bool,
    fund_source: FundSharesSource | None,
    now: datetime | None,
    filed_since: date | None = None,
    split_detector: SplitDetector | None = None,
    gap_source: GapSource | None = None,
) -> NameResult:
    """One member's legs, run while ``ingest_thesis`` holds the company's write lock. Each leg runs
    in its own try, committing on success and rolling back on failure. ``filed_since`` windows the
    per-filing legs for a name still onboarding; ``None`` is the full walk."""
    assert m.security_id is not None
    sec = master.get(conn, m.security_id, tenant_id=tenant_id)
    if sec is None:
        # a placed id not in this tenant's master (shouldn't happen post-promote-guard) — report it
        return NameResult(
            m.ticker,
            m.security_id,
            0,
            0,
            "not in tenant master",
            leg_errors=(("master", "not in tenant master"),),
        )
    # each failed leg is captured TWICE on purpose: the joined `errs` string is the existing
    # `NameResult.error`; `leg_errs` keeps the same failures by leg for the run artifact
    errs: list[str] = []
    leg_errs: list[tuple[str, str]] = []
    f4 = 0
    f4_skipped = 0
    f4_txn_rejected = 0
    # the name's skips; each leg reports to its own tally, kept only when the leg commits
    skips = SkipTally()
    acceptance = AcceptanceTally()
    try:
        f4_skips = SkipTally()
        f4, f4_skipped, f4_txn_rejected = _form4_leg(
            conn,
            client,
            sec,
            tenant_id=tenant_id,
            skips=f4_skips.reporter(security_id=sec.id, ticker=sec.ticker),
            filed_since=filed_since,
            acceptance=acceptance,
        )
        conn.commit()
        skips.extend(f4_skips)
    except Exception as e:  # noqa: BLE001 — fail-visible: capture, roll back this leg, keep going
        conn.rollback()
        errs.append(f"form4: {e}")
        leg_errs.append(("form4", str(e)))
        acceptance = AcceptanceTally()  # nothing it counted was stored
    f8k_appended, f8k_reversioned = 0, 0
    try:
        f8k_appended, f8k_reversioned = _form8k_leg(conn, client, sec, tenant_id=tenant_id)
        conn.commit()
    except Exception as e:  # noqa: BLE001 — same per-leg isolation as the form4 leg
        conn.rollback()
        errs.append(f"form8k: {e}")
        leg_errs.append(("form8k", str(e)))
    s13_appended, s13_reversioned, s13_skipped, s13_outbound = 0, 0, 0, 0
    try:
        s13_skips = SkipTally()
        s13_appended, s13_reversioned, s13_skipped, s13_outbound = _schedule13_leg(
            conn,
            client,
            sec,
            tenant_id=tenant_id,
            skips=s13_skips.reporter(security_id=sec.id, ticker=sec.ticker),
            filed_since=filed_since,
        )
        conn.commit()
        skips.extend(s13_skips)
    except Exception as e:  # noqa: BLE001 — same per-leg isolation as the form4 leg
        conn.rollback()
        errs.append(f"schedule13: {e}")
        leg_errs.append(("schedule13", str(e)))
    # THE FILING INDEX: a PASSENGER, its own transaction, and a failure lands on
    # ``filing_index_error`` ONLY, never on ``errs`` / ``leg_errs``, so a display table can never
    # cost a name its ingest.
    fi = FilingIndexResult()
    fi_error: str | None = None
    try:
        fi_skips = SkipTally()
        fi = _filing_index_leg(
            conn,
            client,
            sec,
            tenant_id=tenant_id,
            skips=fi_skips.reporter(security_id=sec.id, ticker=sec.ticker),
        )
        conn.commit()
        skips.extend(fi_skips)
    except Exception as e:  # noqa: BLE001  # quiet: kept on the result as filing_index_error
        conn.rollback()
        fi = FilingIndexResult()  # nothing it counted was stored
        fi_error = str(e) or type(e).__name__
    # THE SPLIT DETECTION (``pipeline/detect_splits.py``, the nightly only): after the 8-K leg and
    # BEFORE the price leg, so a split filed today is on the split list before this company's price
    # leg. Its own transaction; a fault is the detector's to record, never a name error.
    if split_detector is not None:
        try:
            timed("split_detect")(split_detector.check)(conn, client, sec, tenant_id=tenant_id)
            conn.commit()
        except Exception as e:  # noqa: BLE001 — a detection fault never costs the name its ingest
            conn.rollback()
            split_detector.fault(sec, e)
    px_appended, px_reversioned, px_withheld, px_held = 0, 0, 0, 0
    px_closed_day = 0
    px_split: dict[str, int] = {}
    px_first_night: tuple[str, ...] = ()
    px_rebased: tuple[str, ...] = ()
    px_refused: tuple[str, ...] = ()
    px_stamp: str | None = None
    px_stamped = 0
    px_provenance: str | None = None
    px_filled: tuple[date, ...] = ()
    px_fill_split: str | None = None
    px_fill_deferred = False
    px_fill_error: str | None = None
    px_answer: VendorAnswer | None = None
    px_reread: str | None = None
    px_not_found = False
    px_version_rows = 0
    px_session: SessionOutcome | None = None
    px_ranges: list[tuple[RefusedRange, ...]] = []  # the last one counts
    px_t0 = perf_counter()
    try:
        bars = timed("price")(ingest_bars_for_security)(  # the price leg's wall time
            conn,
            sec,
            tenant_id=tenant_id,
            allow_live=allow_live,
            force_refresh=force_refresh,
            source=source,
            now=now,
            gap_source=gap_source,
            settle=split_detector.settle if split_detector is not None else None,
            on_refused=lambda days: report_refused(
                skips.reporter(security_id=sec.id, ticker=sec.ticker), days
            ),
            on_ranges=px_ranges.append,
        )
        px_appended, px_reversioned, px_withheld, px_held = (
            bars.appended,
            bars.reversioned,
            bars.withheld,
            bars.held,
        )
        px_closed_day = bars.closed_day
        px_split, px_first_night = dict(bars.split_normalized), bars.split_first_night
        px_rebased, px_refused = bars.split_vendor_rebased, bars.split_refused
        px_stamp, px_stamped, px_provenance = (
            bars.split_stamp,
            bars.split_stamped,
            bars.split_provenance,
        )
        px_filled, px_fill_split = bars.filled_dates, bars.fill_split
        px_fill_deferred, px_fill_error = bars.fill_deferred, bars.fill_error
        px_answer = bars.answer
        conn.commit()
        if split_detector is not None:
            split_detector.landed(sec)
        px_reread = bars.reread
        px_version_rows, px_session = bars.version_rows, bars.session
        skips.extend(price_skips(bars, sec))
    except Exception as e:  # noqa: BLE001
        conn.rollback()
        if split_detector is not None:
            split_detector.landed(sec, committed=False)
        errs.append(f"price: {e}")
        leg_errs.append(("price", str(e)))
        px_not_found = _is_not_found(e)  # a FACT (the vendor 404'd), judged in pipeline.daily
        px_reread = reread_skipped(conn, sec.id, gap_source, tenant_id=tenant_id)
        if px_ranges:
            report_ranges(skips.reporter(security_id=sec.id, ticker=sec.ticker), px_ranges[-1])
    px_seconds = perf_counter() - px_t0
    # THE TAPE EDGE: read AFTER the price leg so an appended tail counts, and OUTSIDE its
    # try/except so a name whose price leg FAILED still reports where its stored tape actually ends (a
    # failing name and a dead tape are different facts; the monitor must see both). See `_tape_edge`.
    tape_edge = _tape_edge(conn, sec, tenant_id=tenant_id)
    # the stop-classification facts and rename evidence, off the cached submissions (`_stop_facts`)
    stop = _stop_facts(client, sec, skips)
    fs_appended, fs_reversioned = 0, 0
    try:
        shares = timed("fund_shares")(ingest_fund_shares_for_security)(  # wall time
            conn,
            sec,
            tenant_id=tenant_id,
            allow_live=allow_live,
            force_refresh=force_refresh,
            source=fund_source,
        )
        fs_appended, fs_reversioned = shares.appended, shares.reversioned
        conn.commit()
        if shares.first_source_failed:
            skips.reporter(security_id=sec.id, ticker=sec.ticker).skip(
                FUND_SHARES_BACKUP,
                f"fund share count of {sec.ticker}",
                shares.first_source_failed,
            )
    except Exception as e:  # noqa: BLE001 — fail-visible: a fund with no samplable source is a
        conn.rollback()  # captured error on ITS NameResult, never a silent omission (#7/#9)
        errs.append(f"fund_shares: {e}")
        leg_errs.append(("fund_shares", str(e)))
    # THE FUND-SHARES EDGE: the tape-edge read's twin, placed AFTER the fund-shares leg for the
    # same reason: a sample appended by this pass must count, or a healthy sleeve would read one pass
    # stale forever. OUTSIDE the leg's try, so an ETF whose sampler RAISED still reports where its
    # stored series actually ends — a failing leg and a dead series are different facts and the monitor
    # must see both. See `_fund_edge`.
    fund_shares_edge, fund_shares_tracked = _fund_edge(conn, sec, tenant_id=tenant_id)
    return NameResult(
        sec.ticker,
        sec.id,
        f4,
        px_appended,
        "; ".join(errs) or None,
        f4_skipped,
        form4_txn_rejected=f4_txn_rejected,
        price_bars_reversioned=px_reversioned,
        price_bars_withheld=px_withheld,
        price_bars_closed_day=px_closed_day,
        price_bars_held=px_held,
        price_bars_split_normalized=px_split,
        price_split_first_night=px_first_night,
        price_split_vendor_rebased=px_rebased,
        price_split_refused=px_refused,
        price_split_stamp=px_stamp,
        price_split_stamped=px_stamped,
        price_split_provenance=px_provenance,
        price_bars_filled=px_filled,
        price_fill_split=px_fill_split,
        price_fill_deferred=px_fill_deferred,
        price_fill_error=px_fill_error,
        price_answer=px_answer,
        price_reread=px_reread,
        price_seconds=px_seconds,
        price_version_rows=px_version_rows,
        price_session=px_session,
        fund_shares_appended=fs_appended,
        fund_shares_reversioned=fs_reversioned,
        form8k_appended=f8k_appended,
        form8k_reversioned=f8k_reversioned,
        sched13_appended=s13_appended,
        sched13_reversioned=s13_reversioned,
        sched13_identity_skipped=s13_skipped,
        sched13_outbound_skipped=s13_outbound,
        tape_edge=tape_edge,
        fund_shares_edge=fund_shares_edge,
        fund_shares_tracked=fund_shares_tracked,
        delisting_filings=stop.delisting,
        edgar_tickers=stop.listed,
        price_symbol=sec.price_symbol,
        price_symbol_basis=sec.price_symbol_basis,
        sec_map_tickers=stop.mapped,
        leg_errors=tuple(leg_errs),
        price_not_found=px_not_found,
        edgar_name=stop.current_name,
        former_names=stop.formers,
        name_change_filings=stop.renames,
        deregistration=stop.deregistration,
        succession_filings=stop.succession,
        succession_context=stop.succession_context,
        ingest_skips=skips.rows(),
        # the EDGAR legs above ran against this CIK (each is gated on it) — the freeze floor's denominator
        edgar_cik=sec.cik or None,
        acceptance_header=acceptance.header,
        acceptance_bounded=acceptance.bound,
        filing_index_appended=fi.appended,
        filing_index_skipped=len(fi.skipped),
        filing_index_skips=fi.skipped,
        filing_index_accepted_set_aside=fi.accepted_set_aside,
        filing_index_error=fi_error,
    )


def print_skips(results: Iterable[NameResult]) -> None:
    """The edge's line per skipped filing for a walk with no baseline (the CLI, the on-promote load):
    each filing once, however many members share it."""
    for s in dedup_skips(sk for r in results for sk in r.ingest_skips).values():
        print(s.line())


def _report(results: list[NameResult]) -> int:
    """Print a per-name summary; return the number of names that errored (the process exit signal).
    Skips + backfilled bars surface only when nonzero — loudness marks the exception."""
    print_skips(results)
    total_f4 = sum(r.form4_appended for r in results)
    # price bars that LANDED = the incremental tail + the re-versioned/hole-backfilled bars (the resolve-heal
    # writes the whole recovered history via the reversioned path); count both, like the fund-shares tally
    total_px = sum(r.price_bars_appended + r.price_bars_reversioned for r in results)
    total_sk = sum(r.form4_skipped for r in results)
    total_rj = sum(r.form4_txn_rejected for r in results)  # P1 — loud only when nonzero
    total_fs = sum(r.fund_shares_appended + r.fund_shares_reversioned for r in results)
    total_8k = sum(r.form8k_appended + r.form8k_reversioned for r in results)
    total_s13 = sum(r.sched13_appended + r.sched13_reversioned for r in results)
    total_s13_sk = sum(r.sched13_identity_skipped for r in results)
    errored = [r for r in results if r.error]
    for r in results:
        tail = f"   ERROR: {r.error}" if r.error else ""
        skips = (
            f", {r.form4_skipped} form4 skipped (pre-XML era / unfetchable)"
            if r.form4_skipped
            else ""
        )
        # P1 — the per-TRANSACTION holds (rows whose date cannot be true: held, never stored as a fact),
        # surfaced DISTINCTLY from the per-FILING skips above (they are different failures) and only when
        # nonzero. Each one already printed in full during the leg.
        rejects = (
            f", {r.form4_txn_rejected} insider txn held (impossible date)"
            if r.form4_txn_rejected
            else ""
        )
        # the exceptional path (a split re-base or a resolve-heal hole-backfill) — surfaced DISTINCTLY,
        # loud only when nonzero, so the big backfill is visible and not silently folded into "+bars"
        backfill = f", +{r.price_bars_reversioned} backfilled" if r.price_bars_reversioned else ""
        # only an ETF sleeve ever samples — the line rides only when something landed (exception-loud)
        fund = (
            f", +{r.fund_shares_appended + r.fund_shares_reversioned} fund shares"
            if r.fund_shares_appended or r.fund_shares_reversioned
            else ""
        )
        # the 8-K tape — rides only when something landed; a resolved-items re-version is surfaced
        # DISTINCTLY (the exceptional path), never folded into the new-filing count
        f8k = f", +{r.form8k_appended} 8-K" if r.form8k_appended else ""
        f8k += f", +{r.form8k_reversioned} 8-K re-versioned" if r.form8k_reversioned else ""
        # the 13D/G tape: same exception-loud shape; an unresolved-identity row is surfaced
        # DISTINCTLY (stored, not dropped — #9), never folded into the appended count
        s13 = f", +{r.sched13_appended} 13D/G" if r.sched13_appended else ""
        s13 += f", +{r.sched13_reversioned} 13D/G re-versioned" if r.sched13_reversioned else ""
        s13 += (
            f", {r.sched13_identity_skipped} 13D/G identity unresolved"
            if r.sched13_identity_skipped
            else ""
        )
        s13 += (
            f", {r.sched13_outbound_skipped} 13D about another company skipped"
            if r.sched13_outbound_skipped
            else ""
        )
        # A company another writer held past the bounded wait: its legs did not run HERE (loud — this
        # run is incomplete for it), and a wait that ended in time is noted quietly
        if r.lock_busy:
            lk = f"   NOT INGESTED: {r.lock_busy}"
        elif r.lock_waited_s:
            lk = f" (waited {r.lock_waited_s:.0f}s for another writer)"
        else:
            lk = ""
        # X1 — a name whose history is still loading in the onboarding job: quiet, but said
        ob = (
            f" (onboarding {r.onboarding}: filings since {r.filed_since} only)"
            if r.onboarding and r.filed_since
            else ""
        )
        # the filing index (0070) — rides only when something landed or was skipped; its failure is its OWN
        # fragment, never folded into the name's ERROR (a passenger: it never fails the name)
        fi = f", +{r.filing_index_appended} filings indexed" if r.filing_index_appended else ""
        fi += (
            f", {r.filing_index_skipped} filing index row(s) skipped"
            if r.filing_index_skipped
            else ""
        )
        fi += f"   filing index ERROR: {r.filing_index_error}" if r.filing_index_error else ""
        print(
            f"  {r.ticker or r.security_id}: +{r.form4_appended} form4, "
            f"+{r.price_bars_appended} bars{backfill}{f8k}{s13}{fund}{skips}{rejects}{fi}{tail}{lk}{ob}"
        )
    busy = {r.security_id for r in results if r.lock_busy}
    sk = f", {total_sk} form4 skipped" if total_sk else ""
    rj = f", {total_rj} insider txn held (impossible date)" if total_rj else ""
    fs = f", +{total_fs} fund shares" if total_fs else ""
    e8k = f", +{total_8k} 8-K events" if total_8k else ""
    s13 = f", +{total_s13} 13D/G" if total_s13 else ""
    s13 += f" ({total_s13_sk} identity unresolved)" if total_s13_sk else ""
    bz = f", {len(busy)} NOT ingested (company held by another writer)" if busy else ""
    total_fi = sum(r.filing_index_appended for r in results)
    fi_err = sum(1 for r in results if r.filing_index_error)
    efi = f", +{total_fi} filings indexed" if total_fi else ""
    efi += f", {fi_err} filing index error(s)" if fi_err else ""
    print(
        f"done: {len(results)} names, +{total_f4} insider txns, +{total_px} price bars{e8k}{s13}"
        f"{fs}{efi}{sk}{rj}, {len(errored)} errored{bz}"
    )
    print_withheld_line(results)
    print_closed_day_line(results)
    print_held_lines(results)
    print_split_lines(results)
    print_fill_line(results)
    # the exit signal: an errored name, or one this run could not ingest because another writer held it
    return len(errored) + len(busy)


def print_withheld_line(results: Iterable[NameResult]) -> None:
    """ONE quiet line counting the names whose in-progress bar was withheld (their session had not
    settled), deduped by security; nothing at all when there are none. Lowercase on purpose — it is an
    expected daytime state that the next settled pass resolves by itself, not news (#7)."""
    withheld = {r.security_id for r in results if r.price_bars_withheld}
    if withheld:
        print(
            f"{len(withheld)} name(s): today's in-progress bar withheld — the session settles at "
            f"{get_settings().price_settle_time:%H:%M} market time; the next pass after that stores it"
        )


def print_closed_day_line(results: Iterable[NameResult]) -> None:
    """ONE quiet line counting the fresh bars dated a day with no session that were not stored, and
    on how many names (deduped by security); nothing when there are none. Never a page: expected
    noise the guard absorbs."""
    per_name: dict[UUID, int] = {}
    for r in results:
        if r.price_bars_closed_day:
            per_name[r.security_id] = max(per_name.get(r.security_id, 0), r.price_bars_closed_day)
    if per_name:
        print(
            f"{sum(per_name.values())} bar(s) on {len(per_name)} name(s) dated a day with no market session "
            "(a weekend or a market holiday) — not stored"
        )


def print_acceptance_line(results: Iterable[NameResult]) -> None:
    """ONE quiet line when any new Form 4 / 4/A's listed SEC acceptance time was set aside this pass
    (``ingest.edgar.acceptance``), with what replaced them; nothing when none was. Never a page:
    every such filing was still stored; the line keeps the drift visible.
    """
    header = bounded = 0
    for r in results:
        header += getattr(r, "acceptance_header", 0) or 0
        bounded += getattr(r, "acceptance_bounded", 0) or 0
    total = header + bounded
    if total:
        print(
            f"acceptance · {total} listed time(s) disagreed with the filing date · {header} read from the "
            f"header, {bounded} bounded to the filing date"
        )


def print_held_lines(results: Iterable[NameResult]) -> None:
    """ONE quiet line per name whose older restated bars were held (the vendor reverted them to a
    value it served before, and only one pull has said so), deduped by security; nothing when there
    are none. The next agreeing pull stores the bars; the line keeps a hold visible.
    """
    held: dict[UUID, tuple[str, int]] = {}
    for r in results:
        if r.price_bars_held:
            label = r.ticker or str(r.security_id)
            held[r.security_id] = (
                label,
                max(r.price_bars_held, held.get(r.security_id, ("", 0))[1]),
            )
    for label, n in held.values():
        print(
            f"{label}: {n} older price bar(s) held — the vendor reverted them to values it served before; "
            "stored once a pull on a later night agrees"
        )


def _session_runs(days: Iterable[date]) -> str:
    """``11-20..11-25`` for consecutive sessions (a weekend or a market holiday between two does not break a
    run), ``11-16`` for a single one, runs joined by a bare comma (``11-23,11-25``)."""
    from domain.trading_days import next_scheduled_day

    out: list[str] = []
    ds = sorted(set(days))
    i = 0
    while i < len(ds):
        j = i
        while j + 1 < len(ds) and ds[j + 1] == next_scheduled_day(ds[j]):
            j += 1
        a, b = ds[i], ds[j]
        out.append(f"{a:%m-%d}" if a == b else f"{a:%m-%d}..{b:%m-%d}")
        i = j + 1
    return ",".join(out)


def fills_of(results: Iterable[NameResult]) -> dict[str, dict]:
    """This pass's fills per name, deduped by security across theses:
    ``{security_id (str): {"ticker", "dates": [iso], "split", "deferred", "error"}}``. Names with no
    fill, deferral or error are absent.
    """
    out: dict[str, dict] = {}
    for r in results:
        filled = tuple(getattr(r, "price_bars_filled", ()) or ())
        deferred = bool(getattr(r, "price_fill_deferred", False))
        error = getattr(r, "price_fill_error", None)
        if not (filled or deferred or error):
            continue  # quiet: no bar was filled or put off for this name, and no fill failed
        key = str(r.security_id)
        cur = out.setdefault(
            key,
            {
                "ticker": r.ticker or key,
                "dates": [],
                "split": None,
                "deferred": False,
                "error": None,
            },
        )
        cur["dates"] = sorted(set(cur["dates"]) | {d.isoformat() for d in filled})
        cur["split"] = cur["split"] or getattr(r, "price_fill_split", None)
        cur["deferred"] = cur["deferred"] or deferred
        cur["error"] = cur["error"] or error
    return out


_FILLS_SHOWN = 20


def fill_lines(results: Iterable[NameResult]) -> list[str]:
    """ONE quiet line counting the sessions filled from Massive.com this pass and naming the first
    ``_FILLS_SHOWN`` companies (the run record's ``price_fills`` holds them all), and one per name whose
    Massive.com read failed; nothing on a night with neither. Never a page: the bars are stored."""
    fills = fills_of(results)
    if not fills:
        return []
    lines: list[str] = []
    named = [v for v in fills.values() if v["dates"]]
    deferred = sum(1 for v in fills.values() if v["deferred"])
    if named or deferred:
        parts = []
        for v in sorted(named, key=lambda v: v["ticker"]):
            days = _session_runs(date.fromisoformat(d) for d in v["dates"])
            parts.append(f"{v['ticker']} {days}" + (f" ({v['split']})" if v["split"] else ""))
        if len(parts) > _FILLS_SHOWN:
            parts = [*parts[:_FILLS_SHOWN], f"+{len(parts) - _FILLS_SHOWN} more companies"]
        n = sum(len(v["dates"]) for v in named)
        lines.append(
            f"Massive.com filled {n} close(s) the vendor lacked"
            + (f": {', '.join(parts)}" if parts else "")
            + f"; {deferred} deferred"
            + (" (past the night's range-read cap; filled on a later night)" if deferred else "")
        )
    for v in sorted(fills.values(), key=lambda v: v["ticker"]):
        if v["error"]:
            lines.append(f"{v['ticker']}: Massive.com fill not read — {v['error']}")
    return lines


def print_fill_line(results: Iterable[NameResult]) -> None:
    for line in fill_lines(results):
        print(line)


def split_reads_of(results: Iterable[NameResult]) -> dict[str, dict]:
    """The split list's reads this pass per name, deduped by security (the biggest count per name
    and reason wins): ``{security_id (str): {"ticker", "reasons": {reason: n}, "first_night":
    [labels]}}``, plus ``vendor_rebased`` / ``refused`` / ``stamped`` only when present. Names that
    read nothing are absent."""
    out: dict[str, dict] = {}
    for r in results:
        counts = getattr(r, "price_bars_split_normalized", None) or {}
        first = tuple(getattr(r, "price_split_first_night", ()) or ())
        rebased = tuple(getattr(r, "price_split_vendor_rebased", ()) or ())
        refused = tuple(getattr(r, "price_split_refused", ()) or ())
        stamp = getattr(r, "price_split_stamp", None)
        if not (counts or first or rebased or refused or stamp):
            continue  # quiet: no split touched this name's bars
        key = str(r.security_id)
        cur = out.setdefault(key, {"ticker": r.ticker or key, "reasons": {}, "first_night": []})
        for k, n in counts.items():
            cur["reasons"][k] = max(cur["reasons"].get(k, 0), int(n))
        cur["first_night"] = sorted(set(cur["first_night"]) | set(first))
        if rebased:
            cur["vendor_rebased"] = sorted(set(cur.get("vendor_rebased", ())) | set(rebased))
        if refused:
            cur["refused"] = sorted(set(cur.get("refused", ())) | set(refused))
        if stamp:
            cur["stamped"] = {
                "recorded_at": stamp,
                "bars": int(getattr(r, "price_split_stamped", 0) or 0),
                "provenance": getattr(r, "price_split_provenance", None),
            }
    for v in out.values():
        v["reasons"] = dict(sorted(v["reasons"].items()))
    return out


# A standing divide-back drifts by a few bars a night as the vendor's two-year window slides; a change smaller
# than this (bars, or share of the last count, whichever is larger) is the same condition, not news.
SPLIT_READ_DRIFT_BARS = 5
SPLIT_READ_DRIFT_SHARE = 0.05


def _fmt_reasons(counts: dict[str, int]) -> str:
    return ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in sorted(counts.items()))


def _standing(cur: dict[str, int], prev: dict[str, int]) -> bool:
    """The same divide-back as the last pass: the same reasons, each count within the window drift."""
    if set(cur) != set(prev):
        return False
    return all(
        abs(n - prev[k]) <= max(SPLIT_READ_DRIFT_BARS, SPLIT_READ_DRIFT_SHARE * prev[k])
        for k, n in cur.items()
    )


def print_split_lines(
    results: Iterable[NameResult], *, previous: dict[str, dict[str, int]] | None = None
) -> None:
    """The split list's reads this pass: ONE quiet totals line. Per name, a line only for news: a
    divide-back that changed from ``previous`` (every one when it is None), a first night, a vendor
    re-base, or a refusal; each also logged at WARNING. ``previous`` is ``{security_id: {reason:
    n}}`` from the last live, finished pass."""
    reads = split_reads_of(results)
    if not reads:
        return
    totals: dict[str, int] = {}
    for v in reads.values():
        for k, n in v["reasons"].items():
            totals[k] = totals.get(k, 0) + n
    kept = totals.pop(REASON_HOLE_AS_SERVED, 0)
    parts = " · ".join(f"{k.replace('_', ' ')} {n}" for k, n in sorted(totals.items()))
    held = f"; {kept} hole(s) left as served beside a rescaled neighbor" if kept else ""
    if totals or kept:
        print(
            f"split list: {sum(totals.values())} price bar(s) of {len(reads)} name(s) read onto the list's "
            f"scale ({parts}){held}"
        )
    for key, v in reads.items():
        label = v["ticker"]
        back = {k: n for k, n in v["reasons"].items() if k in DIVIDE_BACK_REASONS}
        prev = {
            k: n for k, n in ((previous or {}).get(key) or {}).items() if k in DIVIDE_BACK_REASONS
        }
        if back and (previous is None or not _standing(back, prev)):
            what = _fmt_reasons(back)
            was = f" (last pass: {_fmt_reasons(prev)})" if prev else ""
            print(f"{label}: split list divided the vendor's bars back — {what}{was}")
            _log.warning("price split normalization: %s — %s%s", label, what, was)
        elif prev and not back:
            print(f"{label}: split list no longer divides the vendor's bars back")
        st = v.get("stamped")
        rec = (
            f" ({st['bars']} bar(s) at {st['recorded_at']}; undo: python -m pipeline.repair_split_basis "
            f"--revoke {st['recorded_at']})"
            if st
            else ""
        )
        for why in v.get("refused") or ():
            line = (
                f"split NOT applied, nothing before it written tonight — {why} — run python -m "
                f"pipeline.repair_split_basis --ticker {label} (dry run), then --apply"
            )
            print(f"{label}: {line}")
            _log.warning("price split normalization: %s — %s", label, line)
        if v.get("vendor_rebased"):
            line = (
                f"the vendor re-based its own history for {'; '.join(v['vendor_rebased'])}; every bar "
                f"before the split is on one scale{'' if v['first_night'] else rec}"
            )
            print(f"{label}: {line}")
            _log.warning("price split normalization: %s — %s", label, line)
        if v["first_night"]:
            line = (
                f"split applied to the stored history for the first time — {'; '.join(v['first_night'])}"
                f"{rec}"
            )
            print(f"{label}: {line}")
            _log.warning("price split normalization: %s — %s", label, line)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Ingest back-half facts (Form 4 + EOD + ETF fund shares) for a thesis's "
        "resolved basket."
    )
    p.add_argument("--thesis", required=True, help="thesis id (uuid)")
    p.add_argument(
        "--no-live",
        action="store_true",
        help="cache-only (no network); else live (needs ALPHADECK_USER_AGENT)",
    )
    p.add_argument(
        "--force-refresh",
        action="store_true",
        help="re-pull live + overwrite the cache (bypass a stale cache hit) — for a manual re-ingest",
    )
    args = p.parse_args(argv)

    conn = connect()
    name_session(conn, "alphadeck-writer:cli-ingest")  # W1 — how a waiting writer names this one
    try:
        results = ingest_thesis(
            conn,
            UUID(args.thesis),
            allow_live=not args.no_live,
            force_refresh=args.force_refresh,
        )
    finally:
        conn.close()
    if _report(results):
        raise SystemExit(1)  # surface partial failure to a cron / wrapper, non-silently


if __name__ == "__main__":
    main()
