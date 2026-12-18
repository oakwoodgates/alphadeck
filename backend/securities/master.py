from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

import psycopg

from db.change_stamp import mark_changed
from db.session import DEFAULT_TENANT_ID
from domain.enums import BusinessType, InstrumentKind
from domain.market_time import market_today
from domain.security import Security, SecurityIdentity
from securities import figi, sec_tickers
from securities.business_type import resolve_business_type, runway_applies
from securities.filer_coverage import foreign_filer_form
from securities.origin import resolve_origin


def _stamped(conn: psycopg.Connection, security_id: UUID, rowcount: int) -> bool:
    """The identity writers' common tail: an UPDATE that touched the row moves the company's change stamp in
    the same transaction (``db.change_stamp``: these writers run outside the company write lock, so without it
    the dashboards would serve the company stale). Returns whether a row was updated."""
    if rowcount > 0:
        mark_changed(conn, [security_id])
        return True
    return False


def _row_to_security(row: dict) -> Security:
    """The row -> domain boundary for the security master."""
    return Security(
        id=row["id"],
        tenant_id=row["tenant_id"],
        ticker=row["ticker"],
        name=row.get("name"),
        cik=row.get("cik"),
        cusip=row.get("cusip"),
        figi=row.get("figi"),
        sector=row.get("sector"),
        exchange=row.get("exchange"),
        status=row.get("status"),
        category=row.get("category"),
        # NOT NULL DEFAULT 'equity' in the DB, so a post-migration row always carries it; the ``or`` guards a
        # pre-migration/hand-built row dict that omits the column (falls back to the equity default).
        instrument_kind=row.get("instrument_kind") or "equity",
        # origin ingredients (0028) — raw locators for the derive-on-read chip; NULL = un-enriched (abstains)
        incorporation=row.get("incorporation"),
        business_city=row.get("business_city"),
        business_country=row.get("business_country"),
        files_foreign_forms=row.get("files_foreign_forms"),
        # filer-form ingredients (0031) — for the derive-on-read foreign-filer tell; NULL = un-enriched
        files_domestic_forms=row.get("files_domestic_forms"),
        recent_foreign_form=row.get("recent_foreign_form"),
        # resolved price symbol (0032) — the vendor symbol to price under; NULL = priced under the canonical ticker
        price_symbol=row.get("price_symbol"),
        price_symbol_basis=row.get("price_symbol_basis"),
        # business-type re-tag (0033) — the operator's stored override; NULL = classified by the maps
        business_type=row.get("business_type"),
        business_type_basis=row.get("business_type_basis"),
    )


def _lookup(conn: psycopg.Connection, ticker: str, tenant_id: UUID) -> Security | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM security_master WHERE tenant_id = %s AND ticker = %s "
            "ORDER BY recorded_at DESC LIMIT 1",
            (tenant_id, ticker),
        )
        row = cur.fetchone()
    return _row_to_security(row) if row else None


def resolve(
    conn: psycopg.Connection,
    ticker: str,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    effective_date: date | None = None,
    figi_cache_dir: Path | None = None,
    sec_cache_dir: Path | None = None,
    allow_live: bool = False,
    instrument_kind: InstrumentKind = InstrumentKind.EQUITY,
    end_read_before_fetch: bool = False,
) -> Security:
    """Resolve a ticker to a canonical Security, inserting it into the master if new; an existing
    row is read back unchanged (this path never updates). FIGI and name come from OpenFIGI, CIK from
    SEC company_tickers, both cache-first and live only behind ``allow_live``. ``instrument_kind``
    stamps the create case only. ``end_read_before_fetch=True`` rolls back after the lookup, before
    the network calls."""
    ticker = ticker.upper()
    existing = _lookup(conn, ticker, tenant_id)
    if existing is not None:
        return existing
    if end_read_before_fetch:
        conn.rollback()

    mapping = figi.map_ticker(ticker, cache_dir=figi_cache_dir, allow_live=allow_live)
    cik = sec_tickers.cik_for(ticker, cache_dir=sec_cache_dir, allow_live=allow_live)

    sid = uuid4()
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, figi, name, instrument_kind, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                sid,
                tenant_id,
                ticker,
                cik,
                mapping.get("figi"),
                mapping.get("name"),
                str(
                    instrument_kind
                ),  # StrEnum -> its 'equity'/'etf' value (explicit, no adapter guesswork)
                effective_date or market_today(),
            ),
        )
    conn.commit()
    return Security(
        id=sid,
        tenant_id=tenant_id,
        ticker=ticker,
        name=mapping.get("name"),
        cik=cik,
        figi=mapping.get("figi"),
        instrument_kind=instrument_kind,
    )


def populate_universe(
    conn: psycopg.Connection,
    rows: Iterable[tuple[str, str, str | None, str | None]],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    effective_date: date | None = None,
) -> dict[str, int]:
    """Refresh this tenant's master from the SEC universe through ``securities.master_refresh``
    (``plan_refresh`` / ``apply_plan``). Returns ``{"inserted", "updated", "skipped"}`` counts (a
    rename counts as an update). Only exact SEC mappings are written (invariant #11); a renamed row
    keeps its id, so its facts stay attached. The caller commits."""
    from securities import master_refresh  # lazy: master_refresh's apply imports a repository

    plan = master_refresh.plan_refresh(
        conn, rows, tenant_id=tenant_id, effective_date=effective_date
    )
    written = master_refresh.apply_plan(conn, plan)
    return master_refresh.legacy_counts(written, plan)


def enrich(
    conn: psycopg.Connection,
    security_id: UUID,
    identity: SecurityIdentity,
    *,
    source: str,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> bool:
    """Update one master row's identity (sector, status, category, the origin and filer-form
    ingredients) from EDGAR submissions, in place. ``exchange`` only fills a NULL: the submissions
    value is company-level, the stored one per instrument. ``source`` is the enrichment basis, never
    a ``ratified_by``. Returns whether a row was updated (an id foreign to the tenant updates
    nothing). The caller commits."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE security_master SET sector = %s, exchange = COALESCE(exchange, %s), "
            "status = %s, category = %s, "
            "incorporation = %s, business_city = %s, business_country = %s, files_foreign_forms = %s, "
            "files_domestic_forms = %s, recent_foreign_form = %s, "
            "enriched_source = %s, enriched_at = now() WHERE tenant_id = %s AND id = %s",
            (
                identity.sector,
                identity.exchange,
                identity.status,
                identity.category,
                # origin ingredients (0028) — company-level like sector/status/category, so they OVERWRITE
                # (latest submissions wins), not the exchange fill-if-null exception
                identity.incorporation,
                identity.business_city,
                identity.business_country,
                identity.files_foreign_forms,
                # filer-form ingredients (0031) — same company-level overwrite (latest submissions wins)
                identity.files_domestic_forms,
                identity.recent_foreign_form,
                source,
                tenant_id,
                security_id,
            ),
        )
        return _stamped(conn, security_id, cur.rowcount)


def mark_instrument_kind(
    conn: psycopg.Connection,
    security_id: UUID,
    kind: InstrumentKind,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> bool:
    """Stamp one master row's ``instrument_kind`` in place. Identity, not a fact: it never feeds a
    number on a call card. Returns whether a row was updated (an id foreign to the tenant updates
    nothing). The caller commits."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE security_master SET instrument_kind = %s WHERE tenant_id = %s AND id = %s",
            (str(kind), tenant_id, security_id),
        )
        return _stamped(conn, security_id, cur.rowcount)


def set_price_symbol(
    conn: psycopg.Connection,
    security_id: UUID,
    price_symbol: str | None,
    *,
    basis: str,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> bool:
    """Stamp one master row's resolved vendor price symbol in place; never writes ``ticker``. A
    symbol equal to the row's ticker (case-insensitive) is stored as NULL, so the column marks only
    the exception; ``None`` clears it. ``basis`` is the provenance stored alongside. Returns whether
    a row was updated (an id foreign to the tenant updates nothing). The caller commits."""
    with conn.cursor() as cur:
        # coerce a symbol that equals the canonical ticker to NULL — the column is stored ONLY when it differs
        # (``NULLIF(upper(%s), upper(ticker))`` maps FDCTD!=FDCT -> FDCTD, but FDCT==FDCT -> NULL). A None input
        # stays None (clear). Guarded so a self-referential resolution never masquerades as an exception.
        cur.execute(
            "UPDATE security_master SET "
            "price_symbol = CASE WHEN %s::text IS NULL THEN NULL "
            "  ELSE NULLIF(upper(%s::text), upper(ticker)) END, "
            "price_symbol_basis = %s "
            "WHERE tenant_id = %s AND id = %s",
            (price_symbol, price_symbol, basis, tenant_id, security_id),
        )
        return _stamped(conn, security_id, cur.rowcount)


def restore_price_symbol(
    conn: psycopg.Connection,
    security_id: UUID,
    price_symbol: str | None,
    price_symbol_basis: str | None,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> bool:
    """Put back a prior ``(price_symbol, price_symbol_basis)`` pair verbatim: the exact-undo writer
    for ``repositories/price_feed_repo.undo_change``. Not ``set_price_symbol``, which normalizes and
    could not reproduce, say, a NULL symbol with a NULL basis. Returns whether a row was updated.
    The caller commits."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE security_master SET price_symbol = %s, price_symbol_basis = %s "
            "WHERE tenant_id = %s AND id = %s",
            (price_symbol, price_symbol_basis, tenant_id, security_id),
        )
        return _stamped(conn, security_id, cur.rowcount)


def set_name(
    conn: psycopg.Connection,
    security_id: UUID,
    name: str | None,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> bool:
    """Set one master row's display ``name`` in place: written by the price-feed and successor-CIK
    Adopts and their Undos. Never a fact, never a call input. The caller commits."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE security_master SET name = %s WHERE tenant_id = %s AND id = %s",
            (name, tenant_id, security_id),
        )
        return _stamped(conn, security_id, cur.rowcount)


# The columns an operator CIK RE-POINT touches (T7, migration 0049): the CIK itself, the display name, and
# every submissions-sourced identity column ``enrich`` writes (the CIK-dependent ones — a successor issuer's
# filer forms, incorporation, address and category are not its predecessor's). The change log records the
# prior and new value of EACH, so an undo restores all of them verbatim (``restore_cik_identity``).
CIK_IDENTITY_COLUMNS = (
    "cik",
    "name",
    "sector",
    "exchange",
    "status",
    "category",
    "incorporation",
    "business_city",
    "business_country",
    "files_foreign_forms",
    "files_domestic_forms",
    "recent_foreign_form",
    "enriched_source",
    "enriched_at",
)
_CIK_IDENTITY_SELECT = ", ".join(CIK_IDENTITY_COLUMNS)
_CIK_IDENTITY_SET = ", ".join(f"{c} = %({c})s" for c in CIK_IDENTITY_COLUMNS)


def cik_identity_of(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    lock: bool = False,
) -> dict | None:
    """The master's current values of ``CIK_IDENTITY_COLUMNS`` (plus ``ticker``) for one row, as stored —
    ``None`` for an unknown / foreign id. ``lock=True`` takes the row ``FOR UPDATE`` for the caller's
    transaction (the CIK change log's writes serialize on it). Read-only otherwise."""
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT ticker, {_CIK_IDENTITY_SELECT} FROM security_master "  # noqa: S608 — module constant
            f"WHERE tenant_id = %s AND id = %s{' FOR UPDATE' if lock else ''}",
            (tenant_id, security_id),
        )
        row = cur.fetchone()
    return dict(row) if row else None


def set_cik(
    conn: psycopg.Connection,
    security_id: UUID,
    cik: str,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> bool:
    """Re-point one master row's ``cik`` in place: the one writer that changes a stored CIK, called
    by the operator's successor-CIK Adopt (``repositories/cik_change_repo.adopt``). The row id
    stays, so every fact and link stays attached. ``cik`` must be 10 zero-padded digits
    (``ValueError`` before any write). Returns whether a row was updated. The caller commits."""
    if not (isinstance(cik, str) and len(cik) == 10 and cik.isdigit() and int(cik) > 0):
        raise ValueError(f"a CIK must be 10 zero-padded digits, got {cik!r}")
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE security_master SET cik = %s WHERE tenant_id = %s AND id = %s",
            (cik, tenant_id, security_id),
        )
        return _stamped(conn, security_id, cur.rowcount)


def restore_cik_identity(
    conn: psycopg.Connection,
    security_id: UUID,
    values: dict,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> bool:
    """Put back a prior set of ``CIK_IDENTITY_COLUMNS`` values verbatim: the exact-undo writer for
    ``repositories/cik_change_repo.undo``. ``values`` must carry every column (``KeyError`` before
    any write); no normalization and no COALESCE, so a NULL is restored. Returns whether a row was
    updated. The caller commits."""
    params = {c: values[c] for c in CIK_IDENTITY_COLUMNS}
    params.update(tenant=tenant_id, sid=security_id)
    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE security_master SET {_CIK_IDENTITY_SET} "  # noqa: S608 — module constant
            "WHERE tenant_id = %(tenant)s AND id = %(sid)s",
            params,
        )
        return _stamped(conn, security_id, cur.rowcount)


# The columns a company-list RENAME touches (the refresh's rule 1, ``master_refresh.write_rename``, and its price
# pin): the steward's rename log (``security_ticker_change``, 0227) records the prior and new value of each, so
# its undo restores them verbatim (``restore_ticker_identity`` for the first four, the repair log for the pin).
TICKER_IDENTITY_COLUMNS = ("ticker", "name", "exchange", "is_primary")
RENAME_COLUMNS = (*TICKER_IDENTITY_COLUMNS, "price_symbol", "price_symbol_basis")


def rename_values_of(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    lock: bool = False,
) -> dict | None:
    """The master's current values of ``RENAME_COLUMNS`` (plus ``cik``) for one row, as stored; ``None`` for an
    unknown / foreign id. ``lock=True`` takes the row ``FOR UPDATE`` for the caller's transaction.
    """
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT cik, {', '.join(RENAME_COLUMNS)} FROM security_master "  # noqa: S608 — constants
            f"WHERE tenant_id = %s AND id = %s{' FOR UPDATE' if lock else ''}",
            (tenant_id, security_id),
        )
        row = cur.fetchone()
    return dict(row) if row else None


def restore_ticker_identity(
    conn: psycopg.Connection,
    security_id: UUID,
    values: dict,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> bool:
    """Put back a prior set of ``TICKER_IDENTITY_COLUMNS`` values verbatim: the exact-undo writer
    for ``repositories/company_list_repo.undo_rename``. ``KeyError`` before any write when a column
    is missing. ``recorded_at`` is stamped now, as every rename stamps it. Returns whether a row was
    updated. The caller commits."""
    params = {c: values[c] for c in TICKER_IDENTITY_COLUMNS}
    params.update(tenant=tenant_id, sid=security_id)
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE security_master SET ticker = %(ticker)s, name = %(name)s, exchange = %(exchange)s, "
            "is_primary = %(is_primary)s, recorded_at = now() WHERE tenant_id = %(tenant)s AND id = %(sid)s",
            params,
        )
        return _stamped(conn, security_id, cur.rowcount)


def set_business_type(
    conn: psycopg.Connection,
    security_id: UUID,
    business_type: str | None,
    *,
    basis: str,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> bool:
    """Stamp one master row's business-type re-tag in place. ``business_type`` must be a
    ``BusinessType`` value (``ValueError`` otherwise); ``None`` clears the re-tag. A re-tag equal to
    what the maps derive for the row is stored as NULL, so the column marks only the exception.
    Returns whether a row was updated (an unknown or foreign id writes nothing). The caller commits.
    """
    stored: str | None = None
    if business_type is not None:
        leaf = BusinessType(business_type)  # unknown leaf -> ValueError, loud, before any write
        row = get(conn, security_id, tenant_id=tenant_id)
        if row is None:
            return False  # unknown/foreign id: write nothing (fail-closed, matching the UPDATE's 0)
        derived = resolve_business_type(
            sector=row.sector, name=row.name, ticker=row.ticker, override=None
        ).business_type
        stored = None if leaf is derived else leaf.value
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE security_master SET business_type = %s, business_type_basis = %s "
            "WHERE tenant_id = %s AND id = %s",
            (stored, basis, tenant_id, security_id),
        )
        return _stamped(conn, security_id, cur.rowcount)


def ciks_for(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> dict[UUID, str | None]:
    """Map security ids -> their issuer CIK (to resolve filing provenance to an EDGAR URL).

    The URL must be built from the ISSUER's CIK, not a filing accession's prefix (which is the filing
    agent's CIK). Ids with no master row are omitted.
    """
    ids = list({sid for sid in security_ids})
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, cik FROM security_master WHERE tenant_id = %s AND id = ANY(%s)",
            (tenant_id, ids),
        )
        return {row["id"]: row["cik"] for row in cur.fetchall()}


def identity_for(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> dict[UUID, dict[str, str | bool | None]]:
    """Map security ids to display identity for read surfaces: name, sector, exchange, category, the
    derived ``origin`` and ``foreign_filer_form``, the stored ``price_symbol``, the derived business
    type (a stored re-tag wins), ``instrument_kind`` and ``runway_applies``. Display only, never a
    call input; ids with no master row are omitted."""
    ids = list({sid for sid in security_ids})
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, ticker, name, sector, exchange, category,"
            " incorporation, business_city, business_country,"
            " files_domestic_forms, recent_foreign_form, price_symbol,"
            " business_type, instrument_kind FROM security_master"
            " WHERE tenant_id = %s AND id = ANY(%s)",
            (tenant_id, ids),
        )
        out: dict[UUID, dict[str, str | bool | None]] = {}
        for row in cur.fetchall():
            btype = resolve_business_type(
                sector=row["sector"],
                name=row["name"],
                ticker=row["ticker"],
                override=row["business_type"],
            )
            out[row["id"]] = {
                "name": row["name"],
                "sector": row["sector"],
                "exchange": row["exchange"],
                "category": row["category"],
                "origin": resolve_origin(
                    business_country=row["business_country"],
                    business_city=row["business_city"],
                    incorporation=row["incorporation"],
                ),
                "foreign_filer_form": foreign_filer_form(
                    recent_foreign_form=row["recent_foreign_form"],
                    files_domestic_forms=row["files_domestic_forms"],
                ),
                # stored verbatim (not derived): the exception vendor symbol, or None (canonical)
                "price_symbol": row["price_symbol"],
                # the two-level business type (derived; the stored re-tag already folded in) + the
                # raw override so the FE can tell "your tag" from "derived" and offer the revert
                "business_type": btype.business_type,
                "business_supersector": btype.supersector,
                "royalty": btype.royalty,
                "business_type_override": row["business_type"],
                "instrument_kind": row["instrument_kind"] or "equity",
                # does a runway mean anything for it (V2 C1, ``runway_applies``: the one rule)
                "runway_applies": runway_applies(
                    sector=row["sector"],
                    ticker=row["ticker"],
                    instrument_kind=row["instrument_kind"],
                ),
            }
        return out


def ids_for_tickers(
    conn: psycopg.Connection,
    tickers: Iterable[str],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> dict[str, UUID]:
    """Map tickers -> their security id (the inverse of ``tickers_for``).

    The DOE feed resolves an awardee's ticker (from the curated table) to the security it should fire a
    catalyst on. Tickers with no master row are omitted — the feed skips awardees outside this universe.
    """
    wanted = {t.upper() for t in tickers}
    if not wanted:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            # the trailing `id` breaks a recorded_at tie deterministically (rows written in one transaction
            # share a timestamp) — same discipline as ids_for_ciks
            "SELECT DISTINCT ON (ticker) ticker, id FROM security_master "
            "WHERE tenant_id = %s AND ticker = ANY(%s) ORDER BY ticker, recorded_at DESC, id",
            (tenant_id, list(wanted)),
        )
        return {row["ticker"]: row["id"] for row in cur.fetchall()}


def ids_for_ciks(
    conn: psycopg.Connection,
    ciks: Iterable[str],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> dict[str, UUID]:
    """Map CIKs to their canonical security id (the inverse of ``ciks_for``): the ``is_primary``
    row, then the newest, then the lowest id, so a multi-sibling CIK resolves the same way every
    run. Numeric inputs are zero-padded to 10 digits and the keys come back in that form; CIKs with
    no master row are omitted."""
    wanted = {(c.zfill(10) if c.isdigit() else c) for c in ciks if c}
    if not wanted:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (cik) cik, id FROM security_master "
            "WHERE tenant_id = %s AND cik = ANY(%s) "
            "ORDER BY cik, is_primary DESC NULLS LAST, recorded_at DESC, id",
            (tenant_id, list(wanted)),
        )
        return {row["cik"]: row["id"] for row in cur.fetchall()}


def all_cik_primary_ids(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> dict[str, UUID]:
    """Every CIK in this tenant's master mapped to its canonical security id, by the same pick as
    ``ids_for_ciks``: the identity-enrich command's ``--universe`` scope, one row per CIK."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (cik) cik, id FROM security_master "
            "WHERE tenant_id = %s AND cik IS NOT NULL "
            "ORDER BY cik, is_primary DESC NULLS LAST, recorded_at DESC, id",
            (tenant_id,),
        )
        return {row["cik"]: row["id"] for row in cur.fetchall()}


def canonicalize_ids(
    conn: psycopg.Connection,
    ids: Iterable[UUID],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> dict[UUID, tuple[UUID, str]]:
    """Map each given security id to its CIK's canonical sibling, ``{given_id: (primary_id,
    primary_ticker)}``, only where the two differ, by the same pick as ``ids_for_ciks``
    (``pipeline.repoint_canonical`` applies it). Ids with no CIK or no sibling are omitted."""
    id_list = [i for i in ids if i is not None]
    if not id_list:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "WITH given AS ("
            "  SELECT id, cik FROM security_master WHERE tenant_id = %s AND id = ANY(%s) AND cik IS NOT NULL"
            "), canon AS ("
            "  SELECT DISTINCT ON (sm.cik) sm.cik, sm.id, sm.ticker FROM security_master sm"
            "  WHERE sm.tenant_id = %s AND sm.cik IN (SELECT cik FROM given)"
            "  ORDER BY sm.cik, sm.is_primary DESC NULLS LAST, sm.recorded_at DESC, sm.id"
            ") "
            "SELECT g.id AS given_id, c.id AS primary_id, c.ticker AS primary_ticker "
            "FROM given g JOIN canon c ON c.cik = g.cik WHERE c.id <> g.id",
            (tenant_id, id_list, tenant_id),
        )
        return {r["given_id"]: (r["primary_id"], r["primary_ticker"]) for r in cur.fetchall()}


def primary_flag_gaps(conn: psycopg.Connection) -> list[dict]:
    """The canonical-primary health check: per tenant with multi-row CIKs, ``[{tenant_id,
    multi_row_ciks, flagged_rows}]``. ``flagged_rows == 0`` with multi-row CIKs means every
    multi-sibling CIK resolves to an arbitrary row, which no read shows. Cross-tenant on purpose, so
    no tenant is missed."""
    with conn.cursor() as cur:
        cur.execute(
            "WITH multi AS ("
            "  SELECT tenant_id, cik FROM security_master"
            "  WHERE cik IS NOT NULL AND ticker IS NOT NULL"
            "  GROUP BY tenant_id, cik HAVING count(*) > 1"
            "), flags AS ("
            "  SELECT tenant_id, count(*) AS flagged FROM security_master"
            "  WHERE is_primary GROUP BY tenant_id"
            ") "
            "SELECT m.tenant_id, count(*) AS multi_row_ciks, COALESCE(f.flagged, 0) AS flagged_rows "
            "FROM multi m LEFT JOIN flags f ON f.tenant_id = m.tenant_id "
            "GROUP BY m.tenant_id, f.flagged ORDER BY m.tenant_id",
        )
        return [
            {
                "tenant_id": r["tenant_id"],
                "multi_row_ciks": r["multi_row_ciks"],
                "flagged_rows": r["flagged_rows"],
            }
            for r in cur.fetchall()
        ]


LIKE_ESCAPE = "\\"


def like_literal(text: str) -> str:
    """``text`` with the LIKE wildcards (``%``, ``_``) and the escape character (a backslash) escaped, for a pattern
    written with ``ESCAPE '\'``: the result matches ``text`` literally."""
    return (
        text.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", LIKE_ESCAPE + "%")
        .replace("_", LIKE_ESCAPE + "_")
    )


def search(
    conn: psycopg.Connection,
    query: str,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    limit: int = 10,
    include_former: bool = False,
    ranked: bool = False,
) -> list[Security]:
    """Discovery net over the tenant's master: securities whose ticker or name contains ``query``
    (case-insensitive, a literal substring), latest row per ticker, for the operator to pick from.
    ``include_former`` also matches a former ticker. ``ranked`` orders exact ticker, ticker prefix,
    name-word prefix, then any substring, before ``limit`` cuts. Read-only; every row is an exact
    master member (invariant #11)."""
    # the query is a LITERAL substring: ``%``, ``_`` and the escape character itself are escaped, so
    # a typed ``%`` or ``_`` matches only itself (never every row)
    q = query.strip().upper()
    lit = like_literal(q)
    like = f"%{lit}%"
    esc = f"ESCAPE '{LIKE_ESCAPE}'"
    former = (
        " OR id IN (SELECT h.security_id FROM security_ticker_history h"
        f" WHERE h.tenant_id = %s AND h.old_ticker LIKE %s {esc})"
        if include_former and q
        else ""
    )
    args: list = [tenant_id, like, like]
    if former:
        args += [tenant_id, like]
    if not (ranked and q):
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT ON (ticker) * FROM security_master "
                "WHERE tenant_id = %s AND ticker IS NOT NULL "
                f"AND (ticker LIKE %s {esc} OR UPPER(name) LIKE %s {esc}"
                f"{former}) "
                "ORDER BY ticker, recorded_at DESC LIMIT %s",
                (*args, limit),
            )
            return [_row_to_security(row) for row in cur.fetchall()]
    # ranked: pick the latest row per ticker, score it, then order and cap. A word boundary is the start of the
    # name or any non-alphanumeric character before the query (so "Aspire-Lakewood" matches "lake").
    exact_former = (
        " OR id IN (SELECT h.security_id FROM security_ticker_history h"
        " WHERE h.tenant_id = %s AND h.old_ticker = %s)"
        if include_former
        else ""
    )
    rank_args: list = [q]
    if include_former:
        rank_args += [tenant_id, q]
    rank_args += [f"{lit}%", _regex_literal(q)]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM (SELECT DISTINCT ON (ticker) *, CASE "
            f"WHEN ticker = %s{exact_former} THEN 0 "
            f"WHEN ticker LIKE %s {esc} THEN 1 "
            "WHEN UPPER(name) ~ ('(^|[^A-Z0-9])' || %s) THEN 2 ELSE 3 END AS match_rank "
            "FROM security_master "
            "WHERE tenant_id = %s AND ticker IS NOT NULL "
            f"AND (ticker LIKE %s {esc} OR UPPER(name) LIKE %s {esc}"
            f"{former}) "
            "ORDER BY ticker, recorded_at DESC) latest "
            "ORDER BY match_rank, ticker LIMIT %s",
            (*rank_args, *args, limit),
        )
        return [_row_to_security(row) for row in cur.fetchall()]


def exact_name_matches(
    conn: psycopg.Connection,
    name: str,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> list[Security]:
    """Every master row whose current name equals ``name`` (case- and edge-whitespace-insensitive),
    latest row per ticker, by ticker. Uncapped on purpose: the chain drafter decides a placement
    only when exactly one row comes back, so it must see every exact row (invariant #9,
    invariant #11). A blank ``name`` returns ``[]``."""
    q = name.strip()
    if not q:
        return []
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM (SELECT DISTINCT ON (ticker) * FROM security_master "
            "WHERE tenant_id = %s AND ticker IN (SELECT ticker FROM security_master "
            "WHERE tenant_id = %s AND UPPER(BTRIM(name)) = UPPER(%s)) "
            "ORDER BY ticker, recorded_at DESC) latest "
            "WHERE UPPER(BTRIM(name)) = UPPER(%s) ORDER BY ticker",
            (tenant_id, tenant_id, q, q),
        )
        return [_row_to_security(row) for row in cur.fetchall()]


_POSIX_REGEX_SPECIAL = frozenset(r"\.^$*+?()[]{}|")


def _regex_literal(text: str) -> str:
    """``text`` escaped for a PostgreSQL POSIX regex (only regex metacharacters backslashed: never ``'``, ``\\```,
    ``<`` or ``>``, which become anchors when escaped in PostgreSQL ARE)."""
    return "".join("\\" + c if c in _POSIX_REGEX_SPECIAL else c for c in text)


def tickers_for(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> dict[UUID, str | None]:
    """Map security ids -> their ticker (to attribute each fired trigger to its name on the card).

    A multi-name basket fires triggers on several securities; the card lists them by ticker so the
    operator sees which name moved. Ids with no master row are omitted.
    """
    ids = list({sid for sid in security_ids})
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, ticker FROM security_master WHERE tenant_id = %s AND id = ANY(%s)",
            (tenant_id, ids),
        )
        return {row["id"]: row["ticker"] for row in cur.fetchall()}


def names_for(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> dict[UUID, str | None]:
    """Map security ids -> their registered company name — the scorecard shows the full name beside
    the ticker (the ticker alone doesn't say what the company is). Ids with no master row are omitted.
    """
    ids = list({sid for sid in security_ids})
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, name FROM security_master WHERE tenant_id = %s AND id = ANY(%s)",
            (tenant_id, ids),
        )
        return {row["id"]: row["name"] for row in cur.fetchall()}


def exists(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID = DEFAULT_TENANT_ID
) -> bool:
    """Whether ``security_id`` is in THIS tenant's master — the write-side tenant-boundary check. A write
    path (e.g. ratifying a fact) validates this fail-closed before persisting: the tenant comes from the
    deployment resolver, but the ``security_id`` is caller-supplied, so a foreign/unknown id must NOT write
    a fact under the deployment tenant."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM security_master WHERE tenant_id = %s AND id = %s LIMIT 1",
            (tenant_id, security_id),
        )
        return cur.fetchone() is not None


def get(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID = DEFAULT_TENANT_ID
) -> Security | None:
    """Fetch one security by id within THIS tenant (``None`` if absent). The full row for the few callers
    that need the ticker / name / CIK, not just existence (cf. ``exists``). Tenant-scoped like every master
    read."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM security_master WHERE tenant_id = %s AND id = %s LIMIT 1",
            (tenant_id, security_id),
        )
        row = cur.fetchone()
    return _row_to_security(row) if row else None


def get_many(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> dict[UUID, Security]:
    """The batch form of ``get`` — fetch many securities by id within THIS tenant in one query (ids with no
    row omitted). The chain reconciler uses it to carry machine-parsed identity (sector / exchange / status)
    onto resolved placements + apply the listing-status gate, without a per-placement round-trip."""
    ids = list({sid for sid in security_ids})
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM security_master WHERE tenant_id = %s AND id = ANY(%s)",
            (tenant_id, ids),
        )
        return {row["id"]: _row_to_security(row) for row in cur.fetchall()}
