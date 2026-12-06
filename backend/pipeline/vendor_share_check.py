"""``pipeline.vendor_share_check`` — THE VENDOR SHARE SWEEP: read Massive.com's share count for every company
with a share count shown, and put it beside that count. Run by hand. DRY RUN by default.

Every platform share count is read from SEC filings by one reader. Massive.com's ticker overview states a count of
its own (``ingest/massive_reference.py``, ``weighted_shares_outstanding``). This CLI reads it per company, stores
the reading (``vendor_share_reading``, migration 0230) and prints what ``platform_values.vendor_check.compare``
says of each pair. EVIDENCE ONLY: it never writes, changes or approves a platform value, and nothing on the call
path, in replay or in editions reads a reading.

    python -m pipeline.vendor_share_check --limit 25                 # dry run: 25 vendor reads, the CSV, no row
    python -m pipeline.vendor_share_check --tickers PCG,NKE --apply  # store those companies' readings
    python -m pipeline.vendor_share_check --apply                    # every company (about 6 hours; resumable)
    python -m pipeline.vendor_share_check --no-live                  # the cache only, no vendor request

THE RULES (this docstring is the tool's contract):

- **Who is covered.** Every company whose share count the meters show today, read through
  ``platform_values.state.read_states`` (one batched read, never a per-company loop).
- **The symbol asked for is the company's own** (invariant 11): its vendor price symbol, else its ticker, written
  as Massive.com writes it (``massive_bars.massive_symbol``: the resolution the price feed uses). Nothing is
  searched or guessed; a company with no symbol the reader can ask for is listed as skipped, with the reason.
- **A dry run reads the vendor too.** It performs the vendor reads (cached per symbol and market day) and the
  comparison and writes the CSV, on a READ-ONLY connection: no database row. ``--apply`` stores each reading.
- **Resumable.** A company with a stored reading for today's market day is not read again. ``--apply`` commits
  per company, so a killed run keeps what it read; one reading per (company, vendor, day), so a re-run adds no row.
- **Polite.** The one Massive.com budget (>= 13 s between live requests, a 429 waits a minute): the full list is
  about 1,700 requests, about 6 hours. It REFUSES to start inside the nightly window (exit 75, nothing read) and
  re-checks before every read: on entering the window it stops cleanly (exit 75; what was read is kept).
- **One failed read stops the run** (exit 1) with what was read so far, as the stale-price evidence unit does:
  never a retry storm against the vendor. ``--no-live``: a company not in the cache is listed ``not_cached``.
- **No lock, no journal row.** It writes no fact, so it never takes the call-of-record lock or the fact-writer
  gate (a 6-hour hold would block a pass) and appends no ``data_repair`` row (that would start an editions repair
  trial). The share counts are read ONCE, at the start; a count that changes during a long run is compared as read.
- **No MASSIVE_API_KEY = nothing read** (the key's absence is the off switch).

The CSV (``--csv``, default ``data/vendor_share_check/``) has one line per covered company: the count shown, its
date, source and ADS fields, the vendor's count and read day, how the line was read (``this_run`` · ``stored_today``
· ``not_read`` · ``not_cached`` · ``skipped``), the outcome and the gap. The gap is signed: the count shown above
the vendor's is positive, in percent of the vendor's, both in the vendor's units. It never says which is right.

Exit codes: 0 done; 1 a vendor read failed (stopped; what was read is kept); 2 refused (a bad argument; nothing
read); 75 the nightly window (refused, or stopped on entering it).
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Protocol, TextIO
from uuid import UUID

import psycopg

from domain.market_time import market_now, market_today
from domain.platform_values import DerivedState
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from domain.splits import ListedSplit, listed_from_row
from ingest import CacheMiss
from ingest.massive_bars import massive_symbol
from ingest.massive_reference import (
    MassiveReferenceError,
    ShareOverview,
    default_reference_source,
    is_massive_symbol,
)
from pipeline.onboarding import window_bounds
from pipeline.schedule import parse_run_at
from platform_values import state as value_state
from platform_values.vendor_check import AGREES, DIFFERS, OUTCOMES, VendorCheck, compare
from repositories import platform_value_repo, split_repo, vendor_share_repo

NAME = "vendor_share_check"
EXIT_FAILED = 1
EXIT_REFUSED = 2
EXIT_BUSY = 75

_DEFAULT_DIR = Path(__file__).resolve().parents[2] / "data" / "vendor_share_check"
_ERROR_CLIP = 200
_GAPS_SHOWN = 20

# how one company's line was read (the CSV's ``read`` column)
READ_THIS_RUN = "this_run"
READ_STORED_TODAY = "stored_today"
READ_NOT_READ = "not_read"  # past --limit, or after the run stopped
READ_NOT_CACHED = "not_cached"  # --no-live and no cached answer
READ_SKIPPED = "skipped"  # no symbol the reader can ask for
READS = (READ_THIS_RUN, READ_STORED_TODAY, READ_NOT_READ, READ_NOT_CACHED, READ_SKIPPED)

SKIP_NO_SYMBOL = "no ticker or vendor price symbol on the security master"
SKIP_BAD_SYMBOL = "its symbol {s!r} is not one the Massive.com reader can ask for"

CSV_FIELDS = (
    "ticker",
    "security_id",
    "symbol",
    "stored_shares",
    "as_of",
    "source",
    "source_ref",
    "value_state",
    "ads_ratio_status",
    "ads_shares_per_ads",
    "ads_ratio_changes_on",
    "count_basis_date",
    "vendor_shares",
    "vendor_listed",
    "vendor_type",
    "vendor_active",
    "read_on",
    "read",
    "outcome",
    "stored_in_vendor_units",
    "gap_pct",
    "note",
)


class ShareSource(Protocol):
    def share_overview(self, symbol: str, *, day: date, allow_live: bool) -> ShareOverview: ...


@dataclass
class Company:
    """One covered company: its master symbols, its share-count state and listed splits (read once), its latest
    stored reading, and what this run made of it."""

    security_id: UUID
    ticker: str | None
    symbol: str | None  # the Massive.com symbol to ask for; None = skipped
    state: DerivedState
    splits: list[ListedSplit]
    reading: Mapping[str, Any] | None = None
    read: str = READ_NOT_READ
    note: str | None = None
    check: VendorCheck | None = None

    @property
    def label(self) -> str:
        return self.ticker or str(self.security_id)


@dataclass
class Report:
    """One run. ``failed`` = the read failure that stopped it (key-free); ``stopped`` = why it stopped early for
    the nightly window; ``stored`` = rows written (``--apply``)."""

    day: date
    apply: bool
    companies: list[Company] = field(default_factory=list)
    failed: str | None = None
    stopped: str | None = None
    stored: int = 0


def resolve_symbol(ticker: str | None, price_symbol: str | None) -> tuple[str | None, str | None]:
    """``(the Massive.com symbol to ask for, None)`` or ``(None, why the company is skipped)``. The company's own
    vendor price symbol, else its ticker (the price feed's resolution), exact: nothing is searched. PURE.
    """
    sym = massive_symbol(price_symbol or ticker)
    if sym is None:
        return None, SKIP_NO_SYMBOL
    if not is_massive_symbol(sym):
        return None, SKIP_BAD_SYMBOL.format(s=sym)
    return sym, None


def covered(conn: psycopg.Connection, day: date) -> list[Company]:
    """Every company whose share count the meters show on ``day``, by ticker: a fixed number of reads (the
    companies with a stored count on or before ``day``, their states through ``read_states``, their master rows,
    their split lists, their latest readings). Read-only."""
    ids = platform_value_repo.share_counts_dated_before(conn, day + timedelta(days=1), asof=day)
    states = value_state.read_states(conn, ids, "shares_outstanding", asof=day)
    shown = [sid for sid in ids if states[sid].meter_value is not None]
    if not shown:
        return []
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, ticker, price_symbol FROM security_master WHERE id = ANY(%s)", (shown,)
        )
        master = {r["id"]: r for r in cur.fetchall()}
    splits: dict[UUID, list[ListedSplit]] = {}
    for v in split_repo.latest_versions(conn, tenant_id=DATA_TENANT_ID, security_ids=shown):
        splits.setdefault(v.security_id, []).append(listed_from_row(v.model_dump()))
    readings = vendor_share_repo.latest_readings(conn, shown)
    out: list[Company] = []
    for sid in shown:
        m = master.get(sid)
        if m is None:
            continue
        symbol, why = resolve_symbol(m["ticker"], m["price_symbol"])
        c = Company(
            security_id=sid,
            ticker=m["ticker"],
            symbol=symbol,
            state=states[sid],
            splits=splits.get(sid, []),
            reading=readings.get(sid),
        )
        if symbol is None:
            c.read, c.note = READ_SKIPPED, why
        out.append(c)
    out.sort(key=lambda c: (c.ticker or "", str(c.security_id)))
    return out


def _reading(symbol: str, day: date, found: ShareOverview) -> dict[str, Any]:
    """One overview answer as a ``vendor_share_reading`` row's fields (a symbol not listed carries nothing)."""
    o = found.overview
    return {
        "symbol": symbol,
        "read_on": day,
        "listed": o is not None,
        "type": o.type if o is not None else None,
        "active": o.active if o is not None else None,
        "weighted_shares": found.weighted_shares if o is not None else None,
    }


def _failure(e: BaseException) -> str:
    """A read failure in key-free words: the reader's own message (scrubbed there), else the error's type only."""
    if isinstance(e, MassiveReferenceError):
        return " ".join(str(e).split())[:_ERROR_CLIP]
    return type(e).__name__


def run(
    conn: psycopg.Connection,
    companies: Sequence[Company],
    source: ShareSource,
    *,
    day: date,
    apply: bool,
    allow_live: bool,
    limit: int | None,
    threshold_pct: float,
    window: Callable[[], str | None] = lambda: None,
) -> Report:
    """Read what is owed and compare every company. A company with a reading for ``day`` is not read again; at
    most ``limit`` companies are read; ``window()`` (why the run must stop now, or None) is asked before every
    read. With ``apply`` each reading is appended and COMMITTED before the next read. Never raises for a failed
    read: the first one stops the reads (``Report.failed``)."""
    report = Report(day=day, apply=apply, companies=list(companies))
    reads = 0
    for c in report.companies:
        if c.symbol is None:
            continue
        if c.reading is not None and c.reading["read_on"] == day:
            c.read = READ_STORED_TODAY
            continue
        if limit is not None and reads >= limit:
            c.note = "past --limit"
            continue
        if report.failed is not None or report.stopped is not None:
            c.note = "the run stopped before this company"
            continue
        why = window()
        if why is not None:
            report.stopped = why
            c.note = "the run stopped before this company"
            continue
        reads += 1
        try:
            found = source.share_overview(c.symbol, day=day, allow_live=allow_live)
        except CacheMiss:
            c.read, c.note = READ_NOT_CACHED, "no cached vendor answer for today (--no-live)"
            continue
        except (
            Exception
        ) as e:  # noqa: BLE001 — one failed read stops the reads, never a retry storm
            report.failed = _failure(e)
            c.note = f"the read failed: {report.failed}"
            continue
        c.reading, c.read = _reading(c.symbol, day, found), READ_THIS_RUN
        if apply:
            wrote = vendor_share_repo.append_reading(conn, security_id=c.security_id, **c.reading)
            conn.commit()  # per company: a killed run keeps what it read
            report.stored += int(wrote)
    for c in report.companies:
        c.check = compare(c.state, c.splits, c.reading, today=day, threshold_pct=threshold_pct)
    return report


# --- the words ------------------------------------------------------------------------------------------------


def _n(v: Any) -> str:
    """A count for a person: 2,680,110,496 (a fraction to one decimal)."""
    if v is None:
        return ""
    f = float(v)
    return f"{f:,.0f}" if f == int(f) else f"{f:,.1f}"


def _plain(v: Any) -> str:
    """A count for the CSV: no separators, exact when whole."""
    if v is None:
        return ""
    f = float(v)
    return str(int(f)) if f == int(f) else repr(f)


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def csv_rows(report: Report) -> list[dict[str, str]]:
    """The CSV's lines, one per covered company. PURE."""
    rows = []
    for c in report.companies:
        shown = c.state.meter_value or {}
        r, k = c.reading or {}, c.check
        note = c.note or (k.reason if k is not None else None)
        rows.append(
            {
                "ticker": _cell(c.ticker),
                "security_id": str(c.security_id),
                "symbol": _cell(c.symbol),
                "stored_shares": _plain(shown.get("shares")),
                "as_of": _cell(shown.get("valid_from")),
                "source": _cell(shown.get("source")),
                "source_ref": _cell(shown.get("source_ref")),
                "value_state": str(c.state.state.value),
                "ads_ratio_status": _cell(shown.get("ads_ratio_status")),
                "ads_shares_per_ads": _cell(
                    shown.get("ads_shares_per_ads")
                    if shown.get("ads_shares_per_ads") is not None
                    else shown.get("ads_ratio")
                ),
                "ads_ratio_changes_on": _cell(shown.get("ads_ratio_changes_on")),
                "count_basis_date": _cell(shown.get("count_basis_date")),
                "vendor_shares": _plain(r.get("weighted_shares")),
                "vendor_listed": _cell(r.get("listed")),
                "vendor_type": _cell(r.get("type")),
                "vendor_active": _cell(r.get("active")),
                "read_on": _cell(r.get("read_on")),
                "read": c.read,
                "outcome": k.outcome if k is not None else "",
                "stored_in_vendor_units": _plain(k.stored) if k is not None else "",
                "gap_pct": f"{k.gap_pct:.4f}" if k is not None and k.gap_pct is not None else "",
                "note": " ".join((note or "").split()),
            }
        )
    return rows


def write_csv(report: Report, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        w.writerows(csv_rows(report))


def summary_lines(report: Report, *, threshold_pct: float) -> list[str]:
    """The printed summary: how each company was read, the outcomes of those with a reading in hand, the largest
    gaps. PURE."""
    cs = report.companies
    by_read = Counter(c.read for c in cs)
    lines = [
        f"{NAME}: {len(cs)} companies with a share count shown · market day {report.day.isoformat()}",
        "  read: " + " · ".join(f"{k} {by_read[k]}" for k in READS if by_read[k]),
    ]
    judged = [c for c in cs if c.reading is not None and c.check is not None]
    by_outcome = Counter(c.check.outcome for c in judged)  # type: ignore[union-attr]
    lines.append(
        f"  outcomes of the {len(judged)} with a reading (threshold {threshold_pct:g}%): "
        + (" · ".join(f"{k} {by_outcome[k]}" for k in OUTCOMES if by_outcome[k]) or "none")
    )
    kinds = Counter(
        f"{c.check.outcome}: {c.check.kind}"  # type: ignore[union-attr]
        for c in judged
        if c.check.outcome not in (AGREES, DIFFERS)  # type: ignore[union-attr]
    )
    for k, n in sorted(kinds.items()):
        lines.append(f"    {k} {n}")
    differs = sorted(
        (c for c in judged if c.check.outcome == DIFFERS),  # type: ignore[union-attr]
        key=lambda c: -abs(c.check.gap_pct or 0.0),  # type: ignore[union-attr]
    )
    if differs:
        lines.append(
            f"  largest gaps (shown vs Massive.com, the vendor's units; neither is called right), "
            f"{min(len(differs), _GAPS_SHOWN)} of {len(differs)}:"
        )
        for c in differs[:_GAPS_SHOWN]:
            k = c.check
            assert k is not None and k.gap_pct is not None
            lines.append(
                f"    {c.label:<8} {k.gap_pct:+9.2f}%  shown {_n(k.stored)}  vendor {_n(k.vendor)}"
            )
    skipped = [c for c in cs if c.read == READ_SKIPPED]
    if skipped:
        lines.append(f"  skipped (no symbol to ask for), {len(skipped)}:")
        for c in skipped[:_GAPS_SHOWN]:
            lines.append(f"    {c.label}: {c.note}")
        if len(skipped) > _GAPS_SHOWN:
            lines.append(f"    +{len(skipped) - _GAPS_SHOWN} more (see the CSV)")
    if report.apply:
        lines.append(f"  stored: {report.stored} reading(s) written")
    else:
        lines.append("  DRY RUN: no reading was stored (--apply stores them)")
    if report.failed:
        lines.append(f"  STOPPED: a vendor read failed ({report.failed}); the rest were not read")
    if report.stopped:
        lines.append(f"  STOPPED: {report.stopped}; the rest were not read")
    return lines


# --- the CLI --------------------------------------------------------------------------------------------------


def _inside_the_window() -> str | None:
    """Why the sweep may not read now (inside the nightly window), or None (``fill_price_gaps``'s rule)."""
    s = get_settings()
    bounds = window_bounds(
        market_now(),
        run_at=parse_run_at(s.cron_run_at),
        before_min=s.onboard_window_before_min,
        after_min=s.onboard_window_after_min,
    )
    if bounds is None:
        return None
    start, end = bounds
    return f"inside the nightly window ({start:%H:%M}-{end:%H:%M}); run it after {end:%H:%M}"


def _tickers(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    return [t.strip().upper() for t in raw.split(",") if t.strip()]


def main(argv: list[str] | None = None, *, out: TextIO | None = None) -> int:
    from db.session import connect

    out = out or sys.stdout
    p = argparse.ArgumentParser(
        prog=f"python -m pipeline.{NAME}",
        description="Read Massive.com's share count for every company with a share count shown and compare the "
        "two (steward evidence only: it never changes a platform value). Dry run by default: the vendor is "
        "read and the CSV written, but no database row. The vendor allows about one request every 13 seconds, so "
        "the full list (about 1,700 companies) takes about 6 hours; a run is resumable, and --limit or "
        "--tickers bounds it. Refuses inside the nightly window.",
    )
    p.add_argument("--apply", action="store_true", help="store the readings (default: dry run)")
    p.add_argument(
        "--limit", type=int, default=None, help="read at most N companies this run (by ticker)"
    )
    p.add_argument(
        "--tickers", default=None, help="only these companies: master tickers, comma-separated"
    )
    p.add_argument("--no-live", action="store_true", help="the cache only (no Massive.com request)")
    p.add_argument(
        "--csv",
        type=Path,
        default=None,
        help="where the CSV goes (default: data/vendor_share_check/<market day>.<mode>.csv)",
    )
    args = p.parse_args(argv)
    if args.limit is not None and args.limit < 0:
        print(f"{NAME}: REFUSED: --limit must be 0 or more (nothing was read)", file=out)
        return EXIT_REFUSED
    want = _tickers(args.tickers)
    if want is not None and not want:
        print(f"{NAME}: REFUSED: --tickers names no ticker (nothing was read)", file=out)
        return EXIT_REFUSED
    why = _inside_the_window()
    if why is not None:
        print(f"{NAME}: REFUSED, {why}. Nothing was read or written (exit {EXIT_BUSY})", file=out)
        return EXIT_BUSY
    source = default_reference_source()
    if source is None:
        print(
            f"{NAME}: no MASSIVE_API_KEY — nothing to read. Nothing was read or written.", file=out
        )
        return 0
    s = get_settings()
    threshold = float(s.vendor_share_check_threshold_pct)
    day = market_today()
    mode = "APPLY" if args.apply else "DRY-RUN (read-only connection; no reading stored)"
    print(f"{NAME} · {mode} · market day {day.isoformat()}", file=out)
    conn = connect()
    try:
        conn.read_only = not args.apply  # a dry run PHYSICALLY cannot write
        companies = covered(conn, day)
        conn.rollback()  # the reads are done: no transaction is held across the vendor reads
        if want is not None:
            known = {c.ticker for c in companies}
            unknown = [t for t in want if t not in known]
            if unknown:
                print(
                    f"{NAME}: REFUSED: no company with a share count shown has the ticker "
                    f"{', '.join(unknown)} (an exact master ticker; nothing was read)",
                    file=out,
                )
                return EXIT_REFUSED
            companies = [c for c in companies if c.ticker in set(want)]
        report = run(
            conn,
            companies,
            source,
            day=day,
            apply=args.apply,
            allow_live=not args.no_live,
            limit=args.limit,
            threshold_pct=threshold,
            window=_inside_the_window,
        )
    finally:
        conn.rollback()
        conn.close()
    path = (
        args.csv or _DEFAULT_DIR / f"{day.isoformat()}.{'apply' if args.apply else 'dry-run'}.csv"
    )
    write_csv(report, path)
    for line in summary_lines(report, threshold_pct=threshold):
        print(line, file=out)
    print(f"  CSV: {path}", file=out)
    if report.failed:
        return EXIT_FAILED
    if report.stopped:
        return EXIT_BUSY
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
