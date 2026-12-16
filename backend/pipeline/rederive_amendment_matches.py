"""Re-derive legacy system Form 4/A decisions that replace a whole original, append-only.

A standing system ``apply`` with ``replaced_rows`` NULL on a matched disposition
(``is_legacy_whole``) gets its row match computed as at ingest, and is re-recorded (a system revoke
plus a new apply) only when that match changes the read. An unresolved match is reported, never
moved; operator-decided amendments are never touched. Dry run by default; ``--apply`` takes the
repair lock and checks the table count.

    python -m pipeline.rederive_amendment_matches --apply
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from db.session import connect
from domain.insider_amendments import AMENDS_ACCESSION
from pipeline.run_lock import EXIT_ALREADY_RUNNING, PassAlreadyRunning, acquire_repair_lock
from repositories import data_repair_repo
from repositories import insider_amendment_repo as repo


def _count(conn: psycopg.Connection) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM insider_amendment_decision")
        return int(cur.fetchone()["n"])


def _num(v: Any) -> str:
    if v is None:
        return "-"
    f = float(v)
    return f"{f:,.0f}" if f == int(f) else f"{f:,.4f}".rstrip("0")


def _row(r: dict[str, Any]) -> str:
    via = f" (4/A {r['accession']})" if r.get(AMENDS_ACCESSION) else ""
    return f"{r.get('txn_code')} {r.get('valid_from')} {_num(r.get('shares'))} sh{via}"


def _line(it: repo.RederiveItem) -> str:
    n = len(it.replaced_rows) + len(it.kept_rows)
    return (
        f"  {it.ticker or it.security_id} {it.accession} [{it.disposition}] -> "
        f"{','.join(it.original_accessions)}: replaces {len(it.replaced_rows)} of {n} original row(s), "
        f"{len(it.kept_rows)} stand, {it.added} added · reading {it.reading} · "
        f"{it.stale['basis']} NULL -> {it.basis}"
    )


def _original_of(r: dict[str, Any]) -> str:
    return str(r.get(AMENDS_ACCESSION) or r.get("accession"))


def report(plan: repo.RederivePlan) -> None:
    by_basis = Counter(str(i.basis) for i in plan.items)
    by_reading = Counter(i.reading for i in plan.items)
    print(
        f"considered {plan.considered} legacy whole-original system decision(s) · re-derive "
        f"{len(plan.items)} ({', '.join(f'{b} {n}' for b, n in sorted(by_basis.items())) or '-'}; reading "
        f"{', '.join(f'{r} {n}' for r, n in sorted(by_reading.items())) or '-'}) · unchanged read — left as is "
        f"{len(plan.unchanged)} · unresolved match — reported, not moved {len(plan.unresolved)} · operator's — "
        f"untouched {len(plan.operator_held)}"
    )
    for it in plan.items:
        print(_line(it))
    for title, rows in (
        ("unresolved match — R8-B owes these to the operator (not moved):", plan.unresolved),
        ("operator's — untouched:", plan.operator_held),
    ):
        if rows:
            print(title)
            for it in rows:
                print(_line(it))
    for title, rows in (
        ("rows the read GAINS (by original):", plan.gained),
        ("rows the read LOSES (by original):", plan.lost),
    ):
        groups: dict[tuple[str | None, str], list[dict[str, Any]]] = {}
        for ticker, _sid, r in rows:
            groups.setdefault((ticker, _original_of(r)), []).append(r)
        composed = sum(1 for rs in groups.values() if any(r.get(AMENDS_ACCESSION) for r in rs))
        codes = Counter(str(r.get("txn_code")) for _, _, r in rows)
        print(
            f"{title} {len(rows)} row(s) on {len(groups)} original(s) "
            f"({composed} via an amendment's rows — the composition) · by code: "
            + (", ".join(f"{c} {n}" for c, n in sorted(codes.items())) or "-")
        )
        for (ticker, orig), rs in sorted(groups.items(), key=lambda kv: (kv[0][0] or "", kv[0][1])):
            print(f"  {ticker} {orig}: " + "; ".join(_row(r) for r in rs))


def _jsonable(x: Any) -> Any:
    if isinstance(x, (datetime, date)):
        return x.isoformat()
    if isinstance(x, (UUID, Decimal)):
        return str(x)
    if isinstance(x, dict):
        return {k: _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    return x


def plan_json(plan: repo.RederivePlan) -> dict[str, Any]:
    def item(it: repo.RederiveItem) -> dict[str, Any]:
        return {
            "security_id": it.security_id,
            "ticker": it.ticker,
            "accession": it.accession,
            "disposition": it.disposition,
            "original_accessions": it.original_accessions,
            "stale": {k: it.stale.get(k) for k in ("id", "action", "basis", "recorded_at")},
            "replaced_rows": it.replaced_rows,
            "kept_rows": it.kept_rows,
            "added": it.added,
            "reading": it.reading,
            "passage": it.passage,
            "basis": it.basis,
            "signal_effect": it.signal_effect,
        }

    def row(t: tuple[str | None, UUID, dict[str, Any]]) -> dict[str, Any]:
        ticker, sid, r = t
        keep = (
            "accession",
            "txn_seq",
            "insider_name",
            "txn_code",
            "valid_from",
            "shares",
            "price",
            AMENDS_ACCESSION,
        )
        return {"ticker": ticker, "security_id": sid, **{k: r.get(k) for k in keep}}

    return _jsonable(
        {
            "considered": plan.considered,
            "items": [item(i) for i in plan.items],
            "unchanged": [item(i) for i in plan.unchanged],
            "unresolved": [item(i) for i in plan.unresolved],
            "operator_held": [item(i) for i in plan.operator_held],
            "gained": [row(t) for t in plan.gained],
            "lost": [row(t) for t in plan.lost],
        }
    )


def run(*, apply: bool, report_json: Path | None) -> repo.RederiveResult | None:
    lock = acquire_repair_lock(holder="rederive_amendment_matches") if apply else None
    try:
        conn = connect()
        try:
            conn.read_only = not apply  # a dry run PHYSICALLY cannot write
            before = _count(conn)
            plan = repo.rederive_plan(conn)
            report(plan)
            if report_json is not None:
                report_json.write_text(json.dumps(plan_json(plan), indent=2), encoding="utf-8")
                print(f"report: {report_json}")
            if not apply:
                conn.rollback()
                print("DRY-RUN — nothing written (pass --apply to append the re-derivations)")
                return None
            result = repo.rederive(conn, plan)
            after = _count(conn)
            if after - before != result.revokes + result.decisions:
                conn.rollback()
                raise SystemExit(
                    f"ABORTED: count mismatch (insider_amendment_decision {before}->{after}, planned "
                    f"+{result.revokes + result.decisions}) — ROLLED BACK, nothing written"
                )
            conn.commit()
            print(
                f"APPLIED: {result.revokes} system revoke(s), {result.decisions} re-derived system "
                f"decision(s) · skipped (moved since the plan) {len(result.skipped)} · "
                f"insider_amendment_decision {before} -> {after}"
            )
            # the data-repair journal: one row per --apply, under the lock
            data_repair_repo.journal(
                conn,
                tool="rederive_amendment_matches",
                summary=f"re-derived {result.decisions} Form 4/A amendment decision(s) as row matches",
                rows_changed=result.revokes + result.decisions,
                counts={
                    "revokes": result.revokes,
                    "decisions": result.decisions,
                    "skipped": len(result.skipped),
                },
            )
            return result
        finally:
            conn.close()
    finally:
        if lock is not None:
            lock.release()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="R8 re-derivation: re-record the legacy system Form 4/A decisions that replace a WHOLE "
        "original (written before the row match) with the row match, where it changes the read. Append-only; "
        "dry-run by default."
    )
    p.add_argument("--apply", action="store_true", help="append (default: dry-run, read-only)")
    p.add_argument("--report-json", default=None, help="write the plan as JSON to this path")
    args = p.parse_args(argv)
    try:
        run(apply=args.apply, report_json=Path(args.report_json) if args.report_json else None)
    except (
        PassAlreadyRunning
    ) as exc:  # also FactWritersBusy (a subclass): company writers did not drain
        print(
            f"rederive_amendment_matches: ALREADY RUNNING — {exc}. Nothing was written "
            f"(exit {EXIT_ALREADY_RUNNING})"
        )
        raise SystemExit(EXIT_ALREADY_RUNNING) from None


if __name__ == "__main__":
    main()
