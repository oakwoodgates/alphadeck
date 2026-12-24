"""Background extraction: the gate that says whether a company is due, and the runner that keeps platform values
current.

The gate is pure: ``inputs_key`` names exactly what the extractor reads, and ``due`` decides from a company's
attempts and stored filing index. A filing not yet public never makes a company due (invariant 1). A run is
fail-open per company and writes exactly one attempt row per company. Nothing here is a call input.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal, NamedTuple
from uuid import UUID

import psycopg

from db import ops_issue
from db.write_lock import CompanyLockBusy
from domain.market_time import market_date_of, market_tz
from domain.platform_values import FACT_TYPES, FactType, ValueState
from domain.settings import get_settings
from ingest import CacheMiss
from ingest.edgar.acceptance import filing_date_bound, parse_filing_date, resolve_public_acceptance
from ingest.edgar.client import CachedNotFound, InvalidBody
from ingest.edgar.extract import extract_with_annual_fallback, from_predecessor, lineage_filer
from ingest.edgar.filing_index import parse_is_xbrl
from ingest.edgar.submissions import fetch_submissions, index_filings
from platform_values.cards import card_counts
from platform_values.machine import MachineOutcome, record_extraction
from platform_values.state import awaiting
from repositories import platform_extraction_repo as repo
from repositories import platform_value_repo as value_repo
from securities import cik_lineage
from skips.tally import Skip, SkipTally

# The forms the extractor chooses from. Exact match: an amendment (10-Q/A) or a current report is never read.
PERIODIC_FORMS: tuple[str, ...] = ("10-Q", "10-K", "20-F", "40-F")
# A 6-K that carries XBRL joins the inputs key as a fifth form, so a newly filed one makes a foreign filer due. An
# untagged 6-K never does: the loaders keep a 6-K only when its row says it is tagged.
TAGGED_6K = "6-K"
KEY_FORMS: tuple[str, ...] = (*PERIODIC_FORMS, TAGGED_6K)

DueReason = Literal["never", "new_filing", "retry", "rescan"]
AttemptStatus = Literal["done", "error", "busy", "skipped"]
RunKind = Literal["nightly", "onboarding", "backfill", "steward", "get_data"]


@dataclass(frozen=True)
class PeriodicFiling:
    """One periodic filing of a company, from the stored filing index or the submissions JSON. ``accepted`` is the
    trusted SEC acceptance, or None."""

    form: str
    accession: str
    filed: date
    accepted: datetime | None = None

    @property
    def public_at(self) -> datetime:
        """When it became public: the acceptance, else the end of the filing date in ET (never early)."""
        return self.accepted if self.accepted is not None else filing_date_bound(self.filed)

    def _order(self) -> tuple:
        return (self.filed, self.public_at, self.accession)


@dataclass(frozen=True)
class AttemptRow:
    """The part of a stored attempt the gate reads. ``run_kind`` None is counted like any other run."""

    status: str
    inputs_key: str
    recorded_at: datetime
    run_kind: str | None = None


class Due(NamedTuple):
    """``reason`` None means not due; ``note`` says why in a word or two."""

    reason: DueReason | None
    note: str


def _norm_cik(cik: str | int | None) -> str:
    text = str(cik or "").strip()
    return str(int(text)) if text.isdigit() else text


def _latest(filings: Iterable[PeriodicFiling]) -> dict[str, PeriodicFiling]:
    out: dict[str, PeriodicFiling] = {}
    for f in filings:
        if f.form not in KEY_FORMS:
            continue  # quiet: a form the inputs key does not track
        cur = out.get(f.form)
        if cur is None or f._order() > cur._order():
            out[f.form] = f
    return out


def inputs_key(cik: str | int | None, filings: Iterable[PeriodicFiling]) -> str:
    """``"<cik>|10-Q:<acc>|10-K:<acc>|20-F:<acc>|40-F:<acc>"`` (an empty part when the company has none), plus
    ``"|6-K:<acc>"`` only when the company has a tagged 6-K, so an older key reads the same. Pure; the same answer
    from the stored filing index and from the submissions JSON."""
    latest = _latest(filings)
    parts = [
        f"{form}:{latest[form].accession if form in latest else ''}" for form in PERIODIC_FORMS
    ]
    if TAGGED_6K in latest:
        parts.append(f"{TAGGED_6K}:{latest[TAGGED_6K].accession}")
    return "|".join([_norm_cik(cik), *parts])


def parse_inputs_key(key: str) -> tuple[str, dict[str, str]]:
    """``inputs_key``'s inverse: ``(cik, {form: accession or ""})``."""
    head, *parts = (key or "").split("|")
    accs = dict.fromkeys(KEY_FORMS, "")
    for part in parts:
        form, _, acc = part.partition(":")
        if form in accs:
            accs[form] = acc
    return head, accs


def _new_filings(ref_key: str, filings: Sequence[PeriodicFiling]) -> list[PeriodicFiling]:
    """The newest filing of each form that is newer than the one ``ref_key`` read. A key naming a filing the stored
    index does not have yet is treated as having read a newer one, since the index lags."""
    _, read = parse_inputs_key(ref_key)
    by_acc = {(f.form, f.accession): f for f in filings}
    new: list[PeriodicFiling] = []
    for form, f in _latest(filings).items():
        seen_acc = read.get(form, "")
        if f.accession == seen_acc:
            continue  # quiet: the last attempt already read this filing
        if seen_acc:
            seen = by_acc.get((form, seen_acc))
            if seen is None or f._order() <= seen._order():
                continue  # quiet: the last attempt read a newer filing, or one the stored index lacks yet
        new.append(f)
    return new


def due(
    attempts: Sequence[AttemptRow],
    filings: Iterable[PeriodicFiling],
    *,
    cik: str | int | None,
    now: datetime,
    hold_h: float,
    retry_max: int,
) -> Due:
    """Whether the company is due. ``attempts`` newest first; ``filings`` in any order. Due: never attempted, a new
    public filing past ``hold_h`` hours, a CIK change, or a failure streak under ``retry_max``. The streak skips
    ``busy`` attempts and a steward's ``error`` attempts, so only unattended failures reach ``retry_max``. Pure.
    """
    if not attempts:
        return Due("never", "never attempted")
    if attempts[0].status == "busy":
        return Due("retry", "busy")  # another writer held it: not a failure, take it next time
    ref = next(a for a in attempts if a.status != "busy")
    public = [f for f in filings if f.form in KEY_FORMS and f.public_at <= now]
    ref_cik, _ = parse_inputs_key(ref.inputs_key)
    if _norm_cik(cik) != ref_cik:
        return Due("new_filing", "cik changed")
    new = _new_filings(ref.inputs_key, public)
    if new:
        newest = max(f.public_at for f in new)
        if now - newest < timedelta(hours=hold_h):
            return Due(None, "held")  # companyfacts lags acceptance: extract it on a later night
        return Due("new_filing", "new filing")
    if ref.status == "error":
        streak = 0
        for a in attempts:
            if a.status == "busy":
                continue  # quiet: another writer held the company; that is not a failure
            if a.run_kind == "steward" and a.status == "error":
                continue  # quiet: a failed steward click never counts toward the cap
            if a.status != "error" or a.inputs_key != ref.inputs_key:
                break
            streak += 1
        if streak < retry_max:
            return Due("retry", "failed")
        return Due(None, "waiting")  # for a new filing or the steward
    return Due(None, "up to date")


def filings_from_rows(rows: Iterable[Mapping]) -> list[PeriodicFiling]:
    """Rows with ``form``, ``accession``, ``filed`` and ``accepted``; a naive ``accepted`` is read as UTC."""
    out = []
    for r in rows:
        accepted = r.get("accepted")
        if accepted is not None and accepted.tzinfo is None:
            accepted = accepted.replace(tzinfo=timezone.utc)
        out.append(PeriodicFiling(r["form"], r["accession"], r["filed"], accepted))
    return out


def filings_from_submissions(submissions: Mapping[str, Any]) -> list[PeriodicFiling]:
    """The periodic filings and tagged 6-Ks of a submissions JSON, with the trusted acceptance or None, request-free.
    A row with no readable accession or filing date is skipped."""
    out = []
    for r in index_filings(dict(submissions)):
        filed = parse_filing_date(r["filed"])
        tagged = r["form"] == TAGGED_6K and parse_is_xbrl(r.get("is_xbrl")) is True
        if (r["form"] not in PERIODIC_FORMS and not tagged) or not r["accession"] or filed is None:
            continue  # quiet: not a tracked form, or a row the filing-index ingest lists as skipped
        accepted = resolve_public_acceptance(r["accepted_raw"] or None, filed).at
        out.append(PeriodicFiling(r["form"], r["accession"], filed, accepted))
    return out


# --- the work list -------------------------------------------------------------------------------------------------

# Due reasons in the order a run takes them. ``rescan`` is never a due reason: only the rescan lists give it.
_REASON_RANK = {"new_filing": 0, "retry": 1, "never": 2, "rescan": 3}
# Attempts read per company: enough for any retry streak (busy rows in between included).
_ATTEMPTS_READ = 20


@dataclass(frozen=True)
class WorkItem:
    """One due company: its card count, why it is due and the gate's inputs key."""

    security_id: UUID
    ticker: str | None
    cik: str | None
    instrument_kind: str
    cards: int
    pen_only: bool
    reason: DueReason
    note: str
    inputs_key: str
    # the value types the run writes for it
    fact_types: tuple[FactType, ...] = FACT_TYPES


@dataclass(frozen=True)
class WorkList:
    """The due companies in run order, and the counts left out: never-extracted companies withheld until a backfill
    has extracted one, companies held for a filing too new, and companies waiting after ``retry_max`` failures.
    """

    items: list[WorkItem]
    withheld_never: int = 0
    held: int = 0
    waiting: int = 0


def extractable(company: Mapping[str, Any]) -> bool:
    """Whether this company is extracted at all: ETFs are not."""
    return company.get("instrument_kind") != "etf"


def backfill_applied(conn: psycopg.Connection) -> bool:
    """Whether a ``backfill`` attempt with status ``done`` exists. Until one does, the nightly and onboarding steps take
    no never-extracted company. One query."""
    return repo.any_attempt(conn, "backfill", status="done")


def work_list(
    conn: psycopg.Connection,
    *,
    now: datetime | None = None,
    include_never: bool | None = None,
    hold_h: float | None = None,
    retry_max: int | None = None,
) -> WorkList:
    """Every due company on a live card, any workspace, in run order: ``new_filing``, ``retry``, then ``never``;
    within each, pen-only companies last, then most cards first, then ticker and id. ``include_never`` None waits
    for ``backfill_applied``. A fixed number of queries; no network."""
    s = get_settings()
    at = now or datetime.now(timezone.utc)
    hold = s.platform_extraction_hold_h if hold_h is None else hold_h
    retries = s.platform_extraction_retry_max if retry_max is None else retry_max
    with_never = backfill_applied(conn) if include_never is None else include_never
    companies = [c for c in repo.on_card_companies(conn) if extractable(c)]
    ids = [c["security_id"] for c in companies]
    counts = card_counts(conn, ids)
    filings = repo.periodic_filings(conn, ids)
    attempts = repo.latest_attempts(conn, ids, per_company=_ATTEMPTS_READ)
    items: list[WorkItem] = []
    withheld = held = waiting = 0
    for c in companies:
        sid = c["security_id"]
        count = counts.get(sid)
        if count is None:  # archived between the two reads: on no live card now
            continue  # quiet: archived between the two reads: on no live card now
        rows = [
            AttemptRow(a["status"], a["inputs_key"], a["recorded_at"], a["run_kind"])
            for a in attempts.get(sid, [])
        ]
        fs = filings_from_rows(filings.get(sid, []))
        d = due(rows, fs, cik=c["cik"], now=at, hold_h=hold, retry_max=retries)
        if d.reason is None:
            held += d.note == "held"
            waiting += d.note == "waiting"
            continue  # quiet: nothing due: held and waiting are counted above, the rest are up to date
        if d.reason == "never" and not with_never:
            withheld += 1
            continue
        items.append(
            WorkItem(
                security_id=sid,
                ticker=c["ticker"],
                cik=c["cik"],
                instrument_kind=c["instrument_kind"],
                cards=count.cards,
                pen_only=count.pen_only,
                reason=d.reason,
                note=d.note,
                inputs_key=inputs_key(c["cik"], [f for f in fs if f.public_at <= at]),
            )
        )
    items.sort(
        key=lambda i: (
            _REASON_RANK[i.reason],
            i.pen_only,
            -i.cards,
            i.ticker or "",
            str(i.security_id),
        )
    )
    return WorkList(items, withheld, held, waiting)


# --- the rescan lists ----------------------------------------------------------------------------------------------

_SHORT = {"shares_outstanding": "shares", "cash_burn": "cash"}


@dataclass(frozen=True)
class RescanList:
    """The rescan's companies in run order and what it left out. ``waiting``: every company the steward's queue lists;
    ``decided``: tickers whose other value's newest candidate a standing decision closes; ``done_since``: those with
    a ``done`` attempt at or after ``since``."""

    items: list[WorkItem]
    waiting: int = 0
    decided: tuple[str, ...] = ()
    etf: int = 0
    off_card: int = 0
    done_since: int = 0


def _closed_by_a_decision(
    conn: psycopg.Connection, ids: Sequence[UUID], waiting: Mapping[UUID, Mapping[str, str]]
) -> set[UUID]:
    """The companies whose newest candidate of a value that does not wait is closed by a standing decision. The waiting
    value is never asked: its open flag may sit under a newer "nothing" whose decision says nothing of it.
    """
    closed: set[UUID] = set()
    for ft in FACT_TYPES:
        newest = value_repo.latest_candidates(conn, ids, ft)
        standing = value_repo.standing_decisions_for_candidates(
            conn, [c["id"] for c in newest.values()]
        )
        closed |= {
            sid
            for sid, c in newest.items()
            if c["id"] in standing and ft not in waiting.get(sid, {})
        }
    return closed


def rescan_list(
    conn: psycopg.Connection,
    *,
    now: datetime | None = None,
    since: datetime | None = None,
) -> RescanList:
    """Every company the steward's queue lists with a waiting value, on a live card, re-extracted whatever ``due``
    says, reason ``rescan``. Left out and counted: ETFs, companies on no live card, companies whose other value a
    standing decision closes (a re-extraction writes both values), and with ``since`` those already re-extracted. A
    fixed number of queries; no network."""
    at = now or datetime.now(timezone.utc)
    waiting: dict[UUID, dict[str, str]] = {}
    for item in awaiting(conn, limit=None, asof=market_date_of(at)):
        how = "awaiting" if item.state.state is ValueState.AWAITING_STEWARD else "pending"
        waiting.setdefault(item.security_id, {})[item.fact_type] = how
    ids = list(waiting)
    companies = {
        c["security_id"]: c for c in repo.on_card_companies(conn) if c["security_id"] in waiting
    }
    counts = card_counts(conn, ids)
    closed = _closed_by_a_decision(conn, ids, waiting)
    filings = repo.periodic_filings(conn, ids)
    attempts = repo.latest_attempts(conn, ids, per_company=_ATTEMPTS_READ) if since else {}
    items: list[WorkItem] = []
    decided: list[str] = []
    etf = off_card = done_since = 0
    for sid in ids:
        c = companies.get(sid)
        count = counts.get(sid)
        if c is None or count is None:
            off_card += 1
            continue
        if not extractable(c):
            etf += 1
            continue
        if sid in closed:
            decided.append(c["ticker"] or str(sid))
            continue  # quiet: named in the list's decided tickers
        if since is not None and any(
            a["status"] == "done" and a["recorded_at"] >= since for a in attempts.get(sid, [])
        ):
            done_since += 1
            continue
        fs = filings_from_rows(filings.get(sid, []))
        what = waiting[sid]
        items.append(
            WorkItem(
                security_id=sid,
                ticker=c["ticker"],
                cik=c["cik"],
                instrument_kind=c["instrument_kind"],
                cards=count.cards,
                pen_only=count.pen_only,
                reason="rescan",
                note=", ".join(f"{_SHORT[ft]} {what[ft]}" for ft in FACT_TYPES if ft in what),
                inputs_key=inputs_key(c["cik"], [f for f in fs if f.public_at <= at]),
            )
        )
    items.sort(key=lambda i: (i.pen_only, -i.cards, i.ticker or "", str(i.security_id)))
    return RescanList(items, len(ids), tuple(sorted(decided)), etf, off_card, done_since)


# The annual path's forms, judged here on the stored index.
_ANNUAL_FORMS = frozenset({"20-F", "40-F"})


def _annual_path(filings: Sequence[PeriodicFiling]) -> bool:
    periodic = [f for f in filings if f.form in PERIODIC_FORMS]
    if not periodic:
        return False
    return max(periodic, key=lambda f: f._order()).form in _ANNUAL_FORMS


def annual_rescan_list(
    conn: psycopg.Connection,
    *,
    now: datetime | None = None,
    since: datetime | None = None,
) -> RescanList:
    """Every company on a live card whose newest public periodic filing is a 20-F or 40-F, re-extracted whatever
    ``due`` says, the share count only, so no cash decision is disturbed. Left out and counted: ETFs, and with
    ``since`` a company with a ``done`` attempt at or after it. No network."""
    at = now or datetime.now(timezone.utc)
    companies = {c["security_id"]: c for c in repo.on_card_companies(conn)}
    ids = list(companies)
    filings = repo.periodic_filings(conn, ids)
    visible = {
        sid: [f for f in filings_from_rows(filings.get(sid, [])) if f.public_at <= at]
        for sid in ids
    }
    annual = [sid for sid in ids if _annual_path(visible[sid])]
    counts = card_counts(conn, annual)
    attempts = repo.latest_attempts(conn, annual, per_company=_ATTEMPTS_READ) if since else {}
    items: list[WorkItem] = []
    etf = off_card = done_since = 0
    for sid in annual:
        c, count = companies[sid], counts.get(sid)
        if count is None:
            off_card += 1
            continue
        if not extractable(c):
            etf += 1
            continue
        if since is not None and any(
            a["status"] == "done" and a["recorded_at"] >= since for a in attempts.get(sid, [])
        ):
            done_since += 1
            continue
        items.append(
            WorkItem(
                security_id=sid,
                ticker=c["ticker"],
                cik=c["cik"],
                instrument_kind=c["instrument_kind"],
                cards=count.cards,
                pen_only=count.pen_only,
                reason="rescan",
                note="annual path, share count only",
                inputs_key=inputs_key(c["cik"], visible[sid]),
                fact_types=("shares_outstanding",),
            )
        )
    items.sort(key=lambda i: (i.pen_only, -i.cards, i.ticker or "", str(i.security_id)))
    return RescanList(items, len(annual), (), etf, off_card, done_since)


# --- the per-company step ------------------------------------------------------------------------------------------

_ERROR_MAX = 200  # one line, at most 200 characters


def error_reason(exc: BaseException) -> str:
    """A bounded, one-line reason for a failed attempt, built from the exception's class, never its text, which can
    carry a URL, a path or a secret."""
    import httpx  # the SEC client's transport; imported here so the pure gate needs no HTTP stack

    if isinstance(exc, CacheMiss):
        reason = "not cached"
    elif isinstance(exc, CachedNotFound):
        reason = "SEC has no such document (404)"
    elif isinstance(exc, InvalidBody):
        reason = "SEC sent an unreadable document"
    elif isinstance(exc, httpx.HTTPStatusError):
        reason = f"SEC answered HTTP {int(exc.response.status_code)}"
    elif isinstance(exc, httpx.TimeoutException):
        reason = "SEC timed out"
    elif isinstance(exc, httpx.TransportError):
        reason = "SEC unreachable"
    elif isinstance(exc, RuntimeError) and "USER_AGENT" in str(exc):
        reason = "no SEC User-Agent set"
    else:
        reason = f"extraction failed ({type(exc).__name__})"
    return " ".join(reason.split())[:_ERROR_MAX]


@dataclass(frozen=True)
class AttemptResult:
    """What one ``extract_one`` did: the attempt's status and row id, the machine writer's reason per value type, the
    error or detail, and the SEC requests it made."""

    status: AttemptStatus
    attempt_id: UUID | None
    shares_reason: str | None = None
    cash_reason: str | None = None
    error: str | None = None
    detail: str | None = None
    live_fetches: int | None = None
    outcomes: Mapping[str, MachineOutcome] = field(default_factory=dict)


def _fetches(client: Any) -> int | None:
    n = getattr(client, "live_fetches", None)
    return n if isinstance(n, int) else None


def extract_one(
    conn: psycopg.Connection,
    company: WorkItem,
    *,
    client: Any,
    wait_s: float,
    run_kind: RunKind,
) -> AttemptResult:
    """Extract one company's platform values and append exactly one attempt row: ``done``, ``error``, ``busy`` or
    ``skipped`` (no CIK). It fetches with no transaction open, over the company's CIK lineage, and only then calls
    the machine writer, which takes the company lock. A filing read in part goes to the
    issue log. Only a failure to write the attempt row propagates.
    """
    conn.rollback()
    before = _fetches(client)
    key = company.inputs_key
    if not company.cik:
        return _append(conn, company, run_kind, key, "skipped", detail="no CIK", fetched=None)
    status: AttemptStatus = "done"
    outcomes: Mapping[str, MachineOutcome] = {}
    err = detail = None
    unread: SkipTally[Skip] = SkipTally()
    try:
        preds = cik_lineage.predecessor_ciks(conn, [company.security_id]).get(
            company.security_id, ()
        )
        conn.rollback()  # end the read: nothing stays open across the fetches
        ciks = cik_lineage.lineage(company.cik, preds)
        key = inputs_key(
            company.cik,
            [f for c in ciks for f in filings_from_submissions(fetch_submissions(client, c))],
        )
        filer = lineage_filer(client, ciks)
        result = from_predecessor(
            extract_with_annual_fallback(
                client,
                filer,
                values_only=True,
                skips=unread.reporter(security_id=company.security_id, ticker=company.ticker),
            ),
            filer,
            int(company.cik),
        )
        outcomes = record_extraction(
            conn,
            company.security_id,
            result,
            wait_s=wait_s,
            cache_dir=getattr(client, "cache_dir", None),
            cik=company.cik if filer == int(company.cik) else str(filer),
            fact_types=company.fact_types,
        )
        # only once the reading is recorded: a busy or failed attempt is retried and reports then
        ops_issue.report_filings(unread)
    except CompanyLockBusy:
        status, detail = (
            "busy",
            "company busy",
        )  # quiet: recorded as a busy attempt, which a later run retries
    except Exception as exc:  # noqa: BLE001 — fail-open per company: recorded as an error attempt
        status, err = "error", error_reason(
            exc
        )  # quiet: recorded as an error attempt with its reason
    conn.rollback()  # the writer committed or rolled back already; leave nothing open
    after = _fetches(client)
    fetched = after - before if before is not None and after is not None else None
    return _append(
        conn,
        company,
        run_kind,
        key,
        status,
        outcomes=outcomes,
        error=err,
        detail=detail,
        fetched=fetched,
    )


def _append(
    conn: psycopg.Connection,
    company: WorkItem,
    run_kind: RunKind,
    key: str,
    status: AttemptStatus,
    *,
    outcomes: Mapping[str, MachineOutcome] | None = None,
    error: str | None = None,
    detail: str | None = None,
    fetched: int | None,
) -> AttemptResult:
    outcomes = outcomes or {}
    shares = outcomes.get("shares_outstanding")
    cash = outcomes.get("cash_burn")
    try:
        aid = repo.append_attempt(
            conn,
            security_id=company.security_id,
            run_kind=run_kind,
            inputs_key=key,
            status=status,
            shares_reason=shares.reason if shares else None,
            cash_reason=cash.reason if cash else None,
            error=error,
            detail=detail,
            live_fetches=fetched,
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return AttemptResult(
        status=status,
        attempt_id=aid,
        shares_reason=shares.reason if shares else None,
        cash_reason=cash.reason if cash else None,
        error=error,
        detail=detail,
        live_fetches=fetched,
        outcomes=outcomes,
    )


# --- the run loop --------------------------------------------------------------------------------------------------

# The run kinds the kill switch turns off (``platform_extraction_max_names = 0``); a backfill or a steward's
# "extract now" still runs by hand.
KILL_SWITCHED: frozenset[str] = frozenset({"nightly", "onboarding"})
_LABELS_MAX = 20  # failed companies named in the summary
_LINE_LABELS = 5  # ... and on the Admin line


def _company_bucket(r: AttemptResult) -> str:
    reasons = {o.reason for o in r.outcomes.values()}
    if any(o.applied for o in r.outcomes.values()):
        return "applied"
    if reasons & {"flagged", "pinned"}:
        return "to_steward"
    if reasons and reasons <= {"nothing_found"}:
        return "nothing_found"
    return "unchanged"


@dataclass
class ExtractionRun:
    """The summary of one run, for the run artifact and the Admin line. ``status``: ``ran`` (``stopped_by`` says why
    it stopped early), ``off`` (the kill switch) or ``error`` (no database connection). ``deferred``: due companies
    left for the next run."""

    run_kind: str
    started_at: datetime
    max_names: int | None
    budget_s: float | None
    status: str = "ran"
    finished_at: datetime | None = None
    seconds: float = 0.0
    due_total: int = 0
    due_by_reason: dict[str, int] = field(default_factory=dict)
    attempted: int = 0
    companies: dict[str, int] = field(
        default_factory=lambda: dict.fromkeys(
            ("applied", "to_steward", "nothing_found", "unchanged"), 0
        )
    )
    outcomes: dict[str, dict[str, int]] = field(
        default_factory=lambda: {"shares_outstanding": {}, "cash_burn": {}}
    )
    failed: int = 0
    failed_labels: list[str] = field(default_factory=list)
    busy: int = 0
    skipped: int = 0
    deferred: int = 0
    stopped_by: str | None = None
    live_fetches: int = 0
    error: str | None = None

    @property
    def extracted(self) -> int:
        return sum(self.companies.values())

    @property
    def attention(self) -> bool:
        """Loud on Admin: a company failed, or the run itself did."""
        return self.failed > 0 or self.status == "error"

    def _add(self, item: WorkItem, r: AttemptResult) -> None:
        self.attempted += 1
        if r.live_fetches:
            self.live_fetches += r.live_fetches
        if r.status == "done":
            self.companies[_company_bucket(r)] += 1
            for ft, o in r.outcomes.items():
                per = self.outcomes.setdefault(ft, {})
                per[o.reason] = per.get(o.reason, 0) + 1
        elif r.status == "error":
            self._fail(item, r.error or "failed")
        elif r.status == "busy":
            self.busy += 1
        else:
            self.skipped += 1

    def _fail(self, item: WorkItem, reason: str) -> None:
        self.failed += 1
        if len(self.failed_labels) < _LABELS_MAX:
            self.failed_labels.append(f"{item.ticker or item.security_id}: {reason}")

    def admin_line(self) -> str:
        """One plain-English line for Admin."""
        local = self.started_at.astimezone(market_tz())
        head = f"Shared facts · {local.strftime('%b')} {local.day}"
        if self.status == "off":
            return f"{head}: off (the kill switch, ALPHADECK_PLATFORM_EXTRACTION_MAX_NAMES=0)"
        if self.status == "error":
            return f"{head}: did not run ({self.error})"
        c = self.companies
        parts = [
            f"{head}: {self.extracted} extracted: {c['applied']} applied, {c['to_steward']} to the steward, "
            f"{c['nothing_found']} nothing found"
            + (f", {c['unchanged']} unchanged" if c["unchanged"] else "")
        ]
        if self.failed:
            named = ", ".join(self.failed_labels[:_LINE_LABELS])
            more = ", …" if self.failed > _LINE_LABELS else ""
            parts.append(f"{self.failed} failed ({named}{more})")
        if self.busy:
            parts.append(f"{self.busy} busy")
        if self.skipped:
            parts.append(f"{self.skipped} skipped")
        if self.deferred:
            parts.append(f"{self.deferred} still due")
        parts.append(f"{self.live_fetches} SEC requests")
        m, sec = divmod(int(round(self.seconds)), 60)
        parts.append(f"{m}m {sec:02d}s" if m else f"{sec}s")
        return " · ".join(parts)

    def to_json(self) -> dict[str, Any]:
        """A JSON-ready dict, ``admin_line`` and ``attention`` included."""
        return {
            "kind": "platform_extraction",
            "run_kind": self.run_kind,
            "status": self.status,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "seconds": round(self.seconds, 3),
            "max_names": self.max_names,
            "budget_s": self.budget_s,
            "due_total": self.due_total,
            "due_by_reason": dict(self.due_by_reason),
            "attempted": self.attempted,
            "extracted": self.extracted,
            "companies": dict(self.companies),
            "outcomes": {ft: dict(v) for ft, v in self.outcomes.items()},
            "failed": self.failed,
            "failed_labels": list(self.failed_labels),
            "busy": self.busy,
            "skipped": self.skipped,
            "deferred": self.deferred,
            "stopped_by": self.stopped_by,
            "live_fetches": self.live_fetches,
            "error": self.error,
            "attention": self.attention,
            "admin_line": self.admin_line(),
        }


def _defaults(run_kind: str) -> tuple[int | None, float | None]:
    s = get_settings()
    if run_kind == "nightly":
        return s.platform_extraction_max_names, s.platform_extraction_budget_s
    if run_kind == "onboarding":
        return s.platform_extraction_onboard_max_names, None
    return None, None


def run_extraction(
    connect: Callable[[], psycopg.Connection],
    work: Sequence[WorkItem],
    *,
    client: Any,
    run_kind: RunKind,
    should_stop: Callable[[], bool] | None = None,
    max_names: int | None = None,
    budget_s: float | None = None,
    wait_s: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> ExtractionRun:
    """Walk ``work`` in order with ``extract_one`` on one connection, re-opened if it breaks. Never raises. For a
    nightly or onboarding run the kill switch turns it ``off``. Between companies it stops on ``should_stop``, on
    ``max_names`` attempts, or when the slowest company so far would not finish inside ``budget_s``; the rest is
    ``deferred``."""
    cap_default, budget_default = _defaults(run_kind)
    cap = cap_default if max_names is None else max_names
    budget = budget_default if budget_s is None else budget_s
    wait = get_settings().ingest_lock_request_wait_s if wait_s is None else wait_s
    run = ExtractionRun(
        run_kind=run_kind,
        started_at=datetime.now(timezone.utc),
        max_names=cap,
        budget_s=budget,
        due_total=len(work),
        due_by_reason=dict(Counter(i.reason for i in work)),
    )
    t0 = clock()
    if run_kind in KILL_SWITCHED and get_settings().platform_extraction_max_names == 0:
        run.status = "off"
        run.deferred = len(work)
        return _finish(run, clock() - t0)
    conn: psycopg.Connection | None = None
    slowest = 0.0
    try:
        for n, item in enumerate(work):
            start = clock()
            if should_stop is not None and should_stop():
                run.stopped_by = "stop"
            elif cap is not None and run.attempted >= cap:
                run.stopped_by = "cap"
            elif budget is not None and (start - t0) + slowest > budget:
                run.stopped_by = "budget"
            if run.stopped_by:
                run.deferred = len(work) - n
                break
            if conn is None or conn.closed or conn.broken:
                conn = _reconnect(conn, connect)
            try:
                result = extract_one(conn, item, client=client, wait_s=wait, run_kind=run_kind)
                run._add(item, result)
            except (
                Exception
            ):  # noqa: BLE001 — the attempt row itself could not be written (database trouble)
                run.attempted += 1
                run._fail(item, "could not record the attempt")
            slowest = max(slowest, clock() - start)
    except Exception as exc:  # noqa: BLE001 — no connection: the run reports it, never raises
        run.status, run.error = (
            "error",
            f"no database connection ({type(exc).__name__})",
        )  # quiet: the run's status and error carry it, and deferred counts what was left
        run.deferred = len(work) - run.attempted
    finally:
        if conn is not None and not conn.closed:
            conn.close()
    return _finish(run, clock() - t0)


def _reconnect(
    conn: psycopg.Connection | None, connect: Callable[[], psycopg.Connection]
) -> psycopg.Connection:
    if conn is not None and not conn.closed:
        conn.close()
    return connect()


def _finish(run: ExtractionRun, seconds: float) -> ExtractionRun:
    run.seconds = seconds
    run.finished_at = datetime.now(timezone.utc)
    return run


__all__ = [
    "annual_rescan_list",
    "KEY_FORMS",
    "TAGGED_6K",
    "KILL_SWITCHED",
    "PERIODIC_FORMS",
    "AttemptResult",
    "AttemptRow",
    "Due",
    "DueReason",
    "ExtractionRun",
    "PeriodicFiling",
    "RescanList",
    "RunKind",
    "WorkItem",
    "WorkList",
    "backfill_applied",
    "due",
    "error_reason",
    "extract_one",
    "extractable",
    "filings_from_rows",
    "filings_from_submissions",
    "inputs_key",
    "parse_inputs_key",
    "rescan_list",
    "run_extraction",
    "work_list",
]
