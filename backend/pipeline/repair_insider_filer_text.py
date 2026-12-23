"""Repair: backfill stored insider rows' filer text (``ownership_nature``, ``txn_footnotes``,
``filing_natures``) so the internal-transfer screen and the private-purchase note can read history.

Targets transfer candidates (a buy and a sale of different owners on one signature) and code-P rows
whose footnotes the note locates. Re-parses each cached filing with ``parse_form4``, matched by
``txn_seq`` and verified, and appends new versions; never deletes. NULL-only and idempotent. Dry run
by default; ``--apply`` takes the repair lock.
"""

from __future__ import annotations

import argparse
import json
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Json

from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID, connect, database_url, mask_password
from domain.insider_private_purchases import private_purchase_note
from ingest.edgar.form4 import parse_form4
from pipeline.backfill_aff10b5_1 import cached_form_doc
from pipeline.repair_adr_insider_misattribution import _require_security_scoped_natural_key
from pipeline.repair_insider_ownership import _JSONB_COLS, _same_txn, _tickers
from pipeline.run_lock import EXIT_ALREADY_RUNNING, PassAlreadyRunning, acquire_repair_lock
from repositories import data_repair_repo

_DEFAULT_CACHE = Path(__file__).resolve().parents[2] / "data" / "edgar_cache"
TEXT = ("ownership_nature", "txn_footnotes", "filing_natures")
EVIDENCE = ("direct_indirect", "shares_owned_after")
TRANSFER, PRIVATE = "transfer", "private_purchase"

# Every latest-version Form 4 row of code P / S and every code-P / S row of the newest version of each 4/A record,
# with its owner (the CIK, leading zeros dropped, else the normalized name) and whether it already carries the
# capture. ``transfer`` marks the rows on a signature holding a P and an S of different owners.
_CANDIDATES = """
WITH latest AS (
    SELECT DISTINCT ON (tenant_id, security_id, accession, insider_name, valid_from, txn_seq)
           id, security_id, accession, insider_name, valid_from, txn_seq, txn_code, shares, price,
           rpt_owner_cik, filing_natures IS NOT NULL AS has_text
    FROM fact_insider_txn
    WHERE tenant_id = %(t)s AND txn_code IN ('P', 'S') {scope}
    ORDER BY tenant_id, security_id, accession, insider_name, valid_from, txn_seq, recorded_at DESC, id DESC
), am AS (
    SELECT DISTINCT ON (security_id, accession) id, security_id, accession, rows
    FROM insider_amendment
    WHERE tenant_id = %(t)s {scope}
    ORDER BY security_id, accession, recorded_at DESC, id DESC
), am_rows AS (
    SELECT am.id, am.security_id, am.accession, x->>'insider_name' AS insider_name,
           left(x->>'txn_date', 10)::date AS valid_from, (x->>'txn_seq')::int AS txn_seq,
           x->>'txn_code' AS txn_code, (x->>'shares')::numeric AS shares, (x->>'price')::numeric AS price,
           x->>'rpt_owner_cik' AS rpt_owner_cik, (x ? 'filing_natures') AS has_text
    FROM am CROSS JOIN LATERAL jsonb_array_elements(am.rows) AS x
    WHERE x->>'txn_date' IS NOT NULL AND x->>'txn_code' IN ('P', 'S')
), allrows AS (
    SELECT 'fact' AS src, id, security_id, accession, valid_from, txn_seq, txn_code, shares, price, has_text,
           COALESCE(NULLIF(ltrim(rpt_owner_cik, '0'), ''),
                    lower(regexp_replace(btrim(coalesce(insider_name, '')), '\\s+', ' ', 'g'))) AS owner
    FROM latest
    UNION ALL
    SELECT 'amendment', id, security_id, accession, valid_from, txn_seq, txn_code, shares, price, has_text,
           COALESCE(NULLIF(ltrim(rpt_owner_cik, '0'), ''),
                    lower(regexp_replace(btrim(coalesce(insider_name, '')), '\\s+', ' ', 'g')))
    FROM am_rows
), sig AS (
    SELECT security_id, valid_from, shares, price
    FROM allrows
    WHERE shares > 0
    GROUP BY security_id, valid_from, shares, price
    HAVING bool_or(txn_code = 'P') AND bool_or(txn_code = 'S') AND count(DISTINCT owner) > 1
)
SELECT a.src, a.id, a.security_id, a.accession, a.txn_seq, a.txn_code, a.valid_from, a.shares, a.price,
       a.has_text, (s.security_id IS NOT NULL) AS transfer
FROM allrows a
LEFT JOIN sig s
  ON s.security_id = a.security_id AND s.valid_from = a.valid_from AND s.shares = a.shares
 AND s.price IS NOT DISTINCT FROM a.price
WHERE a.txn_code = 'P' OR s.security_id IS NOT NULL
"""


@dataclass
class RepairResult:
    """One run's full accounting — printed so the operator counts the TABLES, not just the read."""

    applied: bool
    transfer_candidates: int = 0  # rows on a cross-owner P/S signature (both tables)
    p_rows_examined: int = 0  # code-P rows whose footnotes were read for a private-purchase passage
    already_captured: int = 0  # carrying the capture — skipped
    fact_rows_before: int = 0
    fact_rows_after: int = 0
    amendment_rows_before: int = 0
    amendment_rows_after: int = 0
    fact_rows_versioned: int = 0
    amendment_records_versioned: int = 0
    accessions: int = 0
    not_cached: list[str] = field(default_factory=list)
    parse_errors: list[str] = field(default_factory=list)
    seq_mismatch: list[str] = field(
        default_factory=list
    )  # "<acc>#<seq>" — date/code/shares disagree
    nothing_to_add: int = 0  # a transfer candidate whose filing adds no text and no evidence
    by_reason: Counter = field(
        default_factory=Counter
    )  # fact rows versioned per reason (transfer / note)
    by_security: Counter = field(default_factory=Counter)  # ticker -> rows + records versioned

    def as_json(self) -> dict[str, Any]:
        out = {k: getattr(self, k) for k in self.__dataclass_fields__}
        out["by_reason"] = dict(self.by_reason)
        out["by_security"] = dict(self.by_security)
        return out


def _count(conn: psycopg.Connection, table: str, tenant_id: UUID) -> int:
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT count(*) AS n FROM {table} WHERE tenant_id = %s", (tenant_id,)
        )  # noqa: S608
        return cur.fetchone()["n"]


def candidates(
    conn: psycopg.Connection, tenant_id: UUID, security_ids: list[UUID] | None = None
) -> list[dict[str, Any]]:
    """Every candidate row (module docstring): ``{src, id, security_id, accession, txn_seq, txn_code, valid_from,
    shares, price, has_text, transfer}`` — ``src`` ``'fact'`` (a ``fact_insider_txn`` latest version) or
    ``'amendment'`` (a row of the newest version of a 4/A record, ``id`` = that record's id); every code-P row,
    plus every code-S row on a transfer signature."""
    scope = "" if security_ids is None else "AND security_id = ANY(%(sids)s)"
    with conn.cursor() as cur:
        cur.execute(_CANDIDATES.format(scope=scope), {"t": tenant_id, "sids": security_ids})
        return cur.fetchall()


def _captured(parsed: dict[str, Any]) -> dict[str, Any]:
    return {k: parsed.get(k) for k in TEXT}


def _reasons(cand: dict[str, Any], parsed: dict[str, Any]) -> list[str]:
    """Why this row is versioned: a transfer candidate, and/or a code-P row whose footnotes locate a passage."""
    out = [TRANSFER] if cand["transfer"] else []
    probe = {"txn_code": cand["txn_code"], "txn_footnotes": parsed.get("txn_footnotes")}
    if cand["txn_code"] == "P" and private_purchase_note(probe) is not None:
        out.append(PRIVATE)
    return out


def _gains(row: dict[str, Any], parsed: dict[str, Any]) -> bool:
    """Does the version add anything? (Some text, or ownership evidence the row lacks.)"""
    text = (
        parsed.get("ownership_nature")
        or parsed.get("txn_footnotes")
        or parsed.get("filing_natures")
    )
    evidence = any(row.get(k) is None and parsed.get(k) is not None for k in EVIDENCE)
    return bool(text) or evidence


def run_repair(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    cache_dir: Path = _DEFAULT_CACHE,
    security_ids: list[UUID] | None = None,
    apply: bool,
    log=print,
) -> RepairResult:
    """Version the target rows with their filer text (``apply``), or report what WOULD change. The caller owns the
    transaction on a dry run (rolls back); ``apply`` commits per 200 filings and at the end."""
    if not (cache_dir / "forms").is_dir():
        raise SystemExit(f"no forms/ under cache dir {cache_dir} — wrong --cache-dir? refusing")
    if apply:
        _require_security_scoped_natural_key(conn)
    res = RepairResult(applied=apply)
    res.fact_rows_before = _count(conn, "fact_insider_txn", tenant_id)
    res.amendment_rows_before = _count(conn, "insider_amendment", tenant_id)
    every = candidates(conn, tenant_id, security_ids)
    res.transfer_candidates = sum(1 for r in every if r["transfer"])
    tickers = _tickers(conn, {r["security_id"] for r in every})

    by_acc: dict[str, list[dict[str, Any]]] = {}
    for r in every:
        if r["has_text"]:
            res.already_captured += 1
            continue
        if r["txn_code"] == "P":
            res.p_rows_examined += 1
        by_acc.setdefault(r["accession"], []).append(r)
    accessions = sorted(by_acc)
    res.accessions = len(accessions)

    for i, acc in enumerate(accessions):
        doc = cached_form_doc(cache_dir, acc)
        if doc is None:
            res.not_cached.append(acc)
            continue  # quiet: the filing is in ``not_cached``, which the report prints
        try:
            parsed = parse_form4(doc.read_text(encoding="utf-8"))
        except (ET.ParseError, ValueError, OSError, UnicodeDecodeError) as e:
            res.parse_errors.append(acc)
            log(f"  warn: {acc} unparseable ({e.__class__.__name__}: {e}) — left without the text")
            continue
        by_seq = dict(enumerate(parsed))  # txn_seq -> the ingest's own index
        fact = [c for c in by_acc[acc] if c["src"] == "fact"]
        if fact:
            _version_fact_rows(conn, res, acc, fact, by_seq, tickers, apply, log)
        for rec_id in sorted({c["id"] for c in by_acc[acc] if c["src"] == "amendment"}):
            cands = [c for c in by_acc[acc] if c["src"] == "amendment" and c["id"] == rec_id]
            _version_amendment(conn, res, acc, rec_id, cands, by_seq, tickers, apply, log)
        if apply and i % 200 == 199:
            conn.commit()  # per batch: a crash keeps progress; a re-run resumes at what is still bare
    if apply:
        conn.commit()
    res.fact_rows_after = _count(conn, "fact_insider_txn", tenant_id)
    res.amendment_rows_after = _count(conn, "insider_amendment", tenant_id)
    if apply:
        appended = (
            res.fact_rows_after - res.fact_rows_before,
            res.amendment_rows_after - res.amendment_rows_before,
        )
        if appended != (res.fact_rows_versioned, res.amendment_records_versioned):
            raise SystemExit(
                f"COUNT MISMATCH: appended {appended} rows, planned "
                f"{(res.fact_rows_versioned, res.amendment_records_versioned)} — investigate before re-running"
            )
    return res


def _version_fact_rows(
    conn: psycopg.Connection,
    res: RepairResult,
    acc: str,
    cands: list[dict[str, Any]],
    by_seq: dict[int, dict[str, Any]],
    tickers: dict[UUID, str],
    apply: bool,
    log,
) -> None:
    cand_by_id = {c["id"]: c for c in cands}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM fact_insider_txn WHERE id = ANY(%s) ORDER BY txn_seq, id",
            (list(cand_by_id),),
        )
        rows = cur.fetchall()
    for row in rows:
        p = by_seq.get(row["txn_seq"])
        if p is None or not _same_txn(p, row["valid_from"], row["txn_code"], row["shares"]):
            res.seq_mismatch.append(f"{acc}#{row['txn_seq']}")
            log(f"  warn: {acc}#{row['txn_seq']} does not match the cached filing — left as it is")
            continue  # quiet: the row is in ``seq_mismatch``, which the report prints
        reasons = _reasons(cand_by_id[row["id"]], p)
        if not reasons:
            continue  # quiet: no transfer leg and no footnote passage, so no text is owed
        if not _gains(row, p):
            res.nothing_to_add += 1
            continue
        if apply:
            values = {
                k: v for k, v in row.items() if k not in {"id", "recorded_at", "supersedes", *TEXT}
            }
            values.update(_captured(p))
            for k in EVIDENCE:  # fill the 0054 evidence only where the stored row lacks it
                if values.get(k) is None:
                    values[k] = p.get(k)
            values["supersedes"] = row["id"]
            append_fact(conn, "fact_insider_txn", values)
        res.fact_rows_versioned += 1
        for reason in reasons:
            res.by_reason[reason] += 1
        res.by_security[tickers.get(row["security_id"], str(row["security_id"]))] += 1


def _version_amendment(
    conn: psycopg.Connection,
    res: RepairResult,
    acc: str,
    rec_id: UUID,
    cands: list[dict[str, Any]],
    by_seq: dict[int, dict[str, Any]],
    tickers: dict[UUID, str],
    apply: bool,
    log,
) -> None:
    """A 4/A record is versioned WHOLE (every Table I row gains its text) when one of its candidate rows is a
    target; one row that disagrees with the cached filing leaves the record as stored (never half-repaired).
    """
    want = False
    for c in cands:
        p = by_seq.get(c["txn_seq"])
        if p is not None and _reasons(c, p):
            want = True
    if not want:
        return
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM insider_amendment WHERE id = %s", (rec_id,))
        rec = cur.fetchone()
    new_rows: list[dict[str, Any]] = []
    for x in rec["rows"] or []:
        p = by_seq.get(x.get("txn_seq"))
        if p is None or not _same_txn(p, x.get("txn_date"), x.get("txn_code"), x.get("shares")):
            res.seq_mismatch.append(f"{acc}#{x.get('txn_seq')}")
            log(
                f"  warn: 4/A {acc}#{x.get('txn_seq')} does not match the cached filing — record left as it is"
            )
            return
        out = {**x, **_captured(p)}
        for k in EVIDENCE:
            if out.get(k) is None:
                out[k] = p.get(k)
        new_rows.append(out)
    if apply:
        cols = [c for c in rec if c not in ("id", "recorded_at")]
        values = [Json(new_rows) if c == "rows" else _jsonb(c, rec[c]) for c in cols]
        with conn.cursor() as cur:
            cur.execute(
                f"INSERT INTO insider_amendment ({', '.join(cols)}) "  # noqa: S608 — the table's own columns
                f"VALUES ({', '.join(['%s'] * len(cols))})",
                values,
            )
    res.amendment_records_versioned += 1
    res.by_security[tickers.get(rec["security_id"], str(rec["security_id"]))] += 1


def _jsonb(col: str, v: Any) -> Any:
    return Json(v) if col in _JSONB_COLS else v


def report(res: RepairResult, scope: str) -> None:
    mode = "APPLY (versions appended)" if res.applied else "DRY-RUN (read-only; nothing written)"
    verb = "versioned" if res.applied else "WOULD version"
    print(f"\n=== repair insider filer text — {mode} ===")
    print(f"  scope                          : {scope}")
    print(f"  transfer candidates (P/S rows) : {res.transfer_candidates} (both tables)")
    print(f"  code-P rows read for a note    : {res.p_rows_examined}")
    print(f"  already carrying the capture   : {res.already_captured}")
    print(f"  filings to re-parse            : {res.accessions}")
    print(
        f"  fact_insider_txn rows {verb:13}: {res.fact_rows_versioned}  by reason {dict(res.by_reason)}"
    )
    print(f"  insider_amendment records {verb:9}: {res.amendment_records_versioned}")
    print(
        f"  fact_insider_txn  rows before/after : {res.fact_rows_before} -> {res.fact_rows_after}"
    )
    print(
        f"  insider_amendment rows before/after : {res.amendment_rows_before} -> {res.amendment_rows_after}"
    )
    print(f"  not cached (left bare)         : {len(res.not_cached)} {res.not_cached[:10]}")
    print(f"  unparseable (left bare)        : {len(res.parse_errors)} {res.parse_errors[:10]}")
    print(f"  date/code/shares mismatch      : {len(res.seq_mismatch)} {res.seq_mismatch[:10]}")
    print(f"  filing adds nothing            : {res.nothing_to_add}")
    print("  NB a row left bare is never screened as a transfer — it can only stay counted")
    if res.by_security:
        top = ", ".join(f"{k} {v}" for k, v in res.by_security.most_common(25))
        print(f"  per security (top 25)          : {top}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Backfill ownership_nature + txn_footnotes + filing_natures onto the stored insider rows an "
        "internal-transfer screen or a private-purchase note can read (append-only versions; NULL-only; dry-run "
        "by default)."
    )
    p.add_argument(
        "--apply", action="store_true", help="append the versions (default: dry run, read-only)"
    )
    p.add_argument("--ticker", action="append", default=None, help="only this member (repeatable)")
    p.add_argument(
        "--cache-dir", type=Path, default=_DEFAULT_CACHE, help="EDGAR cache root holding forms/"
    )
    p.add_argument(
        "--report-json", type=Path, default=None, help="also write the accounting to this file"
    )
    p.add_argument("--tenant", default=str(DEFAULT_TENANT_ID))
    args = p.parse_args(argv)
    tenant = UUID(args.tenant)
    print(
        f"repair_insider_filer_text · target {mask_password(database_url())} · cache {args.cache_dir}"
    )
    try:
        lock = acquire_repair_lock(holder="repair_insider_filer_text") if args.apply else None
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
            else:  # the data-repair journal: one row per --apply, under the lock
                data_repair_repo.journal(
                    conn,
                    tool="repair_insider_filer_text",
                    summary=(
                        f"appended the filer's own words to {res.fact_rows_versioned} insider row(s) and "
                        f"{res.amendment_records_versioned} Form 4/A record(s)"
                    ),
                    rows_changed=res.fact_rows_versioned + res.amendment_records_versioned,
                    counts={
                        "fact_rows_versioned": res.fact_rows_versioned,
                        "amendment_records_versioned": res.amendment_records_versioned,
                    },
                    tenant_id=tenant,
                )
        finally:
            conn.close()
    finally:
        if lock is not None:
            lock.release()
    report(res, scope)
    if args.report_json is not None:
        args.report_json.write_text(
            json.dumps(res.as_json(), indent=2, default=str), encoding="utf-8"
        )
        print(f"  accounting written to {args.report_json}")


if __name__ == "__main__":
    main()
