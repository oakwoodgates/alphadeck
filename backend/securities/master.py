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
    """Resolve a ticker to a canonical Security, INSERTING it into the master if new (this path only ever
    inserts — idempotent, never updates).

    FIGI/name come from OpenFIGI, CIK from SEC company_tickers — both cache-first, live only behind
    ``allow_live`` (the caller wires the env flag). Idempotent: an already-resolved ticker is read
    back from the master, never re-inserted.

    ``instrument_kind`` stamps the CREATE case only (ETF Sleeve, Slice 1): the surface-ETF flow passes
    ``ETF`` so a fund absent from SEC (a thematic ETF is a fund-trust series, not an operating-company CIK —
    ``cik`` resolves to ``None``, which this path already handles) is inserted as an ``etf`` from birth. An
    ALREADY-present row is read back UNCHANGED (this path never updates); the caller stamps it via
    ``mark_instrument_kind`` (the surface-ETF endpoint does exactly this — resolve-then-mark covers both the
    hit and the create case).

    Coexists with ``populate_universe`` (the bulk broadener): both set ``cik``, so neither double-inserts the
    other's rows (resolve dedups by ticker via ``_lookup``; the broadener by ``(cik, ticker)``). NOTE: the
    master is NOT append-only — the broadener UPDATEs a name in place (the id stays stable); see
    ``populate_universe``. Post-broadener the universe is already loaded, so this path rarely inserts.

    ``end_read_before_fetch=True`` rolls back after the lookup, before the OpenFIGI / SEC calls, so the connection
    is not idle in a transaction across the network. Only a caller whose transaction holds nothing but that lookup
    may pass it (the API's resolve-etf route, which ends its own read first); the default leaves the transaction
    alone.
    """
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
    """Refresh THIS tenant's master from the SEC universe — the broadener that lifts the loop from "the seeded
    basket" to "any name you just thought of". Idempotent; the caller commits. Returns the original
    ``{"inserted", "updated", "skipped"}`` counts (a rename counts as an update of its row).

    The plan + apply live in ``securities/master_refresh.py`` (``plan_refresh`` / ``apply_plan``), which the
    company-list CLI (``python -m pipeline.populate_master``, dry-run by default) calls directly so it can print
    the plan first. ONE RECORD PER COMPANY: a CIK whose primary ticker SEC no longer lists has that row RENAMED
    IN PLACE to the file's primary ticker (the id stays, so every fact stays attached; the old -> new pair is
    kept in ``security_ticker_history``); any other new ticker on a known CIK is inserted non-primary; a new
    CIK is inserted; at most one ``is_primary`` per CIK in the file after a run; a ticker another CIK holds is a
    surfaced CONFLICT, never re-keyed; a CIK SEC no longer lists is left as it is.

    Two identity attributes ride the row beyond the mapping itself:
    - ``exchange`` — the SEC's PER-INSTRUMENT venue (ASML=Nasdaq vs ASMLF=OTC). This is the authoritative
      value; the submissions enrichment only fills it when NULL (its ``exchanges[0]`` is company-level and
      stamped the wrong sibling — the ASMLF="Nasdaq" bug).
    - ``is_primary`` — the CIK's ONE canonical instrument (``sec_tickers.flag_primaries``, the composite rank
      validated against every multi-row CIK). ``ids_for_ciks`` resolves to it; promote re-asserts it.

    INVARIANT #11 by construction: only EXACT SEC mappings are written, never a fuzzy guess
    (the ``search`` discovery net still only suggests; the operator still picks the exact id). Identity is
    keyed on the stable CIK (the extractor keys on CIK; renames preserve it). The seeded names reconcile for
    free — their ``(cik, ticker)`` is already present, so their ids are reused, never duplicated, and their
    facts stay linked.

    Legal: the ``no_update`` trigger guards the *fact* tables, NOT ``security_master``. Safe: nothing reads the
    master as-of, so overwriting the prior name / ticker leaks into no point-in-time read (the ticker's history
    is kept beside it). Necessary: many tables FK ``security_id`` -> ``security_master(id)``, so the id MUST
    stay stable or those facts orphan — an in-place UPDATE keeps it.
    """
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
    """Enrich one master row with machine-parsed IDENTITY (sector/status/category + the 0028 origin
    ingredients, exchange fill-if-null) from EDGAR submissions — UPDATE-in-place, the same
    identity-mutable pattern as ``populate_universe``'s name-update. The id stays stable (the fact tables that FK ``security_id`` never orphan); nothing reads
    the master as-of, so overwriting a stale value leaks into no point-in-time read. Idempotent — a re-run
    overwrites, never appends.

    ``exchange`` only FILLS a NULL, never overwrites: the submissions value is ``exchanges[0]`` — a
    COMPANY-level attribute — while the populate path writes the SEC table's PER-INSTRUMENT venue, which is
    authoritative for the row (the company-level overwrite is how the ASMLF foreign ordinary got stamped
    "Nasdaq" — a wrong tradeable attribute on the exact sibling the canonical rank must demote).

    ``source`` is the ENRICHMENT BASIS stored alongside (e.g. ``submissions:CIK0001849056``). Identity carries
    a basis, NEVER the facts' ``ratified_by`` — so machine-parsed identity can't masquerade as an
    operator-vouched fact (#3: identity is not a number on a call card). ``identity.former_names`` is NOT
    persisted here — its planned consumer (the identity bridge) was dropped.

    Returns whether a row was updated: a foreign/unknown id under this tenant updates nothing (fail-closed, the
    same write-side tenant boundary as ``exists``). The caller commits (so an enrichment pass can batch).
    """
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
    """Stamp one master row's ``instrument_kind`` — UPDATE-in-place (the surface-ETF flow marks an
    ALREADY-present row as ``etf``; the SPY/GLD hit case). The same identity-mutable pattern as ``enrich`` /
    ``populate_universe``: the id stays stable (FK'd facts never orphan), nothing reads the master as-of so
    overwriting leaks into no point-in-time read, and it is idempotent (a re-mark to the same value is a
    no-op UPDATE, never an append — count-the-table safe).

    IDENTITY, not a fact: ``instrument_kind`` never enters a fact_* table, never feeds a number on a call
    card, and never gates the call path (#4/#6 — the sleeve is an EXPRESSION). Returns whether a row was
    updated: a foreign/unknown id under this tenant updates nothing (fail-closed, the same write-side tenant
    boundary as ``exists`` / ``enrich``). The caller commits."""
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
    """Stamp one master row's RESOLVED PRICE SYMBOL (migration 0032) — UPDATE-in-place, the SAME
    identity-mutable pattern as ``mark_instrument_kind`` / ``enrich``: the id stays stable (FK'd facts never
    orphan), nothing reads the master as-of so overwriting leaks into no point-in-time read, and it is
    idempotent (a re-write of the same value is a no-op UPDATE, never an append — count-the-table safe).

    NEVER writes ``ticker`` — the SEC form is canon (the whole point of the fix). ``price_symbol`` is the
    vendor symbol to price under, stored ONLY when it DIFFERS from the canonical ticker: a value equal to the
    row's ticker (case-insensitive) is coerced to NULL (the healthy "priced under the canonical ticker" state)
    so the column stays the honest EXCEPTION marker. ``price_symbol=None`` clears the resolution (the
    correction path). ``basis`` is the provenance stored alongside (resolver:auto / operator:adopt), the
    identity-basis discipline — never a fact's ``ratified_by`` (#3: a resolved symbol is identity, not a number).

    IDENTITY, not a fact: ``price_symbol`` never enters a fact_* table, never feeds a number on a call card,
    and never gates the call path (#3/#4). Returns whether a row was updated: a foreign/unknown id under
    this tenant updates nothing (fail-closed, the same write-side boundary as ``exists`` / ``mark_instrument_kind``).
    The caller commits."""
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
    """Put back a PRIOR ``(price_symbol, price_symbol_basis)`` pair VERBATIM — the exact-undo writer for
    the price-feed repair log (``repositories/price_feed_repo.undo_change``, migration 0046).

    Deliberately NOT ``set_price_symbol``: that one normalizes (upper-cases, coerces a ticker-equal value to
    NULL) and always stamps a basis, so routing a restore through it could not reproduce a prior state that
    was, say, a NULL symbol with a NULL basis. The values here were READ from this very row before the
    change being undone, so they are already in the stored form; writing them as-is is what makes the undo
    byte-exact. Same identity-mutable UPDATE as its sibling (nothing reads the master as-of). Returns
    whether a row was updated (fail-closed under a foreign tenant). The caller commits."""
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
    """Set one master row's display ``name`` — UPDATE-in-place identity, the same pattern as
    ``populate_universe``'s name refresh (the id stays stable; nothing reads the master as-of). Written
    ONLY by an operator's price-feed Adopt (refreshing a renamed company's name from EDGAR's current entity
    name) and by that Adopt's exact Undo (restoring the prior name verbatim), both recorded in
    ``price_symbol_change`` — and by the successor-CIK Adopt (T7, the successor's entity name), recorded in
    ``security_cik_change`` (its Undo restores the name through ``restore_cik_identity``). Never a fact,
    never a call input. The caller commits."""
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
    """RE-POINT one master row's ``cik`` IN PLACE (T7) — the ONE writer that changes a stored CIK. Written
    ONLY by the operator's successor-CIK Adopt (``repositories/cik_change_repo.adopt``), which records the
    prior value for an exact Undo; nothing automatic ever calls it (#3).

    In place is the point: the row id stays, so the price tape, every fact row, the basket links and the
    sign-off all stay attached (8+ tables FK ``security_id``), and the filing legs read the successor's
    submissions from the next pass. NOT ``populate_universe``: it keys on ``(cik, ticker)`` and would insert
    a second row for the successor instead. The same identity-mutable UPDATE as ``set_price_symbol`` /
    ``enrich`` (nothing reads the master as-of). ``cik`` must be the 10-digit zero-padded form the master
    stores (``ValueError`` otherwise, before any write). Returns whether a row was updated (fail-closed under
    a foreign tenant). The caller commits."""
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
    """Put back a PRIOR set of ``CIK_IDENTITY_COLUMNS`` values VERBATIM — the exact-undo writer for the CIK
    change log (``repositories/cik_change_repo.undo``, migration 0049). Every column is written as given
    (``values`` must carry all of them — ``KeyError`` otherwise, before any write): no normalization and no
    COALESCE, because these are the values READ from this very row before the change being undone, so writing
    them as-is is what makes the undo byte-exact (``enrich``'s exchange fill-if-null could not restore a NULL).
    Same identity-mutable UPDATE as its siblings. Returns whether a row was updated (fail-closed under a
    foreign tenant). The caller commits."""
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
    """Put back a PRIOR set of ``TICKER_IDENTITY_COLUMNS`` values VERBATIM — the exact-undo writer for the steward's
    rename log (``repositories/company_list_repo.undo_rename``, migration 0227). Every column is written as given
    (``KeyError`` before any write when one is missing): no normalization, because these are the values READ from
    this very row before the rename being undone. ``recorded_at`` is stamped now, as every rename stamps it (the
    newest row answers a ticker lookup; bookkeeping is never backdated). Same identity-mutable UPDATE as its
    siblings. Returns whether a row was updated (fail-closed under a foreign tenant). The caller commits.
    """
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
    """Stamp one master row's BUSINESS-TYPE RE-TAG (migration 0033) — UPDATE-in-place, the SAME
    identity-mutable pattern as ``set_price_symbol``: the id stays stable, nothing reads the master
    as-of, and it is idempotent (a re-write of the same value is a no-op UPDATE, never an append —
    count-the-table safe).

    ``business_type`` must be a ``BusinessType`` value (fail loud on an unknown leaf — the write seam
    is where out-of-contract values are stopped); ``None`` clears the re-tag (the visible revert back
    to the derived classification, principle #1). STORE-ON-DIFF like ``set_price_symbol``: a re-tag
    equal to what the maps already DERIVE for this row (sector + name + ticker, no override) is
    coerced to NULL — the column stays the honest exception marker, and the maps stay the single
    source for the agreeing majority. (Corollary, inherited from the price_symbol precedent: an
    agreement stored as NULL follows the maps if they are later re-tuned — identity metadata, not a
    ratified fact.) ``basis`` is the provenance stored alongside (``operator:retag``), identity-basis
    discipline — never a fact's ``ratified_by`` (#3).

    IDENTITY, not a fact: never enters a fact_* table, never feeds a number on a call card, never
    gates the call path (#3/#4 — MONITOR display only). Returns whether a row was updated: a
    foreign/unknown id under this tenant updates nothing (fail-closed, the same write-side boundary
    as ``exists`` / ``set_price_symbol``). The caller commits."""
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
    """Map security ids -> display identity (company ``name`` + the enrichment strings ``sector`` /
    ``exchange`` / ``category`` + the derived ``origin``) for READ surfaces — the scored view joins it so a
    row shows who the company IS, not just its ticker. Display-only (#11): never promoted onto a
    ``BasketMember``; ids with no master row are omitted.

    ``origin`` is DERIVED ON READ via ``resolve_origin`` from the stored 0028 locator ingredients — the same
    discipline as the draft path (``chain_draft._carry_identity_and_gate``): the RAW ingredients stay off the
    wire, only the display string travels, and the ladder can be tuned with zero re-enrich. ``None`` on an
    un-enriched row (the honest abstain — no chip).

    ``foreign_filer_form`` is DERIVED the same way via ``foreign_filer_form`` from the stored 0031 filer-form
    ingredients (the raw ``recent_foreign_form`` / ``files_domestic_forms`` stay off the wire): "20-F" / "40-F"
    for a §16-exempt no-Form-4 foreign filer, else ``None``.

    ``price_symbol`` is the STORED resolved vendor symbol (migration 0032) — carried verbatim (NOT derived):
    the exception symbol a name is priced under when it differs from the canonical ticker (FDCT -> "FDCTD"),
    or ``None`` (priced under the canonical ticker — the healthy common case). Display identity like the
    above, never a call input (#3): the FE renders a "Priced under {price_symbol}" note only when set.

    ``business_type`` / ``business_supersector`` / ``royalty`` are DERIVED ON READ via
    ``resolve_business_type`` (Business-Type M1) — the two-level MONITOR characterization over the stored
    ``sector`` + company name + ticker, with the stored 0033 re-tag winning when present (carried alongside
    as ``business_type_override`` so the FE can mark "your tag" and offer the revert). ``instrument_kind``
    rides verbatim (an ETF's sleeve label keys on it, not on the maps — a fund has no SIC). Display
    identity like everything here, never a call input (#3/#4). ``None``/``False`` on an un-enriched row.
    ``runway_applies`` is the runway rule (``securities.business_type.runway_applies``, V2 C1): ``False`` for a
    bank, insurer, broker, exchange, asset manager, lender or fund, whose runway means nothing.
    """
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
    """Map CIKs -> their CANONICAL security id (the inverse of ``ciks_for``). The EDGAR-first discovery path:
    EFTS returns the CIKs of US filers in a theme; this resolves each to an EXACT master member (INVARIANT #11,
    the cleanest form — CIK is the stable identity, so a rename / DBA / ticker change can't break the match).

    One id per CIK: the ``is_primary`` row (``sec_tickers.flag_primaries`` — the composite rank: instrument
    class > exchange > F-ordinary demotion > SEC file order), so a multi-sibling CIK (dual-class, ADR vs
    foreign ordinary, warrants) resolves to the instrument the operator actually trades — ASML never ASMLF,
    KTTA never KTTAW — and resolves the SAME way every run (the old bare recorded_at ORDER tied on
    byte-identical timestamps and picked an ARBITRARY sibling, so a re-draft could resolve a different
    instrument than the one the operator confirmed). ``NULLS LAST`` + the trailing ``id`` keep the pick
    deterministic even before a populate has flagged the universe. CIKs with no master row are omitted
    (foreign / no US ticker -> the tail-sweep's job, not placeable here).

    The master stores CIKs as the EDGAR zero-padded 10-digit string (``sec_tickers`` writes ``f"{int:010d}"``);
    EFTS returns the same form, so the match is direct. We zero-pad numeric inputs anyway so an unpadded caller
    can't silently miss (a format mismatch would return nothing — the invisible-failure class). Keys returned
    are the normalized 10-digit form."""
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
    """EVERY CIK in THIS tenant's master -> its CANONICAL security id — the universe-wide form of
    ``ids_for_ciks`` (same ``is_primary DESC NULLS LAST, recorded_at DESC, id`` pick, so a multi-sibling CIK
    resolves to the instrument the operator actually trades). The identity-enrich command's ``--universe``
    scope resolver: identity is COMPANY-level (one submissions doc per CIK), so enrichment targets one row
    per CIK — the primary, the row every CIK->id read resolves to. Tenant-scoped like every master read
    (invariant #12: scope resolution stays inside the tenant-filtered accessors, never a raw query).
    """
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
    """Map each given security id to its CIK's CANONICAL sibling — ``{given_id: (primary_id, primary_ticker)}``,
    entries ONLY where the canonical row differs from the given one. The promote write-guard's second half:
    ``exists`` proves the id is *a* master row; this proves the spine stores the *right* sibling (the same
    ``is_primary DESC NULLS LAST, recorded_at DESC, id`` pick as ``ids_for_ciks``, so draft-time and
    promote-time resolution can never disagree). Ids with no CIK (a resolve()-era row) or no sibling map to
    nothing and are stored as-is."""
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
    """The canonical-primary HEALTH CHECK: per tenant, how many multi-row CIKs the master carries vs how many
    rows are flagged ``is_primary`` — ``[{tenant_id, multi_row_ciks, flagged_rows}]``, one entry per tenant
    that HAS multi-row CIKs (a single-instrument-only master needs no flags and reports nothing).

    ``flagged_rows == 0`` with ``multi_row_ciks > 0`` is the SILENT DEGRADED STATE this guard exists for:
    ``ids_for_ciks`` / ``canonicalize_ids`` order ``is_primary DESC NULLS LAST, recorded_at DESC, id``, so an
    entirely-unflagged master resolves every multi-sibling CIK to an ARBITRARY row — a warrant, a preferred
    line, the OTC foreign ordinary (the live finding: 10,366 rows / 0 flags / 1,449 multi-row CIKs → ASML
    bound to ASMLF, Blaize to its BZAIW warrant). The state is invisible to every read (nothing errors), so
    the daily cron surfaces it LOUDLY instead; the fix is one command — ``python -m pipeline.populate_master
    --live --apply`` (a re-run stamps the flags; the refresh updates on the is_primary diff). Cross-tenant
    deliberately: the guard must not miss a tenant the caller didn't think to name."""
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
    """Discovery net over the per-tenant master: the securities whose ticker or name contains ``query``
    (case-insensitive), latest row per ticker, for the operator to PICK from when authoring a basket.
    ``include_former`` also matches a row by a FORMER ticker (``security_ticker_history``, written when the
    company-list refresh renamed it in place) — the Workbench company search sets it, so typing "SVAC" finds
    the company SEC now lists as GFUZ.

    ``ranked`` orders by how well the query matches, BEFORE the ``limit`` cuts: 0 the exact ticker (or an exact
    former ticker), 1 a ticker that starts with it, 2 a company-name word that starts with it, 3 any other
    substring; alphabetical by ticker within a rank. The default (False) keeps the plain alphabetical order.
    A capped net never decides an exact match: the chain drafter reads that from ``exact_name_matches``.

    INVARIANT #11 by construction — "fuzzy is a discovery net, never a decider": every row returned is an
    EXACT master member; the operator picks the exact ``security_id``. **Read-only** — it never ingests
    (cf. ``resolve``'s ``allow_live`` live path) and never conjures an unknown ticker into existence. A
    blank query matches all (capped at ``limit``); no match returns ``[]``. Tenant-scoped like every
    master read.
    """
    # the query is a LITERAL substring: ``%``, ``_`` and the escape character itself are escaped, so a typed
    # ``%`` or ``_`` matches only itself (never every row) (security hardening PR 3)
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
    """Every master row whose CURRENT name equals ``name`` exactly (case- and edge-whitespace-insensitive), latest
    row per ticker, alphabetical by ticker. The chain drafter's exact-name signal: it decides a placement only when
    exactly one row comes back, so it must see every exact row in the master, never a capped slice of a substring
    net (a cut could hide a second exact row or the only one; S30, INVARIANT #11 and #9).

    Uncapped on purpose: an exact name is shared only by a company's own classes and warrants, a handful. A former
    name of a ticker (an older row) does not match. A blank ``name`` returns ``[]``: no name, no exact signal.
    Read-only and tenant-scoped like every master read.
    """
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
