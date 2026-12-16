from __future__ import annotations

import bisect
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

import psycopg

from db.bitemporal import as_of, as_of_many, as_of_many_theses, as_of_thesis
from db.clock import db_now
from db.public_clock import Clock
from domain.config import CallConfig
from domain.market_time import day_clock_public_by, view_day
from domain.scopes import resolve_scopes, tenants_for
from domain.signal import SignalEvent
from domain.splits import on_view_scale
from domain.trading_days import closure_name
from repositories import split_repo


def window_prices(
    rows: list[dict[str, Any]], asof: date, lookback_days: int | None
) -> list[dict[str, Any]]:
    """Sort EOD bars ascending by ``d``, drop bars dated an NYSE full-day closure, and trim to the
    lookback window. Shared with the replay mirror so both engines see the same price view. A
    holiday-dated bar stays stored; only the view leaves it out. Weekends are not dropped.
    """
    rows = sorted((r for r in rows if closure_name(r["d"]) is None), key=lambda r: r["d"])
    if lookback_days is not None:
        cutoff = asof - timedelta(days=lookback_days)
        rows = [r for r in rows if r["d"] >= cutoff]
    return rows


class PointInTimeData:
    """The bitemporal as-of view, fixed at ``(asof, known_at, clock)``, through which detectors read
    facts. ``clock="record"`` gates on ``recorded_at``; ``clock="public"`` on each version's public
    instant (``db.public_clock``). Reads are memoized, prefetched for ``basket`` on first touch, and
    held to the per-table ``bounds`` floor. Accessors return fresh lists; row dicts are shared and
    must not be mutated.
    """

    def __init__(
        self,
        conn: psycopg.Connection,
        *,
        asof: date,
        known_at: datetime | None = None,
        data_tenant: UUID | None = None,
        workspace: UUID,
        basket: Iterable[UUID] | None = None,
        thesis_basket: Iterable[UUID] | None = None,
        bounds: Mapping[str, int | None] | None = None,
        clock: Clock = "record",
    ) -> None:
        """``data_tenant`` (default ``DATA_TENANT_ID``) is the shared DATA scope; ``workspace``
        (required) is the caller's WORKSPACE. Each fact read names one tenant through
        ``domain.scopes.tenants_for`` (docs/TENANT_SCOPES.md)."""
        self.conn = conn
        self.asof = asof
        # THE TRANSACTION-AXIS BOUND, from the clock that STAMPS ``recorded_at`` (``db.clock.db_now``),
        # never the app host's. The gate below is ``recorded_at <= known_at`` against a database-stamped
        # column, so a host clock lagging the database made a just-ingested fact invisible to a live
        # call. Pinned ONCE here, so every accessor of this view answers against one bound.
        self.known_at = known_at or db_now(conn)
        self.data_tenant, self.workspace = resolve_scopes(
            data_tenant=data_tenant, workspace=workspace
        )
        # which axis ``known_at`` bounds (the record clock live, the public clock for a history view)
        self.clock: Clock = clock
        # the resolved basket (prefetch scope); empty == no basket == per-security reads, memoized
        self._basket: frozenset[UUID] = frozenset(basket or ())
        # the resolved thesis basket (prefetch scope for thesis-scoped tables like fact_term_mentions)
        self._thesis_basket: frozenset[UUID] = frozenset(thesis_basket or ())
        # registry-derived read bounds, DAYS before asof per table (None / absent = unbounded)
        self._bounds: dict[str, int | None] = dict(bounds or {})
        self._memo: dict[tuple[str, tuple[UUID, ...], UUID], list[dict[str, Any]]] = {}
        self._price_dates: dict[tuple[str, tuple[UUID, ...], UUID], list[date]] = {}
        self._thesis_memo: dict[tuple[str, tuple[UUID, ...], UUID], list[dict[str, Any]]] = {}
        self._prefetched: set[str] = set()
        self._thesis_prefetched: set[str] = set()
        self._identity: dict[UUID, tuple[str | None, str | None]] = {}  # sid -> (name, cik)
        self._identity_prefetched = False
        self._bench_ids: dict[str, UUID | None] = {}
        # sid -> the split list this view reads from: recorded by known_at (record), or the list's current
        # reading with each split's PUBLIC instant as recorded_at (public, gated per read)
        self._splits: dict[UUID, list[dict[str, Any]]] = {}
        # the VIEW's market day, the scale a history view's bars are put on (``domain.splits``):
        # the night ``known_at`` bounds (``view_day``), never the cap's own date (a Friday cap is
        # Monday's)
        self._view_day = view_day(self.known_at)

    # --- the memo + prefetch seam (every fact accessor below goes through here) ---------------------

    def _lower(self, table: str) -> date | None:
        """The event-time floor for ``table`` under this PIT's bounds, or None (unbounded)."""
        days = self._bounds.get(table)
        return None if days is None else self.asof - timedelta(days=days)

    def _tenants(self, table: str) -> tuple[UUID, ...]:
        """The tenants a read of ``table`` covers — the ONE map (``domain.scopes.tenants_for``): the data
        tenant for a DATA table, the workspace for a WORKSPACE table (one tenant per table, V2)."""
        return tenants_for(table, data=self.data_tenant, workspace=self.workspace)

    def _store_memo(
        self,
        table: str,
        tenants: tuple[UUID, ...],
        sid: UUID,
        rows: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Store as-of rows in the memo. For ``fact_price_eod``, apply view-scale split
        normalization, drop NYSE full-day holiday carries, sort ascending by ``d`` once, and cache
        parallel dates for O(log N) lookback slicing."""
        key = (table, tenants, sid)
        rows = self._on_view_scale(table, sid, rows)
        if table == "fact_price_eod":
            cleaned = sorted(
                (r for r in rows if closure_name(r["d"]) is None),
                key=lambda r: r["d"],
            )
            self._memo[key] = cleaned
            self._price_dates[key] = [r["d"] for r in cleaned]
            return cleaned
        self._memo[key] = rows
        return rows

    def _slice_prices(
        self,
        key: tuple[str, tuple[UUID, ...], UUID],
        rows: list[dict[str, Any]],
        lookback_days: int | None,
    ) -> list[dict[str, Any]]:
        """Return a fresh list of pre-cleaned, date-sorted EOD bars trimmed to ``lookback_days`` via
        binary search."""
        if lookback_days is None:
            return list(rows)
        start = self.asof - timedelta(days=lookback_days)
        idx = bisect.bisect_left(self._price_dates[key], start)
        return rows[idx:]

    def _memo_rows(
        self, table: str, security_id: UUID
    ) -> tuple[tuple[str, tuple[UUID, ...], UUID], list[dict[str, Any]]]:
        """Populate and return the memo key and backing row list (callers must copy or slice before
        handing a list out)."""
        tenants = self._tenants(table)
        key = (table, tenants, security_id)
        if key not in self._memo:
            if security_id in self._basket and table not in self._prefetched:
                # a company already memoized (``seed_price_and_splits``) is not read again; with nothing
                # seeded ``missing`` is the whole basket, the read unchanged
                missing = [sid for sid in self._basket if (table, tenants, sid) not in self._memo]
                if missing:
                    batch = as_of_many(
                        self.conn,
                        table,
                        security_ids=missing,
                        asof=self.asof,
                        known_at=self.known_at,
                        tenant_id=tenants,
                        valid_from_lower=self._lower(table),
                        clock=self.clock,
                    )
                    for sid, rows in batch.items():
                        self._store_memo(
                            table,
                            tenants,
                            sid,
                            rows,  # an empty list too: "nothing on file", memoized
                        )
                self._prefetched.add(table)
            if key not in self._memo:  # outside the basket (a benchmark), or no basket at all
                rows = as_of(
                    self.conn,
                    table,
                    security_id=security_id,
                    asof=self.asof,
                    known_at=self.known_at,
                    tenant_id=tenants,
                    clock=self.clock,
                )
                lower = self._lower(table)
                if lower is not None:  # the memo rule: hold only the bounded window, on every path
                    rows = [r for r in rows if r["valid_from"] >= lower]
                self._store_memo(table, tenants, security_id, rows)
        return key, self._memo[key]

    def _rows(self, table: str, security_id: UUID) -> list[dict[str, Any]]:
        """The memoized as-of rows for ``(table, security_id)`` — prefetched for the basket on the first
        touch of the table, per-security otherwise; both paths hold exactly the bounded window."""
        return list(
            self._memo_rows(table, security_id)[1]
        )  # a fresh list per call; the memo's container is never handed out

    def _on_view_scale(
        self, table: str, security_id: UUID, rows: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """A HISTORY view's price bars on the VIEW's scale (``domain.splits.on_view_scale``, the
        SAME pure function the replay mirror runs): the splits in force by the view's day applied,
        none after it. The live read (the record clock) is returned as stored."""
        if table != "fact_price_eod" or self.clock != "public" or not rows:
            return rows
        return on_view_scale(rows, self._split_rows(security_id), through=self._view_day)

    def _thesis_rows(self, table: str, thesis_id: UUID) -> list[dict[str, Any]]:
        """A THESIS-scoped table (``fact_thesis_catalyst`` / ``fact_term_mentions``): WORKSPACE tables, so
        the read covers the workspace only (``domain.scopes``). Prefetched for ``thesis_basket`` in one
        ``as_of_many_theses`` query on first touch; falls back to per-thesis ``as_of_thesis`` otherwise.
        """
        tenants = self._tenants(table)
        key = (table, tenants, thesis_id)
        if key not in self._thesis_memo:
            lower = self._lower(table)
            if thesis_id in self._thesis_basket and table not in self._thesis_prefetched:
                batch = as_of_many_theses(
                    self.conn,
                    table,
                    thesis_ids=self._thesis_basket,
                    asof=self.asof,
                    known_at=self.known_at,
                    tenant_id=tenants,
                    valid_from_lower=lower,
                    clock=self.clock,
                )
                for tid, rows in batch.items():
                    self._thesis_memo[(table, tenants, tid)] = rows
                self._thesis_prefetched.add(table)
            if key not in self._thesis_memo:
                rows = as_of_thesis(
                    self.conn,
                    table,
                    thesis_id=thesis_id,
                    asof=self.asof,
                    known_at=self.known_at,
                    tenant_id=tenants,
                    clock=self.clock,
                )
                if lower is not None:
                    rows = [r for r in rows if r["valid_from"] >= lower]
                self._thesis_memo[key] = rows
        return list(self._thesis_memo[key])

    def _identity_row(self, security_id: UUID) -> tuple[str | None, str | None]:
        """``(name, cik)`` from ``security_master`` — an IDENTITY read (never as-of), memoized; the basket's
        rows are loaded in ONE tenant-filtered query on the first touch, an id outside it per-id. The master
        is DATA (``domain.scopes``): read under the data tenant."""
        if security_id not in self._identity:
            if security_id in self._basket and not self._identity_prefetched:
                for sid in self._basket:
                    self._identity[sid] = (None, None)  # unknown -> None, exactly the per-id shape
                with self.conn.cursor() as cur:
                    cur.execute(
                        "SELECT id, name, cik FROM security_master "
                        "WHERE tenant_id = %s AND id = ANY(%s)",
                        (self.data_tenant, list(self._basket)),
                    )
                    for row in cur.fetchall():
                        self._identity[row["id"]] = (row["name"], row["cik"])
                self._identity_prefetched = True
            if security_id not in self._identity:
                with self.conn.cursor() as cur:
                    cur.execute(
                        "SELECT name, cik FROM security_master WHERE id = %s AND tenant_id = %s",
                        (security_id, self.data_tenant),
                    )
                    row = cur.fetchone()
                self._identity[security_id] = (row["name"], row["cik"]) if row else (None, None)
        return self._identity[security_id]

    # --- the accessors (the protocol surface — unchanged signatures) ---------------------------------

    def insider_txns(self, security_id: UUID) -> list[dict[str, Any]]:
        return self._rows("fact_insider_txn", security_id)

    def price_history(
        self, security_id: UUID, lookback_days: int | None = None
    ) -> list[dict[str, Any]]:
        key, rows = self._memo_rows("fact_price_eod", security_id)
        return self._slice_prices(key, rows, lookback_days)

    def benchmark_prices(
        self, symbol: str, lookback_days: int | None = None
    ) -> list[dict[str, Any]]:
        """The as-of EOD bars for a benchmark ETF resolved by ticker, for the relative-strength
        DISPLAY column. Display only, so deliberately not on ``SignalPointInTimeData``. An unknown
        or unpriced benchmark returns ``[]``, an honest gap, never a fabricated ratio."""
        sid = self._benchmark_id(symbol)
        if sid is None:
            return []
        key, rows = self._memo_rows("fact_price_eod", sid)
        return self._slice_prices(key, rows, lookback_days)

    def _benchmark_id(self, symbol: str) -> UUID | None:
        """Resolve a benchmark ticker (SPY/IWM) to its ``security_master`` id in the DATA tenant — the
        ``instrument_kind = 'etf'`` filter matches the ``securities.benchmarks`` seed so a benchmark can
        never collide with an operating company that shares the ticker. Identity read, never as-of;
        memoized per symbol for the PIT's lifetime.
        """
        key = symbol.upper()
        if key not in self._bench_ids:
            with self.conn.cursor() as cur:
                cur.execute(
                    "SELECT id FROM security_master "
                    "WHERE tenant_id = %s AND ticker = %s AND instrument_kind = 'etf' "
                    "ORDER BY recorded_at DESC, id DESC LIMIT 1",
                    (self.data_tenant, key),
                )
                row = cur.fetchone()
            self._bench_ids[key] = row["id"] if row else None
        return self._bench_ids[key]

    def dilution_facts(self, security_id: UUID) -> list[dict[str, Any]]:
        return self._rows("fact_dilution", security_id)

    def catalyst_facts(self, security_id: UUID) -> list[dict[str, Any]]:
        return self._rows("fact_catalyst", security_id)

    def fundamentals_facts(self, security_id: UUID) -> list[dict[str, Any]]:
        """The as-of quarterly financial series (``metric_key`` / ``period_end`` / ``value``),
        knowable from each 10-Q/10-K's filed date. Rows also carry ``knowable_from`` and
        ``knowable_accession``, the filing that first made the current value knowable; detectors
        date and age a fact by ``knowable_from``, never by the picked version's ``valid_from``.
        """
        return self._rows("fact_fundamentals", security_id)

    def corporate_event_facts(self, security_id: UUID) -> list[dict[str, Any]]:
        """The as-of 8-K item-code tape, one row per filing (``form`` / ``items`` / ``accession`` /
        ``filed`` / ``source_ref``), latest version per accession. Detectors apply the item-code
        policy (``CallConfig.corporate_event_items``) on read, never at ingest."""
        return self._rows("fact_corporate_event", security_id)

    def activist_stake_facts(self, security_id: UUID) -> list[dict[str, Any]]:
        """The as-of SC 13D/G tape: one row per filing ABOUT this security, latest version per
        accession, knowable from the filing date, not the stake crossing inside it. The detector
        applies the fire policy on read, never at ingest."""
        return self._rows("fact_activist_stake", security_id)

    def revenue_mix_facts(self, security_id: UUID) -> list[dict[str, Any]]:
        """Workbench purity basis — revenue-mix facts (10-K segments) the workspace ratified, as-of (WORKSPACE)."""
        return self._rows("fact_revenue_mix", security_id)

    def shares_outstanding_facts(self, security_id: UUID) -> list[dict[str, Any]]:
        """Workbench market-cap basis — the platform's shares-outstanding facts (10-Q), as-of (DATA)."""
        return self._rows("fact_shares_outstanding", security_id)

    def cash_burn_facts(self, security_id: UUID) -> list[dict[str, Any]]:
        """Workbench runway basis — the platform's cash + quarterly-burn facts (10-Q), as-of (DATA)."""
        return self._rows("fact_cash_burn", security_id)

    def fund_shares(self, security_id: UUID) -> list[dict[str, Any]]:
        """ETF shares-outstanding samples, the DISPLAY flow basis (``signals/display/etf_flow.py``).
        Kept off ``SignalPointInTimeData`` so no detector depends on it. Latest version per
        (security, d)."""
        return self._rows("fact_fund_shares", security_id)

    def filing_index(self, security_id: UUID) -> list[dict[str, Any]]:
        """The company's EDGAR filing index, one row per accession, as-of
        (``dashboards/filings.py``). DISPLAY data: kept off ``SignalPointInTimeData`` and out of the
        replay mirror (``db.bitemporal.DISPLAY_ONLY_FACT_TABLES``)."""
        return self._rows("fact_filing_index", security_id)

    def thesis_catalyst_facts(self, thesis_id: UUID) -> list[dict[str, Any]]:
        """Thesis-scoped: per entry on the card's catalyst list, the newest version visible to this
        view (workspace rows only), as ``repositories.thesis_catalyst_repo.versions_asof`` reads it.
        The call keeps the counting ones (``signals.thesis_catalyst``)."""
        return self._thesis_rows("fact_thesis_catalyst", thesis_id)

    def term_mentions(self, thesis_id: UUID) -> list[dict[str, Any]]:
        """Thesis-scoped: the card's monthly EDGAR full-text counts per signal term
        (``pipeline.term_mentions``), one row per (term, month), as-of; ``valid_from`` is the
        month's last day. DISPLAY data: kept off ``SignalPointInTimeData`` and out of the replay
        mirror."""
        return self._thesis_rows("fact_term_mentions", thesis_id)

    def _split_rows(self, security_id: UUID) -> list[dict[str, Any]]:
        """The split list this view reads from (memoized; the basket's lists load in ONE query on the first
        touch): on the record clock the newest version of each logical split recorded by ``known_at``; on the
        public clock the list's current reading, each row's ``recorded_at`` = the split's PUBLIC instant
        (``split_repo.current_rows``)."""
        if security_id not in self._splits:
            # a company whose list was seeded (``seed_price_and_splits``) is not read again
            ids = (
                [sid for sid in self._basket if sid not in self._splits]
                if security_id in self._basket
                else [security_id]
            )
            if ids and self.clock == "public":
                self._splits.update(
                    split_repo.current_rows(self.conn, tenant_id=self.data_tenant, security_ids=ids)
                )
            elif ids:
                self._splits.update(
                    split_repo.as_of_rows(
                        self.conn,
                        tenant_id=self.data_tenant,  # the split list is DATA (domain.scopes)
                        security_ids=ids,
                        known_at=self.known_at,
                    )
                )
        return self._splits.get(security_id, [])

    def export_price_and_splits(
        self, security_id: UUID
    ) -> tuple[list[dict[str, Any]], list[date], list[dict[str, Any]]] | None:
        """Export the already-memoized, view-scale-cleaned ``fact_price_eod`` rows, their parallel dates,
        and raw ``_splits`` rows for ``security_id``, or ``None`` if not yet loaded in this PIT."""
        tenants = self._tenants("fact_price_eod")
        key = ("fact_price_eod", tenants, security_id)
        if key not in self._memo or security_id not in self._splits:
            return None
        return self._memo[key], self._price_dates[key], self._splits[security_id]

    def seed_price_and_splits(
        self,
        security_id: UUID,
        bars: list[dict[str, Any]],
        dates: list[date],
        splits: list[dict[str, Any]],
    ) -> None:
        """Seed ``fact_price_eod`` and ``_splits`` for ``security_id`` from an unbounded PIT of the same
        ``(asof, clock, known_at, data_tenant)``, trimming ``bars`` to this PIT's ``_lower('fact_price_eod')``
        floor via binary search."""
        tenants = self._tenants("fact_price_eod")
        key = ("fact_price_eod", tenants, security_id)
        lower = self._lower("fact_price_eod")
        if lower is not None:
            idx = bisect.bisect_left(dates, lower)
            self._memo[key] = bars[idx:]
            self._price_dates[key] = dates[idx:]
        else:
            self._memo[key] = list(bars)
            self._price_dates[key] = list(dates)
        self._splits[security_id] = list(splits)

    def split_events(self, security_id: UUID) -> list[dict[str, Any]]:
        """The split list as this view knows it: the newest version of each logical split, every
        status; a reader applies ``domain.splits`` to decide which are in force. Lets a reader
        compare an as-traded Form 4 price with view-scale bars. On the public clock a split counts
        from its own publication (``db.public_clock``)."""
        rows = self._split_rows(security_id)
        if self.clock == "public":
            # a split is DATE-clocked: it counts from its own day's night, never the night before (its instant
            # is that day's 06:00; the day gate also holds for a row stamped at 00:00 before that change)
            rows = [r for r in rows if day_clock_public_by(r["recorded_at"], self.known_at)]
        return list(rows)

    def security_name(self, security_id: UUID) -> str | None:
        """The security's name from ``security_master``: an identity read, never as-of (a stable
        name leaks no future event). ``None`` if unknown."""
        return self._identity_row(security_id)[0]

    def security_cik(self, security_id: UUID) -> str | None:
        """The security's SEC CIK from ``security_master``: an identity read, never as-of. ``None``
        if unknown."""
        return self._identity_row(security_id)[1]


class SignalPointInTimeData(Protocol):
    """The structural fact-view contract consumed by the current signal pipeline.

    Both the Postgres-backed ``PointInTimeData`` above and replay's DuckDB-backed
    ``ReplayPointInTimeData`` satisfy this protocol. It names only the accessors the existing four
    per-security detectors plus the thesis-level theme broadcast use — no future plugin surface.
    """

    asof: date
    known_at: datetime
    data_tenant: UUID  # the shared DATA scope (domain.scopes)
    workspace: UUID  # the caller's WORKSPACE scope

    def insider_txns(self, security_id: UUID) -> list[dict[str, Any]]: ...

    def price_history(
        self, security_id: UUID, lookback_days: int | None = None
    ) -> list[dict[str, Any]]: ...

    def dilution_facts(self, security_id: UUID) -> list[dict[str, Any]]: ...

    def catalyst_facts(self, security_id: UUID) -> list[dict[str, Any]]: ...

    def fundamentals_facts(self, security_id: UUID) -> list[dict[str, Any]]: ...

    def corporate_event_facts(self, security_id: UUID) -> list[dict[str, Any]]: ...

    def activist_stake_facts(self, security_id: UUID) -> list[dict[str, Any]]: ...

    def thesis_catalyst_facts(self, thesis_id: UUID) -> list[dict[str, Any]]: ...

    def split_events(self, security_id: UUID) -> list[dict[str, Any]]: ...

    def security_name(self, security_id: UUID) -> str | None: ...

    def security_cik(self, security_id: UUID) -> str | None: ...


DetectorFn = Callable[
    [SignalPointInTimeData, UUID, date, CallConfig],
    SignalEvent | None,
]
# A detector's READ-HORIZON declaration: ``CallConfig -> {fact table: max days before asof it reads, or
# None = unbounded}``, derived from the SAME dials the detector runs with (``signals/horizons.py``).
HorizonsFn = Callable[[CallConfig], Mapping[str, int | None]]


@dataclass(frozen=True, slots=True)
class Detector:
    """One registered per-security detector. ``horizons`` is required: it declares, per table read,
    the furthest-back days it needs (``None`` unbounded); the view's read bounds derive from these.
    """

    name: str
    detect: DetectorFn
    horizons: HorizonsFn
    # The Form 4 transaction codes this detector reads from ``fact_insider_txn`` (``P`` for insider_conviction,
    # ``S`` for insider_sell) — REQUIRED of any detector that declares ``fact_insider_txn`` in its horizons.
    # The union over the registry is the amendment classifier's signal code set
    # (``signals.horizons.insider_signal_codes``); ``tests/signals/test_insider_signal_codes.py``
    # fails a detector that reads an undeclared code.
    txn_codes: frozenset[str] = frozenset()
    # A detector that reads ``fact_insider_txn`` only for WHO a Form 4 names (``rpt_owner_cik`` +
    # ``insider_role``, rows of any code) declares ``reads_insider_roles=True`` instead of codes. It
    # adds no code to the amendment classifier's signal set; the same test probes that it is
    # code-blind.
    reads_insider_roles: bool = False
    # The split-night hold (``signals/split_hold.py``): a detector that fires on the PRICE PATH
    # (a breakout, a breakdown, an SMA cross) declares its name on the card here ("Breakout"); on a
    # held company it then reads only the bars before an unconfirmed split-shaped step. ``None`` =
    # not a price-path trigger (an insider detector reads the day's low only to screen a Form 4
    # price; it fires on the filing).
    # ``tests/signals/test_split_hold.py`` fails a detector that reads the price path without declaring one.
    price_trigger: str | None = None

    def __call__(
        self,
        pit: SignalPointInTimeData,
        security_id: UUID,
        asof: date,
        cfg: CallConfig,
    ) -> SignalEvent | None:
        event = self.detect(pit, security_id, asof, cfg)
        if event is not None and event.detector != self.name:
            raise ValueError(f"detector {self.name!r} emitted event stamped by {event.detector!r}")
        return event
