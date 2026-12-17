"""The public clock: "when could anyone have known this?", defined once per table (``PUBLIC_TIME``).

History is judged on the public clock (invariant #1): a fact version counts from when it became
public (its filing acceptance, its settled session; a correction from its own publication), never
from ``recorded_at``. The history read (``db.bitemporal``) and the backtest's public mirror
(``replay.export``) build their SQL here, so the two cannot drift. The live read stays on the record
clock, where the two clocks coincide."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any, Literal

from psycopg import sql

from db.set_aside import exclusion_sql, has_set_aside
from domain.market_time import EDGAR_CLOSE, EDGAR_OPEN, market_tz
from domain.settings import get_settings
from domain.splits import LIVE_STATUSES
from domain.splits import STORE_THROUGH_COL as _STORE_THROUGH

# Which axis a history read is judged on. ``record`` = the LIVE read (``recorded_at <= known_at``, today's
# behavior byte-for-byte); ``public`` = a history view (the public instant below ``<= known_at``).
Clock = Literal["record", "public"]

PublicKind = Literal["date", "instant", "settle", "recorded", "filing", "dated", "published"]


@dataclass(frozen=True)
class PublicTime:
    """How one table's versions get their public instant (see the module table)."""

    kind: PublicKind
    # the source column: a DATE (date / settle kinds), a timestamptz (instant / filing / dated / published),
    # ``recorded_at`` (recorded)
    column: str
    # the DATE column a filing / dated instant falls back to when no acceptance is stored — ``None``
    # for every other kind
    fallback: str | None = None
    # the market time of the fallback date it counts from: EDGAR's open (``_start_of_day``) unless the
    # table names its close
    fallback_at: time = EDGAR_OPEN


PUBLIC_TIME: dict[str, PublicTime] = {
    "fact_price_eod": PublicTime("settle", "d"),
    "fact_insider_txn": PublicTime("instant", "accepted"),
    "fact_corporate_event": PublicTime("filing", "accepted", "filed"),
    "fact_activist_stake": PublicTime("filing", "accepted", "filed"),
    # the SEC acceptance, else EDGAR's close on the filing date (the latest it can have been accepted)
    "fact_filing_index": PublicTime("filing", "accepted", "filed", EDGAR_CLOSE),
    "fact_fundamentals": PublicTime("dated", "accepted", "valid_from"),
    "fact_catalyst": PublicTime("date", "valid_from"),
    "fact_dilution": PublicTime("date", "valid_from"),
    "fact_theme_conviction": PublicTime("date", "valid_from"),
    "fact_revenue_mix": PublicTime("recorded", "recorded_at"),
    "fact_shares_outstanding": PublicTime("published", "filing_accepted"),
    "fact_cash_burn": PublicTime("recorded", "recorded_at"),
    "fact_fund_shares": PublicTime("recorded", "recorded_at"),
    "fact_term_mentions": PublicTime("date", "valid_from"),
    "fact_thesis_catalyst": PublicTime("dated", "entered_at", "valid_from"),
}

# The fact tables keyed by THESIS, not co-located on a security (the theme conviction is basket-level; the
# term-mentions count is a card's own term set, 0071; a counting catalyst entry is the card's own, V2 W6a).
# Every other fact table is security-scoped.
THESIS_SCOPED_FACT_TABLES: frozenset[str] = frozenset(
    {"fact_theme_conviction", "fact_term_mentions", "fact_thesis_catalyst"}
)

# The SCOPE each fact is partitioned within — a table's identity is unique only WITHIN one scope
# (``fact_insider_txn``'s is shared across securities — the 0037 lesson). Keyed on the registry, which a test
# pins equal to ``db.bitemporal._FACT_IDENTITY`` (every fact table has a public clock).
SCOPE_COL: dict[str, str] = {
    t: "thesis_id" if t in THESIS_SCOPED_FACT_TABLES else "security_id" for t in PUBLIC_TIME
}

# The extra column every public read adds (the version's public instant) — stripped before a row is returned.
PUBLIC_COL = "_public"
# On a public-clock row ``recorded_at`` carries the PUBLIC instant; the honest ingest instant rides here.
INGESTED_COL = "ingested_at"


def partition_cols(table: str) -> list[str]:
    """``tenant_id, <scope>, <identity minus scope>``: one logical fact, scoped, exactly as the
    as-of reads partition it. ``tenant_id`` leads so a version's public instant is computed within
    its own tenant."""
    from db.bitemporal import _FACT_IDENTITY  # local: db.bitemporal imports this module

    ident = _FACT_IDENTITY[table]
    scope = SCOPE_COL[table]
    return ["tenant_id", scope] + [c for c in ident if c != scope]


def public_params(known_by: datetime | None = None) -> dict[str, Any]:
    """The bound parameters every public-clock query needs: the market zone a DATE is anchored in (a trading
    day is a domain fact — ``domain.market_time``) and the price settle time — plus the FREEZE CEILING when a
    caller freezes the store at a cut (``known_by``; see ``CEILING_PARAM``)."""
    params: dict[str, Any] = {
        "pc_tz": market_tz().key,
        "pc_settle": get_settings().price_settle_time,
    }
    if known_by is not None:
        params[CEILING_PARAM] = known_by
    return params


# --- the FREEZE CEILING (the Scoreboard editions' cut, ``editions/``) -------------------------------------
#
# NOT a history gate, and no history view passes it: on the public clock no version is hidden for having been
# ingested late. The ceiling answers a different question — "the store AS IT STOOD at a cut" — so an edition
# computed from a mirror cut at ``known_by`` can be recomputed later on exactly the rows it saw (the store is
# append-only): every row recorded AFTER the cut is absent, and everything the public instant reads ACROSS
# versions (a Form 4's NULL-filled acceptance, a bar's first version, the price tape's edge and the split list
# that decides a bar's scale, a 4/A's acceptance) is read from the rows held at the cut — exactly what this
# SQL would have computed had it run then. Every builder takes ``ceiling=False`` by default and is then
# byte-identical to the SQL it was before the ceiling existed; ``ceiling=True`` binds ``%(pc_known_by)s``.
CEILING_PARAM = "pc_known_by"


def _ceil(col: sql.Composable, ceiling: bool) -> sql.Composable:
    """`` AND {col} <= %(pc_known_by)s`` when ``ceiling``, else nothing."""
    if not ceiling:
        return sql.SQL("")
    return sql.SQL(" AND {} <= {}").format(col, sql.Placeholder(CEILING_PARAM))


def _start_of_day(col: sql.Composable, at: time = EDGAR_OPEN) -> sql.Composable:
    """A DATE column as the instant ``at`` (default EDGAR's open, 06:00) of that date in market
    time. Every date-only public instant goes through here. Not 00:00: a night runs to 06:00 on the
    next weekday, so a 00:00 anchor would count a date-only fact a night early wherever no
    valid-time gate exists (the split list, a 4/A with no acceptance)."""
    return sql.SQL("(({}::date + {}::time) AT TIME ZONE %(pc_tz)s)").format(
        col, sql.Literal(at.isoformat())
    )


# The values that make two versions of a ``published`` fact ONE statement: a publication stored on
# any of them is the publication of all of them. Each entry is one value, read as the COALESCE of
# its columns in order, and compared NULL-safe (``IS NOT DISTINCT FROM``: a domestic count carries
# no ADS columns, and its restatement must still match it). A share count's statement is its count
# on its date AT ITS ADS RATIO (as ``domain.ads.ratio_of`` reads it), its status, its stated change
# date, the day the ratio was read and the share basis: every ADS column the cap reads
# (``domain.ads.SHARE_KEYS``; a test pins the cover). Without them a version that changed only one
# of these would borrow another filing's acceptance and count before its own filing existed, or move
# an older version's history. ``filing_accepted`` is the publication itself, never part of the key.
_SAME_STATEMENT: dict[str, tuple[tuple[str, ...], ...]] = {
    "fact_shares_outstanding": (
        ("shares",),
        ("valid_from",),
        ("ads_shares_per_ads", "ads_ratio"),
        ("ads_ratio_status",),
        ("ads_ratio_changes_on",),
        ("ads_ratio_read_on",),
        ("count_basis_date",),
    ),
}


def _published_sql(table: str, alias: str, ceiling: bool) -> sql.Composable:
    """A ``published`` version's public instant over ``{table} AS {alias}``: the running max, over
    the fact's versions recorded up to and including this one, of each version's own instant (the
    filing acceptance stored on any version making the same statement, ``_SAME_STATEMENT``, else its
    ``recorded_at``). ``ceiling`` bounds the statement lookup to the rows held at the cut."""
    tbl = sql.Identifier(table)
    part = partition_cols(table)

    def same(a: str, b: str, cols: Sequence[str]) -> sql.Composable:
        return sql.SQL(" AND ").join(
            sql.SQL("{} = {}").format(sql.Identifier(a, c), sql.Identifier(b, c)) for c in cols
        )

    def value(alias_: str, cols: Sequence[str]) -> sql.Composable:
        ids = [sql.Identifier(alias_, c) for c in cols]
        return ids[0] if len(ids) == 1 else sql.SQL("COALESCE({})").format(sql.SQL(", ").join(ids))

    same_statement = sql.SQL(" AND ").join(
        sql.SQL("{} IS NOT DISTINCT FROM {}").format(value("w", cols), value("u", cols))
        for cols in _SAME_STATEMENT[table]
    )

    col_w = sql.Identifier("w", PUBLIC_TIME[table].column)
    statement = sql.SQL(
        "(SELECT {col_w} FROM {tbl} w WHERE {same_fact} AND {same_count} AND {col_w} IS NOT NULL{ceil} "
        "ORDER BY w.recorded_at DESC, w.id DESC LIMIT 1)"
    ).format(
        col_w=col_w,
        tbl=tbl,
        same_fact=same("w", "u", part),
        same_count=same_statement,
        ceil=_ceil(sql.Identifier("w", "recorded_at"), ceiling),
    )
    return sql.SQL(
        "(SELECT max(COALESCE({statement}, u.recorded_at)) FROM {tbl} u WHERE {same_fact} "
        "AND (u.recorded_at, u.id) <= ({rec}, {id}))"
    ).format(
        statement=statement,
        tbl=tbl,
        same_fact=same("u", alias, part),
        rec=sql.Identifier(alias, "recorded_at"),
        id=sql.Identifier(alias, "id"),
    )


def public_time_sql(
    table: str, *, alias: str = "t", serve: bool = True, ceiling: bool = False
) -> sql.Composable:
    """The SQL expression for one version's public instant over ``{table} AS {alias}``, inside a
    query that defines the window ``pc``. ``serve=True`` is the history view's (an ``instant`` fact
    with no acceptance counts from the first time we held it); ``serve=False`` the backtest
    export's, which leaves it NULL so the export can exclude and count the row."""
    spec = PUBLIC_TIME[table]
    col = sql.Identifier(alias, spec.column)
    rec = sql.Identifier(alias, "recorded_at")
    if spec.kind == "date":
        return _start_of_day(col)
    if spec.kind == "recorded":
        return rec
    if spec.kind == "dated":
        # the version's own acceptance, else its public date at the table's fallback time
        return sql.SQL("COALESCE({}, {})").format(
            col,
            _start_of_day(sql.Identifier(alias, spec.fallback or "valid_from"), spec.fallback_at),
        )
    if spec.kind == "filing":
        # the FACT's acceptance on every version (the newest stored statement: one filing, one
        # publication; a re-dated version moves the older ones with it), else its filing day at
        # the table's fallback time
        newest = sql.SQL(
            "first_value({col}) OVER (pc ORDER BY ({col} IS NULL), {rec} DESC, {id} DESC)"
        ).format(col=col, rec=rec, id=sql.Identifier(alias, "id"))
        return sql.SQL("COALESCE({}, {})").format(
            newest, _start_of_day(sql.Identifier(alias, spec.fallback or "filed"), spec.fallback_at)
        )
    if spec.kind == "published":
        return _published_sql(table, alias, ceiling)
    if spec.kind == "settle":
        settle = sql.SQL("(({} + %(pc_settle)s::time) AT TIME ZONE %(pc_tz)s)").format(col)
        return sql.SQL(
            "CASE WHEN row_number() OVER (pc ORDER BY {rec}, {id}) = 1 THEN {settle} "
            "ELSE GREATEST({settle}, {rec}) END"
        ).format(rec=rec, id=sql.Identifier(alias, "id"), settle=settle)
    # instant: the FACT's acceptance, on every version — our NEWEST stored statement of it. Every version of one
    # fact is one filing, so one publication: a re-parse shares it, and a re-dated version (a mis-captured time
    # corrected, ``pipeline.backfill_accepted --drift``) moves the older versions with it — so an early capture
    # stops being visible early, and with every version visible the public pick is still the record pick.
    newest = sql.SQL(
        "first_value({col}) OVER (pc ORDER BY ({col} IS NULL), {rec} DESC, {id} DESC)"
    ).format(col=col, rec=rec, id=sql.Identifier(alias, "id"))
    if not serve:
        return newest
    return sql.SQL("COALESCE({newest}, min({rec}) OVER pc)").format(newest=newest, rec=rec)


def needs_window(table: str) -> bool:
    """Does this table's public instant read across the fact's versions (the ``pc`` window)?"""
    return PUBLIC_TIME[table].kind in ("settle", "instant", "filing")


# --- the split list -------------------------------------------------------------------------------

# the statuses a reader applies (``domain.splits.is_applicable``): a split the operator has not settled
# (needs_review) or has set aside (rejected / revoked) re-scales nothing
LIVE_SPLIT_STATUSES = LIVE_STATUSES
# the column every public-clock price row carries: the market date of the bar's newest stored version — the
# scale its stored value is on (the module note); the view converts from it (``domain.splits.on_view_scale``)
STORE_THROUGH_COL = _STORE_THROUGH


def split_public_sql(alias: str = "s") -> sql.Composable:
    """The PUBLIC instant of a ``security_split`` version over ``security_split AS {alias}`` inside a window
    ``ps`` partitioned by the logical split (``split_versions_sql`` defines it): 06:00 market time (the first
    instant of that day's night, ``_start_of_day``) of the earliest ``valid_from`` / ``effective_date`` any
    version of the split carries (the module note).
    """
    return _start_of_day(
        sql.SQL("min(LEAST({vf}, {eff})) OVER ps").format(
            vf=sql.Identifier(alias, "valid_from"), eff=sql.Identifier(alias, "effective_date")
        )
    )


def split_versions_sql(*, where: sql.Composable, ceiling: bool = False) -> sql.Composable:
    """``SELECT s.*, <public instant> AS _public FROM security_split s WHERE {where}``: the newest
    version of every logical split ``where`` admits, with the split's public instant. ``where`` must
    admit a split's versions together. The one builder the history read and the backtest's public
    mirror both run. ``ceiling`` = the list as it stood at a cut."""
    return sql.SQL(
        "SELECT DISTINCT ON (s.tenant_id, s.security_id, s.key_date) s.*, {pub} AS {col} "
        "FROM security_split s WHERE {where}{ceil} "
        "WINDOW ps AS (PARTITION BY s.tenant_id, s.security_id, s.key_date) "
        "ORDER BY s.tenant_id, s.security_id, s.key_date, s.recorded_at DESC, s.id DESC"
    ).format(
        pub=split_public_sql("s"),
        col=sql.Identifier(PUBLIC_COL),
        where=where,
        ceil=_ceil(sql.Identifier("s", "recorded_at"), ceiling),
    )


def live_splits_sql(*, ceiling: bool = False) -> sql.Composable:
    """The split list's CURRENT reading: the newest version of each logical split, live statuses only —
    ``(tenant_id, security_id, effective_date)``. What decides which price bars a listed split re-scales.
    ``ceiling`` = the reading at a cut (the freeze ceiling above).
    """
    return sql.SQL(
        "SELECT tenant_id, security_id, effective_date FROM ("
        "SELECT DISTINCT ON (tenant_id, security_id, key_date) tenant_id, security_id, effective_date, "
        "status FROM security_split{ceil} "
        "ORDER BY tenant_id, security_id, key_date, recorded_at DESC, id DESC"
        ") z WHERE status IN ({live})"
    ).format(
        live=sql.SQL(", ").join(sql.Literal(s) for s in LIVE_SPLIT_STATUSES),
        ceil=(
            sql.SQL(" WHERE recorded_at <= {}").format(sql.Placeholder(CEILING_PARAM))
            if ceiling
            else sql.SQL("")
        ),
    )


def _price_versions_sql(
    *, where: sql.Composable, extra: sql.Composable | None, ceiling: bool = False
) -> sql.Composable:
    """``public_versions_sql`` for ``fact_price_eod``: the table's rule, except a bar dated before a
    live listed split on or before the security's tape edge (its latest stored bar) has every
    version public at the session settle; every row carries ``split_store_through`` = that edge.
    ``ceiling`` reads the scan, the edge and the split list as they stood at the cut."""
    settle = sql.SQL("((t.d + %(pc_settle)s::time) AT TIME ZONE %(pc_tz)s)")
    window = sql.SQL(", ").join(sql.Identifier("t", c) for c in partition_cols("fact_price_eod"))
    return sql.SQL(
        "WITH _ps AS ("
        " SELECT DISTINCT tenant_id AS ps_tenant, security_id AS ps_security FROM fact_price_eod"
        " WHERE {where}{ceil_ps}"
        "), _pe AS ("
        " SELECT ps_tenant, ps_security, (SELECT max(e.d) FROM fact_price_eod e"
        " WHERE e.tenant_id = ps_tenant AND e.security_id = ps_security{ceil_e}) AS ps_edge FROM _ps"
        "), _pl AS ("
        " SELECT pe.ps_tenant AS pl_tenant, pe.ps_security AS pl_security, pe.ps_edge AS pl_edge,"
        " max(ls.effective_date) AS pl_last"
        " FROM _pe pe LEFT JOIN ({live}) ls ON ls.tenant_id = pe.ps_tenant"
        " AND ls.security_id = pe.ps_security AND ls.effective_date <= pe.ps_edge"
        " GROUP BY pe.ps_tenant, pe.ps_security, pe.ps_edge"
        ") "
        "SELECT t.*, CASE WHEN t.d < pl.pl_last THEN {settle} ELSE {rule} END AS {pub}, "
        "pl.pl_edge AS {through}{extra} "
        "FROM fact_price_eod t "
        "JOIN _pl pl ON pl.pl_tenant = t.tenant_id AND pl.pl_security = t.security_id "
        "WHERE {where}{ceil_t} WINDOW pc AS (PARTITION BY {window})"
    ).format(
        where=where,
        ceil_ps=_ceil(sql.Identifier("recorded_at"), ceiling),
        ceil_e=_ceil(sql.Identifier("e", "recorded_at"), ceiling),
        ceil_t=_ceil(sql.Identifier("t", "recorded_at"), ceiling),
        live=live_splits_sql(ceiling=ceiling),
        settle=settle,
        rule=public_time_sql("fact_price_eod"),
        pub=sql.Identifier(PUBLIC_COL),
        through=sql.Identifier(STORE_THROUGH_COL),
        extra=sql.SQL(", ") + extra if extra is not None else sql.SQL(""),
        window=window,
    )


def public_versions_sql(
    table: str,
    *,
    where: sql.Composable,
    serve: bool = True,
    extra: sql.Composable | None = None,
    ceiling: bool = False,
) -> sql.Composable:
    """``SELECT t.*, <public instant> AS _public [, extra] FROM {table} t WHERE {where}``: every
    version of every fact ``where`` admits, with its public instant; the one builder the history
    read and the backtest export both run. ``where`` must admit a fact's versions together and is
    never a ``recorded_at`` filter. A set-aside version (``db.set_aside``) is left out here."""
    if table == "fact_price_eod":
        return _price_versions_sql(where=where, extra=extra, ceiling=ceiling)
    if has_set_aside(table):
        at = sql.Placeholder(CEILING_PARAM) if ceiling else None
        where = sql.SQL("({}){}").format(where, exclusion_sql(table, alias="t", at=at))
    expr = public_time_sql(table, serve=serve, ceiling=ceiling)
    window = (
        sql.SQL(" WINDOW pc AS (PARTITION BY {})").format(
            sql.SQL(", ").join(sql.Identifier("t", c) for c in partition_cols(table))
        )
        if needs_window(table) or extra is not None
        else sql.SQL("")
    )
    return sql.SQL(
        "SELECT t.*, {expr} AS {pub}{extra} FROM {table} t WHERE {where}{ceil}{window}"
    ).format(
        expr=expr,
        pub=sql.Identifier(PUBLIC_COL),
        extra=sql.SQL(", ") + extra if extra is not None else sql.SQL(""),
        table=sql.Identifier(table),
        where=where,
        ceil=_ceil(sql.Identifier("t", "recorded_at"), ceiling),
        window=window,
    )


def to_public_row(row: dict[str, Any]) -> dict[str, Any]:
    """A fetched public-read row -> the returned shape: ``recorded_at`` := its public instant (the axis the
    read was judged on — the backtest mirror's rewrite), the honest ingest instant kept beside it as
    ``ingested_at`` (bookkeeping: "were we late?" — the drawer's "ingested" line), the helper column dropped.
    Mutates + returns."""
    row[INGESTED_COL] = row["recorded_at"]
    row["recorded_at"] = row.pop(PUBLIC_COL)
    return row


# --- the Form 4/A tables (db.insider_resolution; replay.export's public aux) ----------------------------

SYSTEM_BASIS_PREFIX = "system:"  # ``domain.insider_amendments.is_system_basis``'s prefix


def _amendment_public(alias: str) -> sql.Composable:
    """The public instant of the 4/A record ``alias`` — its SEC acceptance, else its EDGAR filing day at 06:00
    market time (``_start_of_day``: the first instant of that day's night, so a 4/A with no acceptance stored
    never counts on the night before its filing day), else (neither known) when we first held it."""
    return sql.SQL("COALESCE({acc}, {filed}, {rec})").format(
        acc=sql.Identifier(alias, "accepted"),
        filed=_start_of_day(sql.Identifier(alias, "filed")),
        rec=sql.Identifier(alias, "recorded_at"),
    )


def _amendment_public_of(alias: str, ceiling: bool = False) -> sql.Composable:
    """The public instant of the amendment a link / decision row ``alias`` names — the earliest across the
    stored versions of its 4/A record (they share the acceptance), NULL when no record is stored.
    ``ceiling`` = the versions stored by the cut (the freeze ceiling)."""
    return sql.SQL(
        "(SELECT min({pub}) FROM insider_amendment a "
        "WHERE a.tenant_id = {al}.tenant_id AND a.security_id = {al}.security_id "
        "AND a.accession = {al}.amendment_accession{ceil})"
    ).format(
        pub=_amendment_public("a"),
        al=sql.Identifier(alias),
        ceil=_ceil(sql.Identifier("a", "recorded_at"), ceiling),
    )


# --- a HELD row's acceptance (rule 2026-11-held-row-reads-its-filings-acceptance) --------------------------
#
# A hold copies its filing's acceptance when it is written and is never updated (0082's ``no_update``). A hold
# written while its filing's stored rows carried no acceptance stays NULL even after ``backfill_accepted``
# appends the acceptance to those rows. So a Form 4 hold with no acceptance of its own READS its filing's: the
# ``accepted`` on the newest version (``recorded_at DESC, id DESC``) among the ``fact_insider_txn`` rows of the
# SAME tenant, security and accession that carry one — the fact rule above ("the newest version that carries
# one; all versions are one filing, so one publication"). Precedence: the hold's own ``accepted``, else that,
# else NULL. Never another security's rows, never a filing date, never "now". A Form 4/A hold keeps its own:
# an amendment's rows are not in ``fact_insider_txn`` (they live in ``insider_amendment``).

# Every column of ``insider_txn_hold`` (0082), in table order; ``hold_select_sql`` swaps ``accepted`` for the
# resolved value so every reader of a hold row sees the one rule.
HOLD_COLUMNS: tuple[str, ...] = (
    "id",
    "tenant_id",
    "security_id",
    "accession",
    "txn_seq",
    "form",
    "reason",
    "row",
    "period_of_report_as_filed",
    "signature_date_as_filed",
    "filed",
    "accepted",
    "recorded_at",
)


def hold_accepted_sql(alias: str = "h", *, ceiling: bool = False) -> sql.Composable:
    """The RESOLVED acceptance of the hold row ``alias`` (``insider_txn_hold AS {alias}``): its own
    ``accepted``, else (a Form 4 hold only) the newest stored acceptance among its filing's
    ``fact_insider_txn`` rows of the same tenant and security, else NULL. ``ceiling`` = the fact rows stored
    by the cut (the freeze ceiling)."""
    al = sql.Identifier(alias)
    filing = sql.SQL(
        "(SELECT f.accepted FROM fact_insider_txn f "
        "WHERE f.tenant_id = {al}.tenant_id AND f.security_id = {al}.security_id "
        "AND f.accession = {al}.accession AND f.accepted IS NOT NULL{ceil} "
        "ORDER BY f.recorded_at DESC, f.id DESC LIMIT 1)"
    ).format(al=al, ceil=_ceil(sql.Identifier("f", "recorded_at"), ceiling))
    return sql.SQL("COALESCE({own}, CASE WHEN {form} = '4' THEN {filing} END)").format(
        own=sql.Identifier(alias, "accepted"),
        form=sql.Identifier(alias, "form"),
        filing=filing,
    )


def hold_select_sql(alias: str = "h", *, ceiling: bool = False) -> sql.Composable:
    """Every ``insider_txn_hold`` column of ``alias``, ``accepted`` RESOLVED (``hold_accepted_sql``) — the
    select list every reader of a hold row uses (the insider read, the steward's queue and its decision verbs,
    the amendment linker's view, the backtest mirror)."""
    return sql.SQL(", ").join(
        (
            sql.SQL("{} AS {}").format(
                hold_accepted_sql(alias, ceiling=ceiling), sql.Identifier("accepted")
            )
            if c == "accepted"
            else sql.Identifier(alias, c)
        )
        for c in HOLD_COLUMNS
    )


def aux_public_sql(table: str, alias: str = "x", *, ceiling: bool = False) -> sql.Composable:
    """The public instant of one row of a Form 4/A table (``insider_amendment`` / ``_link`` / ``_decision``)
    over ``{table} AS {alias}``. Never NULL: each falls back to the row's own ``recorded_at``. ``ceiling``
    reads the OTHER rows it consults (the 4/A record, the link) as stored by the cut (the freeze ceiling).
    """
    al = sql.Identifier(alias)
    rec = sql.Identifier(alias, "recorded_at")
    if table == "insider_amendment":
        return _amendment_public(alias)
    if table == "insider_amendment_link":
        # the link's ``accepted`` IS the amendment's acceptance (stored for display)
        return sql.SQL("COALESCE({acc}, {amend}, {rec})").format(
            acc=sql.Identifier(alias, "accepted"),
            amend=_amendment_public_of(alias, ceiling),
            rec=rec,
        )
    if table == "insider_amendment_decision":
        link_acc = sql.SQL(
            "(SELECT min(l.accepted) FROM insider_amendment_link l "
            "WHERE l.tenant_id = {al}.tenant_id AND l.security_id = {al}.security_id "
            "AND l.amendment_accession = {al}.amendment_accession{ceil})"
        ).format(al=al, ceil=_ceil(sql.Identifier("l", "recorded_at"), ceiling))
        return sql.SQL(
            "CASE WHEN starts_with({basis}, {system}) THEN COALESCE({amend}, {link_acc}, {rec}) "
            "ELSE {rec} END"
        ).format(
            basis=sql.Identifier(alias, "basis"),
            system=sql.Literal(SYSTEM_BASIS_PREFIX),
            amend=_amendment_public_of(alias, ceiling),
            link_acc=link_acc,
            rec=rec,
        )
    if table == "insider_txn_hold":
        # a held row is public from its filing's SEC acceptance (``hold_accepted_sql``: its own, else the one
        # its filing's stored rows carry), else from when we held it (rules
        # 2026-11-insider-rows-dated-after-filing + 2026-11-held-row-reads-its-filings-acceptance)
        return sql.SQL("COALESCE({acc}, {rec})").format(
            acc=hold_accepted_sql(alias, ceiling=ceiling), rec=rec
        )
    if table == "insider_txn_hold_decision":
        return rec  # a steward's decision counts from when it was made (the operator-decision rule)
    raise ValueError(f"no public clock for aux table {table!r}")
