from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from operator import itemgetter
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.rows import tuple_row

from db import insider_resolution
from db.public_clock import (
    INGESTED_COL,
    PUBLIC_COL,
    THESIS_SCOPED_FACT_TABLES,
    Clock,
    public_params,
    public_versions_sql,
    to_public_row,
)
from db.set_aside import exclusion_sql
from domain.scopes import as_tenants

# Whitelist of bitemporal fact tables -> the natural-key columns that identify one logical fact
# (so an as-of read keeps the latest *version* of each, by recorded_at). Whitelisting also keeps
# the dynamic SQL injection-safe.
_FACT_IDENTITY: dict[str, list[str]] = {
    "fact_insider_txn": ["accession", "insider_name", "valid_from", "txn_seq"],
    "fact_price_eod": ["security_id", "d"],
    "fact_dilution": ["accession"],  # one convert offering per accession
    "fact_catalyst": [
        "source_ref"
    ],  # one catalyst per source (accession / award id / ratified URL)
    "fact_theme_conviction": ["source_ref"],  # one theme conviction per source (ratified doc / URL)
    "fact_revenue_mix": [
        "source_ref"
    ],  # one revenue-mix fact per source (10-K segment) — Workbench purity
    "fact_shares_outstanding": [
        "source_ref"
    ],  # one shares fact per source (10-Q cover) — Workbench mkt cap
    "fact_cash_burn": ["source_ref"],  # one cash/burn fact per source (10-Q) — Workbench runway
    "fact_fund_shares": [
        "security_id",
        "d",
    ],  # one fund shares-out sample per day (ETF net flow) — a restated count is a new version
    "fact_fundamentals": [
        "security_id",
        "metric_key",
        "period_end",
    ],  # one financial fact per (security, metric, fiscal period) — a restatement is a new version (§2.2)
    "fact_corporate_event": [
        "accession"
    ],  # one 8-K filing per accession (within the security scope) — items resolving is a new version
    "fact_activist_stake": [
        "accession"
    ],  # one 13D/G filing per accession (within the SUBJECT security scope) — filer/pct resolving is a new version (S5)
    "fact_filing_index": [
        "accession"
    ],  # one EDGAR index row per accession (within the security scope) — insert-only, display only (0070)
    "fact_term_mentions": [
        "term",
        "month",
    ],  # one EDGAR full-text count per (term, month) within the THESIS scope — a re-count is a new version (0071)
    "fact_thesis_catalyst": [
        "entry_id"
    ],  # one counting statement per catalyst entry within the THESIS scope — an edit is a new version (V2 W6a, 0212)
}

# The fact tables NO detector reads — DISPLAY data only (the research dashboards), kept OUT of the replay mirror.
# ``replay.export.FACT_TABLES`` (the mirror's table set) excludes them, because ``replay.pit.connect_mirror``
# REQUIRES a parquet file for every table in that set: registering a display-only table there would make every
# frozen mirror written before it (the backtest archives, the editions run dirs) fail to open, and no replay
# reader could ever use the rows. They stay in ``_FACT_IDENTITY`` (the as-of read's whitelist, the public clock's
# registry) so the live point-in-time view reads them with both clocks like any fact.
DISPLAY_ONLY_FACT_TABLES: frozenset[str] = frozenset({"fact_filing_index", "fact_term_mentions"})

# The KNOWABILITY axis per table — the SQL expression for the transaction-time no-lookahead gate
# (``{expr} <= known_at``): "which rows had THIS SYSTEM actually recorded as of the pinned read time?".
# EVERY fact table gates on ``recorded_at`` (our ingest instant) — the strict "what we held" axis, and the
# SINGLE no-lookahead definition across all tables (a mirror test,
# ``test_mirror_has_no_valid_time_lookahead_corporate_events``, pins that strictness).
#
# ``fact_insider_txn`` deliberately does NOT special-case this onto ``COALESCE(accepted,
# recorded_at)``. ``accepted`` (the SEC acceptance datetime) is a display and metrics column only,
# read directly, never through this gate: insider rows are re-versioned in place by backfills, so a
# later version carrying the SAME ``accepted`` would clear a ``COALESCE(accepted, ...)`` gate before
# it was recorded, and the ``recorded_at DESC`` version pick would surface it. Gating on
# ``recorded_at`` closes that; on live reads (``known_at = now``) the choice is inert.
#
# The map is intentionally EMPTY — every table falls through to ``_DEFAULT_KNOWABILITY_EXPR``. It stays as
# the injection-safe seam for any future per-table override (a trusted literal, never caller input); both
# engines (Postgres ``_as_of`` + DuckDB ``ReplayPointInTimeData._as_of``) render whatever it returns
# BYTE-IDENTICALLY, so the replay-parity gate stays provable.
#
# THIS IS THE RECORD CLOCK: the live read's gate (``asof`` = today, ``known_at = now``), where it
# coincides with the public one. History is judged on the PUBLIC clock (invariant #1): a past-asof
# view reads with ``clock="public"``, which gates each version on its public instant
# (``db.public_clock``) instead of ``recorded_at``.
_KNOWABILITY_EXPR: dict[str, str] = {}
_DEFAULT_KNOWABILITY_EXPR = "recorded_at"


def knowability_expr(table: str) -> str:
    """The transaction-time no-lookahead gate column/expression for ``table`` (``_KNOWABILITY_EXPR`` above,
    else ``recorded_at`` — currently every table). ONE source of truth, imported by both the Postgres and
    DuckDB as-of reads so their WHERE gate is identical (replay parity)."""
    return _KNOWABILITY_EXPR.get(table, _DEFAULT_KNOWABILITY_EXPR)


# --- FIRST KNOWABILITY (D3a) — a re-reported, UNCHANGED number is not new knowledge ----------------------
#
# The XBRL fundamentals ingest versions every ``(metric, period_end, filed)``: when a later
# 10-Q/10-K re-reports a period as its prior-year comparative, that comparative is a NEW VERSION
# dated by the later filing, and the latest-version pick would hand a detector that later date as
# the period's "filed", so a year-old inflection would re-fire as fresh.
#
# The rule: a fact's knowability date is the EARLIEST public date in the trailing run of
# value-identical versions that ends at the version the as-of read picked. Every input is a version
# the as-of read could already see, so a version recorded after ``known_at`` influences nothing.
#
# A version's own knowable date is its PUBLIC date (``valid_from``, the filing's acceptance date),
# never the day this system recorded it (invariant #1); ``recorded_at`` only bounds which rows the
# gate hands in. Dating by ``recorded_at`` would date every historical quarter of a name onboarded
# today as today.
#
# Equality is EXACT on the stored number (compared as float on both engines, lossless for these
# integer XBRL values). Any nonzero difference is new knowledge at its own date, so an event is
# never dated before the exact number it rests on was public.
#
# THE PICK is the latest FILING the read can see: versions ordered ``valid_from, recorded_at, id``,
# the last one wins. Not ``recorded_at`` first: one pass writes several filings of one period in one
# transaction, sharing one ``recorded_at``, so that order would let a late-recorded older filing
# outrank a newer one. The row carries two more keys; detectors date, cite and age a fact by them,
# never by the picked ``valid_from``.
#
# the first knowable date of the row's CURRENT value (a date)
KNOWABLE_FROM = "knowable_from"
# the filing that first made that value knowable (provenance, #6)
KNOWABLE_SOURCE = "knowable_accession"


@dataclass(frozen=True)
class _FirstKnowability:
    # the columns whose equality makes two versions "the same fact re-reported"
    value_cols: tuple[str, ...]
    # the column naming the filing that carried a version (-> KNOWABLE_SOURCE)
    source_col: str
    # the version's PUBLIC date: its own knowable date, and the leading key of the version order
    public_col: str


# The tables whose as-of read carries the first-knowability annotation — a trusted whitelist like
# ``_FACT_IDENTITY``. Both engines (Postgres here, DuckDB ``replay/pit.py``) branch on it and post-process
# through the SAME pure ``first_knowable_versions`` below, so replay parity holds by construction.
_FIRST_KNOWABILITY: dict[str, _FirstKnowability] = {
    "fact_fundamentals": _FirstKnowability(
        value_cols=("value",), source_col="accession", public_col="valid_from"
    ),
}


def has_first_knowability(table: str) -> bool:
    """Does the as-of read of ``table`` carry the D3a first-knowability annotation?"""
    return table in _FIRST_KNOWABILITY


def first_knowable_order(table: str) -> str:
    """The SQL ORDER BY tail (after the partition columns) both engines pre-sort a first-knowability read by:
    the version order itself — public date, then ``recorded_at``, then ``id`` — so the Python pick re-sorts
    nothing in the common case. Rendered from the trusted ``_FIRST_KNOWABILITY`` literals, never input.
    """
    return f"{_FIRST_KNOWABILITY[table].public_col}, recorded_at, id"


def _same_number(v: Any) -> Any:
    """The equality key for one value column: numerics as float (Postgres numeric -> Decimal, the mirror ->
    float64 — one representation on both engines), anything else as-is."""
    return float(v) if isinstance(v, (Decimal, int, float)) and not isinstance(v, bool) else v


def first_knowable_versions(
    table: str,
    columns: Sequence[str],
    versions: Iterable[Sequence[Any]],
    partition: Sequence[str],
) -> list[dict[str, Any]]:
    """Pure: every as-of-visible version of ``table`` -> the latest version per natural key (the
    last in ``first_knowable_order``), its columns untouched, annotated with ``KNOWABLE_FROM`` /
    ``KNOWABLE_SOURCE`` from the first version of the trailing run whose values equal the pick's
    (one latest-recorded version per public date). ``versions`` are tuple rows in ``columns`` order;
    output follows each key's first appearance."""
    spec = _FIRST_KNOWABILITY[table]
    columns = list(columns)
    at = {c: i for i, c in enumerate(columns)}
    pub_i, rec_i, id_i, src_i = (
        at[spec.public_col],
        at["recorded_at"],
        at["id"],
        at[spec.source_col],
    )
    key_of = itemgetter(*(at[c] for c in partition))
    order_of = itemgetter(pub_i, rec_i)
    value_of = itemgetter(*(at[c] for c in spec.value_cols))  # a scalar for one column
    multi = len(spec.value_cols) > 1

    def same_value(row: Sequence[Any]) -> Any:
        v = value_of(row)
        return tuple(_same_number(x) for x in v) if multi else _same_number(v)

    def version_order(row: Sequence[Any]) -> tuple[Any, Any, str]:
        return (row[pub_i], row[rec_i], str(row[id_i]))

    groups: dict[Any, list[Sequence[Any]]] = {}
    for row in versions:
        k = key_of(row)
        group = groups.get(k)
        if group is None:
            groups[k] = [row]
        else:
            group.append(row)

    out: list[dict[str, Any]] = []
    for group in groups.values():
        if len(group) == 1:
            pick = first = group[0]
        else:
            group.sort(key=order_of)
            if any(order_of(a) == order_of(b) for a, b in zip(group, group[1:])):
                group.sort(
                    key=version_order
                )  # an exact (public date, recorded_at) tie: the id decides
            pick = group[-1]
            # ONE version per public date (per FILING, for fundamentals), its latest-recorded: a
            # same-filing re-parse replaces that filing's earlier parse, exactly as the public read
            # collapses a fact's versions sharing one public instant (``_public_read``). Without it
            # an old tag's superseded number sitting between two filings of the current tag's number
            # breaks the run, and the current number dates at its year-later comparative (late,
            # never early). The group is in version order, so a public date's last version is its
            # latest-recorded, and the pick (the last of all) always survives.
            group = [r for r, nxt in zip(group, group[1:]) if r[pub_i] != nxt[pub_i]] + [pick]
            target = same_value(pick)
            start = len(group) - 1
            while start > 0 and same_value(group[start - 1]) == target:
                start -= 1
            first = group[start]  # ascending by public date: the run's earliest filing
        row = dict(zip(columns, pick))
        row[KNOWABLE_FROM] = first[pub_i]
        row[KNOWABLE_SOURCE] = first[src_i]
        out.append(row)
    return out


def _as_of(
    conn: psycopg.Connection,
    table: str,
    *,
    scope_col: str,
    scope_id: UUID,
    asof: date,
    known_at: datetime,
    tenant_id: UUID | Sequence[UUID],
    clock: Clock = "record",
) -> list[dict[str, Any]]:
    """Shared bitemporal point-in-time read scoped by ``scope_col`` (a trusted literal): the latest
    version of each fact with ``valid_from <= asof`` and its knowability ``<= known_at``, a tie
    broken by the greater ``id`` as the replay mirror does. ``clock="public"`` judges each version
    on its public instant (``_public_read``). A first-knowability table picks in Python;
    ``fact_insider_txn`` is resolved against the Form 4/A amendments."""
    if table not in _FACT_IDENTITY:
        raise ValueError(f"unknown fact table: {table!r}")
    tenants = list(as_tenants(tenant_id))
    if clock == "public":
        rows = _public_read(
            conn,
            table,
            where=sql.SQL(
                "tenant_id = ANY(%(tenants)s) AND {scope} = %(scope_id)s AND valid_from <= %(asof)s"
            ).format(scope=sql.Identifier(scope_col)),
            params={"tenants": tenants, "scope_id": scope_id, "asof": asof},
            known_at=known_at,
            partition=_FACT_IDENTITY[table],
        )
        if table == insider_resolution.RESOLVED_TABLE and scope_col == "security_id":
            inputs = insider_resolution.load_inputs(
                conn, [scope_id], known_at=known_at, tenant_id=tenants, clock=clock
            )
            rows = inputs.resolve(scope_id, rows, asof=asof, lower=None)
        return rows
    ident = sql.SQL(", ").join(sql.Identifier(c) for c in _FACT_IDENTITY[table])
    # the RECORD-clock knowability gate — recorded_at for every table (the strict "what we held" axis; the
    # live read). A public-clock history read took the branch above, where an insider fact's gate is its
    # ``accepted`` (``db.public_clock``); the version-pick ORDER BY is unchanged
    knowability = sql.SQL(knowability_expr(table))  # noqa: S608 — hardcoded map, never caller input
    first_knowable = has_first_knowability(table)
    template = (
        # every visible version (the run walk needs the history), pre-sorted in the Python pick's own order
        "SELECT * FROM {table} "
        "WHERE tenant_id = ANY(%(tenants)s) AND {scope} = %(scope_id)s "
        "AND valid_from <= %(asof)s AND {knowability} <= %(known_at)s{set_aside} "
        "ORDER BY {ident}, {version_order}"
        if first_knowable
        else "SELECT DISTINCT ON ({ident}) * FROM {table} "
        "WHERE tenant_id = ANY(%(tenants)s) AND {scope} = %(scope_id)s "
        "AND valid_from <= %(asof)s AND {knowability} <= %(known_at)s{set_aside} "
        "ORDER BY {ident}, recorded_at DESC, id DESC"
    )
    parts: dict[str, sql.Composable] = {
        "ident": ident,
        "table": sql.Identifier(table),
        "scope": sql.Identifier(scope_col),
        "knowability": knowability,
        # a set-aside version (migration 0062, ``db.set_aside``) is skipped BEFORE the pick and the D3a walk,
        # so the read falls back to the version it superseded; the empty SQL for every other table
        "set_aside": exclusion_sql(table),
    }
    if first_knowable:  # a trusted literal from the whitelist, never caller input
        parts["version_order"] = sql.SQL(first_knowable_order(table))  # noqa: S608
    query = sql.SQL(template).format(**parts)
    params = {"tenants": tenants, "scope_id": scope_id, "asof": asof, "known_at": known_at}
    if first_knowable:
        return _first_knowable_read(conn, table, query, params, _FACT_IDENTITY[table])
    with conn.cursor() as cur:
        cur.execute(query, params)
        rows = cur.fetchall()
    if table == insider_resolution.RESOLVED_TABLE and scope_col == "security_id":
        inputs = insider_resolution.load_inputs(
            conn, [scope_id], known_at=known_at, tenant_id=tenants
        )
        rows = inputs.resolve(scope_id, rows, asof=asof, lower=None)
    return rows


def _first_knowable_read(
    conn: psycopg.Connection,
    table: str,
    query: sql.Composable,
    params: dict[str, Any],
    partition: Sequence[str],
) -> list[dict[str, Any]]:
    """Run an all-visible-versions query on a tuple-row cursor and pick and annotate through
    ``first_knowable_versions``. Tuple rows because most versions are discarded: only the picks
    become dicts."""
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute(query, params)
        columns = [d.name for d in cur.description]
        return first_knowable_versions(table, columns, cur.fetchall(), partition)


_PICK_COL = "_pick"


def _public_read(
    conn: psycopg.Connection,
    table: str,
    *,
    where: sql.Composable,
    params: dict[str, Any],
    known_at: datetime,
    partition: Sequence[str],
) -> list[dict[str, Any]]:
    """The public-clock as-of read (a history view): each version ``where`` admits gets its public
    instant (``db.public_clock.public_versions_sql``, the SQL the backtest's public mirror
    materializes); the gate is ``public <= known_at`` and the pick the newest version public by
    then. Returned rows carry ``recorded_at`` = that public instant, as the mirror does, so replay
    parity holds row-for-row."""
    versions = public_versions_sql(table, where=where)
    ident = sql.SQL(", ").join(sql.Identifier(c) for c in partition)
    pub = sql.Identifier(PUBLIC_COL)
    params = {**params, "known_at": known_at, **public_params()}
    if has_first_knowability(table):
        query = sql.SQL(
            "WITH v AS ({versions}), c AS ("
            "  SELECT *, row_number() OVER (PARTITION BY {ident}, {pub} "
            "    ORDER BY recorded_at DESC, id DESC) AS {pick} "
            "  FROM v WHERE {pub} <= %(known_at)s"
            ") SELECT * FROM c WHERE {pick} = 1 ORDER BY {ident}, {pub}, id"
        ).format(versions=versions, ident=ident, pub=pub, pick=sql.Identifier(_PICK_COL))
        with conn.cursor(row_factory=tuple_row) as cur:
            cur.execute(query, params)
            columns = [d.name for d in cur.description]
            raw = cur.fetchall()
        # the rewrite (``to_public_row``'s, on tuple rows): recorded_at := the public instant, the honest
        # ingest instant appended as ``ingested_at``, the helper columns dropped
        rec_i, pub_i = columns.index("recorded_at"), columns.index(PUBLIC_COL)
        keep = [i for i, c in enumerate(columns) if c not in (PUBLIC_COL, _PICK_COL)]
        rows = [(*(r[pub_i] if i == rec_i else r[i] for i in keep), r[rec_i]) for r in raw]
        out_cols = [columns[i] for i in keep] + [INGESTED_COL]
        return first_knowable_versions(table, out_cols, rows, partition)
    query = sql.SQL(
        "WITH v AS ({versions}) "
        "SELECT DISTINCT ON ({ident}) * FROM v WHERE {pub} <= %(known_at)s "
        "ORDER BY {ident}, {pub} DESC, recorded_at DESC, id DESC"
    ).format(versions=versions, ident=ident, pub=pub)
    with conn.cursor() as cur:
        cur.execute(query, params)
        return [to_public_row(r) for r in cur.fetchall()]


def as_of(
    conn: psycopg.Connection,
    table: str,
    *,
    security_id: UUID,
    asof: date,
    known_at: datetime,
    tenant_id: UUID | Sequence[UUID],
    clock: Clock = "record",
) -> list[dict[str, Any]]:
    """Bitemporal as-of read for a SECURITY-scoped fact table. **Behavior-identical** to the original
    single-function ``as_of`` (same inputs, same rows); it delegates to the shared ``_as_of``. The only
    SQL difference versus that original is cosmetic: the scope column is rendered quoted via
    ``sql.Identifier`` (``"security_id"``), semantically identical for the lowercase fact-table columns.
    ``clock="public"`` is the history read (``_as_of``).
    """
    return _as_of(
        conn,
        table,
        scope_col="security_id",
        scope_id=security_id,
        asof=asof,
        known_at=known_at,
        tenant_id=tenant_id,
        clock=clock,
    )


def _projection(
    table: str, partition: Sequence[str], columns: Sequence[str] | None, *, clock: Clock
) -> sql.Composable:
    """The select list of the batched record-clock read: ``*``, or with ``columns`` the scope and
    natural-key columns followed by the requested ones, each once. A narrow read is offered only on
    the record clock, for a table without first knowability and not the insider table; anything else
    raises ``ValueError``. Column names are checked and quoted."""
    if columns is None:
        return sql.SQL("*")
    if clock != "record":
        raise ValueError("a narrow as-of read is offered on the record clock only")
    if has_first_knowability(table) or table == insider_resolution.RESOLVED_TABLE:
        raise ValueError(f"a narrow as-of read is not offered for {table}")
    names = list(dict.fromkeys([*partition, *columns]))
    for c in names:
        if not (c.isidentifier() and c.islower() and c.isascii()):
            raise ValueError(f"not a column name: {c!r}")
    return sql.SQL(", ").join(sql.Identifier(c) for c in names)


def _as_of_many(
    conn: psycopg.Connection,
    table: str,
    *,
    scope_col: str,
    scope_ids: Iterable[UUID],
    asof: date,
    known_at: datetime,
    tenant_id: UUID | Sequence[UUID],
    valid_from_lower: date | None = None,
    clock: Clock = "record",
    columns: Sequence[str] | None = None,
) -> dict[UUID, list[dict[str, Any]]]:
    """Shared batched bitemporal point-in-time read, scoped by ``scope_col`` — ONE query for a whole
    basket of securities or theses, the SAME bitemporal gate as ``_as_of``.

    ``scope_col`` is a TRUSTED literal ('security_id' / 'thesis_id') from the wrappers below, never
    caller input — kept injection-safe via ``sql.Identifier``. ``columns`` (``as_of_many``'s): the narrow
    projection, the same rows with fewer columns (``_projection``).
    """
    if table not in _FACT_IDENTITY:
        raise ValueError(f"unknown fact table: {table!r}")
    tenants = list(as_tenants(tenant_id))
    ids = list(dict.fromkeys(scope_ids))  # de-duplicated, order-preserving
    out: dict[UUID, list[dict[str, Any]]] = {sid: [] for sid in ids}
    partition = [scope_col] + [c for c in _FACT_IDENTITY[table] if c != scope_col]
    select = _projection(table, partition, columns, clock=clock)
    if not ids:
        return out
    scope_ident = sql.Identifier(scope_col)
    if clock == "public":
        first_knowable = has_first_knowability(table)
        floor = (
            sql.SQL(" AND valid_from >= %(lower)s")
            if valid_from_lower is not None and not first_knowable
            else sql.SQL("")
        )
        rows = _public_read(
            conn,
            table,
            where=sql.SQL(
                "tenant_id = ANY(%(tenants)s) AND {scope} = ANY(%(ids)s) "
                "AND valid_from <= %(asof)s{floor}"
            ).format(scope=scope_ident, floor=floor),
            params={"tenants": tenants, "ids": ids, "asof": asof, "lower": valid_from_lower},
            known_at=known_at,
            partition=partition,
        )
        for row in rows:
            if first_knowable and valid_from_lower is not None:
                if row["valid_from"] < valid_from_lower:
                    continue  # the post-pick floor (the record read's first-knowability rule)
            out[row[scope_col]].append(row)
        if table == insider_resolution.RESOLVED_TABLE and scope_col == "security_id":
            inputs = insider_resolution.load_inputs(
                conn, ids, known_at=known_at, tenant_id=tenants, clock=clock
            )
            for sid in ids:
                out[sid] = inputs.resolve(sid, out[sid], asof=asof, lower=valid_from_lower)
        return out
    ident = sql.SQL(", ").join(sql.Identifier(c) for c in partition)
    knowability = sql.SQL(knowability_expr(table))  # noqa: S608 — hardcoded map, never caller input
    params = {
        "tenants": tenants,
        "ids": ids,
        "asof": asof,
        "known_at": known_at,
        "lower": valid_from_lower,
    }
    if has_first_knowability(table):
        query = sql.SQL(
            "SELECT * FROM {table} "
            "WHERE tenant_id = ANY(%(tenants)s) AND {scope} = ANY(%(ids)s) "
            "AND valid_from <= %(asof)s AND {knowability} <= %(known_at)s{set_aside} "
            "ORDER BY {ident}, {version_order}"
        ).format(
            ident=ident,
            table=sql.Identifier(table),
            scope=scope_ident,
            knowability=knowability,
            set_aside=exclusion_sql(table),  # migration 0062 — skipped before the pick
            version_order=sql.SQL(first_knowable_order(table)),  # noqa: S608 — trusted literal
        )
        for row in _first_knowable_read(conn, table, query, params, partition):
            if valid_from_lower is None or row["valid_from"] >= valid_from_lower:
                out[row[scope_col]].append(row)
        return out
    lower = sql.SQL(" AND valid_from >= %(lower)s") if valid_from_lower is not None else sql.SQL("")
    query = sql.SQL(
        "SELECT DISTINCT ON ({ident}) {select} FROM {table} "
        "WHERE tenant_id = ANY(%(tenants)s) AND {scope} = ANY(%(ids)s) "
        "AND valid_from <= %(asof)s AND {knowability} <= %(known_at)s{lower}{set_aside} "
        "ORDER BY {ident}, recorded_at DESC, id DESC"
    ).format(
        ident=ident,
        select=select,
        table=sql.Identifier(table),
        scope=scope_ident,
        knowability=knowability,
        lower=lower,
        set_aside=exclusion_sql(table),
    )
    with conn.cursor() as cur:
        cur.execute(query, params)
        for row in cur.fetchall():
            out[row[scope_col]].append(row)
    if table == insider_resolution.RESOLVED_TABLE and scope_col == "security_id":
        # the SAME resolution the scoped ``as_of`` applies, over the whole basket in one load; the
        # floor rides along so an amended row dated before it stays out (row-for-row the scoped read
        # trimmed in Python)
        inputs = insider_resolution.load_inputs(conn, ids, known_at=known_at, tenant_id=tenants)
        for sid in ids:
            out[sid] = inputs.resolve(sid, out[sid], asof=asof, lower=valid_from_lower)
    return out


def as_of_many(
    conn: psycopg.Connection,
    table: str,
    *,
    security_ids: Collection[UUID],
    asof: date,
    known_at: datetime,
    tenant_id: UUID | Sequence[UUID],
    valid_from_lower: date | None = None,
    clock: Clock = "record",
    columns: Sequence[str] | None = None,
) -> dict[UUID, list[dict[str, Any]]]:
    """The batch twin of ``as_of``: one query for a basket, row-for-row the per-id ``as_of`` (same
    gate, pick, tiebreak, row order and insider resolution). Returns an entry for every requested id
    (``[]`` when none). ``valid_from_lower`` is an optional caller-supplied event-time floor,
    applied after the pick for a first-knowability table. ``columns`` asks for a narrow read
    (``_projection``)."""
    return _as_of_many(
        conn,
        table,
        scope_col="security_id",
        scope_ids=security_ids,
        asof=asof,
        known_at=known_at,
        tenant_id=tenant_id,
        valid_from_lower=valid_from_lower,
        clock=clock,
        columns=columns,
    )


def as_of_thesis(
    conn: psycopg.Connection,
    table: str,
    *,
    thesis_id: UUID,
    asof: date,
    known_at: datetime,
    tenant_id: UUID | Sequence[UUID],
    clock: Clock = "record",
) -> list[dict[str, Any]]:
    """Bitemporal as-of read for a THESIS-scoped fact table (e.g. ``fact_theme_conviction``) — the same
    honesty as ``as_of`` but keyed by thesis, since a theme conviction is basket-level, not co-located
    on a security."""
    return _as_of(
        conn,
        table,
        scope_col="thesis_id",
        scope_id=thesis_id,
        asof=asof,
        known_at=known_at,
        tenant_id=tenant_id,
        clock=clock,
    )


def as_of_many_theses(
    conn: psycopg.Connection,
    table: str,
    *,
    thesis_ids: Iterable[UUID],
    asof: date,
    known_at: datetime,
    tenant_id: UUID | Sequence[UUID],
    valid_from_lower: date | None = None,
    clock: Clock = "record",
) -> dict[UUID, list[dict[str, Any]]]:
    """The BATCH twin of ``as_of_thesis``: ONE query for a whole set of theses, the SAME bitemporal gate.

    Row-for-row and order-for-order equivalent to calling ``as_of_thesis`` once per thesis id across both
    ``clock="record"`` and ``clock="public"``. Returns an entry for EVERY requested id — ``[]`` when it has
    no rows — so a caller can memoize "nothing on file" and never re-query.
    """
    if table not in THESIS_SCOPED_FACT_TABLES:
        raise ValueError(f"unknown thesis-scoped fact table: {table!r}")
    return _as_of_many(
        conn,
        table,
        scope_col="thesis_id",
        scope_ids=thesis_ids,
        asof=asof,
        known_at=known_at,
        tenant_id=tenant_id,
        valid_from_lower=valid_from_lower,
        clock=clock,
    )


def _fact_exists(
    conn: psycopg.Connection,
    table: str,
    *,
    scope_col: str,
    scope_id: UUID,
    tenant_id: UUID | Sequence[UUID],
    key: dict[str, Any],
) -> bool:
    """Shared "is this natural key stored AT ALL?" probe — see ``fact_exists`` for the contract.

    ``scope_col`` is a TRUSTED literal from the wrappers below, never caller input. Every ``key`` column
    must belong to the table's ``_FACT_IDENTITY`` — the SAME whitelist ``_as_of`` renders from, so the
    dynamic SQL stays injection-safe.
    """
    if table not in _FACT_IDENTITY:
        raise ValueError(f"unknown fact table: {table!r}")
    if not key:
        raise ValueError(f"fact_exists on {table!r} needs at least one natural-key column")
    allowed = set(_FACT_IDENTITY[table])
    unknown = sorted(set(key) - allowed)
    if unknown:
        raise ValueError(
            f"{unknown} is not part of {table!r}'s natural key ({sorted(allowed)}) — "
            "an existence probe must key on the identity, nothing else"
        )
    where = sql.SQL(" AND ").join(
        sql.SQL("{col} = {val}").format(col=sql.Identifier(c), val=sql.Placeholder(c)) for c in key
    )
    query = sql.SQL(
        "SELECT 1 FROM {table} "
        "WHERE tenant_id = ANY(%(tenants)s) AND {scope} = %(scope_id)s AND {where} LIMIT 1"
    ).format(table=sql.Identifier(table), scope=sql.Identifier(scope_col), where=where)
    with conn.cursor() as cur:
        cur.execute(query, {"tenants": list(as_tenants(tenant_id)), "scope_id": scope_id, **key})
        return cur.fetchone() is not None


def fact_exists(
    conn: psycopg.Connection,
    table: str,
    *,
    security_id: UUID,
    tenant_id: UUID | Sequence[UUID],
    **key: Any,
) -> bool:
    """Is any version of this natural key already stored for (tenant(s), security)? Not an as-of
    read and never a stand-in for one: no time gate, no version pick. A guard for a caller replaying
    a static fixture (``pipeline.seed``); the ingest writers stay unguarded, so a restatement still
    appends. ``key`` names ``_FACT_IDENTITY`` columns; any other column raises."""
    return _fact_exists(
        conn, table, scope_col="security_id", scope_id=security_id, tenant_id=tenant_id, key=key
    )


def append_fact(conn: psycopg.Connection, table: str, values: dict[str, Any]) -> UUID:
    """Append a fact row. Corrections are new rows with a later ``recorded_at`` — never UPDATEs."""
    if table not in _FACT_IDENTITY:
        raise ValueError(f"unknown fact table: {table!r}")
    cols = list(values.keys())
    query = sql.SQL("INSERT INTO {table} ({cols}) VALUES ({vals}) RETURNING id").format(
        table=sql.Identifier(table),
        cols=sql.SQL(", ").join(sql.Identifier(c) for c in cols),
        vals=sql.SQL(", ").join(sql.Placeholder() for _ in cols),
    )
    with conn.cursor() as cur:
        cur.execute(query, list(values.values()))
        return cur.fetchone()["id"]
