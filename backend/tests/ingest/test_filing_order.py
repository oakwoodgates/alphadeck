"""An original and its amendment with one filing date: every companyfacts reader takes the amendment, in
either listing order. Every company, figure and accession is made up."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from db.bitemporal import as_of
from db.session import DEFAULT_TENANT_ID
from domain.config import DEFAULT_EXTRACTOR_CONFIG as CFG
from ingest.edgar import annual_runway as ar
from ingest.edgar import extract as ex
from ingest.edgar import filing_order
from ingest.edgar.annual_shares import _latest_dei_cover
from ingest.fundamentals import (
    _label_series,
    carry_stored_acceptance,
    extract_revenue_quarters,
    extract_share_points,
    held_versions,
    plan_versions,
    select_revenue,
    store_quarters,
)

DAY = "2026-05-12"
EASTERN = timezone(timedelta(hours=-4))
Q1 = ("2026-01-01", "2026-03-31")


def _row(val, form, filed=DAY, *, start=None, end=Q1[1], accn=None):
    row = {"end": end, "val": val, "form": form, "filed": filed, "accn": accn or f"{form}-{val}"}
    return row | ({"start": start} if start else {})


def _facts(concept, rows, *, tax="us-gaap", unit="USD"):
    return {tax: {concept: {"units": {unit: rows}}}}


@pytest.fixture(params=["original first", "amendment first"])
def listed(request):
    """``listed(original, amendment)``: the two rows in one of SEC's two orders."""
    return lambda *rows: list(rows if request.param == "original first" else reversed(rows))


def test_the_rule():
    late, first, amended = _row(3, "10-K", "2026-08-01"), _row(1, "10-Q"), _row(2, "10-Q/A")
    assert filing_order.latest([first, amended, late]) is late
    assert filing_order.latest([first, amended]) is amended
    assert filing_order.earliest([late, first, amended]) is amended
    assert filing_order.first_listed([first, late, amended]) is amended
    assert filing_order.first_listed([late, first, amended]) is late  # its own day has no amendment
    twin = _row(9, "10-Q")
    assert filing_order.latest([first, twin]) is first  # nothing tells them apart: as listed
    assert filing_order.latest([{"val": 1}, {"val": 2}])["val"] == 1


def test_the_periodic_cash_and_burn_reads(listed):
    cash = "CashAndCashEquivalentsAtCarryingValue"
    facts = _facts(cash, listed(_row(100, "10-Q"), _row(90, "10-Q/A")))
    assert ex._pick_instant(facts, [("us-gaap", cash)]) == (90.0, Q1[1], cash)
    assert ex._at(facts, cash, Q1[1]) == 90.0

    ocf = "NetCashProvidedByUsedInOperatingActivities"
    quarter = listed(_row(-10, "10-Q", start=Q1[0]), _row(-12, "10-Q/A", start=Q1[0]))
    facts = _facts(ocf, quarter)
    assert ex._quarter(facts, CFG).value == -12.0
    assert ex._value_for_period(facts, ocf, *Q1) == -12.0

    # the half-year less the first quarter: the prior is the amendment's, and so is the pace's row
    half = listed(
        _row(-30, "10-Q", "2026-08-11", start=Q1[0], end="2026-06-30"),
        _row(-33, "10-Q/A", "2026-08-11", start=Q1[0], end="2026-06-30"),
    )
    q = ex._quarter(_facts(ocf, [*quarter, *half]), CFG)
    assert (q.basis, q.value) == ("derived", -21.0)
    assert ex._ytd_pace(_facts(ocf, [*quarter, *half]), q, CFG).burn_usd == 33.0


def test_an_amendment_of_another_date_is_read_as_before():
    """The rule breaks ties; a reader that takes the first listed row still does."""
    ocf = "NetCashProvidedByUsedInOperatingActivities"
    rows = [_row(-10, "10-Q", start=Q1[0]), _row(-12, "10-Q/A", "2026-06-20", start=Q1[0])]
    assert ex._quarter(_facts(ocf, rows), CFG).value == -10.0
    assert ex._value_for_period(_facts(ocf, rows), ocf, *Q1) == -10.0


def test_the_annual_reads(listed):
    year = ("2025-01-01", "2025-12-31")
    flows = listed(
        _row(-40, "20-F", start=year[0], end=year[1]),
        _row(-44, "20-F/A", start=year[0], end=year[1]),
    )
    assert ar._cf_latest_duration(flows)[0] == -44.0
    doc = {"facts": _facts("Flow", flows, tax="ifrs-full")}
    assert ar._latest_duration(ar._cf_rows(doc, (("ifrs-full", "Flow"),), duration=True)).val == -44
    held = listed(_row(5, "20-F", end=year[1]), _row(6, "20-F/A", end=year[1]))
    doc = {"facts": _facts("Cash", held, tax="ifrs-full")}
    assert ar._latest_instant(ar._cf_rows(doc, (("ifrs-full", "Cash"),), duration=False)).val == 6
    cover = listed(_row(700, "20-F"), _row(710, "20-F/A"))
    doc = {
        "facts": _facts("EntityCommonStockSharesOutstanding", cover, tax="dei", unit="shares"),
    }
    assert _latest_dei_cover(doc) == (710.0, date(2026, 3, 31))


# --- the stored series --------------------------------------------------------------------------------


def _revenue(rows):
    return {"facts": _facts("Revenues", rows)}


def _pair(listed, original=100, amendment=105):
    return listed(
        _row(original, "10-Q", start=Q1[0], accn="orig"),
        _row(amendment, "10-Q/A", start=Q1[0], accn="amend"),
    )


def test_revenue_public_on_one_night_is_the_amendments(listed):
    points = extract_revenue_quarters(_revenue(_pair(listed)))
    assert [(p.accession, p.amended) for p in points] == [("orig", False), ("amend", True)]
    planned, skipped = plan_versions({}, points)
    assert [(v.point.accession, v.point.value) for v in planned] == [("amend", 105.0)]
    assert skipped == 1


def test_revenue_public_on_two_nights_keeps_both_and_never_leaks_the_amendment(
    db, security_id, listed
):
    """The original is accepted after 17:30 ET the evening before their shared filing date."""
    points = extract_revenue_quarters(_revenue(_pair(listed)))
    at = {
        "orig": datetime(2026, 5, 11, 22, 0, tzinfo=timezone.utc),
        "amend": datetime(2026, 5, 12, 14, 0, tzinfo=timezone.utc),
    }
    points = carry_stored_acceptance(
        points, {("revenue", p.period_end, p.accession): at[p.accession] for p in points}
    )
    assert store_quarters(db, security_id, points).appended == 2
    db.commit()

    def read(day):
        rows = as_of(
            db,
            "fact_fundamentals",
            security_id=security_id,
            asof=day,
            known_at=datetime(day.year, day.month, day.day, 22, 30, tzinfo=EASTERN),
            tenant_id=DEFAULT_TENANT_ID,
            clock="public",
        )
        return max(rows, key=lambda r: r["valid_from"])["value"] if rows else None

    assert read(date(2026, 5, 10)) is None
    assert float(read(date(2026, 5, 11))) == 100.0  # the amendment is not public yet
    assert float(read(date(2026, 5, 12))) == 105.0
    assert store_quarters(db, security_id, points).appended == 0
    assert sum(h.versions for h in held_versions(db, security_id).values()) == 2


def test_a_stored_revenue_original_is_superseded_and_a_stored_share_count_is_not(
    db, security_id, listed
):
    def doc(revenue, shares):
        us = _facts("Revenues", revenue)["us-gaap"]
        us |= _facts("CommonStockSharesOutstanding", shares, unit="shares")["us-gaap"]
        return {"facts": {"us-gaap": us}}

    def store(d):
        return store_quarters(
            db, security_id, select_revenue(d).points + extract_share_points(d)
        ).appended

    shares = listed(_row(50, "10-Q", accn="orig"), _row(55, "10-Q/A", accn="amend"))
    revenue = _pair(listed)
    first = doc(
        [r for r in revenue if r["accn"] == "orig"], [r for r in shares if r["accn"] == "orig"]
    )
    assert store(first) == 2
    both = doc(revenue, shares)
    assert [p.value for p in extract_share_points(both)] == [55.0]  # what a new store would hold
    assert store(both) == 1
    held = {k[0]: h for k, h in held_versions(db, security_id).items()}
    assert (held["revenue"].versions, held["revenue"].value) == (2, 105.0)
    assert (held["shares_out_xbrl"].versions, held["shares_out_xbrl"].value) == (1, 50.0)
    assert store(both) == 0


def test_a_derived_fourth_quarter_takes_the_amended_year_and_nine_months(listed):
    year, nine = ("2025-01-01", "2025-12-31"), ("2025-01-01", "2025-09-30")
    rows = [
        *listed(
            _row(300, "10-Q", "2025-11-10", start=nine[0], end=nine[1], accn="q3"),
            _row(310, "10-Q/A", "2025-11-10", start=nine[0], end=nine[1], accn="q3a"),
        ),
        _row(400, "10-K", "2026-02-20", start=year[0], end=year[1], accn="fy"),
    ]
    (q4,) = _label_series(rows)[0]
    assert (q4.value, q4.accession, q4.amended) == (90.0, "fy", False)

    rows[2:] = listed(
        rows[2], _row(401, "10-K/A", "2026-02-20", start=year[0], end=year[1], accn="fya")
    )
    points, screened = _label_series(rows)
    assert screened == []
    (kept,), _ = plan_versions({}, points)
    assert (kept.point.value, kept.point.accession) == (91.0, "fya")
