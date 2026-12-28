"""Repair CLI: delete byte-identical bitemporal re-versions of a fact.

A row equal to the version just before it is a copy. The earliest of each run is kept, so no as-of
read can observe the delete; so are a row a self-FK points at and a bar a ``price_bar_fill`` names.
``--verify-asof`` rolls back a table whose delete changes any canonical call.

    python -m pipeline.dedup_identical_versions                                  # dry-run (default)
    python -m pipeline.dedup_identical_versions --apply --verify-asof YYYY-MM-DD # write + verify
"""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from db.bitemporal import _FACT_IDENTITY
from db.clock import db_now
from db.session import DEFAULT_TENANT_ID, host_and_db
from domain.scopes import WORKSPACE_ANY
from pipeline.call_for_thesis import call_for_thesis
from pipeline.run_lock import repair_lock_or_exit
from repositories import calls_repo, data_repair_repo, thesis_repo

# The two large tables, the only ones worth the extra top-5-partitions query in the report.
_BIG_TABLES = frozenset({"fact_price_eod", "fact_insider_txn"})

# Columns never part of the payload compare: a NEW version always gets a new id, and recorded_at IS the
# version axis (the transaction-time clock) — comparing on it would make every row unique by definition.
_NOT_PAYLOAD = frozenset({"id", "recorded_at"})


# --------------------------------------------------------------------------------------------------
# Schema introspection — derives scope column + payload columns per table from information_schema,
# never hardcoded (verify the scope column per table via information_schema rather than assuming).
# --------------------------------------------------------------------------------------------------


def _table_columns(conn: psycopg.Connection, table: str) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position",
            (table,),
        )
        return [r["column_name"] for r in cur.fetchall()]


def payload_columns(conn: psycopg.Connection, table: str) -> list[str]:
    """Every column except ``id`` / ``recorded_at`` — the compare basis for "is this a redundant copy"."""
    cols = _table_columns(conn, table)
    if not cols:
        raise ValueError(f"no columns found for table {table!r} — wrong DB / schema?")
    return [c for c in cols if c not in _NOT_PAYLOAD]


def scope_column(conn: psycopg.Connection, table: str) -> str:
    """``thesis_id`` for the one thesis-scoped fact table, else ``security_id`` — DERIVED, not assumed."""
    cols = set(_table_columns(conn, table))
    if "thesis_id" in cols:
        return "thesis_id"
    if "security_id" in cols:
        return "security_id"
    raise ValueError(
        f"{table!r} has neither thesis_id nor security_id — cannot derive its scope column"
    )


def partition_columns(scope_col: str, table: str) -> list[str]:
    """``(tenant_id, scope_col, *natural_key_cols)`` — the SAME de-dup-the-column-list shape
    ``db.bitemporal.as_of_many`` already uses for its ``DISTINCT ON`` partition. ``_FACT_IDENTITY[table]``
    is the natural key WITHIN one scope (mirrors how ``_as_of`` reads it under a ``WHERE scope = ...``
    filter); this tool scans the WHOLE table, so the scope column is prefixed explicitly."""
    return ["tenant_id", scope_col] + [c for c in _FACT_IDENTITY[table] if c != scope_col]


def self_referencing_fk_columns(conn: psycopg.Connection, table: str) -> list[str]:
    """FK columns on ``table`` that point back at ``table`` itself (``supersedes``), read from
    ``information_schema``. A row they reference is kept, since deleting it would orphan the
    pointer. Raises ``ValueError`` if another table holds an FK onto ``table``, which this tool does
    not handle.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT tc.table_name AS referencing_table, kcu.column_name AS referencing_column "
            "FROM information_schema.table_constraints tc "
            "JOIN information_schema.key_column_usage kcu "
            "  ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema "
            "JOIN information_schema.constraint_column_usage ccu "
            "  ON tc.constraint_name = ccu.constraint_name AND tc.table_schema = ccu.table_schema "
            "WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = 'public' "
            "  AND ccu.table_name = %s",
            (table,),
        )
        rows = cur.fetchall()
    self_cols = sorted({r["referencing_column"] for r in rows if r["referencing_table"] == table})
    external = sorted(
        {
            f"{r['referencing_table']}.{r['referencing_column']}"
            for r in rows
            if r["referencing_table"] != table
        }
    )
    if external:
        raise ValueError(
            f"{table!r} is referenced by FK(s) from another table {external} that this tool does not "
            "account for — deleting a row could orphan them. Refusing until dedup_identical_versions "
            "is updated to exclude rows referenced from outside the table too."
        )
    return self_cols


# --------------------------------------------------------------------------------------------------
# The shared "is this row a redundant copy of its immediate predecessor" query — one builder, reused by
# the dry-run report, the top-5-partitions breakdown, and the delete.
# --------------------------------------------------------------------------------------------------


def _tenant_where(tenant_id: UUID | None) -> tuple[sql.Composable, dict]:
    if tenant_id is None:
        return sql.SQL(""), {}
    return sql.SQL(" WHERE tenant_id = %(tenant_id)s"), {"tenant_id": tenant_id}


def _is_dup_select(
    table: str, payload_cols: list[str], partition_cols: list[str], where: sql.Composable
) -> sql.Composed:
    payload = sql.SQL(", ").join(sql.Identifier(c) for c in payload_cols)
    partition = sql.SQL(", ").join(sql.Identifier(c) for c in partition_cols)
    return sql.SQL(
        "SELECT id, {partition}, "
        "ROW({payload}) IS NOT DISTINCT FROM "
        "lag(ROW({payload})) OVER (PARTITION BY {partition} ORDER BY recorded_at, id) AS is_dup "
        "FROM {table}{where}"
    ).format(partition=partition, payload=payload, table=sql.Identifier(table), where=where)


def _candidates_select(
    conn: psycopg.Connection, table: str, tenant_id: UUID | None
) -> tuple[sql.Composed, dict, list[str]]:
    """The per-row flags every query below is built on: ``is_dup`` (payload matches the predecessor
    in its partition) and ``is_referenced`` (a self-FK, or a ``price_bar_fill`` row, points at it). Returns ``(select,
    params, partition_cols)``. ``is_referenced`` is a ``LEFT JOIN``, never ``IN (SELECT ...)``,
    which can degrade to a per-row scan.
    """
    if table not in _FACT_IDENTITY:
        raise ValueError(f"unknown fact table: {table!r}")
    payload_cols = payload_columns(conn, table)
    scope_col = scope_column(conn, table)
    partition_cols = partition_columns(scope_col, table)
    where, params = _tenant_where(tenant_id)
    inner = _is_dup_select(table, payload_cols, partition_cols, where)
    partition = sql.SQL(", ").join(sql.Identifier(c) for c in partition_cols)
    fk_cols = self_referencing_fk_columns(conn, table)
    pointers: list[sql.Composable] = [
        sql.SQL("SELECT DISTINCT {c} AS rid FROM {t} WHERE {c} IS NOT NULL").format(
            c=sql.Identifier(c), t=sql.Identifier(table)
        )
        for c in fk_cols
    ]
    if table == "fact_price_eod":
        # by (company, day, stamp), which is unique: no FK says so
        pointers.append(
            sql.SQL(
                "SELECT p.id AS rid FROM price_bar_fill f JOIN fact_price_eod p "
                "ON p.tenant_id = f.tenant_id AND p.security_id = f.security_id "
                "AND p.d = f.d AND p.recorded_at = f.bar_recorded_at"
            )
        )
    if pointers:
        referenced = sql.SQL(" UNION ").join(pointers)
        select = sql.SQL(
            "SELECT y.id, {partition}, y.is_dup, (r.rid IS NOT NULL) AS is_referenced "
            "FROM ({inner}) y LEFT JOIN ({referenced}) r ON r.rid = y.id"
        ).format(partition=partition, inner=inner, referenced=referenced)
    else:
        select = sql.SQL(
            "SELECT y.id, {partition}, y.is_dup, false AS is_referenced FROM ({inner}) y"
        ).format(partition=partition, inner=inner)
    return select, params, partition_cols


@dataclass
class Candidates:
    """One execution of the candidates query, split into deletable and referenced ids. Computed once
    per table per run, because the whole-table window query is the expensive part."""

    table: str
    deletable_ids: list[UUID]  # payload-duplicate AND unreferenced — safe to delete
    referenced_ids: list[UUID]  # payload-duplicate but referenced by another row — KEPT

    @property
    def identical_copies(self) -> int:
        return len(self.deletable_ids) + len(self.referenced_ids)


def fetch_candidates(
    conn: psycopg.Connection, table: str, *, tenant_id: UUID | None = None
) -> Candidates:
    """Run the shared is_dup/is_referenced query EXACTLY ONCE and partition the flagged rows in
    Python. ``build_report`` and ``apply_table`` both call this (and only this) for the candidate set
    — never ``duplicate_ids``/``referenced_duplicate_ids`` separately — so a table's window query is
    never paid for twice in the same run. Ordered by id for deterministic test/report output."""
    select, params, _ = _candidates_select(conn, table, tenant_id)
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL("SELECT id, is_referenced FROM ({s}) z WHERE is_dup ORDER BY id").format(
                s=select
            ),
            params,
        )
        rows = cur.fetchall()
    deletable = [r["id"] for r in rows if not r["is_referenced"]]
    referenced = [r["id"] for r in rows if r["is_referenced"]]
    return Candidates(table=table, deletable_ids=deletable, referenced_ids=referenced)


def duplicate_ids(
    conn: psycopg.Connection, table: str, *, tenant_id: UUID | None = None
) -> list[UUID]:
    """Convenience wrapper over ``fetch_candidates`` for callers (tests, ad-hoc use) that only need the
    DELETABLE ids. Runs the full candidates query on its own — prefer ``fetch_candidates`` directly
    when you also need ``referenced_ids``, to avoid paying for the query twice."""
    return fetch_candidates(conn, table, tenant_id=tenant_id).deletable_ids


def referenced_duplicate_ids(
    conn: psycopg.Connection, table: str, *, tenant_id: UUID | None = None
) -> list[UUID]:
    """Convenience wrapper over ``fetch_candidates`` for callers that only need the REFERENCED (kept)
    ids. Same caveat as ``duplicate_ids`` — prefer ``fetch_candidates`` when you need both."""
    return fetch_candidates(conn, table, tenant_id=tenant_id).referenced_ids


def top_duplicate_partitions(
    conn: psycopg.Connection, table: str, *, tenant_id: UUID | None = None, limit: int = 5
) -> list[dict]:
    """The ``limit`` partitions with the most DELETABLE identical-copy rows — the "which name/date is
    the pile-up concentrated on" breakdown for the two big tables (a referenced-and-kept row never
    actually shrinks the table, so it's excluded from this concentration view too)."""
    select, params, partition_cols = _candidates_select(conn, table, tenant_id)
    part_list = sql.SQL(", ").join(sql.Identifier(c) for c in partition_cols)
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL(
                "SELECT {p}, count(*) AS copies FROM ({s}) z WHERE is_dup AND NOT is_referenced "
                "GROUP BY {p} ORDER BY copies DESC LIMIT %(limit)s"
            ).format(p=part_list, s=select),
            {**params, "limit": limit},
        )
        return [dict(r) for r in cur.fetchall()]


def row_count(conn: psycopg.Connection, table: str, *, tenant_id: UUID | None = None) -> int:
    """COUNT THE TABLE — the CLAUDE.md convention: idempotency/impact must be proven against the raw
    row count, never the as-of read (which already dedups and would hide a stuck duplicate append).
    """
    where, params = _tenant_where(tenant_id)
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL("SELECT count(*) AS n FROM {t}{w}").format(t=sql.Identifier(table), w=where),
            params,
        )
        return cur.fetchone()["n"]


def distinct_fact_count(
    conn: psycopg.Connection, table: str, *, tenant_id: UUID | None = None
) -> int:
    scope_col = scope_column(conn, table)
    partition_cols = partition_columns(scope_col, table)
    where, params = _tenant_where(tenant_id)
    part_list = sql.SQL(", ").join(sql.Identifier(c) for c in partition_cols)
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL("SELECT count(*) AS n FROM (SELECT DISTINCT {p} FROM {t}{w}) s").format(
                p=part_list, t=sql.Identifier(table), w=where
            ),
            params,
        )
        return cur.fetchone()["n"]


def table_size(conn: psycopg.Connection, table: str) -> int:
    """``pg_total_relation_size`` (table + indexes + TOAST) in bytes — reported before/after so the
    operator sees size does NOT shrink from the DELETE alone (only a non-locking ``VACUUM (ANALYZE)``
    runs here; reclaiming the file needs ``VACUUM FULL`` in a maintenance window)."""
    with conn.cursor() as cur:
        cur.execute("SELECT pg_total_relation_size(%s::regclass) AS n", (table,))
        return cur.fetchone()["n"]


# --------------------------------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------------------------------


@dataclass
class TableReport:
    table: str
    rows: int
    distinct_facts: int
    identical_copies: int  # payload-duplicate rows, total (referenced_kept + deletable)
    referenced_kept: int  # of those, pinned by another row that points at it — KEPT
    deletable: int  # of those, safe to delete
    top_partitions: list[dict] = field(default_factory=list)
    size_bytes: int = 0


def build_report(
    conn: psycopg.Connection, table: str, *, tenant_id: UUID | None = None
) -> TableReport:
    # ONE candidates query (fetch_candidates), never duplicate_ids + referenced_duplicate_ids
    # separately — see Candidates' docstring for why paying for the window query twice matters.
    candidates = fetch_candidates(conn, table, tenant_id=tenant_id)
    top = top_duplicate_partitions(conn, table, tenant_id=tenant_id) if table in _BIG_TABLES else []
    return TableReport(
        table=table,
        rows=row_count(conn, table, tenant_id=tenant_id),
        distinct_facts=distinct_fact_count(conn, table, tenant_id=tenant_id),
        identical_copies=candidates.identical_copies,
        referenced_kept=len(candidates.referenced_ids),
        deletable=len(candidates.deletable_ids),
        top_partitions=top,
        size_bytes=table_size(conn, table),
    )


def _human(nbytes: int) -> str:
    v = float(nbytes)
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return f"{v:.1f}{unit}"
        v /= 1024
    return f"{v:.1f}GB"  # pragma: no cover


def _print_report(rep: TableReport) -> None:
    print(f"\n-- {rep.table} --")
    print(f"  rows                    : {rep.rows}")
    print(f"  distinct facts          : {rep.distinct_facts}")
    print(f"  identical later copies  : {rep.identical_copies}")
    print(f"    referenced by a supersedes-style FK (kept) : {rep.referenced_kept}")
    print(f"    deletable                                  : {rep.deletable}")
    print(f"  on-disk size            : {_human(rep.size_bytes)} ({rep.size_bytes} bytes)")
    for p in rep.top_partitions:
        copies = p["copies"]
        key = {k: v for k, v in p.items() if k != "copies"}
        print(f"    {copies:>6} copies  {key}")


@dataclass
class ApplyResult:
    table: str
    rows_before: int
    rows_after: int
    size_before: int
    size_after: int
    identical_copies: int
    referenced_kept: int
    deleted: int


def _print_apply(res: ApplyResult) -> None:
    print(f"\n-- {res.table} — APPLIED --")
    print(f"  rows before : {res.rows_before}")
    print(f"  rows after  : {res.rows_after}")
    print(
        f"  identical later copies : {res.identical_copies}  "
        f"(referenced by a supersedes-style FK, kept: {res.referenced_kept})"
    )
    print(f"  deleted     : {res.deleted}")
    print(f"  size before : {_human(res.size_before)} ({res.size_before} bytes)")
    print(
        f"  size after  : {_human(res.size_after)} ({res.size_after} bytes)  "
        f"[VACUUM (ANALYZE) only — file size does NOT shrink until a VACUUM FULL / maintenance window]"
    )


# --------------------------------------------------------------------------------------------------
# --verify-asof — the canonical-call safety net
# --------------------------------------------------------------------------------------------------


def snapshot_canonical_calls(
    conn: psycopg.Connection, asof: date, known_at: datetime
) -> dict[UUID, str]:
    """``calls_repo._canonical`` of every non-archived thesis's CallCard at ``asof``/``known_at``,
    read-only (``record=False``) — the "did this DELETE change what any call reads" snapshot."""
    out: dict[UUID, str] = {}
    for thesis in thesis_repo.list_all(conn, include_archived=False, workspace=WORKSPACE_ANY):
        card = call_for_thesis(conn, thesis.id, asof, known_at=known_at, record=False)
        out[thesis.id] = calls_repo._canonical(card)
    return out


def diff_snapshots(before: dict[UUID, str], after: dict[UUID, str]) -> list[UUID]:
    ids = set(before) | set(after)
    return sorted(tid for tid in ids if before.get(tid) != after.get(tid))


# --------------------------------------------------------------------------------------------------
# Apply
# --------------------------------------------------------------------------------------------------


def apply_table(
    conn: psycopg.Connection, table: str, *, tenant_id: UUID | None = None
) -> Candidates:
    """Delete exactly the DELETABLE duplicate ids for ``table`` (a row referenced by a self-FK pointer
    is excluded — uncommitted; the caller owns the transaction). Runs ``fetch_candidates`` ONCE and
    returns the full ``Candidates`` — ``deletable_ids`` is what was just removed, ``referenced_ids`` is
    what was kept — so a caller (``main``'s apply loop) never re-queries just to report the
    referenced-kept count."""
    candidates = fetch_candidates(conn, table, tenant_id=tenant_id)
    if candidates.deletable_ids:
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("DELETE FROM {t} WHERE id = ANY(%(ids)s)").format(t=sql.Identifier(table)),
                {"ids": candidates.deletable_ids},
            )
    return candidates


def vacuum_analyze(conn: psycopg.Connection, table: str) -> None:
    """Non-locking ``VACUUM (ANALYZE)`` — must run outside a transaction block (autocommit). Refreshes
    planner statistics and frees space FOR REUSE; never shrinks the on-disk file (that needs
    ``VACUUM FULL``, which takes an exclusive lock — deliberately not run here)."""
    prior = conn.autocommit
    conn.autocommit = True
    try:
        conn.execute(sql.SQL("VACUUM (ANALYZE) {t}").format(t=sql.Identifier(table)))
    finally:
        conn.autocommit = prior


# --------------------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------------------


def require_database_url() -> str:
    """``DATABASE_URL`` must be set explicitly, with no fallback (``db.session.database_url`` falls
    back to a default DSN). This is a destructive repair tool."""
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit(
            "DATABASE_URL is not set. This is a DESTRUCTIVE repair tool (it deletes rows) — refusing "
            "to fall back to any default. Set DATABASE_URL to the exact target DB and rerun."
        )
    return url


def _validate_tables(names: list[str]) -> list[str]:
    unknown = [n for n in names if n not in _FACT_IDENTITY]
    if unknown:
        raise SystemExit(
            f"unknown table(s) {unknown!r} — must be one of {sorted(_FACT_IDENTITY)}. Refusing."
        )
    return names


def _parse_date(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def _parse_uuid(s: str) -> UUID:
    return UUID(s)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Delete byte-identical bitemporal fact re-versions (B2 — the seed pile-up). "
        "Dry-run by default; --apply writes."
    )
    p.add_argument(
        "--apply", action="store_true", help="write the deletes (default: dry-run report only)"
    )
    p.add_argument(
        "--tables",
        default=None,
        help="comma-separated subset of fact tables (default: every table in _FACT_IDENTITY)",
    )
    p.add_argument("--tenant", type=_parse_uuid, default=None, help="restrict to one tenant_id")
    p.add_argument(
        "--verify-asof",
        type=_parse_date,
        default=None,
        metavar="YYYY-MM-DD",
        help="--apply only: before/after every table's delete, assert every non-archived thesis's "
        "canonical call at this as-of (one pinned known_at) is unchanged; abort+rollback on any diff",
    )
    args = p.parse_args(argv)

    url = require_database_url()
    print(f"target DB : {host_and_db(url)}")
    tables = _validate_tables(args.tables.split(",")) if args.tables else sorted(_FACT_IDENTITY)

    # a writing run excludes the nightly pass AND every company writer (pipeline.run_lock): its
    # window query reads each table whole and its delete must not race an append; exit 75 if busy
    lock = (
        repair_lock_or_exit(holder="dedup_identical_versions", conninfo=url) if args.apply else None
    )
    conn = psycopg.connect(url, row_factory=dict_row)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database() AS db")
            print(f"connected : current_database() = {cur.fetchone()['db']}")

        if not args.apply:
            print("\n=== dedup_identical_versions — DRY-RUN (nothing written) ===")
            for table in tables:
                _print_report(build_report(conn, table, tenant_id=args.tenant))
            conn.rollback()  # read-only; nothing to commit
            print(
                "\nSUMMARY: dry-run only, nothing written — rerun with --apply to delete "
                "the reported candidates"
            )
            return

        # --verify-asof: pin ONE known_at for the whole run, snapshot BEFORE touching any table.
        # ONE clock: this bound is compared against database-stamped ``recorded_at`` values, so it comes
        # from the database (``db.clock``). A host clock running behind would hide a just-ingested fact
        # from the BEFORE snapshot and report a spurious card difference in the verify.
        known_at = db_now(conn)
        before_snapshot: dict[UUID, str] | None = None
        if args.verify_asof is not None:
            before_snapshot = snapshot_canonical_calls(conn, args.verify_asof, known_at)
            conn.rollback()  # the snapshot is read-only; keep it out of the first table's transaction
            print(
                f"\nverify-asof baseline: {len(before_snapshot)} non-archived thesis call(s) "
                f"@ asof={args.verify_asof} known_at={known_at.isoformat()}"
            )

        print("\n=== dedup_identical_versions — APPLY ===")
        results: list[ApplyResult] = []
        for table in tables:
            rows_before = row_count(conn, table, tenant_id=args.tenant)
            size_before = table_size(conn, table)
            # one candidates query plus the delete; apply_table returns the full Candidates, so the
            # referenced-kept count below needs no second window query
            candidates = apply_table(conn, table, tenant_id=args.tenant)  # uncommitted

            if before_snapshot is not None:
                after_snapshot = snapshot_canonical_calls(conn, args.verify_asof, known_at)
                diffs = diff_snapshots(before_snapshot, after_snapshot)
                if diffs:
                    conn.rollback()
                    print(
                        f"\nVERIFY-ASOF FAILED after deleting from {table}: "
                        f"{len(diffs)} thesis call(s) changed — ROLLED BACK, aborting run."
                    )
                    for tid in diffs[:10]:
                        print(f"  changed: {tid}")
                    raise SystemExit(1)

            conn.commit()
            vacuum_analyze(conn, table)
            rows_after = row_count(conn, table, tenant_id=args.tenant)
            size_after = table_size(conn, table)
            res = ApplyResult(
                table=table,
                rows_before=rows_before,
                rows_after=rows_after,
                size_before=size_before,
                size_after=size_after,
                identical_copies=candidates.identical_copies,
                referenced_kept=len(candidates.referenced_ids),
                deleted=len(candidates.deletable_ids),
            )
            results.append(res)
            _print_apply(res)

        total_deleted = sum(r.deleted for r in results)
        total_referenced_kept = sum(r.referenced_kept for r in results)
        verify_line = (
            f"verify_asof=PASS(asof={args.verify_asof},known_at={known_at.isoformat()})"
            if before_snapshot is not None
            else "verify_asof=SKIPPED"
        )
        per_table = " ".join(f"{r.table}=-{r.deleted}rows" for r in results)
        print(
            f"\nSUMMARY: {per_table} total_deleted={total_deleted} "
            f"total_referenced_kept={total_referenced_kept} {verify_line}"
        )
        # the data-repair journal: one row per --apply (a DELETE: an older cut sees it too)
        data_repair_repo.journal(
            conn,
            tool="dedup_identical_versions",
            summary=f"deleted {total_deleted} byte-identical fact re-version(s)",
            rows_changed=total_deleted,
            deletes=True,
            counts={r.table: r.deleted for r in results},
            tenant_id=args.tenant or DEFAULT_TENANT_ID,
        )
    finally:
        conn.close()
        if lock is not None:
            lock.release()


if __name__ == "__main__":
    main()
