"""THE PUBLIC CLOCK — "when could ANYONE have known this?" — defined ONCE, per table.

**The rule (operator decision 2026-10-21; ``docs/INVARIANTS.md`` §1).** History is
judged on the PUBLIC clock: a fact version counts only from when it became public — its filing / acceptance
time, its settled session; a correction from its OWN publication. ``recorded_at`` (when THIS system ingested a
row) stays honest bookkeeping — stamped now, never backdated — but it is not the history gate: gating a past
view on it only replays our own outages and the order companies were onboarded (MEASURED by the backtest
builder: 61 nights 2026-07-13..09-11 read differently on the record clock than on a filing-date view).

**Who reads this module.** Every history view and the backtest's public mirror, so the two can never drift:

- the SERVE path for a PAST asof (``/theses/{id}/call``, ``/display-signals``, ``/workbench/.../scored``), the
  Scoreboard drawer's dated overlays, ``pipeline.backfill`` (a missed night) and ``pipeline.run`` for a past
  asof — through ``db.bitemporal`` (``clock="public"``) and ``db.insider_resolution``;
- ``replay.export.export_snapshot(clock="public")`` — the SAME SQL, materialized once into the Parquet mirror.

The LIVE read (``asof`` = today: the nightly call-of-record, the live Board) stays on the record clock with
``known_at = now``: there the two clocks coincide (everything public by now and held by now is the same set),
and the live path is byte-identical to what it was.

**The table** (``PUBLIC_TIME`` below). Each version of a fact gets a PUBLIC INSTANT:

============================  =========  ==================================================================
table                          kind       a version's public instant
============================  =========  ==================================================================
fact_price_eod                 settle     the FIRST version: the bar's session settle (``d`` at
                                          ``Settings.price_settle_time``, market tz — when a close is final).
                                          A RE-version (a vendor correction, a refetch): its own
                                          ``recorded_at`` (never before the settle) — it carries no
                                          publication time of its own, so we cannot know it earlier.
                                          EXCEPT a bar a LISTED SPLIT re-scales (split plan S2, below):
                                          every version at the session settle, the newest read.
fact_insider_txn               instant    SEC ACCEPTANCE (``accepted``) — the FACT's, on every version: the
                                          newest version that carries one (all versions are one filing, so
                                          one publication: a re-parse shares it, and a version re-dating a
                                          mis-captured time moves the older ones with it — the
                                          ``backfill_accepted --drift`` repair, 2026-10-24). A fact with no
                                          acceptance on ANY version: the serve
                                          path counts it from the FIRST time we held it (``min(recorded_at)``
                                          — an upper bound: a filing we held was public by then, so it is
                                          never early, and never dropped — #9); the backtest export keeps its
                                          rule of excluding + COUNTING it.
fact_corporate_event           filing     F7 (2026-11): SEC ACCEPTANCE (``accepted``) — the FACT's, on every
fact_activist_stake                       version: the newest version carrying a trusted one (all versions are
                                          one filing; ``pipeline.repair_filing_dates`` re-dates a stored one);
                                          none on any version: 06:00 market time of the ``filed`` date (the
                                          8-K's / 13D/G's filing date; 00:00 before F6's night end).
                                          ``valid_from`` is the acceptance's night (``edgar_night`` — its
                                          market-time date), so an 8-K accepted after 17:30 ET
                                          (filing date: the next business day) counts that evening's night
fact_filing_index              date       ``filed`` (the EDGAR index row's filing date; display only, 0070)
fact_fundamentals              dated      F7: the version's own SEC ACCEPTANCE (``accepted`` — a revenue row
                                          the ingest or the repair dated by it), else 06:00 market time of
                                          its ``valid_from`` (= the 10-Q/10-K ``filed`` date). Each
                                          version is its own filing (a restatement counts from its OWN
                                          publication), so the instant is per version, not per fact
fact_catalyst / fact_dilution  date       ``valid_from`` — the announcement date by construction (the
/ fact_theme_conviction                   backtest's existing operator decision; the ratification itself is
                                          later — the named hindsight caveat on the decision axis). The
                                          WRITER owns that construction: a DOE award catalyst's
                                          ``valid_from`` is the date the award was RECORDED (USAspending
                                          ``date_signed``, its first action date — ``ingest.doe.feed``,
                                          rule log ``2026-11-catalysts-dated-by-record-date``): late by
                                          design (it can be LATER than the announcement, which that
                                          source does not carry), and not proven against a date a few
                                          days too early (a record can appear after its action date);
                                          its work-period start only when the award carries no record
                                          date
fact_shares_outstanding        published  F9 (2026-11): the ACCEPTANCE of a filing that states the version's
                                          count on its date — its companyfacts cover row, or (S13) the cited
                                          filing's own inline cover (``ingest.shares.shares_publication``;
                                          ``filing_accepted`` —
                                          on any version of the fact stating that same count and date with
                                          the same ADS ratio, status and change date (S25), ratio read
                                          day and share basis (0229): one publication), else the version's ``recorded_at`` (an operator-typed
                                          count counts from its ratification); then the RUNNING MAX over the
                                          fact's versions in record order, so a version never counts before
                                          the one it replaced (monotone — below). The named hindsight caveat:
                                          a count the operator ratified later counts from its filing
fact_revenue_mix /             recorded   ``recorded_at`` — operator-RATIFIED Workbench facts whose
fact_cash_burn                            ``valid_from`` is the filing PERIOD (``event_date``), earlier than
                                          the filing was public, and whose row carries no filing date: the
                                          ratification instant is the only never-early bound (an operator
                                          decision counts from when the operator made it)
fact_fund_shares               recorded   ``recorded_at`` — a scraped issuer page states an as-of ``d`` but no
                                          publication time; we cannot know it earlier than we read it
fact_term_mentions             date       ``valid_from`` (= the counted month's LAST day; THESIS-scoped,
                                          display only, 0071)
fact_thesis_catalyst           dated      an operator version: the instant it was SAVED (``entered_at``, the
                                          database's ``now()``, equal to its ``recorded_at``; R5, V2 W6a,
                                          0212); the one converted theme row, which carries none: 06:00 of
                                          its stated date (N4). THESIS-scoped. Never the typed calendar date
============================  =========  ==================================================================

THE SPLIT LIST (``security_split``, split plan S2 — not a fact table; ``split_versions_sql``): every version
of one logical split counts from the split's OWN publication — 06:00 market time (the first instant of that
day's night) of the earliest
``valid_from`` (its first SEC filing, else its first session: S1 dates it so) or ``effective_date`` any of its
versions carries — never from when we added the row. A view reads the NEWEST version (today's reading: the
backfill's and the operator's confirm / revoke are readings of one public corporate act, so they count from
it). This deliberately differs from the 4/A rule below (an operator decision from when it was made): a split
gated on the day the operator confirmed it would leave every view between the split and the confirm reading
the repaired bars on one scale and the list on another — the mixed-scale history S2 exists to remove.

THE PRICE TAPE'S SCALE (S2). A vendor re-version of a bar BEFORE a listed split is overwhelmingly the split
itself, not market information (MEASURED on the dev copy of prod 2026-10-22: of 29,057 bars before an in-force
split, 22,654 were first stored AFTER it — an onboarding pull, already split-adjusted — so their FIRST version,
public at the settle, carried a split that had not happened yet, and a view before the split read it). So for
a bar ``d`` before a live listed split (``live_splits_sql``: confirmed / announced, the newest version of each)
whose first session is on or before the security's TAPE EDGE (its latest stored bar), every version is public
at the session settle and the newest is read. Every price row carries ``split_store_through`` = that edge —
the scale the stored values are on: the store keeps the whole tape on the list's scale as of its edge (the S2
price leg rescales the history in the same leg that stores a split's first post-split bar; the repair tool
restores it; the ``splits_applied`` audit names a split it does not hold — a per-security invariant the
system checks nightly, chosen over "a version carries the splits in force when it was written", which a
vendor that adjusts a night EARLY breaks invisibly: MEASURED, BTOC's 2024-10-15/16 bars re-based at 22:49 ET
the evening before its 2026-10-15 split). The VIEW then puts each bar on ITS scale
(``domain.splits.on_view_scale``, shared by both engines): x the splits in force by the view's day, / the
splits the store carries — so a view before a split reads the pre-split scale, a view after it one consistent
scale, and nothing a view reads carries a split that was not in force by its day. What this gives up, NAMED: a
non-split vendor correction to such a bar counts from the settle, not from its own publication (MEASURED: 34
version-to-version changes beyond 3% and 740 between 0.5% and 3% — most of them a vendor's own split-factor
rounding, SMX / ATRO — across those 29,057 bars).

The Form 4/A tables (``db.insider_resolution``): an amendment and the system's link count from the 4/A's SEC
acceptance (else its filing date); a SYSTEM decision about it (``basis`` ``system:*`` — the system's reading
of a public filing under today's rules) counts from that same publication; an OPERATOR decision counts from
when the operator made it (its ``recorded_at``). A HELD insider row (``insider_txn_hold``) counts from its
filing's SEC acceptance (else when we held it), and a steward's decision about one
(``insider_txn_hold_decision``) from when it was made (rule ``2026-11-insider-rows-dated-after-filing``). The
hold's acceptance is RESOLVED (``hold_accepted_sql``, rule ``2026-11-held-row-reads-its-filings-acceptance``):
its own ``accepted``, else — a Form 4 hold only — the newest acceptance stored on its filing's
``fact_insider_txn`` rows of the same security (the fact rule: one filing, one publication), else none. A hold
is never updated (0082), so a hold written before its filing's acceptance was backfilled reads it this way.

**Version picking on the public clock.** The visible version at a past asof is the NEWEST version that was
public by then: ``ORDER BY public DESC, recorded_at DESC, id DESC`` among versions with ``public <= known_at``
— so a pure re-parse of one filing (the same public instant) resolves to our best parse, and a correction
counts only from its own publication. The rows a public read returns carry ``recorded_at`` = the version's
PUBLIC instant (the axis the read was judged on — exactly what the backtest mirror stores), so a downstream
reader of ``recorded_at`` (the version order D3a's walk sorts by, ``db.bitemporal.first_knowable_versions``)
reads the public clock too. D3a's knowable date itself is a version's ``valid_from``, on either clock.

**Monotone, so the live read is unchanged by construction.** Within one fact, a version's public instant never
decreases as ``recorded_at`` increases (a re-version's is ``max(settle, recorded_at)``; a share count's is a
running max in record order; every other kind is constant per fact — an insider fact's or an 8-K's acceptance
is its newest statement, on every version — or IS ``recorded_at``), so with every version visible the public
pick IS the record pick. (``fact_fundamentals`` is the exception by design — each version is its own filing —
and its pick is the latest FILING by public date on both clocks, ``db.bitemporal._FIRST_KNOWABILITY``.)

**F7's two gates (the F6 trap).** A date-kind fact is anchored at 06:00 market time of its date — EDGAR's open,
the first instant of that date's night (``_start_of_day``; it was 00:00 before F6 moved a night's end past
midnight) — and a filing-kind fact at its acceptance, a trusted time inside EDGAR's 06:00-22:00. So no date-only
instant falls inside the night before its date even where no valid-time gate exists (the split list, a 4/A's
filing day). The read ALSO gates ``valid_from <= asof`` (``db.bitemporal``), and ``valid_from`` is the public
DATE (the acceptance's night, else the filing date), so a Tuesday 8-K never reaches Monday's night whatever the
cutoff. Both gates stay.
A split re-scaled bar puts every version at one instant (the settle), so its pick is the newest by
``recorded_at`` — the record pick again.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from psycopg import sql

from db.set_aside import exclusion_sql, has_set_aside
from domain.market_time import EDGAR_OPEN, market_tz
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
    # the DATE column a filing / dated instant falls back to (06:00 market time of that date,
    # ``_start_of_day``) when no acceptance
    # is stored — ``None`` for every other kind
    fallback: str | None = None


PUBLIC_TIME: dict[str, PublicTime] = {
    "fact_price_eod": PublicTime("settle", "d"),
    "fact_insider_txn": PublicTime("instant", "accepted"),
    "fact_corporate_event": PublicTime("filing", "accepted", "filed"),
    "fact_activist_stake": PublicTime("filing", "accepted", "filed"),
    "fact_filing_index": PublicTime("date", "filed"),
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
    """``tenant_id, <scope>, <identity minus scope>`` — ONE logical fact, scoped, exactly as the as-of reads
    partition it.

    ``tenant_id`` leads because a version's public instant is computed WITHIN its own tenant (the two tenant
    scopes, ``domain.scopes``: every read names one tenant per table since V2, so a stray row under another
    tenant is windowed on its own and never mixes into the read's versions). Every cross-version join below (the price tape's edge, the split list,
    the 4/A record behind a link) matches the row's OWN tenant, which is right for those DATA tables.
    """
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


def _start_of_day(col: sql.Composable) -> sql.Composable:
    """A DATE column as the first instant of that date's NIGHT — 06:00 market time on that date, EDGAR's open
    (``domain.market_time.EDGAR_OPEN``), an aware instant. Every date-only public instant goes through here: a
    ``date`` kind, the ``filing`` / ``dated`` kinds' no-acceptance fallback (F7), the split list's day and a
    4/A's NULL-acceptance filing day.

    WHY 06:00, not 00:00 (F6, rule log ``2026-11-night-ends-at-edgar-open``). Since F6 a night's history read
    runs to the last instant before 06:00 on the next weekday, so a 00:00 anchor put a Tuesday-dated fact
    INSIDE Monday's night: harmless for a fact table (its ``valid_from <= asof`` half still gates the day) but
    a night early wherever no valid-time gate exists — the split list, a 4/A filed with no acceptance stored.
    At 06:00 the date's own instant is the first instant of its own night (``edgar_night``), so no date-only
    fact can count a night early with or without a valid-time gate. A Saturday date's 06:00 falls in Friday's
    night (it runs to Monday 06:00); every gated fact table still keeps it out of Friday by its ``valid_from``.
    The literal is the shared constant, so the SQL needs no extra bound parameter."""
    return sql.SQL("(({}::date + {}::time) AT TIME ZONE %(pc_tz)s)").format(
        col, sql.Literal(EDGAR_OPEN.isoformat())
    )


# The values that make two versions of a ``published`` fact ONE statement: a publication stored on any of them is
# the publication of all of them (F9). Each entry is one value, read as the COALESCE of its columns in order, and
# compared NULL-safe (``IS NOT DISTINCT FROM``: a domestic count carries no ADS columns, and its restatement must
# still match it). A share count's statement is its count on its date AT ITS ADS RATIO (S25, 2026-12): the ratio as
# ``domain.ads.ratio_of`` reads it (0222's exact column, else 0025's integer, so a pre-0222 integer 5 and a 5 in
# both columns are one ratio), its status and its stated change date, every ADS column the cap reads
# (``domain.ads.SHARE_KEYS``; a test pins the cover). Without them a version that changed only the ratio borrowed
# the older filing's acceptance (the new ratio counted before its filing existed), or a later filing's acceptance
# on it moved the older version to that instant (the old ratio's history vanished). Neither hides a version now:
# a ratio-only version with no filing of its own counts from when it was written, late and never early. 0229 adds
# the day the ratio was read and the share basis the count is stated on, for the same reason: a version that only
# sets the basis (a steward's Fix) or the read day never borrows an earlier publication. ``filing_accepted`` is the
# publication itself, never part of the key.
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
    """A ``published`` version's public instant over ``{table} AS {alias}`` (F9, the module table): the running
    max, over the fact's versions recorded up to and including this one, of each version's own instant — the
    filing acceptance stored on ANY version making the same statement (``_SAME_STATEMENT``: its count on its date
    at its ADS ratio; the newest such statement), else its
    own ``recorded_at``. Correlated subqueries over the WHOLE fact (never the read's ``where``), so the history
    read and the backtest export compute the same instant; ``ceiling`` bounds the statement lookup to the rows
    held at the cut (the earlier versions are older than this one, so held whenever it is)."""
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
    """The SQL expression for one version's PUBLIC instant over ``{table} AS {alias}``, inside a query that
    defines the window ``pc`` (``PARTITION BY partition_cols(table)`` — ``public_versions_sql`` does).

    ``serve=True`` is the history-view definition (an ``instant`` fact with no acceptance on any version counts
    from the first time we held it — never early, never dropped); ``serve=False`` is the backtest export's,
    which leaves that instant NULL so the export can exclude + count the row (its existing contract). The
    ``filing`` / ``dated`` / ``published`` kinds always resolve (their fallback is a stored date / instant).
    ``ceiling`` = the freeze ceiling, for the one kind that reads rows beyond the window (``published``).
    """
    spec = PUBLIC_TIME[table]
    col = sql.Identifier(alias, spec.column)
    rec = sql.Identifier(alias, "recorded_at")
    if spec.kind == "date":
        return _start_of_day(col)
    if spec.kind == "recorded":
        return rec
    if spec.kind == "dated":
        # F7: the version's own acceptance, else 06:00 of its public date (``_start_of_day``)
        return sql.SQL("COALESCE({}, {})").format(
            col, _start_of_day(sql.Identifier(alias, spec.fallback or "valid_from"))
        )
    if spec.kind == "filing":
        # F7: the FACT's acceptance on every version (the newest stored statement — one filing, one
        # publication; a re-dated version moves the older ones with it), else 06:00 of its filing day
        newest = sql.SQL(
            "first_value({col}) OVER (pc ORDER BY ({col} IS NULL), {rec} DESC, {id} DESC)"
        ).format(col=col, rec=rec, id=sql.Identifier(alias, "id"))
        return sql.SQL("COALESCE({}, {})").format(
            newest, _start_of_day(sql.Identifier(alias, spec.fallback or "filed"))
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


# --- the split list (split plan S2) ------------------------------------------------------------------------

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
    """``SELECT s.*, <public instant> AS _public FROM security_split s WHERE {where}`` — the NEWEST version of
    every logical split ``where`` admits, with the split's public instant. ``where`` must admit a split's
    versions together (tenant + security do). The ONE builder the history read (``split_repo``) and the
    backtest's public mirror (``replay.export``) both run; neither gates on ``recorded_at``. ``ceiling`` =
    the list as it stood at a cut (the freeze ceiling above — an edition mirror's, never a history view's).
    """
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
    """``public_versions_sql`` for ``fact_price_eod``: the table's rule, except a bar a live listed split
    re-scales — one dated before a split whose first session is on or before the security's TAPE EDGE (its
    latest stored bar) — has every version public at the session settle; every row carries
    ``split_store_through`` = that edge (the module note). The edge is the store's, read whole (never bounded
    by ``where``'s as-of): the scale the stored values are on now. ``where`` bounds the bar scan only, and
    admits a bar's versions together. ``ceiling`` (the freeze ceiling) reads the scan, the edge and the split
    list as they stood at the cut — the scale the stored values were on THEN."""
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
    """``SELECT t.*, <public instant> AS _public [, extra] FROM {table} t WHERE {where}`` — every version of
    every fact ``where`` admits, each with its public instant. The ONE builder the history read
    (``db.bitemporal``) and the backtest export (``replay.export``) both run.

    ``where`` must not change a fact's cross-version instant. Scope and tenant admit or drop a fact's versions
    TOGETHER. So do ``valid_from`` bounds on price and insider (kinds ``settle`` and ``instant``), where
    ``valid_from`` is part of the identity. The third kind that reads across versions, ``filing``
    (``fact_corporate_event``, ``fact_activist_stake``; identity ``accession``), can hold one fact at two
    ``valid_from`` dates: ``pipeline.repair_filing_dates`` appends a version carrying the acceptance at an
    EARLIER ``valid_from``, never a later one (a later day is listed, not written), and the ingest dates
    every version by the same rule (``ingest.edgar.acceptance.public_date``). The read's upper bound
    (``valid_from <= asof``) is still safe there: the version that carries the acceptance has the earliest
    ``valid_from``, so any ``asof`` that admits a version of the fact admits that one, and the window reads
    the same instant as over the whole fact. That holds only while a newer version never moves ``valid_from``
    later, and a LOWER bound on a ``filing`` table would break it (none is passed:
    ``signals.horizons.BOUNDED_TABLES``). Never a ``recorded_at`` filter: on the public
    clock no version is hidden for having been ingested late. (``ceiling`` is not one either: it is the
    freeze ceiling above — the store as it stood at a cut, for an edition mirror; no history view passes it.)

    ``fact_price_eod`` is built by ``_price_versions_sql`` (a bar a listed split re-scales, S2).

    A SET-ASIDE version (migration 0062, ``db.set_aside`` — a stored fundamentals row the data-quality screen
    would have refused) is left out HERE, in the one builder, so the history read and the public mirror skip it
    alike; the version it superseded is then the one each (identity, public instant) keeps. Every other table's
    SQL is byte-for-byte unchanged. Under the freeze ceiling the set-asides are judged AS THEY STOOD AT THE
    CUT (``db.set_aside.active_ids``): a set-aside or a revoke recorded after the cut changes nothing in that
    edition's mirror. With no ceiling the exclusion is exactly 0062's."""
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
