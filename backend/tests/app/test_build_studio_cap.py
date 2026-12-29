"""Build Studio's candidate-row market cap goes through the owner (``platform_values.market_cap.cap_of``): the same
ADS rule as every other cap path (``domain.ads.ads_divisor``), and the five bands of ``domain.market_cap``. Pure.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.routers import build_studio
from domain.splits import STATUS_CONFIRMED, ListedSplit
from domain.trading_days import is_scheduled_day
from platform_values import steward
from platform_values.market_cap import cap_of

CLOSE_DAY = date(2026, 11, 27)


def row(status=None, ratio=None, exact=None, changes_on=None):
    return {
        "shares": 10_000_000,
        "valid_from": date(2025, 12, 31),
        "ads_ratio": ratio,
        "ads_ratio_status": status,
        "ads_shares_per_ads": exact,
        "ads_ratio_changes_on": changes_on,
    }


def cap(sh, splits=()):
    return cap_of(close=(CLOSE_DAY, 25.0), shares=sh, splits=tuple(splits)).value


@pytest.mark.parametrize(
    "sh",
    [
        row("known"),
        row("known", ratio=0),
        row("unread"),
        row("known", ratio=2, changes_on=date(2026, 3, 3)),  # a change the list does not carry
        row("terminated", changes_on=date(2026, 12, 1)),  # a close before the termination
    ],
)
def test_whatever_the_ads_rule_withholds_is_withheld_here_too(sh):
    assert cap(sh) is None


def test_a_known_ratio_a_fraction_and_a_split_price_as_the_other_paths_do():
    assert cap(row()) == 250_000_000.0
    assert cap(row("known", ratio=5)) == 50_000_000.0
    assert cap(row("known", exact=Decimal("0.1"))) == 2_500_000_000.0
    bway = row("known", ratio=2, exact=Decimal(2), changes_on=date(2026, 3, 3))
    adss = ListedSplit(
        key_date=date(2026, 3, 3),
        effective_date=date(2026, 3, 3),
        ratio_from=Decimal(1),
        ratio_to=Decimal(2),
        status=STATUS_CONFIRMED,
    )
    # 10M ordinary / 2 per ADS on the count's date, x2 ADSs after the 2026-03-03 change: 10M ADSs x 25.0
    assert cap(bway, [adss]) == 250_000_000.0


def test_the_router_keeps_no_cap_rule_or_band_of_its_own():
    assert not hasattr(build_studio, "fallback_market_cap")
    assert not hasattr(build_studio, "_cap_tier")
    assert "mega" not in build_studio.CapTier.__args__


def _bar(db, security_id, d: date, close: float, volume: float) -> None:
    from db.bitemporal import append_fact
    from db.session import DEFAULT_TENANT_ID

    append_fact(
        db,
        "fact_price_eod",
        {
            "tenant_id": DEFAULT_TENANT_ID,
            "security_id": security_id,
            "d": d,
            "close": close,
            "volume": volume,
            "valid_from": d,
        },
    )


def test_the_20_day_dollar_volume_is_the_volume_regime_member_s(db, security_id):
    """Under 20 volume bars there is no 20-day figure, and the note says why; at 20 it is the member's mean."""
    from datetime import timedelta

    asof = date(2026, 7, 1)
    span = (asof - timedelta(days=n) for n in range(1, 40))
    # weekdays before the as-of, Juneteenth left out (a market holiday)
    days = sorted(d for d in span if d.weekday() < 5 and d != date(2026, 6, 19))[-20:]
    for d in days[:5]:
        _bar(db, security_id, d, 10.0, 1_000.0)
    db.commit()
    read = build_studio._batch_price_and_adv(db, [security_id], asof)[security_id]
    assert read["adv_20d_usd"] is None and read["adv_20d_note"] == "n/a: 5/20 volume bars"
    for d in days[5:]:
        _bar(db, security_id, d, 10.0, 1_000.0)
    db.commit()
    read = build_studio._batch_price_and_adv(db, [security_id], asof)[security_id]
    assert read["adv_20d_usd"] == 10_000.0 and read["adv_20d_note"] is None


def _inbox_row(
    db, security_id, monkeypatch, flag: str | None, *, priced: bool = True, withhold: bool = False
):
    """One Inbox candidate with a $50B cap on file, read through ``_enrich_candidates`` with ``flag`` as its price
    data flags' reason (``price_flag_reasons`` stubbed: the flag rules are tested where they live).
    """
    import uuid
    from datetime import datetime, timedelta, timezone

    from db.session import DEFAULT_TENANT_ID
    from domain.market_time import market_today
    from domain.thesis import Thesis
    from ingest.shares import ingest_shares_outstanding
    from repositories.candidate_repo import ThesisCandidate

    asof = market_today()  # today: the live (record-clock) Inbox read
    ingest_shares_outstanding(
        db,
        security_id,
        shares=10_000_000_000,
        source="annual-cover",
        source_ref="https://sec.gov/10k",
        # a count is withheld only past the age limit
        event_date=asof - timedelta(days=700) if withhold else date(2025, 12, 31),
        ratified_by="operator",
    )
    # the session before today's: a bar dated a market holiday is no price
    session = next(d for n in range(1, 10) if is_scheduled_day(d := asof - timedelta(days=n)))
    if priced:
        _bar(db, security_id, session, 5.0, 1_000_000.0)
    db.commit()
    if withhold:
        steward.stale_decide(
            db,
            security_id,
            action="withhold",
            reason="deregistered",
            note="too old",
            by="s@q.test",
        )
        db.commit()
    flags = {security_id: flag} if flag is not None else {}
    monkeypatch.setattr(build_studio, "price_flag_reasons", lambda *a, **k: dict(flags))
    thesis = Thesis(id=uuid.uuid4(), tenant_id=DEFAULT_TENANT_ID, name="t", narrative="n")
    now = datetime.now(timezone.utc)
    cand = ThesisCandidate(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        thesis_id=thesis.id,
        security_id=security_id,
        ticker="DEVCO",
        company_name="Devco",
        state="inbox",
        triage_tier=1,
        discovery_sources=["efts"],
        matched_terms=["widget"],
        operating_hits=4,
        latest_filing_date=asof - timedelta(days=5),
        evidence_json={"matched_signal_terms": ["widget"], "grounded": True},
        fit_summary="makes widgets",
        first_seen_at=now,
        updated_at=now,
    )
    (row,) = build_studio._enrich_candidates(db, thesis, [cand], asof=asof)
    return row


@pytest.mark.parametrize("priced", [True, False])
def test_a_withheld_share_count_says_so_with_or_without_a_price(
    db, security_id, monkeypatch, priced
):
    row = _inbox_row(db, security_id, monkeypatch, None, priced=priced, withhold=True)
    assert row.market_cap_usd is None and row.market_cap_gap == "withheld"
    assert "the steward withheld it" in row.market_cap_note


def test_a_stated_large_cap_sits_in_1b(db, security_id, monkeypatch):
    row = _inbox_row(db, security_id, monkeypatch, None)
    assert row.market_cap_usd == 50_000_000_000.0 and row.market_cap_gap is None
    assert row.sub_tier == "1b"


def test_a_cap_a_price_flag_withholds_is_no_cap_in_the_inbox_split(db, security_id, monkeypatch):
    """A withheld cap carries no number: the row says withheld and why, and the split reads no cap, so 1A."""
    # the same row unflagged has a cap, so the flag is what withholds it
    assert _inbox_row(db, security_id, monkeypatch, None).market_cap_usd == 50_000_000_000.0
    row = _inbox_row(db, security_id, monkeypatch, "price feed stopped")
    assert row.market_cap_usd is None and row.cap_tier is None
    assert row.market_cap_gap == "flagged"
    assert row.market_cap_note == "The cap is withheld: price feed stopped."
    assert row.sub_tier == "1a"
