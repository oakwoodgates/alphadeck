"""Repair: backfill each stored insider transaction's FILING SYMBOL (``issuer_trading_symbol``, migration 0224) and,
where it is still missing, its per-transaction ``security_title`` (0041) — and MEASURE how often a filing names a
different ticker than the security it is stored under.

WHY. The ingest stores every Form 4 of a CIK under each ingested security of that CIK. Two fields the filing itself
states tell which instrument a row trades: the per-transaction ``<securityTitle>`` (the non-common-security screen
reads it: ``domain.insider_instrument``, rule ``2026-12-insider-non-common-and-above-high``) and the filing's
``<issuerTradingSymbol>`` (recorded only; no reader screens on it). The ingest captures both on new filings; this
tool records them on the history, so the title screen sees the rows ingested before 0041 too.

THE MEASUREMENT (read-only, every run). After the planned fill, the run reports every stored symbol that differs
from the CURRENT ticker of the security the row is stored under (letters and digits compared, so ``BRK.B`` equals
``BRK-B``), grouped by (filing symbol, member ticker) with row and filing counts, and the rows the title screen
would set aside, grouped by (member ticker, title). It screens nothing: the operator reads it to decide whether a
filing-ticker screen is worth building (a renamed company's old ticker and a different listed line look alike
here; telling them apart is that later decision).

MECHANISM — re-parse the CACHED filing (``forms/<accession>/<doc>``, the immutable cache class; no SEC request)
with the SAME ``parse_form4`` the ingest uses, matched to each stored row by ``txn_seq`` and VERIFIED on date + code
+ shares (a mismatch is printed and the row left as it is). An append-only NEW VERSION of each target row: every
column copied verbatim, only the NULL columns the filing fills set, ``supersedes`` = the old id, ``recorded_at`` =
the database ``now()`` (never backdated). A row whose filing states neither field is not versioned.

RULES (the insider repair tools'): NULL-only + idempotent (a re-run appends nothing — count the TABLE, not the
read); safe on what it cannot do (an uncached / unparseable filing or a mismatched row stays NULL, and a NULL title
is never screened); keep-not-delete; Form 4 rows only (a 4/A record keeps its rows as stored: the symbol is
recorded, not read); dry-run by default on a READ-ONLY connection; ``--apply`` writes under the repair lock
(``pipeline/run_lock.py``; exit 75 if a daily pass or backfill holds it) and verifies the appended count.

    python -m pipeline.repair_insider_trading_symbol                    # DRY-RUN + measurement, the whole tape
    python -m pipeline.repair_insider_trading_symbol --ticker ABC       # DRY-RUN, one member
    python -m pipeline.repair_insider_trading_symbol --apply            # write (the operator, after a backup)
"""

from __future__ import annotations

import argparse
import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID, connect, database_url
from domain.insider_instrument import is_non_common_title
from ingest.edgar.form4 import parse_form4
from pipeline.backfill_aff10b5_1 import cached_form_doc
from pipeline.repair_adr_insider_misattribution import _require_security_scoped_natural_key
from pipeline.repair_insider_ownership import _redact, _same_txn
from pipeline.run_lock import EXIT_ALREADY_RUNNING, PassAlreadyRunning, acquire_repair_lock
from repositories import data_repair_repo

_DEFAULT_CACHE = Path(__file__).resolve().parents[2] / "data" / "edgar_cache"
FILLED = ("issuer_trading_symbol", "security_title")
TOOL = "repair_insider_trading_symbol"

# The latest version per logical insider fact (the as-of read's grain, the 0037 security-scoped key), every column,
# with its security's current ticker. Optionally scoped to a set of security ids ({scope}).
_LATEST = """
SELECT latest.*, sm.ticker AS member_ticker FROM (
    SELECT DISTINCT ON (tenant_id, security_id, accession, insider_name, valid_from, txn_seq) *
    FROM fact_insider_txn
    WHERE tenant_id = %(t)s {scope}
    ORDER BY tenant_id, security_id, accession, insider_name, valid_from, txn_seq, recorded_at DESC, id DESC
) latest
LEFT JOIN security_master sm ON sm.id = latest.security_id
"""


def symbol_key(s: str | None) -> str:
    """Letters and digits, uppercased: ``BRK.B`` / ``BRK-B`` / ``brk b`` compare equal. ``None`` -> ``""``."""
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


@dataclass
class RepairResult:
    """One run's full accounting — printed so the operator counts the TABLE, not just the read."""

    applied: bool
    rows_in_scope: int = 0  # latest-version rows in scope
    rows_missing: int = 0  # latest-version rows with a NULL symbol or a NULL title
    accessions: int = 0  # filings re-parsed
    fact_rows_before: int = 0
    fact_rows_after: int = 0
    rows_versioned: int = 0
    symbols_filled: int = 0
    titles_filled: int = 0
    not_cached: list[str] = field(default_factory=list)
    parse_errors: list[str] = field(default_factory=list)
    seq_mismatch: list[str] = field(default_factory=list)  # "<acc>#<seq>"
    nothing_to_add: int = 0  # the filing states neither missing field
    by_security: Counter = field(default_factory=Counter)  # ticker -> rows versioned
    # the measurement: (filing symbol, member ticker) -> rows / filings, after the planned fill
    symbol_mismatch_rows: Counter = field(default_factory=Counter)
    symbol_mismatch_filings: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    rows_with_symbol: int = 0
    rows_without_symbol: int = 0
    # the title screen's hits after the planned fill: (member ticker, title) -> rows
    title_screen_rows: Counter = field(default_factory=Counter)

    def as_json(self) -> dict[str, Any]:
        out = {k: getattr(self, k) for k in self.__dataclass_fields__}
        out["by_security"] = dict(self.by_security)
        out["symbol_mismatch"] = [
            {
                "symbol": s,
                "member_ticker": t,
                "rows": n,
                "filings": len(self.symbol_mismatch_filings[(s, t)]),
            }
            for (s, t), n in self.symbol_mismatch_rows.most_common()
        ]
        out["title_screen"] = [
            {"member_ticker": t, "title": ti, "rows": n}
            for (t, ti), n in self.title_screen_rows.most_common()
        ]
        for k in ("symbol_mismatch_rows", "symbol_mismatch_filings", "title_screen_rows"):
            out.pop(k)
        return out


def _count(conn: psycopg.Connection, tenant_id: UUID) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_insider_txn WHERE tenant_id = %s", (tenant_id,))
        return cur.fetchone()["n"]


def latest_rows(
    conn: psycopg.Connection, tenant_id: UUID, security_ids: list[UUID] | None = None
) -> list[dict[str, Any]]:
    """Every latest-version ``fact_insider_txn`` row in scope (all columns) plus ``member_ticker``."""
    scope = "" if security_ids is None else "AND security_id = ANY(%(sids)s)"
    with conn.cursor() as cur:
        cur.execute(_LATEST.format(scope=scope), {"t": tenant_id, "sids": security_ids})
        return cur.fetchall()


def _measure(res: RepairResult, row: dict[str, Any], symbol: str | None, title: str | None) -> None:
    """Count one row (with its symbol and title AFTER the planned fill) into the read-only measurement."""
    ticker = row.get("member_ticker") or "?"
    if symbol:
        res.rows_with_symbol += 1
        if symbol_key(symbol) != symbol_key(ticker):
            key = (symbol.strip().upper(), ticker)
            res.symbol_mismatch_rows[key] += 1
            res.symbol_mismatch_filings.setdefault(key, set()).add(str(row["accession"]))
    else:
        res.rows_without_symbol += 1
    if row.get("txn_code") in ("P", "S") and is_non_common_title(title):
        res.title_screen_rows[(ticker, title)] += 1


def run_repair(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    cache_dir: Path = _DEFAULT_CACHE,
    security_ids: list[UUID] | None = None,
    apply: bool,
    log=print,
) -> RepairResult:
    """Version the rows missing the symbol or the title (``apply``), or report what WOULD change; measure either
    way. The caller owns the transaction on a dry run (rolls back); ``apply`` commits per 200 filings and at the
    end, then checks the appended count against the plan."""
    if not (cache_dir / "forms").is_dir():
        raise SystemExit(f"no forms/ under cache dir {cache_dir} — wrong --cache-dir? refusing")
    if apply:
        _require_security_scoped_natural_key(conn)
    res = RepairResult(applied=apply)
    res.fact_rows_before = _count(conn, tenant_id)
    rows = latest_rows(conn, tenant_id, security_ids)
    res.rows_in_scope = len(rows)

    by_acc: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if all(r.get(k) is not None for k in FILLED):
            _measure(res, r, r["issuer_trading_symbol"], r["security_title"])
            continue
        res.rows_missing += 1
        by_acc.setdefault(str(r["accession"]), []).append(r)
    res.accessions = len(by_acc)

    for i, acc in enumerate(sorted(by_acc)):
        targets = by_acc[acc]
        doc = cached_form_doc(cache_dir, acc)
        parsed: list[dict[str, Any]] | None = None
        if doc is None:
            res.not_cached.append(acc)
        else:
            try:
                parsed = parse_form4(doc.read_text(encoding="utf-8"))
            except (ET.ParseError, ValueError, OSError, UnicodeDecodeError) as e:
                res.parse_errors.append(acc)
                log(f"  warn: {acc} unparseable ({e.__class__.__name__}: {e}) — left as stored")
        by_seq = dict(enumerate(parsed or []))  # txn_seq -> the ingest's own index
        for row in sorted(targets, key=lambda r: (r["txn_seq"] or 0, str(r["id"]))):
            fill: dict[str, Any] = {}
            if parsed is not None:
                p = by_seq.get(row["txn_seq"])
                if p is None or not _same_txn(p, row["valid_from"], row["txn_code"], row["shares"]):
                    res.seq_mismatch.append(f"{acc}#{row['txn_seq']}")
                    log(
                        f"  warn: {acc}#{row['txn_seq']} does not match the cached filing — left as stored"
                    )
                else:
                    fill = {
                        k: p.get(k) for k in FILLED if row.get(k) is None and p.get(k) is not None
                    }
                    if not fill:
                        res.nothing_to_add += 1
            if fill:
                if apply:
                    values = {
                        k: v
                        for k, v in row.items()
                        if k not in {"id", "recorded_at", "supersedes", "member_ticker"}
                    }
                    values.update(fill)
                    values["supersedes"] = row["id"]
                    append_fact(conn, "fact_insider_txn", values)
                res.rows_versioned += 1
                res.symbols_filled += "issuer_trading_symbol" in fill
                res.titles_filled += "security_title" in fill
                res.by_security[row.get("member_ticker") or str(row["security_id"])] += 1
            _measure(
                res,
                row,
                fill.get("issuer_trading_symbol", row.get("issuer_trading_symbol")),
                fill.get("security_title", row.get("security_title")),
            )
        if apply and i % 200 == 199:
            conn.commit()  # per batch: a crash keeps progress; a re-run resumes at what is still NULL
    if apply:
        conn.commit()
    res.fact_rows_after = _count(conn, tenant_id)
    if apply and res.fact_rows_after - res.fact_rows_before != res.rows_versioned:
        raise SystemExit(
            f"COUNT MISMATCH: appended {res.fact_rows_after - res.fact_rows_before} rows, planned "
            f"{res.rows_versioned} — investigate before re-running"
        )
    return res


def report(res: RepairResult, scope: str, top: int = 50) -> None:
    mode = "APPLY (versions appended)" if res.applied else "DRY-RUN (read-only; nothing written)"
    verb = "versioned" if res.applied else "WOULD version"
    print(f"\n=== repair insider filing symbol + title — {mode} ===")
    print(f"  scope                            : {scope}")
    print(f"  latest-version rows in scope     : {res.rows_in_scope}")
    print(f"  missing the symbol or the title  : {res.rows_missing} ({res.accessions} filings)")
    print(
        f"  rows {verb:13}                : {res.rows_versioned} "
        f"(symbol filled {res.symbols_filled}, title filled {res.titles_filled})"
    )
    print(f"  fact_insider_txn rows before/after: {res.fact_rows_before} -> {res.fact_rows_after}")
    print(f"  not cached (left as stored)      : {len(res.not_cached)} {res.not_cached[:10]}")
    print(f"  unparseable (left as stored)     : {len(res.parse_errors)} {res.parse_errors[:10]}")
    print(f"  date/code/shares mismatch        : {len(res.seq_mismatch)} {res.seq_mismatch[:10]}")
    print(f"  filing states neither field      : {res.nothing_to_add}")
    print("  NB never deletes; a NULL title is never screened")
    print(
        "\n--- measurement (read-only; screens nothing): filing symbol vs the member's current ticker ---"
    )
    print(
        f"  rows with a symbol after the fill: {res.rows_with_symbol} (without: {res.rows_without_symbol})"
    )
    mism = res.symbol_mismatch_rows
    print(
        f"  rows whose symbol differs        : {sum(mism.values())} in "
        f"{len({a for s in res.symbol_mismatch_filings.values() for a in s})} filings, {len(mism)} pairs"
    )
    if mism:
        print(f"  {'filing symbol':14} {'member ticker':14} {'rows':>6} {'filings':>8}")
        for (sym, tk), n in mism.most_common(top):
            print(f"  {sym:14} {tk:14} {n:>6} {len(res.symbol_mismatch_filings[(sym, tk)]):>8}")
    hits = res.title_screen_rows
    print(
        f"\n--- title screen (code P/S rows it sets aside after the fill): {sum(hits.values())} rows ---"
    )
    for (tk, title), n in hits.most_common(top):
        print(f"  {tk:10} {n:>5}  {title}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Backfill issuer_trading_symbol (and a missing security_title) onto the stored insider rows "
        "from the cached filings (append-only versions; NULL-only; dry-run by default), and report how often a "
        "filing names a different ticker than its security (read-only measurement)."
    )
    p.add_argument(
        "--apply", action="store_true", help="append the versions (default: dry run, read-only)"
    )
    p.add_argument("--ticker", action="append", default=None, help="only this member (repeatable)")
    p.add_argument(
        "--cache-dir", type=Path, default=_DEFAULT_CACHE, help="EDGAR cache root holding forms/"
    )
    p.add_argument("--top", type=int, default=50, help="rows of each measurement table to print")
    p.add_argument(
        "--report-json", type=Path, default=None, help="also write the accounting to this file"
    )
    p.add_argument("--tenant", default=str(DEFAULT_TENANT_ID))
    args = p.parse_args(argv)
    tenant = UUID(args.tenant)
    print(f"{TOOL} · target {_redact(database_url())} · cache {args.cache_dir}")
    try:
        lock = acquire_repair_lock(holder=TOOL) if args.apply else None
    except PassAlreadyRunning as exc:
        print(f"ALREADY RUNNING — {exc}. Nothing was written (exit {EXIT_ALREADY_RUNNING})")
        raise SystemExit(EXIT_ALREADY_RUNNING) from None
    try:
        conn = connect()
        try:
            conn.read_only = not args.apply  # a dry run PHYSICALLY cannot write
            sids = None
            scope = "ALL securities"
            if args.ticker:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id FROM security_master WHERE tenant_id = %s AND ticker = ANY(%s)",
                        (tenant, [t.upper() for t in args.ticker]),
                    )
                    sids = [r["id"] for r in cur.fetchall()]
                scope = (
                    f"tickers {', '.join(t.upper() for t in args.ticker)} ({len(sids)} master rows)"
                )
                if not sids:
                    print(f"scope {scope} matched NO master row — nothing to repair (loud no-op)")
                    return
            res = run_repair(
                conn,
                tenant_id=tenant,
                cache_dir=args.cache_dir,
                security_ids=sids,
                apply=args.apply,
            )
            if not args.apply:
                conn.rollback()
            else:  # S7 — the data-repair journal: one row per --apply, under the lock
                data_repair_repo.journal(
                    conn,
                    tool=TOOL,
                    summary=(
                        f"appended the filing symbol / security title to {res.rows_versioned} insider row(s) "
                        f"({scope})"
                    ),
                    rows_changed=res.rows_versioned,
                    counts={
                        "rows_versioned": res.rows_versioned,
                        "symbols_filled": res.symbols_filled,
                        "titles_filled": res.titles_filled,
                    },
                    tenant_id=tenant,
                )
        finally:
            conn.close()
    finally:
        if lock is not None:
            lock.release()
    report(res, scope, top=args.top)
    if args.report_json is not None:
        args.report_json.write_text(
            json.dumps(res.as_json(), indent=2, default=str), encoding="utf-8"
        )
        print(f"  accounting written to {args.report_json}")


if __name__ == "__main__":
    main()
