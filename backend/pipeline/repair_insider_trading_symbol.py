"""Repair: fill a stored insider row's missing ``security_title`` from its cached Form 4, only where
the title makes a title-reading screen fire (``title_screens``). Narrow by design.

A NULL title reads as common, so a filled common title changes nothing and is left NULL and counted.
Re-parses with ``parse_form4``, matched by ``txn_seq`` and verified; appends new versions only. The
dry run lists every distinct title it would write. NULL-only, idempotent, Form 4 rows only;
``--apply`` takes the repair lock.
"""

from __future__ import annotations

import argparse
import json
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID, connect, database_url, mask_password
from domain.insider_instrument import OTHER_SECURITY, is_other_security
from ingest.edgar.form4 import parse_form4
from pipeline.backfill_aff10b5_1 import cached_form_doc
from pipeline.repair_adr_insider_misattribution import _require_security_scoped_natural_key
from pipeline.repair_insider_ownership import _same_txn
from pipeline.run_lock import EXIT_ALREADY_RUNNING, PassAlreadyRunning, acquire_repair_lock
from repositories import data_repair_repo
from signals.insider_conviction import _is_foreign_ordinary

_DEFAULT_CACHE = Path(__file__).resolve().parents[2] / "data" / "edgar_cache"
TOOL = "repair_insider_trading_symbol"
FOREIGN_ORDINARY = "foreign_ordinary"
# the codes the foreign-ordinary screen is read on (conviction: P; sell: S; the display flow and the chart: both)
_TRADED = ("P", "S")
_NOT_COPIED = frozenset({"id", "recorded_at", "supersedes", "member_ticker"})

# The latest version per logical insider fact (the as-of read's grain, the 0037 security-scoped key), every column,
# with its security's current ticker — kept only when that LATEST version's title is NULL (filtered after the
# DISTINCT ON, never before: an older NULL-title version of a titled row is not a target). Optionally scoped to a
# set of security ids ({scope}).
_LATEST_NULL_TITLE = """
SELECT latest.*, sm.ticker AS member_ticker FROM (
    SELECT DISTINCT ON (tenant_id, security_id, accession, insider_name, valid_from, txn_seq) *
    FROM fact_insider_txn
    WHERE tenant_id = %(t)s {scope}
    ORDER BY tenant_id, security_id, accession, insider_name, valid_from, txn_seq, recorded_at DESC, id DESC
) latest
LEFT JOIN security_master sm ON sm.id = latest.security_id
WHERE latest.security_title IS NULL
"""


def title_screens(row: Mapping[str, Any]) -> frozenset[str]:
    """The title-reading screens that fire on ``row`` as it stands: ``other_security`` (any code) and
    ``foreign_ordinary`` (code P or S). A NULL title fires neither."""
    out = set()
    if is_other_security(row):
        out.add(OTHER_SECURITY)
    if row.get("txn_code") in _TRADED and _is_foreign_ordinary(dict(row)):
        out.add(FOREIGN_ORDINARY)
    return frozenset(out)


@dataclass
class RepairResult:
    """One run's full accounting — printed so the operator counts the TABLE, not just the read."""

    applied: bool
    rows_null_title: int = 0  # latest-version rows in scope whose title is NULL
    accessions: int = 0  # filings re-parsed
    fact_rows_before: int = 0
    fact_rows_after: int = 0
    rows_versioned: int = 0  # the narrow set: the filled title makes a screen fire
    symbols_filled: int = 0  # of those, the symbol was NULL too and the filing states it
    left_null_no_screen: int = 0  # the filing states a title that fires no screen: left NULL
    filing_states_no_title: int = 0
    not_cached: list[str] = field(default_factory=list)
    parse_errors: list[str] = field(default_factory=list)
    seq_mismatch: list[str] = field(default_factory=list)  # "<acc>#<seq>"
    by_security: Counter = field(default_factory=Counter)  # ticker -> rows versioned
    # the COMPLETE list the apply writes: (title, txn code, screens) -> rows
    titles: Counter = field(default_factory=Counter)

    def title_list(self) -> list[dict[str, Any]]:
        """Every distinct title the apply writes, most rows first: rows, rows per code, the screens it fires."""
        per: dict[str, dict[str, Any]] = {}
        for (title, code, screens), n in self.titles.items():
            e = per.setdefault(
                title, {"title": title, "rows": 0, "by_code": Counter(), "screens": set()}
            )
            e["rows"] += n
            e["by_code"][code or "?"] += n
            e["screens"].update(screens)
        return [
            {**e, "by_code": dict(sorted(e["by_code"].items())), "screens": sorted(e["screens"])}
            for e in sorted(per.values(), key=lambda e: (-e["rows"], e["title"]))
        ]

    def as_json(self) -> dict[str, Any]:
        out = {k: getattr(self, k) for k in self.__dataclass_fields__ if k != "titles"}
        out["by_security"] = dict(self.by_security)
        out["titles"] = self.title_list()
        return out


def _count(conn: psycopg.Connection, tenant_id: UUID) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_insider_txn WHERE tenant_id = %s", (tenant_id,))
        return cur.fetchone()["n"]


def latest_null_title_rows(
    conn: psycopg.Connection, tenant_id: UUID, security_ids: list[UUID] | None = None
) -> list[dict[str, Any]]:
    """Every latest-version ``fact_insider_txn`` row in scope whose title is NULL (all columns + ``member_ticker``)."""
    scope = "" if security_ids is None else "AND security_id = ANY(%(sids)s)"
    with conn.cursor() as cur:
        cur.execute(_LATEST_NULL_TITLE.format(scope=scope), {"t": tenant_id, "sids": security_ids})
        return cur.fetchall()


def run_repair(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    cache_dir: Path = _DEFAULT_CACHE,
    security_ids: list[UUID] | None = None,
    apply: bool,
    log=print,
) -> RepairResult:
    """Version the NULL-title rows whose filing title makes a title screen fire (``apply``), or report what WOULD
    be written. The caller owns the transaction on a dry run (rolls back); ``apply`` commits per 200 filings and
    at the end, then checks the appended count against the plan."""
    if not (cache_dir / "forms").is_dir():
        raise SystemExit(f"no forms/ under cache dir {cache_dir} — wrong --cache-dir? refusing")
    if apply:
        _require_security_scoped_natural_key(conn)
    res = RepairResult(applied=apply)
    res.fact_rows_before = _count(conn, tenant_id)
    rows = latest_null_title_rows(conn, tenant_id, security_ids)
    res.rows_null_title = len(rows)

    by_acc: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_acc.setdefault(str(r["accession"]), []).append(r)
    res.accessions = len(by_acc)

    for i, acc in enumerate(sorted(by_acc)):
        doc = cached_form_doc(cache_dir, acc)
        if doc is None:
            res.not_cached.append(acc)
            continue  # quiet: the filing is in ``not_cached``, which the report prints
        try:
            parsed = parse_form4(doc.read_text(encoding="utf-8"))
        except (ET.ParseError, ValueError, OSError, UnicodeDecodeError) as e:
            res.parse_errors.append(acc)
            log(f"  warn: {acc} unparseable ({e.__class__.__name__}: {e}) — left as stored")
            continue
        by_seq = dict(enumerate(parsed))  # txn_seq -> the ingest's own index
        for row in sorted(by_acc[acc], key=lambda r: (r["txn_seq"] or 0, str(r["id"]))):
            p = by_seq.get(row["txn_seq"])
            if p is None or not _same_txn(p, row["valid_from"], row["txn_code"], row["shares"]):
                res.seq_mismatch.append(f"{acc}#{row['txn_seq']}")
                log(
                    f"  warn: {acc}#{row['txn_seq']} does not match the cached filing — left as stored"
                )
                continue  # quiet: the row is in ``seq_mismatch``, which the report prints
            title = p.get("security_title")
            if title is None:
                res.filing_states_no_title += 1
                continue
            # the stored title is NULL, which fires no title screen: any screen the filed title fires is a change
            screens = title_screens({**row, "security_title": title})
            if not screens:
                res.left_null_no_screen += 1
                continue
            fill: dict[str, Any] = {"security_title": title}
            if row.get("issuer_trading_symbol") is None and p.get("issuer_trading_symbol"):
                fill["issuer_trading_symbol"] = p["issuer_trading_symbol"]
            if apply:
                values = {k: v for k, v in row.items() if k not in _NOT_COPIED}
                values.update(fill)
                values["supersedes"] = row["id"]
                append_fact(conn, "fact_insider_txn", values)
            res.rows_versioned += 1
            res.symbols_filled += "issuer_trading_symbol" in fill
            res.titles[(title, row.get("txn_code"), screens)] += 1
            res.by_security[row.get("member_ticker") or str(row["security_id"])] += 1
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


def report(res: RepairResult, scope: str) -> None:
    mode = "APPLY (versions appended)" if res.applied else "DRY-RUN (read-only; nothing written)"
    verb = "versioned" if res.applied else "WOULD version"
    print(f"\n=== repair insider titles that change a screen — {mode} ===")
    print(f"  scope                             : {scope}")
    print(f"  latest-version rows, NULL title   : {res.rows_null_title} ({res.accessions} filings)")
    print(
        f"  rows {verb:13}                 : {res.rows_versioned} "
        f"(title filled {res.rows_versioned}, symbol filled too {res.symbols_filled})"
    )
    print(f"  left NULL: title fires no screen  : {res.left_null_no_screen}")
    print(f"  left NULL: filing states no title : {res.filing_states_no_title}")
    print(f"  fact_insider_txn rows before/after: {res.fact_rows_before} -> {res.fact_rows_after}")
    print(f"  not cached (left as stored)       : {len(res.not_cached)} {res.not_cached[:10]}")
    print(f"  unparseable (left as stored)      : {len(res.parse_errors)} {res.parse_errors[:10]}")
    print(f"  date/code/shares mismatch         : {len(res.seq_mismatch)} {res.seq_mismatch[:10]}")
    print("  NB never deletes; a NULL title is never screened")
    titles = res.title_list()
    print(
        f"\n--- every title the apply writes: {len(titles)} distinct, {res.rows_versioned} rows ---"
    )
    for e in titles:
        codes = " ".join(f"{c}:{n}" for c, n in e["by_code"].items())
        print(f"  {e['rows']:>6}  [{codes}] [{', '.join(e['screens'])}]  {e['title']}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Fill a missing security_title onto stored insider rows from the cached filings, only where "
        "the filled title makes a title screen fire (non-common security, or the foreign ordinary line); the "
        "filing symbol rides along on those rows. Append-only versions; NULL-only; dry-run by default, listing "
        "every title it would write."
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
    print(f"{TOOL} · target {mask_password(database_url())} · cache {args.cache_dir}")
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
            else:  # the data-repair journal: one row per --apply, under the lock
                data_repair_repo.journal(
                    conn,
                    tool=TOOL,
                    summary=(
                        f"filled the security title on {res.rows_versioned} insider row(s) whose title makes "
                        f"a screen fire ({scope})"
                    ),
                    rows_changed=res.rows_versioned,
                    counts={
                        "rows_versioned": res.rows_versioned,
                        "titles_filled": res.rows_versioned,
                        "symbols_filled": res.symbols_filled,
                        "left_null_no_screen": res.left_null_no_screen,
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
