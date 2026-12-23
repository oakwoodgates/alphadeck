"""Regression tests for the Module 12b dashboard review fixes (all 7 areas).

Strictly synthetic tickers, companies, and card names only.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Json

from app.deps import get_conn
from app.main import app
from app.routers.dashboards import etfs as etfs_router
from app.routers.dashboards import narrative_adoption as na_router
from app.routers.dashboards import theme_leaderboard as tl_router
from app.routers.dashboards import ticker_lookup as tlk_router
from app.routers.dashboards import what_changed as wc_router
from dashboards import cache as cache_mod
from dashboards.cache import CACHE, DashboardCache, get_piece, put_piece
from dashboards.daily_digest import HeldPosition, NameTape, since_fill
from dashboards.etfs import FundBundle, FundReadings, Reading, range_position
from dashboards.hot_board import since_arm
from dashboards.narrative_adoption import narrative_adoption
from dashboards.series import Series
from dashboards.ticker_lookup import sparkline_of
from dashboards.track_record import Bar, Benchmarks, Market, exit_by_span
from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID
from domain.call import CallCard, KeyState
from domain.enums import State, TermTier, Verdict
from domain.market_time import MarketClock
from domain.thesis import BasketMember, Segment, TermSetEntry, Thesis
from pipeline import term_mentions as tm_mod
from repositories import calls_repo, thesis_repo
from signals.display.base import DisplayBasis, DisplayMetric, DisplaySeries, DisplaySignal

UTC = timezone.utc


def _seed_security(
    db,
    ticker: str,
    *,
    cik: str | None = None,
    name: str = "Synthetic Corp",
    kind: str = "equity",
) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, instrument_kind, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik, name, kind, date(2020, 1, 1)),
        )
    db.commit()
    return sid


def _seed_price(
    db,
    sid: uuid.UUID,
    d: date,
    close: float,
    *,
    recorded_at: datetime | None = None,
) -> None:
    append_fact(
        db,
        "fact_price_eod",
        {
            "tenant_id": DEFAULT_TENANT_ID,
            "security_id": sid,
            "d": d,
            "open": close,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": 10_000.0,
            "valid_from": d,
            "recorded_at": recorded_at or datetime.combine(d, time(21, 0), tzinfo=UTC),
        },
    )


def _seed_card(
    db,
    name: str,
    members: list[BasketMember],
    *,
    term_set: list[TermSetEntry] | None = None,
) -> Thesis:
    thesis = Thesis(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        name=name,
        narrative="Synthetic thesis narrative.",
        segments=[Segment(label="Core")],
        basket=members,
        term_set=term_set or [],
    )
    thesis_repo.upsert(db, thesis)
    with db.cursor() as cur:
        cur.execute("UPDATE thesis SET created_at = %s WHERE id = %s", ("2026-01-02", thesis.id))
        cur.execute(
            "UPDATE basket_snapshot SET taken_at = %s WHERE thesis_id = %s",
            (datetime(2026, 1, 5, 12, tzinfo=UTC), thesis.id),
        )
    db.commit()
    return thesis


def _valid_card(thesis_id: uuid.UUID, asof: date) -> CallCard:
    return CallCard(
        thesis_id=thesis_id,
        asof=asof,
        state=State.INCUBATING,
        verdict=Verdict.WATCHING,
        expression="Synthetic watch expression",
        key_conviction=KeyState(turned=False, label="waiting"),
        key_confirmation=KeyState(turned=False, label="waiting"),
    )


# ---------------------------------------------------------------------------------------------------------
# Fix 1: Cross-workspace term_mentions artifact leak & stale cache on term_set / term_mentions
# ---------------------------------------------------------------------------------------------------------


def test_latest_run_scopes_artifacts_by_tenant_id(tmp_path: Path):
    ws_a = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
    ws_b = uuid.UUID("00000000-0000-0000-0000-0000000000b2")
    ws_c = uuid.UUID("00000000-0000-0000-0000-0000000000c3")

    def write_art(fname: str, payload: dict) -> None:
        (tmp_path / fname).write_text(json.dumps(payload), encoding="utf-8")

    write_art(
        "20260601T100000Z-000000a1.json",
        {
            "kind": tm_mod.PASS_KIND,
            "mode": tm_mod.MODE_APPLY,
            "tenant_id": str(ws_a),
            "started_at": "2026-06-01T10:00:00+00:00",
        },
    )
    write_art(
        "20260602T100000Z-000000b2.json",
        {
            "kind": tm_mod.PASS_KIND,
            "mode": tm_mod.MODE_APPLY,
            "tenant_id": str(ws_b),
            "started_at": "2026-06-02T10:00:00+00:00",
        },
    )
    # Newer artifact missing tenant_id should not satisfy a tenant-scoped lookup
    write_art(
        "20260603T100000Z-notenant.json",
        {
            "kind": tm_mod.PASS_KIND,
            "mode": tm_mod.MODE_APPLY,
            "started_at": "2026-06-03T10:00:00+00:00",
        },
    )

    # Unscoped lookup stays backward-compatible (returns newest applied artifact)
    unscoped = tm_mod.latest_run(runs_dir=tmp_path)
    assert unscoped is not None and unscoped["started_at"] == "2026-06-03T10:00:00+00:00"

    # Workspace A sees only its own artifact, never B's or the tenantless one
    for_a = tm_mod.latest_run(runs_dir=tmp_path, tenant_id=ws_a)
    assert for_a is not None and for_a["tenant_id"] == str(ws_a)

    # Workspace B sees its own artifact
    for_b = tm_mod.latest_run(runs_dir=tmp_path, tenant_id=ws_b)
    assert for_b is not None and for_b["tenant_id"] == str(ws_b)

    # Workspace C has no artifact and never sees A's or B's
    assert tm_mod.latest_run(runs_dir=tmp_path, tenant_id=ws_c) is None


def test_narrative_adoption_router_passes_workspace_to_read_last_run(monkeypatch):
    seen_workspaces: list[uuid.UUID | None] = []
    tid = uuid.uuid4()

    monkeypatch.setattr(
        na_router,
        "read_cards",
        lambda conn, asof, **kw: SimpleNamespace(
            live_cards=1,
            not_yet_created=0,
            cards=(SimpleNamespace(thesis_id=tid, thesis_name="Syn Theme", links=1),),
        ),
    )
    monkeypatch.setattr(
        na_router,
        "read_last_run",
        lambda workspace=None, **kw: (seen_workspaces.append(workspace), None)[1],
    )
    monkeypatch.setattr(
        na_router,
        "read_page",
        lambda conn, thesis_id, asof, known_at, clock, **kw: (
            narrative_adoption(
                thesis_id=tid,
                thesis_name="Syn Theme",
                asof=asof,
                term_set=[],
                rows=[],
                roster=[],
                closes={},
                spy_closes={},
                flagged={},
            ),
            False,
        ),
    )
    monkeypatch.setattr(CACHE, "_token_fn", lambda conn: "gen-fix1")
    CACHE.clear()
    app.dependency_overrides[get_conn] = lambda: object()
    try:
        r = TestClient(app).get(
            f"/dashboards/narrative-adoption/{tid}", params={"asof": "2026-06-15"}
        )
        assert r.status_code == 200, r.text
        assert seen_workspaces == [DEFAULT_TENANT_ID]
    finally:
        app.dependency_overrides.clear()
        CACHE.clear()


def test_db_term_set_edit_and_term_mentions_append_move_soft_generation_only(db, monkeypatch):
    monkeypatch.setattr(
        cache_mod, "latest_run_identity", lambda: ("2026-06-01T02:30:00Z", "ok", "x")
    )
    sid = _seed_security(db, "TST1", name="Test One Corp")
    card = _seed_card(
        db,
        "Synthetic Adoption Card",
        [BasketMember(ticker="TST1", role="core", security_id=sid)],
        term_set=[TermSetEntry(term="synthetic term one", tier=TermTier.SIGNAL)],
    )

    d = date(2026, 6, 1)
    piece_reads: list[uuid.UUID] = []

    def compute_page() -> int:
        found, val = get_piece("syn_bars", sid, d, "public", None)
        if not found:
            piece_reads.append(sid)
            val = 1
            put_piece("syn_bars", sid, d, "public", None, val)
        return val

    cache = DashboardCache()
    first = cache.get(db, "narrative-adoption", (), d, compute_page, workspace=DEFAULT_TENANT_ID)
    assert first.status == "computed" and piece_reads == [sid]
    assert (
        cache.get(db, "narrative-adoption", (), d, compute_page, workspace=DEFAULT_TENANT_ID).status
        == "hit"
    )

    # 1. Editing thesis.term_set clears page entries (soft move) while keeping company pieces
    with db.cursor() as cur:
        cur.execute(
            "UPDATE thesis SET term_set = %s WHERE id = %s",
            (
                Json([{"term": "synthetic term two", "tier": "signal"}]),
                card.id,
            ),
        )
    db.commit()

    after_term_edit = cache.get(
        db, "narrative-adoption", (), d, compute_page, workspace=DEFAULT_TENANT_ID
    )
    assert after_term_edit.status == "computed"
    assert piece_reads == [sid]  # piece survived
    assert cache.piece_count() == 1
    assert (
        cache.get(db, "narrative-adoption", (), d, compute_page, workspace=DEFAULT_TENANT_ID).status
        == "hit"
    )

    # 2. Appending a fact_term_mentions row clears page entries (soft move) while keeping pieces
    append_fact(
        db,
        "fact_term_mentions",
        {
            "tenant_id": DEFAULT_TENANT_ID,
            "thesis_id": card.id,
            "term": "synthetic term two",
            "month": date(2026, 5, 1),
            "documents": 4,
            "reports": 2,
            "events": 1,
            "issuance": 0,
            "other": 1,
            "filers": 3,
            "filers_sampled": False,
            "filer_ciks": ["0000000001", "0000000002", "0000000003"],
            "new_filers": None,
            "source_ref": "https://efts.sec.gov/LATEST/search-index?q=syn",
            "fetched_at": datetime(2026, 6, 2, 10, 0, tzinfo=UTC),
            "valid_from": date(2026, 5, 31),
            "recorded_at": datetime(2026, 6, 2, 10, 0, tzinfo=UTC),
        },
    )
    db.commit()

    after_mentions = cache.get(
        db, "narrative-adoption", (), d, compute_page, workspace=DEFAULT_TENANT_ID
    )
    assert after_mentions.status == "computed"
    assert piece_reads == [sid]  # piece still survived
    assert cache.piece_count() == 1


# ---------------------------------------------------------------------------------------------------------
# Fix 2: ticker_lookup price-window no-lookahead on bars/splits & live daytime filings
# ---------------------------------------------------------------------------------------------------------


def test_db_price_window_no_lookahead_on_restatement_split_and_live_daytime_filing(db, monkeypatch):
    # Pin today to 2026-06-25 so 2026-06-05 is a past public-clock view
    monkeypatch.setattr(
        "domain.market_time.market_clock",
        lambda now=None: MarketClock(
            today=date(2026, 6, 25),
            night=date(2026, 6, 24),
            action_day=date(2026, 6, 25),
        ),
    )

    # --- Part A: bar restatement recorded after past asof must not leak ---
    sid_restate = _seed_security(db, "TST2", cik="0001112223", name="Test Two Corp")
    asof_past = date(2026, 6, 5)
    _seed_price(db, sid_restate, date(2026, 6, 4), 10.0)
    _seed_price(
        db,
        sid_restate,
        asof_past,
        10.0,
        recorded_at=datetime(2026, 6, 5, 22, 0, tzinfo=UTC),
    )
    # Later vendor restatement recorded 2026-06-20 (after 2026-06-05)
    _seed_price(
        db,
        sid_restate,
        asof_past,
        50.0,
        recorded_at=datetime(2026, 6, 20, 22, 0, tzinfo=UTC),
    )
    db.commit()

    app.dependency_overrides[get_conn] = lambda: db
    try:
        r_past = TestClient(app).get(
            f"/dashboards/ticker-lookup/{sid_restate}/price-window",
            params={"asof": asof_past.isoformat()},
        )
        assert r_past.status_code == 200, r_past.text
        bars_past = {b["d"]: b["close"] for b in r_past.json()["bars"]}
        assert bars_past[asof_past.isoformat()] == pytest.approx(10.0)

        # --- Part B: post-asof reverse split must not leak into past asof bars or insider buy scale ---
        sid_split = _seed_security(db, "SYN1", cik="0001112224", name="Syn One Corp")
        # Stored tape is already on post-split 10x scale (reverse split 10->1 effective 2026-06-15)
        _seed_price(db, sid_split, date(2026, 6, 3), 100.0)
        _seed_price(db, sid_split, date(2026, 6, 4), 100.0)
        _seed_price(db, sid_split, asof_past, 100.0)
        _seed_price(db, sid_split, date(2026, 6, 15), 100.0)
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO security_split ("
                "  tenant_id, security_id, key_date, effective_date, ratio_from, ratio_to, "
                "  status, confirmed_via, value_source, action, author, valid_from, recorded_at"
                ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    DEFAULT_TENANT_ID,
                    sid_split,
                    date(2026, 6, 15),
                    date(2026, 6, 15),
                    Decimal("10"),
                    Decimal("1"),
                    "confirmed",
                    "operator",
                    "both",
                    "confirm",
                    "operator",
                    date(2026, 6, 15),
                    datetime(2026, 6, 15, 13, 0, tzinfo=UTC),
                ),
            )
        # Pre-split insider buy traded at $10.00 on 2026-06-03
        append_fact(
            db,
            "fact_insider_txn",
            {
                "tenant_id": DEFAULT_TENANT_ID,
                "security_id": sid_split,
                "accession": "0001112224-26-000001",
                "txn_seq": 0,
                "insider_name": "Alex Synthetic",
                "insider_role": "CEO",
                "txn_code": "P",
                "shares": 1000.0,
                "price": 10.0,
                "usd": 10_000.0,
                "accepted": datetime(2026, 6, 4, 20, 0, tzinfo=UTC),
                "valid_from": date(2026, 6, 3),
                "recorded_at": datetime(2026, 6, 4, 21, 0, tzinfo=UTC),
            },
        )
        db.commit()

        r_split = TestClient(app).get(
            f"/dashboards/ticker-lookup/{sid_split}/price-window",
            params={"asof": asof_past.isoformat()},
        )
        assert r_split.status_code == 200, r_split.text
        split_body = r_split.json()
        split_bars = {b["d"]: b["close"] for b in split_body["bars"]}
        # On 2026-06-05 (before the 2026-06-15 10->1 split), bars are unscaled back to $10.00
        assert split_bars[asof_past.isoformat()] == pytest.approx(10.0)
        assert len(split_body["insider_buys"]) == 1
        # Insider buy matches the unscaled $10 bar (open_market), not falsely scaled 10x by the future split
        assert split_body["insider_buys"][0]["character"] == "open_market"

        # --- Part C: live daytime view (asof == current_night < today) shows daytime filing ---
        # Pin clock to Tuesday 2026-06-09 10:00 ET -> night = Monday 2026-06-08
        monkeypatch.setattr(
            "domain.market_time.market_clock",
            lambda now=None: MarketClock(
                today=date(2026, 6, 9),
                night=date(2026, 6, 8),
                action_day=date(2026, 6, 9),
            ),
        )
        sid_live = _seed_security(db, "DEVCO", cik="0001112225", name="Devco Synthetic")
        _seed_price(db, sid_live, date(2026, 6, 8), 20.0)
        # 8-K valid_from Monday 2026-06-08, recorded Tuesday 2026-06-09 13:00 UTC (09:00 ET, after 06:00 ET cap!)
        append_fact(
            db,
            "fact_corporate_event",
            {
                "tenant_id": DEFAULT_TENANT_ID,
                "security_id": sid_live,
                "form": "8-K",
                "items": ["8.01"],
                "accession": "0001112225-26-000001",
                "filed": date(2026, 6, 8),
                "source_ref": "https://www.sec.gov/Archives/edgar/data/1112225/000111222526000001/",
                "valid_from": date(2026, 6, 8),
                "recorded_at": datetime(2026, 6, 9, 13, 0, tzinfo=UTC),
            },
        )
        db.commit()

        r_live = TestClient(app).get(
            f"/dashboards/ticker-lookup/{sid_live}/price-window",
            params={"asof": "2026-06-08"},
        )
        assert r_live.status_code == 200, r_live.text
        live_body = r_live.json()
        assert [(e["d"], e["form"], e["items"]) for e in live_body["corporate_events"]] == [
            ("2026-06-08", "8-K", ["8.01"])
        ]
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------------------------------------
# Fix 3: etfs range_position ZeroDivisionError & price_flags ordering
# ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("off_high", "above_low"),
    [
        (-100.0, 10.0),
        (-150.0, 10.0),
        (-10.0, -100.0),
        (-10.0, -120.0),
    ],
)
def test_etf_range_position_guards_non_positive_denominators(off_high: float, above_low: float):
    sig = DisplaySignal(
        kind="price_range",
        label="52-week range",
        metrics=[
            DisplayMetric(key="pct_off_52w_high", label="Off 52w high", value=off_high),
            DisplayMetric(key="pct_above_52w_low", label="Above 52w low", value=above_low),
        ],
        basis=DisplayBasis(source="fact_price_eod"),
    )
    got = range_position(sig)
    assert got == Reading(None, "n/a: invalid range")


def test_etfs_router_calls_price_flags_before_per_company(monkeypatch):
    calls: list[str] = []
    fid = uuid.uuid4()
    cid = uuid.uuid4()
    tid = uuid.uuid4()
    card = Thesis(
        id=tid,
        tenant_id=DEFAULT_TENANT_ID,
        name="Synthetic ETF Theme",
        narrative="x",
        segments=[Segment(label="Core")],
        basket=[
            BasketMember(ticker="SYNETF", role="etf", security_id=fid),
            BasketMember(ticker="ACME", role="core", security_id=cid),
        ],
    )

    monkeypatch.setattr(
        etfs_router,
        "cards_as_of",
        lambda conn, asof, known_at, **kw: SimpleNamespace(
            live_count=1, cards=[card], not_yet_created=0, roster_fallback=0
        ),
    )
    monkeypatch.setattr(etfs_router, "_etf_ids", lambda conn, ids: {fid})
    monkeypatch.setattr(etfs_router, "display_members", lambda names, dash: {})

    def fake_price_flags(*args, **kwargs):
        calls.append("price_flags")
        return {}

    def fake_per_company(*args, **kwargs):
        piece = kwargs.get("piece")
        calls.append(f"per_company:{piece}")
        if piece == "etfs.fund_bundle":
            return {fid: FundBundle(closes={}, readings=FundReadings())}
        return {cid: {}}

    monkeypatch.setattr(etfs_router, "price_flags", fake_price_flags)
    monkeypatch.setattr(etfs_router, "per_company", fake_per_company)
    monkeypatch.setattr(etfs_router.master, "identity_for", lambda conn, ids: {})
    monkeypatch.setattr(etfs_router, "_iwm", lambda *a, **kw: {})

    etfs_router.read_inputs(
        object(),  # type: ignore[arg-type]
        date(2026, 6, 1),
        None,
        "record",
        workspace=DEFAULT_TENANT_ID,
    )
    assert calls[0] == "price_flags"
    assert any(c.startswith("per_company:") for c in calls[1:])


# ---------------------------------------------------------------------------------------------------------
# Fix 4: Benchmark date-window mismatches in hot_board.since_arm & daily_digest.since_fill
# ---------------------------------------------------------------------------------------------------------


def test_hot_board_since_arm_matches_exact_entry_and_last_dates_for_iwm():
    d1, d2, d3, d4, d5 = (
        date(2026, 6, 1),
        date(2026, 6, 2),
        date(2026, 6, 3),
        date(2026, 6, 4),
        date(2026, 6, 5),
    )
    # Stock starts on d2 and halts on d3; IWM trades d1..d5
    stock = [(d2, 10.0), (d3, 12.0)]
    iwm = [(d1, 90.0), (d2, 100.0), (d3, 105.0), (d4, 120.0), (d5, 130.0)]

    res = since_arm(stock, iwm, d1)
    assert res.entry_date == d2 and res.last_date == d3
    assert res.ret_pct == 20.0
    # Must match IWM over (d2, d3): 105 / 100 - 1 = +5.0%, NOT d1..d5!
    assert res.iwm_pct == 5.0

    # Missing IWM bar on stock's last_date -> iwm_pct is None (never mismatches dates)
    iwm_missing_d3 = [(d1, 90.0), (d2, 100.0), (d4, 120.0)]
    res_missing = since_arm(stock, iwm_missing_d3, d1)
    assert res_missing.ret_pct == 20.0
    assert res_missing.iwm_pct is None


def test_daily_digest_since_fill_omits_bench_pct_when_logged_fill_predates_window_start():
    asof = date(2026, 6, 5)
    window_start = date(2026, 1, 1)
    bench = Series.of({date(2026, 1, 2): 100.0, asof: 120.0})
    tape = NameTape(bars=((date(2026, 1, 2), 11.0), (asof, 15.0)), splits=())

    # Logged fill predates window_start: ret_pct computes honestly, bench_pct is None
    old_held = HeldPosition(
        security_id=uuid.uuid4(),
        opened_on=date(2025, 6, 1),
        entry_price=10.0,
        shares=100.0,
    )
    old_res = since_fill(old_held, tape, bench, asof, flag=None, window_start=window_start)
    assert old_res.status == "priced"
    assert old_res.basis == "logged_price"
    assert old_res.ret_pct == 50.0
    assert old_res.bench_pct is None

    # Logged fill on/after window_start: bench_pct computes normally
    in_window_held = HeldPosition(
        security_id=uuid.uuid4(),
        opened_on=date(2026, 1, 2),
        entry_price=10.0,
        shares=100.0,
    )
    in_res = since_fill(in_window_held, tape, bench, asof, flag=None, window_start=window_start)
    assert in_res.status == "priced"
    assert in_res.ret_pct == 50.0
    assert in_res.bench_pct == 20.0


# ---------------------------------------------------------------------------------------------------------
# Fix 5: Unhandled ValidationError on schema-drifted calls rows
# ---------------------------------------------------------------------------------------------------------


def test_db_schema_drifted_calls_rows_are_kept_as_unread_across_routers(db, caplog):
    sid = _seed_security(db, "EXMP", name="Example Synthetic Corp")
    valid_thesis = _seed_card(
        db, "Syn Valid Card", [BasketMember(ticker="EXMP", role="core", security_id=sid)]
    )
    drifted_thesis = _seed_card(
        db, "Syn Drifted Card", [BasketMember(ticker="EXMP", role="core", security_id=sid)]
    )

    d_prior = date(2026, 5, 1)
    d_curr = date(2026, 6, 5)
    calls_repo.append(db, _valid_card(valid_thesis.id, d_prior), DEFAULT_TENANT_ID)
    calls_repo.append(db, _valid_card(valid_thesis.id, d_curr), DEFAULT_TENANT_ID)

    # Insert schema-drifted JSON directly into calls for drifted_thesis (both prior and current)
    with db.cursor() as cur:
        for d_bad in (d_prior, d_curr):
            cur.execute(
                "INSERT INTO calls (tenant_id, thesis_id, asof, state, verdict, card) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    DEFAULT_TENANT_ID,
                    drifted_thesis.id,
                    d_bad,
                    "incubating",
                    "watching",
                    Json({"schema_drifted": True}),
                ),
            )
    db.commit()

    ids = [valid_thesis.id, drifted_thesis.id]
    with caplog.at_level(logging.WARNING):
        nights, prior = tlk_router.read_nights(db, ids, date(2026, 6, 1), d_curr)
        recorded = tl_router.read_recorded(db, ids, d_curr)
        in_eff = wc_router._in_effect(db, ids, d_curr)

    # each card keeps its night, so "there is one and it would not load" never reads as "no recorded call"
    assert set(nights) == set(prior) == set(recorded) == set(in_eff) == set(ids)
    assert [n.card for n in nights[drifted_thesis.id]] == [None]
    assert prior[drifted_thesis.id].card is None
    assert recorded[drifted_thesis.id] is None
    assert in_eff[drifted_thesis.id].card is None
    assert nights[valid_thesis.id][0].card is not None
    assert recorded[valid_thesis.id] is not None and in_eff[valid_thesis.id].card is not None

    warnings = [rec.message for rec in caplog.records if rec.levelno == logging.WARNING]
    assert any("ticker_lookup: unreadable calls row" in m for m in warnings)
    assert any("theme_leaderboard: unreadable calls row" in m for m in warnings)
    assert any("what_changed: unreadable calls row" in m for m in warnings)


# ---------------------------------------------------------------------------------------------------------
# Fix 6: track_record.exit_by_span weekend/holiday exit_by & live entry_i is None
# ---------------------------------------------------------------------------------------------------------


def test_track_record_exit_by_span_weekend_exit_by_and_live_missing_entry():
    # Market sessions: Mon..Fri for 6 weeks starting 2026-06-01
    market_days = tuple(
        d for i in range(45) if (d := date(2026, 6, 1) + timedelta(days=i)).weekday() < 5
    )
    market = Market(market_days, "SPY")
    asof = market_days[-1]  # 2026-07-15

    # Market.last_on_or_before
    assert market.last_on_or_before(date(2026, 6, 14)) == date(2026, 6, 12)  # Sunday -> Friday
    assert market.last_on_or_before(date(2026, 6, 12)) == date(2026, 6, 12)  # Friday -> Friday
    assert market.last_on_or_before(date(2026, 5, 1)) is None

    # 1. Weekend exit_by (Sunday 2026-06-14): stock traded through Friday 2026-06-12 then delisted.
    # Even though market.behind(2026-06-12) is True at asof=2026-07-15, the stock covered every
    # market session through exit_by -> must be "counted", not falsely "path_ended"!
    name_bars = [Bar(d, 10.0 + idx) for idx, d in enumerate(market_days) if d <= date(2026, 6, 12)]
    assert market.behind(name_bars[-1].d) is True
    span_weekend = exit_by_span(
        name_bars,
        0,
        date(2026, 6, 14),  # Sunday
        asof,
        Benchmarks({}),
        market,
    )
    assert span_weekend.status == "counted"
    assert span_weekend.end_date == date(2026, 6, 12)

    # 2. Live tape with entry_i is None (not behind the market) -> "none", not "path_ended"
    live_bars = [Bar(d, 10.0) for d in market_days]
    assert market.behind(live_bars[-1].d) is False
    span_live_no_entry = exit_by_span(
        live_bars,
        None,
        asof,
        asof,
        Benchmarks({}),
        market,
    )
    assert span_live_no_entry.status == "none"

    # 3. Behind/stale tape with entry_i is None -> still "path_ended"
    span_stale_no_entry = exit_by_span(
        name_bars,
        None,
        date(2026, 7, 10),
        asof,
        Benchmarks({}),
        market,
    )
    assert span_stale_no_entry.status == "path_ended"


# ---------------------------------------------------------------------------------------------------------
# Fix 7: ticker_lookup live daytime decisions & sparkline_of non-positive first bar
# ---------------------------------------------------------------------------------------------------------


def test_db_ticker_lookup_shows_live_daytime_decisions_on_current_night_view(db, monkeypatch):
    # Pin clock to Tuesday morning 2026-06-09: current night is Monday 2026-06-08, action day is Tuesday 2026-06-09
    pinned_clock = MarketClock(
        today=date(2026, 6, 9),
        night=date(2026, 6, 8),
        action_day=date(2026, 6, 9),
    )
    monkeypatch.setattr(tlk_router, "market_clock", lambda now=None: pinned_clock)
    monkeypatch.setattr("domain.market_time.market_clock", lambda now=None: pinned_clock)

    sid = _seed_security(db, "SYN2", cik="0001112226", name="Syn Two Corp")
    _seed_price(db, sid, date(2026, 6, 5), 10.0)
    _seed_price(db, sid, date(2026, 6, 8), 11.0)
    card = _seed_card(
        db, "Syn Live Decisions Card", [BasketMember(ticker="SYN2", role="core", security_id=sid)]
    )

    # Operator logs a fill Tuesday morning (decision_date = 2026-06-09, action_day)
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO operator_decision "
            "(tenant_id, thesis_id, security_id, action, decision_date, shares, price, recorded_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                DEFAULT_TENANT_ID,
                card.id,
                sid,
                "take",
                date(2026, 6, 9),
                50,
                11.25,
                datetime(2026, 6, 9, 14, 0, tzinfo=UTC),
            ),
        )
    db.commit()

    CACHE.clear()
    app.dependency_overrides[get_conn] = lambda: db
    try:
        # Live daytime view at Monday night (asof = 2026-06-08) must surface Tuesday's fill
        live_resp = TestClient(app).get(
            f"/dashboards/ticker-lookup/{sid}", params={"asof": "2026-06-08"}
        )
        assert live_resp.status_code == 200, live_resp.text
        live_decs = live_resp.json()["decisions"]
        assert [(d["action"], d["decision_date"]) for d in live_decs] == [("take", "2026-06-09")]

        # Past view (asof = 2026-06-05) must NOT include Tuesday's fill
        past_resp = TestClient(app).get(
            f"/dashboards/ticker-lookup/{sid}", params={"asof": "2026-06-05"}
        )
        assert past_resp.status_code == 200, past_resp.text
        assert past_resp.json()["decisions"] == []
    finally:
        app.dependency_overrides.clear()
        CACHE.clear()


def test_sparkline_of_handles_non_positive_first_bar_without_iwm():
    d1, d2, d3 = date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)
    path = DisplaySignal(
        kind="price_path",
        label="Price path",
        series=[DisplaySeries(key="close", label="Close", values=[0.0, 10.0, 12.0])],
        basis=DisplayBasis(source="fact_price_eod"),
    )
    bars = [
        {"d": d1, "close": 0.0},
        {"d": d2, "close": 10.0},
        {"d": d3, "close": 12.0},
    ]
    sp = sparkline_of(path, bars, iwm_bars=[])
    assert sp is not None
    assert sp.dates == (d1, d2, d3)
    assert sp.stock == (None, 100.0, 120.0)
    assert sp.iwm == (None, None, None)
