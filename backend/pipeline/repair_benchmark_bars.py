"""Append corrected versions of price bars a market-hours pull froze, for explicitly named dates
only.

``--dates`` repairs the benchmarks; ``--bars TICKER:DATE`` or ``--ticker T --dates`` repairs named
pairs on any security. Each bar is re-pulled live into a throwaway cache and appended (never
updated) when any OHLCV field differs; a bar whose neighbors disagree with the vendor is reported
``basis_differs``. The scope guard refuses unsettled or weekend dates. Dry run by default;
``--apply`` takes the repair lock.
"""

from __future__ import annotations

import argparse
import json
import logging
import tempfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from db.clock import db_now
from db.session import DEFAULT_TENANT_ID, connect
from domain.market_time import market_tz
from domain.settings import get_settings
from ingest.prices.eod_loader import ingest_prices
from ingest.prices.ingest_security import _moved
from ingest.prices.settle import is_settled, settle_instant
from ingest.prices.source import DEFAULT_RANGE as NIGHTLY_RANGE
from ingest.prices.source import PriceSource, YahooPriceSource
from ingest.prices.vendor_read import protected_closes
from pipeline.ingest_benchmarks import DEFAULT_RANGE
from pipeline.run_lock import EXIT_ALREADY_RUNNING, PassAlreadyRunning, acquire_repair_lock
from repositories import data_repair_repo
from repositories.price_feed_repo import limited_history_marks
from securities.benchmarks import BENCHMARKS, benchmark_ids

_log = logging.getLogger("alphadeck.repair_benchmark_bars")

FIELDS: tuple[str, ...] = ("open", "high", "low", "close", "volume")

# Per-bar outcomes. APPEND: the stored version differs from the vendor's bar, so the vendor's is appended
# as a new version. MATCHES: already equal within the restatement tolerance, nothing to do. NO_VENDOR_BAR:
# the vendor has no bar for the date (a holiday, a gap), reported and skipped. REFUSED_CLOSE: the vendor sent
# one whose close is zero or less, which the reader refuses (``ingest/prices/refused_close.py``). NO_STORED_BAR: nothing is
# stored for the date; a hole is a backfill, not a repair, so it is skipped.
APPEND = "append"
MATCHES = "matches"
NO_VENDOR_BAR = "no_vendor_bar"
REFUSED_CLOSE = "refused_close"
NO_STORED_BAR = "no_stored_bar"
# BASIS_DIFFERS: the bar differs, but a NEIGHBOR's stored close disagrees with the vendor's too — the vendor
# tape is on another basis (a split re-base); appending would plant a mixed-basis bar, so it is skipped.
BASIS_DIFFERS = "basis_differs"
# PROTECTED: the bar differs, but it is a protected Massive.com bar (``ingest/prices/vendor_read.py``), which
# the vendor's never replaces.
PROTECTED = "protected"
ACTIONS: tuple[str, ...] = (
    APPEND,
    MATCHES,
    NO_VENDOR_BAR,
    REFUSED_CLOSE,
    NO_STORED_BAR,
    BASIS_DIFFERS,
    PROTECTED,
)

# The basis check (module docstring): neighbors within this many calendar days, and the relative close gap
# above which a neighbor says "another basis". 5%: a split moves every bar by its factor (>= 25% for 5:4),
# a settled close is revised by a fraction of a percent.
_BASIS_SPAN_DAYS = 7
_BASIS_TOL = 0.05

EXIT_REFUSED = 2  # the scope guard said no (argparse's usage-error code); nothing was written

RULE = "q3-benchmark-frozen-intraday"
RULE_BARS = "pre-settle-only-version"  # the explicit-pairs mode (2026-10-21)

MODE_BENCHMARKS = "benchmarks"
MODE_BARS = "bars"

# Provenance lives beside the backfills' / annotations' (the repo's gitignored data/ == the container's /data).
_DEFAULT_LOG_DIR = Path(__file__).resolve().parents[2] / "data" / "repairs"


class ScopeRefused(ValueError):
    """The scope guard refused the request; ``reasons`` lists every refusal (one line per date)."""

    def __init__(self, reasons: list[str]) -> None:
        self.reasons = reasons
        super().__init__("; ".join(reasons))


@dataclass(frozen=True)
class BarRepair:
    """One (benchmark, date): the latest stored version, the vendor's current bar, and the outcome.

    ``stored`` is the latest stored version (OHLCV + ``recorded_at`` + ``versions``, the count of versions
    held for the date); ``vendor`` is the vendor's bar (the row ``--apply`` writes); ``changed`` names the
    fields that differ (``APPEND`` only)."""

    ticker: str
    security_id: UUID
    d: date
    action: str
    stored: dict[str, Any] | None
    vendor: dict[str, Any] | None
    changed: tuple[str, ...] = ()
    # BASIS_DIFFERS only: the neighbor that disagreed — "<date> stored <close> vs vendor <close>"
    basis: str | None = None


@dataclass(frozen=True)
class Target:
    """One security to repair: its label (the master ticker — with the id's first 8 hex when several rows
    share the ticker), its id, the VENDOR symbol it is priced under (``price_symbol or ticker``, the
    nightly's rule) and the session dates named for it."""

    ticker: str
    security_id: UUID
    symbol: str
    dates: tuple[date, ...]


@dataclass
class RepairResult:
    """One invocation's outcome. ``recorded_at`` is the stamp the appended versions carry (``--apply`` with
    something to append); ``fetch_errors`` maps a ticker to its failed vendor pull (on ``--apply`` any such
    error means NOTHING was written); ``missing`` lists tickers with no master row. ``mode`` is
    ``benchmarks`` (``--dates``: SPY/IWM) or ``bars`` (explicit ``pairs``); ``range_`` the vendor range.
    """

    dates: list[date]
    applied: bool
    bars: list[BarRepair] = field(default_factory=list)
    appended: int = 0
    recorded_at: datetime | None = None
    fetch_errors: dict[str, str] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    mode: str = MODE_BENCHMARKS
    pairs: list[tuple[str, date]] = field(default_factory=list)
    range_: str = DEFAULT_RANGE
    # 0056 — security_id -> the operator's KNOWN FEED LIMITATION note ("marked <date>: <reason>") for the
    # targets marked "limited history": their no_vendor_bar is expected, and the report says so
    limitations: dict[UUID, str] = field(default_factory=dict)

    def count(self, action: str) -> int:
        return sum(1 for b in self.bars if b.action == action)

    def limited(self, b: BarRepair) -> str | None:
        """The limitation note for ``b`` when it is a NO_VENDOR_BAR on a marked name, else None."""
        return self.limitations.get(b.security_id) if b.action == NO_VENDOR_BAR else None


# --- the scope guard (pure) ------------------------------------------------------------------------------


def scope_refusals(dates: Sequence[date], *, now: datetime) -> list[str]:
    """PURE: every reason the guard refuses ``dates`` at ``now`` (an AWARE instant); empty =
    allowed.

    Refuses an empty list, and per date: a weekend (no session), today or later in market time (the
    newest bars are the nightly leg's), and a session that has not settled by ``now``."""
    if not dates:
        return [
            "no dates given: pass --dates YYYY-MM-DD[,YYYY-MM-DD...] (the repair never defaults to a range)"
        ]
    today = now.astimezone(market_tz()).date()
    out: list[str] = []
    for d in sorted(set(dates)):
        why: list[str] = []
        if d.weekday() >= 5:
            why.append("a weekend date (no session)")
        if d >= today:
            why.append(f"today or later (market today is {today})")
        if not is_settled(d, now=now):
            why.append(f"not settled (its close settles at {settle_instant(d).isoformat()})")
        if why:
            out.append(f"{d}: " + "; ".join(why))
    return out


# --- reads + the planner -----------------------------------------------------------------------------------


def stored_versions(
    conn: psycopg.Connection,
    security_id: UUID,
    dates: Iterable[date],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> dict[date, dict[str, Any]]:
    """The latest stored version per requested date (OHLCV + ``recorded_at``) and how many versions the
    date holds. The SAME latest-version pick as the as-of read (``recorded_at DESC, id DESC``)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (d) d, open, high, low, close, volume, recorded_at, "
            "count(*) OVER (PARTITION BY d) AS versions FROM fact_price_eod "
            "WHERE tenant_id = %s AND security_id = %s AND d = ANY(%s) "
            "ORDER BY d, recorded_at DESC, id DESC",
            (tenant_id, security_id, list(dates)),
        )
        return {r["d"]: dict(r) for r in cur.fetchall()}


def plan_repairs(
    ticker: str,
    security_id: UUID,
    dates: Iterable[date],
    *,
    vendor: list[dict[str, Any]],
    stored: dict[date, dict[str, Any]],
) -> list[BarRepair]:
    """PURE: the outcome per requested date. A bar is APPENDed only when the vendor has one, the store has
    one, and at least one OHLCV field moved beyond the restatement tolerance (``_moved``). ``vendor`` is the
    pull as the source returned it: it names the days whose close was refused."""
    refused = set(getattr(vendor, "refused_closes", ()))
    by_d = {r["d"]: r for r in vendor}
    out: list[BarRepair] = []
    for d in sorted(set(dates)):
        v, s = by_d.get(d), stored.get(d)
        if v is None:
            action = REFUSED_CLOSE if d in refused else NO_VENDOR_BAR
            out.append(BarRepair(ticker, security_id, d, action, s, None))
        elif s is None:
            out.append(BarRepair(ticker, security_id, d, NO_STORED_BAR, None, v))
        else:
            changed = tuple(f for f in FIELDS if _moved(v, s, f))
            out.append(
                BarRepair(ticker, security_id, d, APPEND if changed else MATCHES, s, v, changed)
            )
    return out


def neighbor_dates(d: date, vendor: list[dict[str, Any]], *, exclude: Iterable[date]) -> list[date]:
    """PURE: the vendor's session dates within ``_BASIS_SPAN_DAYS`` of ``d`` — the basis check's
    neighbors — leaving out ``d`` and every date being repaired (an early pull is not a reference).
    """
    skip = set(exclude) | {d}
    return sorted(
        r["d"] for r in vendor if r["d"] not in skip and abs((r["d"] - d).days) <= _BASIS_SPAN_DAYS
    )


def basis_disagreement(
    neighbors: Iterable[date],
    *,
    vendor: list[dict[str, Any]],
    stored: dict[date, dict[str, Any]],
) -> str | None:
    """PURE: the first neighbor whose stored latest close and the vendor's differ by more than
    ``_BASIS_TOL`` (relative) — the vendor tape is on another basis — as ``"<date> stored <c> vs vendor
    <c>"``; None when every comparable neighbor agrees (or none is comparable: no evidence of a re-base).
    """
    by_d = {r["d"]: r for r in vendor}
    for n in sorted(neighbors):
        v, s = by_d.get(n), stored.get(n)
        if v is None or s is None or v.get("close") is None or s.get("close") is None:
            continue  # quiet: no close on one side, so nothing to compare
        vc, sc = float(v["close"]), float(s["close"])
        if sc == 0 or abs(vc / sc - 1.0) > _BASIS_TOL:
            return f"{n} stored {sc:.6f} vs vendor {vc:.6f}"
    return None


def resolve_targets(
    conn: psycopg.Connection,
    pairs: Sequence[tuple[str, date]],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> tuple[list[Target], list[str]]:
    """The explicit pairs -> one ``Target`` per master row carrying each ticker (READ-ONLY: a repair never
    resolves or seeds a security), with the dates named for that ticker, plus the tickers no row carries.
    The vendor symbol is ``price_symbol or ticker`` — what the nightly price leg pulls it under."""
    dates_by_ticker: dict[str, set[date]] = {}
    for t, d in pairs:
        dates_by_ticker.setdefault(t, set()).add(d)
    targets: list[Target] = []
    missing: list[str] = []
    with conn.cursor() as cur:
        for t in sorted(dates_by_ticker):
            cur.execute(
                "SELECT id, ticker, price_symbol FROM security_master "
                "WHERE tenant_id = %s AND ticker = %s ORDER BY recorded_at, id",
                (tenant_id, t),
            )
            rows = cur.fetchall()
            if not rows:
                missing.append(t)
            for r in rows:
                label = t if len(rows) == 1 else f"{t} ({str(r['id'])[:8]})"
                targets.append(
                    Target(
                        label,
                        r["id"],
                        r["price_symbol"] or r["ticker"],
                        tuple(sorted(dates_by_ticker[t])),
                    )
                )
    return targets, missing


def _pull(
    targets: Iterable[Target], source: PriceSource | None, *, range_: str = DEFAULT_RANGE
) -> tuple[dict[str, list[dict]], dict[str, str]]:
    """The vendor's current bars per vendor SYMBOL (live, force-refreshed) + the pulls that failed, keyed by
    the target's ticker label. With no injected ``source`` the Yahoo adapter writes its cache into a
    throwaway temp dir, removed on return — the shared price cache is never touched."""
    bars: dict[str, list[dict]] = {}
    errors: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="alphadeck-q3-") as tmp:
        src = source or YahooPriceSource(cache_dir=Path(tmp), range_=range_)
        for t in targets:
            if t.symbol in bars:
                continue  # quiet: another target already pulled this symbol
            try:
                bars[t.symbol] = src.get_bars(t.symbol, allow_live=True, force_refresh=True)
            except Exception as e:  # noqa: BLE001 — fail-visible: reported; --apply writes nothing
                errors[t.ticker] = f"{type(e).__name__}: {e}"
    return bars, errors


def _count_stamped(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    dates: Iterable[date],
    stamp: datetime,
    *,
    tenant_id: UUID,
) -> int:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM fact_price_eod WHERE tenant_id = %s AND security_id = ANY(%s) "
            "AND d = ANY(%s) AND recorded_at = %s",
            (tenant_id, list(security_ids), list(dates), stamp),
        )
        return cur.fetchone()["n"]


# --- the run -----------------------------------------------------------------------------------------------


def repair_benchmark_bars(
    conn: psycopg.Connection,
    dates: Sequence[date],
    *,
    apply: bool = False,
    source: PriceSource | None = None,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    now: datetime | None = None,
) -> RepairResult:
    """Plan (with ``apply``, append) corrected versions for ``dates`` across the benchmarks.

    Raises ``ScopeRefused`` before anything else. ``now`` (aware) is the guard's clock and the
    versions' ``recorded_at``; default the database clock. Caller owns the connection and, for
    ``apply``, the lock. ``apply`` commits only when the stamped count matches; a failed vendor pull
    for any target writes nothing (``fetch_errors`` says which)."""
    started = datetime.now(timezone.utc)
    if not dates:
        raise ScopeRefused(scope_refusals(dates, now=started))
    guard_now = now or db_now(conn)
    conn.rollback()
    refusals = scope_refusals(dates, now=guard_now)
    if refusals:
        raise ScopeRefused(refusals)
    wanted = sorted(set(dates))
    result = RepairResult(dates=wanted, applied=apply, started_at=started)

    ids = benchmark_ids(conn, tenant_id=tenant_id)  # read-only: a repair never seeds the master
    conn.rollback()  # no transaction stays open across the network pull
    result.missing = [t for t in BENCHMARKS if t not in ids]
    targets = [Target(t, sid, t, tuple(wanted)) for t, sid in ids.items()]
    return _run(conn, targets, result, source=source, tenant_id=tenant_id, now=now)


def repair_bars(
    conn: psycopg.Connection,
    pairs: Sequence[tuple[str, date]],
    *,
    apply: bool = False,
    source: PriceSource | None = None,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    now: datetime | None = None,
) -> RepairResult:
    """The same repair for explicit ``(ticker, date)`` pairs on any security: tickers resolved
    read-only in the master, each priced under its nightly vendor symbol and range, only the named
    pairs compared. Same contract as ``repair_benchmark_bars``."""
    started = datetime.now(timezone.utc)
    dates = [d for _, d in pairs]
    if not pairs:
        raise ScopeRefused(
            [
                "no bars given: pass --bars TICKER:YYYY-MM-DD[,...] or --ticker T --dates YYYY-MM-DD[,...]"
            ]
        )
    guard_now = now or db_now(conn)
    conn.rollback()
    refusals = scope_refusals(dates, now=guard_now)
    if refusals:
        raise ScopeRefused(refusals)
    result = RepairResult(
        dates=sorted(set(dates)),
        applied=apply,
        started_at=started,
        mode=MODE_BARS,
        pairs=sorted(set(pairs)),
        range_=NIGHTLY_RANGE,
    )
    targets, result.missing = resolve_targets(conn, pairs, tenant_id=tenant_id)
    conn.rollback()  # no transaction stays open across the network pull
    return _run(conn, targets, result, source=source, tenant_id=tenant_id, now=now)


def _run(
    conn: psycopg.Connection,
    targets: list[Target],
    result: RepairResult,
    *,
    source: PriceSource | None,
    tenant_id: UUID,
    now: datetime | None,
) -> RepairResult:
    """Both modes' shared body: pull, plan (with the basis check), and with ``result.applied`` append."""
    apply = result.applied
    wanted = result.dates
    # 0056 — the targets' known feed limitations, read once (read-only) before the pull
    result.limitations = {
        sid: f"marked {mark.created_at.date().isoformat()}: {mark.reason}"
        for sid, mark in limited_history_marks(
            conn, {t.security_id for t in targets}, tenant_id=tenant_id
        ).items()
    }
    conn.rollback()  # no transaction stays open across the network pull
    vendor, result.fetch_errors = _pull(targets, source, range_=result.range_)

    try:
        # read AFTER the pull: the stamp never predates the bars being in hand
        stamp = now or db_now(conn)
        for t in targets:
            if t.ticker in result.fetch_errors:
                continue  # quiet: listed under fetch_errors; --apply then writes nothing
            bars = vendor[t.symbol]
            stored = stored_versions(conn, t.security_id, t.dates, tenant_id=tenant_id)
            kept = protected_closes(conn, t.security_id, tenant_id=tenant_id)
            planned = [
                replace(b, action=PROTECTED) if b.action == APPEND and b.d in kept else b
                for b in plan_repairs(t.ticker, t.security_id, t.dates, vendor=bars, stored=stored)
            ]
            # the BASIS check: a bar to append whose neighbors disagree with the vendor is another basis
            near = {
                b.d: neighbor_dates(b.d, bars, exclude=t.dates)
                for b in planned
                if b.action == APPEND
            }
            ref = stored_versions(
                conn,
                t.security_id,
                sorted({n for ns in near.values() for n in ns}),
                tenant_id=tenant_id,
            )
            for b in planned:
                why = (
                    basis_disagreement(near[b.d], vendor=bars, stored=ref)
                    if b.action == APPEND
                    else None
                )
                result.bars.append(
                    BarRepair(
                        b.ticker,
                        b.security_id,
                        b.d,
                        BASIS_DIFFERS,
                        b.stored,
                        b.vendor,
                        b.changed,
                        why,
                    )
                    if why
                    else b
                )
        todo = [b for b in result.bars if b.action == APPEND]
        if apply and todo and not result.fetch_errors:
            for b in todo:  # the restatement writer: valid_from = d, an INSERT stamped now
                result.appended += ingest_prices(
                    conn, b.security_id, [b.vendor], tenant_id=tenant_id, recorded_at=stamp
                )
            landed = _count_stamped(
                conn, {b.security_id for b in todo}, wanted, stamp, tenant_id=tenant_id
            )
            if landed != len(todo) or result.appended != len(todo):
                raise RuntimeError(
                    f"stamped-row count mismatch (planned {len(todo)}, wrote {result.appended}, "
                    f"found {landed}) — ROLLED BACK, nothing written"
                )
            conn.commit()
            result.recorded_at = stamp
        else:
            conn.rollback()
    except BaseException:
        conn.rollback()
        result.appended = 0
        raise
    result.finished_at = datetime.now(timezone.utc)
    return result


# --- provenance + report -----------------------------------------------------------------------------------


def _jsonable(x: Any) -> Any:
    if isinstance(x, datetime):
        return x.isoformat()
    if isinstance(x, date):
        return x.isoformat()
    if x is None or isinstance(x, (bool, int, str)):
        return x
    return float(x)  # Decimal / float


def _bar_json(bar: dict[str, Any] | None, *, extra: tuple[str, ...] = ()) -> dict[str, Any] | None:
    if bar is None:
        return None
    return {k: _jsonable(bar.get(k)) for k in (*FIELDS, *extra)}


def build_payload(result: RepairResult) -> dict[str, Any]:
    """The provenance payload — PURE (no I/O)."""
    bars_mode = result.mode == MODE_BARS
    return {
        "kind": "repair_price_bars" if bars_mode else "repair_benchmark_bars",
        "rule": f"{RULE_BARS if bars_mode else RULE}@{get_settings().image_sha or 'unknown'}",
        "applied": result.applied,
        "dates": [d.isoformat() for d in result.dates],
        "pairs": [{"ticker": t, "d": d.isoformat()} for t, d in result.pairs],
        "started_at": _jsonable(result.started_at),
        "finished_at": _jsonable(result.finished_at),
        "recorded_at": _jsonable(result.recorded_at),
        "vendor": {"source": "yahoo chart (PriceSource seam)", "range": result.range_},
        "summary": {
            "appended": result.appended,
            **{a: result.count(a) for a in ACTIONS},
        },
        "appended": [
            {
                "ticker": b.ticker,
                "security_id": str(b.security_id),
                "d": b.d.isoformat(),
                "valid_from": b.d.isoformat(),
                "recorded_at": _jsonable(result.recorded_at),
                "changed": list(b.changed),
                "old": _bar_json(b.stored, extra=("recorded_at", "versions")),
                "new": _bar_json(b.vendor),
            }
            for b in result.bars
            if b.action == APPEND and result.recorded_at is not None
        ],
        "skipped": [
            {"ticker": b.ticker, "d": b.d.isoformat(), "reason": b.action}
            | ({"basis": b.basis} if b.basis else {})
            | ({"feed_limitation": result.limited(b)} if result.limited(b) else {})
            for b in result.bars
            if b.action != APPEND
        ],
        "fetch_errors": result.fetch_errors,
        ("missing_tickers" if bars_mode else "missing_benchmarks"): result.missing,
    }


def write_payload(payload: dict[str, Any], base_dir: Path | None = None) -> Path | None:
    """Write the provenance JSON to ``<base>/<utc-timestamp>-benchmark-bars.json`` (the explicit-pairs
    mode: ``-price-bars.json``); return the path, or ``None`` fail-open (the committed appends ARE the
    repair; a provenance fault is logged, never raised).
    """
    try:
        run_dir = base_dir or _DEFAULT_LOG_DIR
        run_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        suffix = "price-bars" if payload.get("kind") == "repair_price_bars" else "benchmark-bars"
        path = run_dir / f"{stamp}-{suffix}.json"
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path
    except Exception:  # noqa: BLE001  # quiet: the repair journal row then names no file
        _log.exception("repair provenance write failed (fail-open — the appends are committed)")
        return None


def _fmt(bar: dict[str, Any] | None) -> str:
    if bar is None:
        return "—"
    px = " ".join(
        f"{k[0].upper()} {float(bar[k]):.6f}" if bar.get(k) is not None else f"{k[0].upper()} —"
        for k in ("open", "high", "low", "close")
    )
    vol = bar.get("volume")
    return f"{px}  V {int(float(vol)):,}" if vol is not None else f"{px}  V —"


def report(result: RepairResult) -> None:
    """Print the per-bar comparison and the summary."""
    what = "row in the master with this ticker" if result.mode == MODE_BARS else "benchmark row"
    for t in result.missing:
        print(f"  {t}: no {what} — nothing stored to repair")
    for t, err in result.fetch_errors.items():
        print(f"  {t}: VENDOR PULL FAILED — {err}")
    for b in result.bars:
        verb = {
            APPEND: f"APPEND ({', '.join(b.changed)} differ)",
            MATCHES: "matches the vendor — nothing to append",
            NO_VENDOR_BAR: "the vendor has NO bar for this date — skipped (never fabricated)",
            REFUSED_CLOSE: "refused: zero or less (the vendor's close for this date) — skipped",
            NO_STORED_BAR: "nothing stored for this date — skipped (a hole is a backfill, not a repair)",
            BASIS_DIFFERS: (
                f"differs ({', '.join(b.changed)}), but the vendor tape is on ANOTHER BASIS around it "
                f"({b.basis}) — a split re-base? skipped, never appended (repair the basis first)"
            ),
            PROTECTED: (
                f"differs ({', '.join(b.changed)}), but the stored bar is Massive.com's and protected: kept"
            ),
        }[b.action]
        note = result.limited(b)
        if note:
            # 0056 — expected, not news: the operator marked this feed "the vendor serves no history"
            verb = (
                "the vendor has NO bar for this date — a KNOWN FEED LIMITATION: the vendor serves no "
                f"history for this symbol, so this bar can never be repaired from it ({note}) — skipped "
                "(never fabricated)"
            )
        print(f"  {b.ticker} {b.d}  {verb}")
        if b.stored is not None:
            print(
                f"      stored  {_fmt(b.stored)}  (latest of {b.stored['versions']} version(s), "
                f"recorded_at {b.stored['recorded_at'].isoformat()})"
            )
        if b.vendor is not None:
            print(f"      vendor  {_fmt(b.vendor)}")
    verb = "appended" if result.applied else "would append"
    n = result.appended if result.applied else result.count(APPEND)
    stamp = f" · recorded_at {result.recorded_at.isoformat()}" if result.recorded_at else ""
    basis = f" · basis differs {result.count(BASIS_DIFFERS)}" if result.count(BASIS_DIFFERS) else ""
    kept = f" · protected {result.count(PROTECTED)}" if result.count(PROTECTED) else ""
    refused = (
        f" · refused (zero or less) {result.count(REFUSED_CLOSE)}"
        if result.count(REFUSED_CLOSE)
        else ""
    )
    known = sum(1 for b in result.bars if result.limited(b))
    limited = f" ({known} a known feed limitation)" if known else ""
    print(
        f"SUMMARY: {verb} {n} · matches {result.count(MATCHES)} · no vendor bar "
        f"{result.count(NO_VENDOR_BAR)}{limited}{refused} · no stored bar {result.count(NO_STORED_BAR)}"
        f"{basis}{kept}{stamp}"
    )


# --- the CLI ---------------------------------------------------------------------------------------------


def _parse_dates(raw: str) -> list[date]:
    return [date.fromisoformat(p.strip()) for p in raw.split(",") if p.strip()]


def _parse_bars(raw: str) -> list[tuple[str, date]]:
    """``TICKER:YYYY-MM-DD[,TICKER:YYYY-MM-DD...]`` -> explicit pairs (the ticker upper-cased, as the master
    stores it). A malformed entry raises ``ValueError`` naming it."""
    out: list[tuple[str, date]] = []
    for part in (p.strip() for p in raw.split(",")):
        if not part:
            continue  # quiet: an empty entry from a stray comma
        ticker, sep, d = part.rpartition(":")
        if not sep or not ticker.strip():
            raise ValueError(f"{part!r} is not TICKER:YYYY-MM-DD")
        out.append((ticker.strip().upper(), date.fromisoformat(d.strip())))
    return out


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Append corrected versions of EOD bars that differ from the vendor's current bar, for "
        "EXPLICIT bars only (append-only, stamped now; dry-run by default): --dates alone = the SPY/IWM "
        "benchmarks (Q3); --bars TICKER:DATE,... or --ticker T --dates ... = any security's named bars."
    )
    p.add_argument(
        "--dates",
        default=None,
        help="comma-separated session dates, YYYY-MM-DD[,YYYY-MM-DD...] — explicit, never a range; alone = "
        "the benchmarks, with --ticker = that ticker's bars",
    )
    p.add_argument("--ticker", default=None, help="one ticker whose --dates to repair")
    p.add_argument(
        "--bars",
        default=None,
        help="explicit pairs TICKER:YYYY-MM-DD[,TICKER:YYYY-MM-DD...] (never a cross product)",
    )
    p.add_argument(
        "--apply", action="store_true", help="write (default: dry-run, read-only, print only)"
    )
    args = p.parse_args(argv)
    if args.bars is not None and (args.dates is not None or args.ticker is not None):
        p.error("--bars names its own pairs: do not combine it with --dates / --ticker")
    if args.bars is None and args.dates is None:
        p.error("pass --dates (benchmarks, or with --ticker) or --bars")
    pairs: list[tuple[str, date]] | None = None
    dates: list[date] = []
    try:
        if args.bars is not None:
            pairs = _parse_bars(args.bars)
        else:
            dates = _parse_dates(args.dates)
            if args.ticker is not None:
                pairs = [(args.ticker.strip().upper(), d) for d in dates]
    except ValueError as exc:  # quiet: p.error prints it and exits
        p.error(f"{'--bars' if args.bars is not None else '--dates'}: {exc}")

    mode = "APPLY" if args.apply else "DRY-RUN (read-only connection; nothing written)"
    if pairs is None:
        scope = f"dates {', '.join(d.isoformat() for d in dates) or '—'}"
        rng = DEFAULT_RANGE
    else:
        scope = f"bars {', '.join(f'{t}:{d.isoformat()}' for t, d in pairs) or '—'}"
        rng = NIGHTLY_RANGE
    print(
        f"repair_benchmark_bars · {mode} · {scope} · "
        f"vendor: live Yahoo pull ({rng}, force-refresh, throwaway cache dir)"
    )
    try:
        lock = acquire_repair_lock(holder="repair") if args.apply else None
    except PassAlreadyRunning as exc:
        print(f"repair: ALREADY RUNNING — {exc}. Nothing was written (exit {EXIT_ALREADY_RUNNING})")
        raise SystemExit(EXIT_ALREADY_RUNNING) from None
    try:
        conn = connect()
        try:
            conn.read_only = not args.apply  # a dry run PHYSICALLY cannot write
            if pairs is None:
                result = repair_benchmark_bars(conn, dates, apply=args.apply)
            else:
                result = repair_bars(conn, pairs, apply=args.apply)
            provenance = write_payload(build_payload(result)) if args.apply else None
            if args.apply:  # the data-repair journal: one row per --apply, under the lock
                what = "price bar" if result.mode == MODE_BARS else "benchmark bar"
                data_repair_repo.journal(
                    conn,
                    tool="repair_benchmark_bars",
                    summary=f"appended {result.appended} corrected {what}(s) from the vendor",
                    rows_changed=result.appended,
                    counts={"appended": result.appended, **{a: result.count(a) for a in ACTIONS}},
                    provenance=str(provenance) if provenance else None,
                )
        except ScopeRefused as exc:
            print("REFUSED (nothing was written):")
            for line in exc.reasons:
                print(f"  {line}")
            raise SystemExit(EXIT_REFUSED) from None
        finally:
            conn.close()
    finally:
        if lock is not None:
            lock.release()

    report(result)
    if args.apply:
        print(f"provenance: {provenance}")
    if result.fetch_errors:
        if args.apply:
            print(
                "ABORTED: a vendor pull failed — nothing was written (re-run when the vendor answers)"
            )
        raise SystemExit(1)


if __name__ == "__main__":
    main()
