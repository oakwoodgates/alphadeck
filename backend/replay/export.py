from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
from psycopg import sql

from db.bitemporal import _FACT_IDENTITY, DISPLAY_ONLY_FACT_TABLES
from db.public_clock import (
    CEILING_PARAM,
    INGESTED_COL,
    PUBLIC_COL,
    PUBLIC_TIME,
    aux_public_sql,
    hold_select_sql,
    partition_cols,
    public_params,
    public_versions_sql,
    split_versions_sql,
    to_public_row,
)
from db.set_aside import active_ids, exclusion_sql, has_set_aside
from domain.scopes import as_tenants, resolve_scopes, tenants_for
from securities.cik_lineage import STANDING_PREDECESSOR_SQL

# The bitemporal fact tables, taken from the as-of read's own whitelist (single source of truth — the
# mirror can never drift from the set of tables the live reader knows) MINUS the display-only tables no detector
# reads (``db.bitemporal.DISPLAY_ONLY_FACT_TABLES``): ``connect_mirror`` requires a file for every table in this
# set, so one added here would make every frozen mirror written before it unreadable — for rows no replay reads.
FACT_TABLES: tuple[str, ...] = tuple(t for t in _FACT_IDENTITY if t not in DISPLAY_ONLY_FACT_TABLES)

MANIFEST_NAME = "manifest.json"

# --- The public clock -----------------------------------------------------------------------------
# History is judged on the public clock (invariant #1). The per-table registry is
# ``db.public_clock.PUBLIC_TIME``, and a public export runs the same ``public_versions_sql`` the
# live history read runs. ``clock="record"`` is the parity gate's mode: every row, every version,
# ``recorded_at`` untouched, in ``_EXPORT_ORDER``.
#
# A table absent from the registry is excluded whole from a public mirror and named in the manifest
# with the detectors it blinds. A row whose public instant is NULL (a Form 4 with no acceptance on
# any version) is excluded and counted. Nothing is estimated from a neighboring column.
_PUBLIC_CLOCK = PUBLIC_TIME  # the name this module's callers and tests read


# Postgres type OID -> Arrow type, so the Parquet schema is EXPLICIT (correct even for an empty table — a
# tenant missing one fact kind still gets a date-typed `valid_from`, so the as-of date filter binds). numeric
# -> float64 (we float() it; every detector floats numerics anyway, so this is lossless for the call); uuid /
# jsonb / text -> string; date -> date32; timestamptz -> tz-aware timestamp. Unknown OIDs fall back to string.
_OID_ARROW: dict[int, pa.DataType] = {
    16: pa.bool_(),  # bool
    21: pa.int64(),  # int2
    23: pa.int64(),  # int4
    20: pa.int64(),  # int8
    25: pa.string(),  # text
    1043: pa.string(),  # varchar
    1082: pa.date32(),  # date  (valid_from / valid_to / d / horizon_end)
    1114: pa.timestamp("us"),  # timestamp (no tz)
    1184: pa.timestamp("us", tz="UTC"),  # timestamptz (recorded_at)
    700: pa.float64(),  # float4
    701: pa.float64(),  # float8
    1700: pa.float64(),  # numeric (close/usd/shares/... -> float)
    2950: pa.string(),  # uuid
    # uuid[] (fact_thesis_catalyst.security_ids): stored as a JSON array of uuid strings in stored
    # order, decoded by ``replay.pit._JSON_COLS``; named so the type is explicit
    2951: pa.string(),
    114: pa.string(),  # json
    3802: pa.string(),  # jsonb (terms -> JSON string; the accessor json.loads it back)
}


def _coerce(v: Any) -> Any:
    """Coerce a Postgres value to the Parquet schema's Python type. Lossless for what the call cares about:
    numerics float (every detector ``float(...)``s them), uuids stringify, jsonb (dict/list — fact_dilution
    .terms) JSON-dumps (the accessor ``json.loads`` it back so ``ConvertTerms.model_validate`` still gets a
    dict). dates / datetimes / strings / ints / None pass through."""
    if isinstance(v, UUID):
        return str(v)
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, sort_keys=True, default=str)
    return v


def _ceiling_sql(known_by: datetime | None, alias: str | None = None) -> sql.Composable:
    """The FREEZE CEILING (``db.public_clock.CEILING_PARAM``) on a plain scan: `` AND recorded_at <= cut``
    when ``known_by`` is set, else nothing (the export is then byte-identical to before the ceiling).
    """
    if known_by is None:
        return sql.SQL("")
    col = sql.Identifier(alias, "recorded_at") if alias else sql.Identifier("recorded_at")
    return sql.SQL(" AND {} <= {}").format(col, sql.Placeholder(CEILING_PARAM))


# The record-mode order for every record-clock file written from a versioned table. ``id`` is the
# primary key of each, so ``(recorded_at, id)`` is a total order and the Parquet bytes (and the
# mirror hash) do not depend on the query plan. ``recorded_at`` ties are common (one transaction
# shares ``now()``); ``id`` breaks them. The public path keeps its own total order
# (``_read_table_public``).
_EXPORT_ORDER: tuple[str, ...] = ("recorded_at", "id")


def _order_sql(alias: str | None = None) -> sql.Composable:
    """`` ORDER BY recorded_at, id`` (``_EXPORT_ORDER``), each column ``alias``-qualified when given."""
    cols = [sql.Identifier(alias, c) if alias else sql.Identifier(c) for c in _EXPORT_ORDER]
    return sql.SQL(" ORDER BY {}").format(sql.SQL(", ").join(cols))


def _read_table(
    conn: psycopg.Connection,
    table: str,
    tenants: UUID | Sequence[UUID],
    *,
    known_by: datetime | None = None,
) -> tuple[pa.Schema, list[dict]]:
    """All columns and rows of one fact table for ``tenants``, with an Arrow schema from the
    Postgres column types, in ``_EXPORT_ORDER``.

    Set-aside versions (``db.set_aside``) are skipped, as the live read skips them. ``known_by``
    keeps only rows recorded by that cut, with set-asides judged as they stood at it.
    """
    at = sql.Placeholder(CEILING_PARAM) if known_by is not None else None
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL("SELECT * FROM {} WHERE tenant_id = ANY(%(tenants)s){}{}{}").format(
                sql.Identifier(table),
                exclusion_sql(table, at=at),
                _ceiling_sql(known_by),
                _order_sql(),
            ),
            {"tenants": list(as_tenants(tenants)), CEILING_PARAM: known_by},
        )
        rows = cur.fetchall()
        schema = pa.schema(
            [(d.name, _OID_ARROW.get(d.type_code, pa.string())) for d in cur.description]
        )
    return schema, rows


def _count_set_aside(
    conn: psycopg.Connection,
    table: str,
    tenants: UUID | Sequence[UUID],
    *,
    known_by: datetime | None = None,
) -> int:
    """How many of the tenants' stored versions of ``table`` are actively set aside: the versions
    both export modes leave out. ``known_by`` counts versions stored by the cut whose set-aside was
    active at the cut."""
    at = sql.Placeholder(CEILING_PARAM) if known_by is not None else None
    query = sql.SQL(
        "SELECT count(*) AS n FROM {} WHERE tenant_id = ANY(%(tenants)s) AND id IN ({}){}"
    ).format(sql.Identifier(table), active_ids(table, at=at), _ceiling_sql(known_by))
    with conn.cursor() as cur:
        cur.execute(query, {"tenants": list(as_tenants(tenants)), CEILING_PARAM: known_by})
        return cur.fetchone()["n"]


def _read_table_public(
    conn: psycopg.Connection,
    table: str,
    tenants: UUID | Sequence[UUID],
    *,
    known_by: datetime | None = None,
) -> tuple[pa.Schema, list[dict], dict[str, int]]:
    """Read one fact table onto the public clock: ``recorded_at`` becomes each version's public
    instant and the ingest instant moves to ``ingested_at``.

    Keeps the latest version per (identity, public instant), so the reader's random-``id`` tiebreak
    never decides. Rows with no public instant are dropped and counted. Returns the schema, the rows
    and the manifest counts.
    """
    part_cols = partition_cols(
        table
    )  # one tenant per table (domain.scopes.tenants_for, V2): no union
    part = sql.SQL(", ").join(sql.Identifier(c) for c in part_cols)
    versions = public_versions_sql(
        table,
        where=sql.SQL("tenant_id = ANY(%(tenants)s)"),
        serve=False,
        ceiling=known_by is not None,
    )
    pub = sql.Identifier(PUBLIC_COL)
    # Already a total order, so not ``_EXPORT_ORDER``: the ``_rn = 1`` filter keeps one row per
    # ``(partition, public instant)``, the sort key. Changing it would move every public export's
    # bytes.
    query = sql.SQL(
        "WITH v AS ({versions}) "
        "SELECT *, ROW_NUMBER() OVER ("
        "    PARTITION BY {part}, {pub} ORDER BY recorded_at DESC, id DESC) AS _rn "
        "FROM v ORDER BY {part}, {pub}"
    ).format(versions=versions, part=part, pub=pub)

    with conn.cursor() as cur:
        cur.execute(query, {"tenants": list(as_tenants(tenants)), **public_params(known_by)})
        raw = cur.fetchall()
        schema = pa.schema(
            [
                (d.name, _OID_ARROW.get(d.type_code, pa.string()))
                for d in cur.description
                if not d.name.startswith("_")
            ]
            + [(INGESTED_COL, pa.timestamp("us", tz="UTC"))]
        )

    identities_total = len({tuple(r[c] for c in part_cols) for r in raw})
    kept, dropped_null_clock = [], 0
    survivors: set[tuple] = set()
    for r in raw:
        if r[PUBLIC_COL] is None:  # no version of this fact carries a disclosure instant
            dropped_null_clock += 1
            continue
        survivors.add(tuple(r[c] for c in part_cols))
        if r["_rn"] != 1:
            continue  # quiet: an older ingest of the same public version, counted in versions_collapsed
        row = {k: v for k, v in r.items() if not k.startswith("_")}
        # The mirror's transaction axis becomes the public one: readers still gate on
        # ``recorded_at``. The ingest instant rides as ``ingested_at`` (bookkeeping, never a gate).
        row[INGESTED_COL] = row["recorded_at"]
        row["recorded_at"] = r[PUBLIC_COL]
        kept.append(row)

    counts = {
        "rows_in": len(raw),
        "rows_out": len(kept),
        "rows_dropped_null_clock": dropped_null_clock,
        "versions_collapsed": len(raw) - dropped_null_clock - len(kept),
        "identities_lost": identities_total - len(survivors),
    }
    return schema, kept, counts


# --- The insider-amendment aux tables -------------------------------------------------------------
# What ``domain.insider_amendments.resolve_insider_rows`` reads beside ``fact_insider_txn``: the
# Form 4/As as filed, their links, the decisions, and each security's CIK lineage (identity, from
# the master and its standing predecessors, never as-of). Not fact tables, so they sit outside
# ``FACT_TABLES`` and the public-clock registry, with their own export rule (``_read_aux``).
AUX_TABLES: tuple[str, ...] = (
    "insider_amendment",
    "insider_amendment_link",
    "insider_amendment_decision",
    "security_cik",
)
# The column a public mirror adds to the Form 4/A tables: each row's public instant
# (``db.public_clock.aux_public_sql``). ``replay.pit`` gates on it when present, while the resolver
# still orders by the ingest ``recorded_at``, as the live public read does.
AUX_PUBLIC_COL = "public_at"

# The held insider rows and the steward's decisions about them, read by
# ``domain.insider_holds.resolve_holds``. Exported like the 4/A aux tables but as their own
# all-or-none pair, recorded in the manifest (``hold_tables``): a mirror without them reads no
# holds, and one whose manifest records them but lacks a file refuses to open. A hold's ``accepted``
# is exported resolved (``_aux_cols``), so ``replay.pit`` needs no join.
HOLD_TABLES: tuple[str, ...] = ("insider_txn_hold", "insider_txn_hold_decision")

# Identity pairs, not versions: no ``recorded_at`` to order on. ``ORDER BY 1, 2`` over a UNION (which is
# distinct) is already a total order; left as is.
_SECURITY_CIK_SQL = (
    "SELECT id::text AS security_id, ltrim(cik, '0') AS cik FROM security_master "
    "WHERE tenant_id = %(t)s AND cik IS NOT NULL "
    # the standing predecessor CIKs: the insider reader's own-issuer set, the same union
    # ``db.insider_resolution.load_inputs`` reads
    "UNION SELECT l.security_id::text, ltrim(l.cik, '0') FROM (" + STANDING_PREDECESSOR_SQL + ") l "
    "WHERE l.tenant_id = %(t)s "
    "ORDER BY 1, 2"
)


def _aux_cols(table: str, known_by: datetime | None) -> sql.Composable:
    """The select list of one aux table over alias ``x``: every column, with a held row's
    ``accepted`` resolved by ``db.public_clock.hold_select_sql`` so the DuckDB reader needs no
    join."""
    if table == "insider_txn_hold":
        return hold_select_sql("x", ceiling=known_by is not None)
    return sql.SQL("x.*")


def _read_aux(
    conn: psycopg.Connection,
    table: str,
    tenant_id: UUID,
    clock: str,
    *,
    known_by: datetime | None = None,
) -> tuple[pa.Schema, list[dict], int]:
    """One aux table for the mirror: ``(schema, rows, rows_dropped_null_clock)``; the count is
    always 0.

    ``record``: every version, untouched. ``public``: every version with its ingest ``recorded_at``
    kept (the order the resolver reads), plus ``public_at`` from ``aux_public_sql``. ``known_by`` is
    the freeze ceiling. ``security_cik`` is identity, never as-of, and is read uncapped.
    """
    with conn.cursor() as cur:
        if table == "security_cik":
            cur.execute(_SECURITY_CIK_SQL, {"t": tenant_id})
        elif clock == "public":
            cur.execute(
                sql.SQL(
                    "SELECT {cols}, {pub} AS {col} FROM {table} x WHERE x.tenant_id = %(t)s{ceil}{order}"
                ).format(
                    cols=_aux_cols(table, known_by),
                    pub=aux_public_sql(table, alias="x", ceiling=known_by is not None),
                    col=sql.Identifier(AUX_PUBLIC_COL),
                    table=sql.Identifier(table),
                    ceil=_ceiling_sql(known_by, "x"),
                    order=_order_sql("x"),
                ),
                {"t": tenant_id, **public_params(known_by)},
            )
        else:
            cur.execute(
                sql.SQL(
                    "SELECT {cols} FROM {table} x WHERE x.tenant_id = %(t)s{ceil}{order}"
                ).format(
                    cols=_aux_cols(table, known_by),
                    table=sql.Identifier(table),
                    ceil=_ceiling_sql(known_by, "x"),
                    order=_order_sql("x"),
                ),
                {"t": tenant_id, CEILING_PARAM: known_by},
            )
        rows = cur.fetchall()
        schema = pa.schema(
            [(d.name, _OID_ARROW.get(d.type_code, pa.string())) for d in cur.description]
        )
    return schema, rows, 0


# The split list beside the fact tables: what the insider price screen reads
# (``PointInTimeData.split_events``) to put a Form 4's as-traded price on the tape's scale. Not a
# fact table, so it rides as one optional file; a mirror without it reads as "no splits listed".
SPLIT_TABLE = "security_split"


def _read_splits(
    conn: psycopg.Connection, tenant_id: UUID, clock: str, *, known_by: datetime | None = None
) -> tuple[pa.Schema, list[dict]]:
    """The split list for the mirror. ``record``: every version, untouched. ``public``: one row per
    split from ``db.public_clock.split_versions_sql``, with ``recorded_at`` set to its public
    instant and the ingest stamp as ``ingested_at``. ``known_by`` is the freeze ceiling.
    """
    # record: ``_EXPORT_ORDER``; the public branch's DISTINCT ON order is already total
    if clock != "public":
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("SELECT * FROM security_split WHERE tenant_id = %(t)s{}{}").format(
                    _ceiling_sql(known_by), _order_sql()
                ),
                {"t": tenant_id, CEILING_PARAM: known_by},
            )
            rows = cur.fetchall()
            schema = pa.schema(
                [(d.name, _OID_ARROW.get(d.type_code, pa.string())) for d in cur.description]
            )
        return schema, rows
    query = split_versions_sql(
        where=sql.SQL("s.tenant_id = %(tenant_id)s"), ceiling=known_by is not None
    )
    with conn.cursor() as cur:
        cur.execute(query, {"tenant_id": tenant_id, **public_params(known_by)})
        raw = cur.fetchall()
        schema = pa.schema(
            [
                (d.name, _OID_ARROW.get(d.type_code, pa.string()))
                for d in cur.description
                if not d.name.startswith("_")
            ]
            + [(INGESTED_COL, pa.timestamp("us", tz="UTC"))]
        )
    return schema, [to_public_row(dict(r)) for r in raw]


# The IDENTITY aux (the Scoreboard editions, ``editions/``): ``(security_id, name, cik)`` from
# ``security_master`` — what the live PIT's ``security_name`` / ``security_cik`` read (identity, never as-of).
# Without it a mirror answers ``None`` there, and the insider issuer-self NAME screen and the activist
# self-filed screen read differently from the Postgres call the edition must equal (``replay/pit.py``).
# Written only when asked (``identity=True``), so a backtest mirror is byte-identical to before.
IDENTITY_TABLE = "security_identity"


def _read_identity(conn: psycopg.Connection, tenant_id: UUID) -> tuple[pa.Schema, list[dict]]:
    # ``ORDER BY id`` (the master's primary key) is already a total order; left as is.
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id::text AS security_id, name, cik FROM security_master "
            "WHERE tenant_id = %(t)s ORDER BY id",
            {"t": tenant_id},
        )
        rows = cur.fetchall()
    schema = pa.schema([("security_id", pa.string()), ("name", pa.string()), ("cik", pa.string())])
    return schema, rows


def blind_detectors(excluded: list[str]) -> list[str]:
    """Which registered detectors read only excluded tables, so cannot fire in this mirror.

    Derived from each detector's declared read horizons. A role-only read of the Form 4 tape
    (``reads_insider_roles`` with no ``txn_codes``) can only stop a fire, so it does not count.
    """
    if not excluded:
        return []
    from domain.config import DEFAULT_CONFIG
    from signals import registered_detectors
    from signals.horizons import INSIDER_TABLE

    gone = set(excluded)
    out = []
    for det in registered_detectors():
        tables = set(det.horizons(DEFAULT_CONFIG))
        if det.reads_insider_roles and not det.txn_codes:
            tables.discard(
                INSIDER_TABLE
            )  # a role read only screens; it can never make the detector fire
        if tables and tables <= gone:
            out.append(det.name)
    return sorted(out)


def export_snapshot(
    conn: psycopg.Connection,
    out_dir: str | Path,
    *,
    data_tenant: UUID | None = None,
    workspace: UUID,
    clock: Literal["record", "public"] = "record",
    known_by: datetime | None = None,
    identity: bool = False,
) -> dict[str, Any]:
    """Export the fact, aux and split tables to one Parquet file each in ``out_dir``; returns the
    manifest it writes.

    The ``known_at`` pin is applied at read time, not here. ``clock`` picks the axis ``recorded_at``
    carries. ``known_by`` is the freeze ceiling. ``identity`` also writes ``IDENTITY_TABLE``. Fact
    tables are read for ``tenants_for``; the others are DATA.
    """
    data_tenant, workspace = resolve_scopes(data_tenant=data_tenant, workspace=workspace)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    excluded = [t for t in FACT_TABLES if clock == "public" and t not in PUBLIC_TIME]
    manifest: dict[str, Any] = {
        "tenant_id": str(workspace),
        "clock": clock,
        "tables": {},
        "excluded_tables": excluded,
        "blind_detectors": blind_detectors(excluded),
    }
    if data_tenant != workspace:  # only when the scopes differ, so today's manifest is unchanged
        manifest["data_tenant"] = str(data_tenant)
    if (
        known_by is not None
    ):  # only when set, so a plain export's manifest is byte-identical to before
        manifest["known_by"] = known_by.isoformat()
    for table in FACT_TABLES:
        if table in excluded:
            continue  # quiet: named in the manifest's excluded_tables
        counts: dict[str, int] = {}
        tenants = tenants_for(table, data=data_tenant, workspace=workspace)
        if clock == "public":
            schema, rows, counts = _read_table_public(conn, table, tenants, known_by=known_by)
        else:
            schema, rows = _read_table(conn, table, tenants, known_by=known_by)
        if has_set_aside(table):
            # the versions left out as set aside, counted so the mirror says what it does not hold
            counts["rows_set_aside"] = _count_set_aside(conn, table, tenants, known_by=known_by)
        coerced = [{k: _coerce(v) for k, v in row.items()} for row in rows]
        pq.write_table(pa.Table.from_pylist(coerced, schema=schema), out / f"{table}.parquet")
        max_rec = max((r["recorded_at"] for r in rows), default=None)
        manifest["tables"][table] = {
            "rows": len(rows),
            "max_recorded_at": max_rec.isoformat() if max_rec is not None else None,
            **counts,
        }
    # the aux tables are always written, empty or not (``replay.pit.connect_mirror`` refuses a
    # partial set)
    manifest["aux_tables"] = {}
    for table in AUX_TABLES:
        # the 4/A tables + the CIK identity are DATA (domain.scopes)
        schema, rows, dropped = _read_aux(conn, table, data_tenant, clock, known_by=known_by)
        coerced = [{k: _coerce(v) for k, v in row.items()} for row in rows]
        pq.write_table(pa.Table.from_pylist(coerced, schema=schema), out / f"{table}.parquet")
        manifest["aux_tables"][table] = {"rows": len(rows), "rows_dropped_null_clock": dropped}
    # the held insider rows + the steward's decisions (DATA), ALWAYS written as a pair (see HOLD_TABLES)
    manifest["hold_tables"] = {}
    for table in HOLD_TABLES:
        schema, rows, _ = _read_aux(conn, table, data_tenant, clock, known_by=known_by)
        coerced = [{k: _coerce(v) for k, v in row.items()} for row in rows]
        pq.write_table(pa.Table.from_pylist(coerced, schema=schema), out / f"{table}.parquet")
        manifest["hold_tables"][table] = {"rows": len(rows)}
    # the split list, always written, empty or not
    schema, rows = _read_splits(conn, data_tenant, clock, known_by=known_by)  # DATA
    coerced = [{k: _coerce(v) for k, v in row.items()} for row in rows]
    pq.write_table(pa.Table.from_pylist(coerced, schema=schema), out / f"{SPLIT_TABLE}.parquet")
    manifest["split_table"] = {"rows": len(rows)}
    if (
        identity
    ):  # see IDENTITY_TABLE — only when asked, so a backtest mirror's manifest is unchanged
        schema, rows = _read_identity(conn, data_tenant)  # the master is DATA
        pq.write_table(pa.Table.from_pylist(rows, schema=schema), out / f"{IDENTITY_TABLE}.parquet")
        manifest["identity_table"] = {"rows": len(rows)}
    (out / MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    return manifest


@dataclass(frozen=True)
class MirrorManifest:
    """What a materialized mirror says about itself, read back from its manifest.

    The clock is a property of the mirror, fixed when the Parquet is written; downstream code reads
    it here rather than taking its own flag, which could disagree with the bytes. ``clock`` defaults
    to ``"record"`` when the manifest has no such field.
    """

    clock: Literal["record", "public"] = "record"
    tables: dict[str, dict[str, Any]] = field(default_factory=dict)
    excluded_tables: list[str] = field(default_factory=list)
    blind_detectors: list[str] = field(default_factory=list)
    # the exporter wrote ``security_split.parquet``. True makes the file required at open: a lost
    # file must fail loudly, never replay as "no splits listed". A run manifest carries it too
    # (``backtest.manifest.MirrorInfo.split_table``).
    split_table: bool = False
    split_rows: int | None = None
    # the exporter wrote ``security_identity.parquet`` (``identity=True``): REQUIRED at open, like the split
    # file — a lost file must fail loudly, never answer ``None`` where the edition read a name
    identity_table: bool = False
    # the exporter wrote the held-row pair (``HOLD_TABLES``): REQUIRED at open, like the split file
    hold_tables: bool = False


def read_mirror_manifest(mirror_dir: str | Path) -> MirrorManifest | None:
    """The mirror's own manifest, or ``None`` when there is none or it cannot be read.

    Reads two shapes from ``MANIFEST_NAME``: an exporter manifest, or a run manifest
    (``backtest.manifest``, recognized by ``run_id``) that carries the same facts under ``mirror``,
    since a run that exports its own mirror overwrites the file. Callers read ``None`` as "nothing
    was excluded".
    """
    path = Path(mirror_dir) / MANIFEST_NAME
    if not path.is_file():
        return None
    try:
        blob = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(blob, dict):
        return None
    inner = blob.get("mirror") if "run_id" in blob else blob
    if not isinstance(inner, dict):
        inner = {}
    clock = blob.get("clock", "record")
    return MirrorManifest(
        clock="public" if clock == "public" else "record",
        tables=inner.get("tables") or {},
        excluded_tables=list(inner.get("excluded_tables") or []),
        blind_detectors=list(inner.get("blind_detectors") or []),
        # present and not null in either shape (an exporter's ``{"rows": N}``, a run's ``MirrorInfo``)
        split_table=isinstance(inner.get("split_table"), dict),
        split_rows=(inner.get("split_table") or {}).get("rows"),
        identity_table=isinstance(inner.get("identity_table"), dict),
        hold_tables=isinstance(inner.get("hold_tables"), dict),
    )


def mirror_clock(mirror_dir: str | Path) -> Literal["record", "public"]:
    """Which axis this mirror's ``recorded_at`` carries. A mirror with no manifest is the system clock —
    the only thing this exporter wrote before the public mode existed."""
    m = read_mirror_manifest(mirror_dir)
    return m.clock if m else "record"
