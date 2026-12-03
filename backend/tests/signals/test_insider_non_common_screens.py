"""The non-common-security and above-the-day's-high insider screens (rule
``2026-12-insider-non-common-and-above-high``), on REAL filings where they exist and on direct-input contracts
where a fact the screen reads (a day's high) has no real fixture.

Real filings (``tests/fixtures/edgar``, named by accession and shape):

- ``form4_common_cluster_0000912282-26-000833.xml`` — five open-market common buys, 2026-06-11/12.
- ``form4_preferred_placement_0000912282-26-000910.xml`` — the same filer group's 16,700 shares of "Series D
  Convertible Preferred Stock" at $1,000 on 2026-06-30 (a $16.7M private placement), common trading near $7.
- ``form4_par_preferred_0000897069-26-001838.xml`` — an officer's 40,000 shares of "9.25% Series B Cumulative
  Redeemable Preferred Stock" at its $25 par, 2026-10-08.

Each test ingests the filings into the per-worktree test database through the real ``ingest_form4`` and reads them
through the live point-in-time view, the same read the nightly call uses.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from db.session import DEFAULT_TENANT_ID
from domain.config import DEFAULT_CONFIG
from domain.insider_instrument import OTHER_SECURITY
from ingest.edgar.form4 import ingest_form4, parse_form4
from signals import insider_conviction, insider_sell
from signals.base import PointInTimeData
from signals.display import insider_flow

FAR = datetime(2100, 1, 1, tzinfo=timezone.utc)
FIX = Path(__file__).resolve().parents[1] / "fixtures" / "edgar"
COMMON = ("0000912282-26-000833", "form4_common_cluster_0000912282-26-000833.xml")
PLACEMENT = ("0000912282-26-000910", "form4_preferred_placement_0000912282-26-000910.xml")
PAR_PREFERRED = ("0000897069-26-001838", "form4_par_preferred_0000897069-26-001838.xml")


def _xml(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def _issuer_cik(name: str) -> str:
    return parse_form4(_xml(name))[0]["issuer_cik"]


def _security(db, ticker: str, cik: str) -> uuid.UUID:
    """A master row carrying the filing's REAL issuer CIK (the other-issuer screen reads it) and a placeholder
    ticker (the screens never read the ticker)."""
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik, f"{ticker} (fixture)", "2020-01-01"),
        )
    db.commit()
    return sid


def _ingest(db, sid: uuid.UUID, *filings: tuple[str, str]) -> None:
    for acc, name in filings:
        ingest_form4(db, sid, _xml(name), acc)
    db.commit()


def _pit(db, sid: uuid.UUID, asof: date) -> PointInTimeData:
    return PointInTimeData(db, asof=asof, known_at=FAR, basket=[sid], workspace=DEFAULT_TENANT_ID)


def _common_usd() -> float:
    """The common cluster's dollar total, summed from the real filing (shares x price per row)."""
    return sum(r["usd"] for r in parse_form4(_xml(COMMON[1])) if r["txn_code"] == "P")


# --- the placement on the common line: the golden ------------------------------------------------------------


@pytest.fixture
def placement_line(db):
    sid = _security(db, "TSTA", _issuer_cik(COMMON[1]))
    _ingest(db, sid, COMMON, PLACEMENT)
    return sid


def test_the_common_cluster_counts_its_own_buys(db, placement_line):
    """Before the placement, the five common buys (one 10% holder, so a flip) fire on their own dollars."""
    common = _common_usd()
    # 24,224@6.99 + 9,662@7.19 + 10,000@7.05 + 8@7.62 + 25,776@7.33
    assert round(common, 2) == 498294.58
    asof = date(2026, 6, 15)
    ev = insider_conviction.detect(_pit(db, placement_line, asof), placement_line, asof)
    assert ev is not None
    assert f"1 insider bought ${common:,.0f} open-market (code P) across 5 txns" in ev.label
    assert {p.ref for p in ev.provenance} == {COMMON[0]}


def test_on_the_placement_night_the_preferred_no_longer_makes_a_cluster(db, placement_line):
    """On the placement night the pre-rule reading (the title unread, as on a row stored before 0041) fired a
    $17.2M cluster anchored on the placement; with the screen the placement leaves the total and the common
    buys alone are past their 18-day flip window, so nothing fires."""
    asof = date(2026, 6, 30)
    pit = _pit(db, placement_line, asof)
    rows = [{**r, "security_title": None} for r in pit.insider_txns(placement_line)]
    before = insider_conviction.score(rows, placement_line, asof, DEFAULT_CONFIG)
    assert before is not None
    assert f"bought ${_common_usd() + 16_700_000:,.0f} open-market" in before.label
    assert insider_conviction.detect(pit, placement_line, asof) is None


def test_a_screened_row_inside_the_cluster_is_named():
    rows = [
        _buy(10.0, shares=5_000.0, insider_name="A"),
        _buy(
            1_000.0,
            shares=100.0,
            insider_name="B",
            accession="0000000000-26-000002",
            security_title="Series D Convertible Preferred Stock",
        ),
    ]
    ev = insider_conviction.score(rows, uuid.uuid4(), date(2026, 3, 2), DEFAULT_CONFIG)
    assert ev is not None
    assert "bought $50,000 open-market" in ev.label
    assert "; 1 non-common-security txn ($100,000) screened" in ev.label
    assert {p.ref for p in ev.provenance} == {"0000000000-26-000001"}


def test_the_rows_stay_stored(db, placement_line):
    with db.cursor() as cur:
        cur.execute(
            "SELECT accession, security_title FROM fact_insider_txn WHERE security_id = %s",
            (placement_line,),
        )
        rows = cur.fetchall()
    assert len(rows) == 6
    assert sum(1 for r in rows if r["accession"] == PLACEMENT[0]) == 1


def test_the_display_flow_and_the_chart_agree_with_the_call(db, placement_line):
    asof = date(2026, 6, 30)
    sig = insider_flow.display(_pit(db, placement_line, asof), placement_line, asof)
    metrics = {m.key: m.value for m in sig.metrics}
    assert metrics["buy_usd"] == round(_common_usd(), 2)
    assert metrics["buy_count"] == 5
    assert "set aside 1 non-common-security txn (~$16.7M)" in sig.basis.note
    rows = _pit(db, placement_line, asof).insider_txns(placement_line)
    chars = {r["accession"]: insider_flow._screen(r, {}, None) for r in rows}
    assert chars[PLACEMENT[0]] == OTHER_SECURITY
    assert chars[COMMON[0]] == insider_flow.OPEN_MARKET


# --- the par preferred: screened by its title, with no price bar at all --------------------------------------


def test_a_par_preferred_buy_is_screened_by_title_without_any_bar(db):
    sid = _security(db, "TSTB", _issuer_cik(PAR_PREFERRED[1]))
    _ingest(db, sid, PAR_PREFERRED)
    asof = date(2026, 10, 8)
    pit = _pit(db, sid, asof)
    assert pit.price_history(sid) == []  # no bar: the price screens cannot judge it
    assert insider_conviction.detect(pit, sid, asof) is None
    # the same row with its title unread is a $1M senior buy that fires: the title is what screens it
    rows = [{**r, "security_title": None} for r in pit.insider_txns(sid)]
    ev = insider_conviction.score(rows, sid, asof, DEFAULT_CONFIG)
    assert ev is not None and "bought $1,000,000 open-market" in ev.label


# --- above the day's high: direct-input contracts (no real bar fixture exists) ---------------------------------


def _buy(price: float, shares: float = 1_000.0, **extra) -> dict:
    return {
        "txn_code": "P",
        "valid_from": date(2026, 3, 2),
        "price": price,
        "shares": shares,
        "usd": price * shares,
        "insider_name": "A",
        "insider_role": "Director",
        "accession": "0000000000-26-000001",
        "security_title": "Common Stock",
        **extra,
    }


HIGHS = {date(2026, 3, 2): 10.0}


@pytest.mark.parametrize(
    ("price", "set_aside"),
    [(20.0, False), (20.01, True), (9.0, False), (1_000.0, True)],
)
def test_the_above_high_boundary_is_strictly_more_than_double(price, set_aside):
    assert DEFAULT_CONFIG.insider_offmarket_above_high_frac == 1.0
    assert insider_conviction._is_above_day_high(_buy(price), HIGHS, DEFAULT_CONFIG) is set_aside
    assert insider_flow._is_above_day_high(_buy(price), HIGHS) is set_aside


def test_above_high_keeps_a_buy_with_no_bar_or_no_price():
    assert not insider_conviction._is_above_day_high(_buy(1_000.0), {}, DEFAULT_CONFIG)
    assert not insider_conviction._is_above_day_high(
        {**_buy(1_000.0), "price": None}, HIGHS, DEFAULT_CONFIG
    )


def test_above_high_puts_the_price_on_the_tape_scale_first():
    # a 1-for-10 reverse split after the trade: the tape is restated UP, the as-traded $1.50 reads $15 (kept)
    assert not insider_conviction._is_above_day_high(
        _buy(1.5), {date(2026, 3, 2): 14.0}, DEFAULT_CONFIG, price_scale=lambda d: 10.0
    )
    # a 3-for-1 forward split ON the list: the as-traded $45 reads $15 against a $14 high (kept)
    assert not insider_conviction._is_above_day_high(
        _buy(45.0), {date(2026, 3, 2): 14.0}, DEFAULT_CONFIG, price_scale=lambda d: 1 / 3
    )
    # the same split MISSING from the list: $45 against $14 reads above double the high (the named residual)
    assert insider_conviction._is_above_day_high(
        _buy(45.0), {date(2026, 3, 2): 14.0}, DEFAULT_CONFIG
    )


def test_an_above_high_buy_leaves_the_cluster_and_is_named():
    rows = [
        _buy(10.0, shares=5_000.0, insider_name="A"),
        _buy(1_000.0, shares=100.0, insider_name="B", accession="0000000000-26-000002"),
    ]
    ev = insider_conviction.score(
        rows, uuid.uuid4(), date(2026, 3, 2), DEFAULT_CONFIG, day_highs=HIGHS
    )
    assert ev is not None
    assert "bought $50,000 open-market" in ev.label
    assert "; 1 above-day's-high txn ($100,000) set aside" in ev.label
    # without the high the buy counts (recall-safe: no bar, no screen)
    ev = insider_conviction.score(rows, uuid.uuid4(), date(2026, 3, 2), DEFAULT_CONFIG)
    assert ev is not None and "bought $150,000 open-market" in ev.label


def test_the_display_sets_an_above_high_buy_aside_and_says_so():
    rows = [_buy(10.0, shares=5_000.0), _buy(1_000.0, shares=100.0, insider_name="B")]
    sig = insider_flow.compute(rows, date(2026, 3, 2), day_highs=HIGHS)
    metrics = {m.key: m.value for m in sig.metrics}
    assert metrics["buy_usd"] == 50_000.0
    assert "above-the-day's-high" in sig.basis.note
    assert insider_flow._screen(rows[1], {}, None, day_highs=HIGHS) == insider_flow.ABOVE_HIGH


# --- the sell side and the display's sells: the title screen -------------------------------------------------


def _sale(title: str, name: str, usd: float = 400_000.0, seq: int = 1) -> dict:
    return {
        "txn_code": "S",
        "valid_from": date(2026, 3, 2),
        "price": 20.0,
        "shares": usd / 20.0,
        "usd": usd,
        "insider_name": name,
        "insider_role": "Chief Executive Officer",
        "accession": f"0000000000-26-{seq:06d}",
        "security_title": title,
        "aff_10b5_1": False,
    }


def test_a_preferred_sale_is_screened_out_of_the_sell_cluster_and_named():
    common = [_sale("Common Stock", "A", seq=1), _sale("Common Stock", "B", seq=2)]
    preferred = _sale("Series A Preferred Stock", "C", usd=900_000.0, seq=3)
    assert insider_sell._screen(preferred, {}, None, DEFAULT_CONFIG) == OTHER_SECURITY
    ev = insider_sell.score([*common, preferred], uuid.uuid4(), date(2026, 3, 2), DEFAULT_CONFIG)
    assert ev is not None
    assert "sold $800,000 open-market (code S) across 2 txns" in ev.label
    assert "; 1 non-common-security txn ($900,000) screened" in ev.label
    detail = ev.provenance[0].detail
    assert detail["other_security_screened"] == 1
    assert detail["other_security_screened_usd"] == 900_000.0


def test_a_sell_cluster_without_one_keeps_its_exact_detail():
    common = [_sale("Common Stock", "A", seq=1), _sale("Common Stock", "B", seq=2)]
    ev = insider_sell.score(common, uuid.uuid4(), date(2026, 3, 2), DEFAULT_CONFIG)
    assert "other_security_screened" not in ev.provenance[0].detail
    assert "non-common-security" not in ev.label


def test_the_display_flow_leaves_a_preferred_sale_out_and_names_it():
    rows = [_sale("Common Stock", "A", seq=1), _sale("Notes due 2030", "B", usd=900_000.0, seq=2)]
    sig = insider_flow.compute(rows, date(2026, 3, 2))
    metrics = {m.key: m.value for m in sig.metrics}
    assert metrics["sell_usd"] == 400_000.0
    assert metrics["sell_count"] == 1
    assert "set aside 1 non-common-security txn (~$900K)" in sig.basis.note


# --- the chart's buy character for the foreign ordinary line (it was missing) --------------------------------


def test_a_foreign_ordinary_buy_carries_its_character_and_still_counts_in_the_flow():
    row = _buy(60.0, security_title="Common Shares (9999.TW)", issuer_foreign_symbol="9999.TW")
    assert insider_flow._screen(row, {}, None) == insider_flow.FOREIGN_ORDINARY
    assert insider_flow._is_open_market_buy(
        row, {}
    )  # labeled, not set aside (the self-filing posture)
    assert insider_conviction._is_foreign_ordinary(row)  # the call screens it


# --- the display mirror constants are pinned to the call's dials -----------------------------------------------


def test_the_display_mirror_constants_equal_the_call_dials():
    assert insider_flow.OFFMARKET_BELOW_LOW_FRAC == DEFAULT_CONFIG.insider_offmarket_below_low_frac
    assert (
        insider_flow.OFFMARKET_ABOVE_HIGH_FRAC == DEFAULT_CONFIG.insider_offmarket_above_high_frac
    )
    assert insider_flow.MAX_PLAUSIBLE_TXN_USD == DEFAULT_CONFIG.insider_max_plausible_txn_usd
