"""THE VENDOR FILING SEARCH: when Massive.com's share count differs from ours, find that exact number in the
company's own SEC filings and store where it appears. Steward evidence, never a value.

WHY. A vendor count that differs from the platform's usually comes from a filing the platform has not read or read
differently. MEASURED by hand on prod 2026-12-06: the vendor's number appeared word for word in a filing for 34 of
56 disagreements. EDGAR full-text search finds it in one request; the steward opens the filing, reads it and uses
Fix.

WHAT THIS MODULE IS, AND IS NOT:

- **EVIDENCE, never a value.** It appends to ``vendor_share_filing_search`` (``repositories/vendor_share_repo.py``,
  migration 0231) and nothing else. It never writes, changes or approves a platform value, and nothing on the call
  path, in replay or in editions reads a search (``tests/pipeline/test_vendor_share_schedule.py`` guards the
  imports). A hit says the digits appear in a document. It never says they are a share count.
- **Who is searched.** Of the companies given, those whose LATEST stored reading ``differs`` from the count shown
  or from the candidate awaiting the steward (the caller's comparison, ``platform_values.vendor_check``), and
  whose (company, vendor, vendor count) has no stored search. The steward's queue first, then the largest
  absolute gap.
- **What is searched.** The vendor's count as stored on the reading (its own units, unconverted), with thousands
  commas, as an exact phrase, restricted to the company's own CIK from the master
  (``ingest.edgar.fulltext.search_company_phrase``). Nothing is guessed (invariant 11): a company with no CIK is
  not searched.
- **One search per (company, vendor, count).** ``found`` and ``not_found`` are stored and never asked again; a
  later reading with another count gets its own search. A count under ``MIN_SEARCHED_COUNT``, a count that is not
  a whole number and a company with no CIK are stored ``not_searched`` with the reason, with no request.
- **A failed search stores nothing.** The network, an error reply, a reply that is not a search page: the company
  is listed, no row is written and the next run asks again. It never becomes ``not_found``.
  ``MAX_FAILURES_IN_A_ROW`` (3) in a row stop the unit, never its caller.
- **Bounded.** At most ``Settings.vendor_share_filing_search_max_names`` requests a run (0 = off); ``window()`` is
  asked before every request (the nightly window for the sweep, the pass's time bound for the nightly read).
- **A dry run makes no request and no write.** It lists what it would search.
- **Fail-open.** ``run_filing_search`` never raises: every outcome is a status on ``FilingSearchRun``.

Called by the sweep (``pipeline/vendor_share_check.py``: at the end of an ``--apply`` run, and alone with
``--filings-only``) and by the nightly read (``pipeline/vendor_share_evidence.py``). Event-driven: a search is owed
when a reading with a new count is stored, and never on a timer.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol
from uuid import UUID

import psycopg

from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from ingest import CacheMiss
from ingest.edgar.fulltext import PhraseSearch, padded_cik, search_company_phrase
from platform_values.vendor_check import DIFFERS
from repositories import vendor_share_repo

STATUS_ON = "on"
STATUS_OFF = "off"
STATUS_FAILED = "failed"
STATUS_NOT_RUN = "not_run"

# A vendor count under this is not searched: so few digits appear in filings as many other things (a price, a
# page count, a share grant), so a hit would say nothing. Stored ``not_searched`` with the reason.
MIN_SEARCHED_COUNT = 100_000
# Failed searches IN A ROW that stop the unit: EDGAR or the network is down, and going on would only spend the
# shared SEC budget on failures. A lone failure is its company's alone.
MAX_FAILURES_IN_A_ROW = 3

REASON_SMALL = f"the count is under {MIN_SEARCHED_COUNT:,}, too short to be distinctive"
REASON_NOT_WHOLE = "the count is not a whole number"
REASON_NO_CIK = "the company has no CIK on the security master"

_ERROR_CLIP = 200


class Compared(Protocol):
    """What the unit reads off a company (``pipeline.vendor_share_check.Company`` after its comparison): its
    latest ``reading`` and the two answers of ``platform_values.vendor_check``."""

    security_id: UUID
    reading: Mapping[str, Any] | None
    check: Any
    candidate_check: Any

    @property
    def in_queue(self) -> bool: ...

    @property
    def label(self) -> str: ...


class _Client(Protocol):
    def get_json(self, url: str, cache_key: str, *, validate: Any = None) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Owed:
    """One company whose latest reading differs and whose count has no stored search: the ``count`` to search,
    whether the company is in the steward's queue, and its largest absolute ``gap`` (percent)."""

    security_id: UUID
    label: str
    in_queue: bool
    count: Decimal
    gap: float


@dataclass
class FilingSearchRun:
    """One run. ``status`` (``on`` / ``off`` / ``failed`` / ``not_run``) and ``note``; ``error`` = the unit's own
    fault. ``differ`` = the companies given whose latest reading differs, ``owed`` = those of them with no stored
    search. By company label: ``found`` / ``not_found`` (searched this run), ``not_searched`` (no request; the
    reason is stored), ``would_search`` (a dry run: what it would ask, nothing asked), ``failures`` (the search
    failed; nothing stored), ``not_cached`` (a cache-only run with no cached answer; nothing stored). ``stored`` =
    rows written, ``deferred`` = owed companies not reached (the cap, a stop), ``failed`` = why failed searches
    stopped the run, ``stopped`` = why ``window()`` stopped it."""

    status: str = STATUS_NOT_RUN
    note: str | None = None
    error: str | None = None
    apply: bool = False
    cap: int | None = None
    differ: int = 0
    owed: int = 0
    found: tuple[str, ...] = ()
    not_found: tuple[str, ...] = ()
    not_searched: tuple[str, ...] = ()
    would_search: tuple[str, ...] = ()
    failures: tuple[str, ...] = ()
    not_cached: tuple[str, ...] = ()
    stored: int = 0
    deferred: int = 0
    failed: str | None = None
    stopped: str | None = None

    @property
    def searched(self) -> int:
        return len(self.found) + len(self.not_found)


def _fault(e: BaseException) -> str:
    msg = " ".join(str(e).split())[:_ERROR_CLIP]
    return f"{type(e).__name__}: {msg}" if msg else type(e).__name__


def _decimal(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() and d > 0 else None


def searched_text(count: Decimal) -> str | None:
    """The phrase searched for ``count``: the whole number with thousands commas ("45,278,499"), as a filing
    prints it. ``None`` for a count that is not a whole number. PURE."""
    if count != count.to_integral_value():
        return None
    return f"{int(count):,}"


def _gap(c: Compared) -> float | None:
    """The company's largest absolute gap among its comparisons that DIFFER, or ``None`` when neither does."""
    gaps = [
        abs(k.gap_pct or 0.0)
        for k in (c.check, c.candidate_check)
        if k is not None and k.outcome == DIFFERS
    ]
    return max(gaps) if gaps else None


def differing(companies: Sequence[Compared]) -> list[Owed]:
    """The companies whose latest reading states a count that differs from the count shown or from the waiting
    candidate, in the order they are searched: the steward's queue first, then the largest absolute gap, the
    label (then the id) as the tiebreak. PURE."""
    out: list[Owed] = []
    for c in companies:
        gap = _gap(c)
        count = _decimal(c.reading.get("weighted_shares")) if c.reading is not None else None
        if gap is None or count is None:
            continue
        out.append(Owed(c.security_id, c.label, c.in_queue, count, gap))
    out.sort(key=lambda o: (not o.in_queue, -o.gap, o.label, str(o.security_id)))
    return out


def unsearched(
    differ: Sequence[Owed], stored: Mapping[UUID, Sequence[Mapping[str, Any]]]
) -> list[Owed]:
    """Those of ``differ`` whose own count has no stored search (``stored``: each company's search rows). PURE."""
    return [
        o
        for o in differ
        if vendor_share_repo.search_of({"weighted_shares": o.count}, stored.get(o.security_id, ()))
        is None
    ]


def not_searched_reason(count: Decimal, cik: str | None) -> str | None:
    """Why ``count`` is not searched for a company with ``cik``, or ``None`` when it is. PURE."""
    if count < MIN_SEARCHED_COUNT:
        return REASON_SMALL
    if searched_text(count) is None:
        return REASON_NOT_WHOLE
    if padded_cik(cik) is None:
        return REASON_NO_CIK
    return None


def _ciks(conn: psycopg.Connection, ids: Sequence[UUID]) -> dict[UUID, str | None]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, cik FROM security_master WHERE id = ANY(%s) AND tenant_id = %s",
            (list(ids), DATA_TENANT_ID),
        )
        return {r["id"]: r["cik"] for r in cur.fetchall()}


def _hits(found: PhraseSearch) -> list[dict[str, Any]]:
    return [
        {"accession": h.accession, "document": h.document, "form": h.form, "filed": h.filed}
        for h in found.hits
    ]


def run_filing_search(
    conn: psycopg.Connection,
    companies: Sequence[Compared],
    *,
    apply: bool,
    client_factory: Callable[[], _Client],
    limit: int | None = None,
    window: Callable[[], str | None] = lambda: None,
) -> FilingSearchRun:
    """Search what is owed among ``companies`` (each already compared by its caller) and store each answer.

    ``client_factory`` builds the EDGAR client, called once and only when a request is about to be made (a client
    built with ``allow_live=False`` answers from the cache only); ``limit`` lowers the run's cap of requests
    (``Settings.vendor_share_filing_search_max_names``); ``window()`` (why the run must stop now, or None) is
    asked before every request. With ``apply`` each answer is appended and COMMITTED before the next request, so
    a killed run keeps what it found; without it nothing is asked and nothing is written. ``conn`` is the
    caller's: this function reads through it, rolls back before the first request (no transaction is held across
    one) and leaves it rolled back after a fault. Never raises.
    """
    run = FilingSearchRun(status=STATUS_ON, apply=apply)
    try:
        cap = int(get_settings().vendor_share_filing_search_max_names)
        run.cap = cap
        if cap <= 0:
            run.status, run.note = STATUS_OFF, "ALPHADECK_VENDOR_SHARE_FILING_SEARCH_MAX_NAMES=0"
            return run
        if limit is not None:
            cap = min(cap, max(0, limit))
        differ = differing(companies)
        run.differ = len(differ)
        ids = [o.security_id for o in differ]
        owed = unsearched(differ, vendor_share_repo.filing_searches(conn, ids)) if ids else []
        run.owed = len(owed)
        ciks = _ciks(conn, [o.security_id for o in owed]) if owed else {}
        conn.rollback()  # the reads are done: no transaction is held across a request
        found: list[str] = []
        not_found: list[str] = []
        skipped: list[str] = []
        would: list[str] = []
        failures: list[str] = []
        not_cached: list[str] = []
        client: _Client | None = None
        requests = 0
        in_a_row = 0
        for o in owed:
            cik = ciks.get(o.security_id)
            text = searched_text(o.count)
            reason = not_searched_reason(o.count, cik)
            if reason is not None:
                skipped.append(o.label)
                if apply:
                    run.stored += int(
                        vendor_share_repo.append_filing_search(
                            conn,
                            security_id=o.security_id,
                            searched_count=o.count,
                            searched_text=text or str(o.count),
                            cik=cik or None,
                            status=vendor_share_repo.SEARCH_NOT_SEARCHED,
                            reason=reason,
                        )
                    )
                    conn.commit()
                continue
            assert text is not None and cik is not None  # ``not_searched_reason`` said so
            if requests >= cap or run.failed is not None or run.stopped is not None:
                run.deferred += 1
                continue
            if not apply:
                requests += 1
                would.append(f'{o.label} "{text}" (CIK {padded_cik(cik)})')
                continue
            why = window()
            if why is not None:
                run.stopped = why
                run.deferred += 1
                continue
            requests += 1
            try:
                if client is None:
                    client = client_factory()
                answer = search_company_phrase(client, text, cik)
            except CacheMiss:
                not_cached.append(o.label)
                continue
            except (
                Exception
            ) as e:  # noqa: BLE001 — a failed search is listed, never stored, never a raise
                failures.append(o.label)
                in_a_row += 1
                if in_a_row >= MAX_FAILURES_IN_A_ROW:
                    run.failed = f"{in_a_row} searches failed in a row (the last: {_fault(e)})"
                continue
            in_a_row = 0
            hit = answer.total > 0
            (found if hit else not_found).append(o.label)
            run.stored += int(
                vendor_share_repo.append_filing_search(
                    conn,
                    security_id=o.security_id,
                    searched_count=o.count,
                    searched_text=text,
                    cik=padded_cik(cik),
                    status=(
                        vendor_share_repo.SEARCH_FOUND
                        if hit
                        else vendor_share_repo.SEARCH_NOT_FOUND
                    ),
                    total_hits=answer.total,
                    hits=_hits(answer),
                )
            )
            conn.commit()  # per company: a killed run keeps what it found
        run.found, run.not_found = tuple(found), tuple(not_found)
        run.not_searched, run.would_search = tuple(skipped), tuple(would)
        run.failures, run.not_cached = tuple(failures), tuple(not_cached)
    except Exception as e:  # noqa: BLE001 — the unit's fault is reported, never its caller's
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001, S110 — a dead connection is the caller's to close
            pass
        return FilingSearchRun(status=STATUS_FAILED, apply=apply, error=_fault(e))
    return run


# --- the words ------------------------------------------------------------------------------------------------


def _n(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def words(run: FilingSearchRun) -> str | None:
    """What the run did, in one line of parts, or ``None`` when there is nothing to say (off, nothing owed).
    "12 searched: 7 found, 5 not found; 2 not searched (the reason is stored); 30 wait for a later run". PURE.
    """
    if run.error:
        return f"FAILED — {run.error} (no filing was searched)"
    parts: list[str] = []
    if run.searched:
        parts.append(
            f"{run.searched} searched: {len(run.found)} found, {len(run.not_found)} not found"
        )
    if run.would_search:
        parts.append(
            f"{_n(len(run.would_search), 'search', 'searches')} would be made (a dry run asks nothing)"
        )
    if run.not_searched:
        tail = "the reason is stored" if run.apply else "a dry run stores nothing"
        parts.append(f"{len(run.not_searched)} not searched ({tail})")
    if run.failures:
        parts.append(
            f"{_n(len(run.failures), 'search', 'searches')} failed (nothing stored; asked again next run)"
        )
    if run.not_cached:
        parts.append(f"{len(run.not_cached)} not in the cache (nothing stored)")
    if run.failed:
        parts.append(f"stopped: {run.failed}")
    if run.stopped:
        parts.append(f"stopped ({run.stopped})")
    if run.deferred:
        parts.append(f"{run.deferred} wait for a later run")
    return "; ".join(parts) if parts else None


def summary_lines(run: FilingSearchRun, *, listing: bool = False) -> list[str]:
    """The sweep's printed lines: one for the run and, with ``listing`` (``--filings-only``), one per search a
    dry run would make. PURE."""
    if run.status == STATUS_OFF:
        return [f"  filing search: off ({run.note})"]
    said = words(run)
    head = (
        f"  filing search: {run.differ} compan{'y' if run.differ == 1 else 'ies'} whose latest "
        f"Massive.com count differs, {run.owed} not searched yet"
    )
    if run.error:
        return [f"  filing search: {said}"]
    lines = [f"{head}{' · ' + said if said else ''}"]
    if listing:
        lines += [f"    would search {w}" for w in run.would_search]
    return lines


def report_lines(run: FilingSearchRun | None) -> list[str]:
    """The cron's printed line (``pipeline.vendor_share_evidence.report_lines``): one quiet line when anything
    was searched, failed or left for later; nothing on a quiet night or when off. Never a page."""
    if run is None or run.status in (STATUS_OFF, STATUS_NOT_RUN):
        return []
    said = words(run)
    return [f"Massive.com's numbers in SEC filings · {said}"] if said else []
