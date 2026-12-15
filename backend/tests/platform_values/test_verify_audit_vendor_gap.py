"""``vendor-gap``: the audit's finding from a stored Massive.com reading (``platform_values.audit.vendor_gap``).

What is pinned, from direct inputs (the comparison is ``vendor_check.compare_row``'s, never a second one):

- a count shown 96 times below Massive.com's raises ``vendor-gap`` (NORMAL, must-see), the detail giving both numbers
  in the same units and the factor, saying "differs from", never "should be";
- a 1.5% gap (``differs`` at the 1% threshold) raises nothing; a row ``compare_row`` cannot compare raises nothing;
- an ADS row is compared in ADS units (the count divided by the ordinary shares per ADS): 200,000,000 ordinary at
  10 per ADS agrees with 20,000,000, and 2,000,000 is a factor of 10;
- the key: a kept ``vendor-gap`` re-raises when Massive.com's number changes or a split rescales the count as
  compared (not on a re-read of the same numbers), and a row with no ``vendor-gap`` keeps its key
  (``test_verify_audit_must_see``);
- a reading taken before a split took effect (``reading_predates_change``) raises nothing; a value the Stale
  companies tab withholds is never compared (no count is shown);
- on the database: ``audit`` reads the latest stored reading beside the split list and raises the finding.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from domain.scopes import DATA_TENANT_ID
from ingest.shares import ingest_shares_outstanding
from platform_values import audit as au
from platform_values import vendor_check as vc
from repositories import vendor_share_repo

TODAY = date(2026, 12, 6)
COUNTED = date(2026, 9, 30)


def _fact(shares, **cols) -> dict:
    return {"shares": shares, "valid_from": COUNTED, "ratified_by": "auto", **cols}


def _reading(weighted, read_on=TODAY) -> dict:
    return {"read_on": read_on, "listed": True, "weighted_shares": Decimal(weighted)}


def _gap(fact, reading, splits=()):
    check = vc.compare_row(fact, list(splits), reading, today=TODAY, threshold_pct=1.0)
    return check, au.vendor_gap(check, reading)


def test_a_count_96_times_below_massive_com_raises_vendor_gap():
    check, got = _gap(_fact(1_000_000), _reading(96_000_000))
    assert check.outcome == vc.DIFFERS and got is not None
    f, key = got
    assert (f.check, f.severity) == (au.VENDOR_GAP, au.NORMAL)
    assert "1,000,000 shares" in f.detail and "96,000,000 shares" in f.detail
    assert "differs from Massive.com's" in f.detail and "factor of 96" in f.detail
    assert "should be" not in f.detail
    assert key == "1000000|96000000"  # the count as compared and the vendor's count
    # above it too: either way
    assert _gap(_fact(96_000_000), _reading(1_000_000))[1] is not None
    assert au.VENDOR_GAP_FACTOR == 2


def test_a_small_gap_or_a_row_not_compared_raises_nothing():
    check, got = _gap(_fact(1_015_000), _reading(1_000_000))
    assert (
        check.outcome == vc.DIFFERS and check.gap_pct == 1.5 and got is None
    )  # differs, under a factor of 2
    check, got = _gap(_fact(1_999_999), _reading(1_000_000))
    assert check.outcome == vc.DIFFERS and got is None  # just under 2
    assert _gap(_fact(2_000_000), _reading(1_000_000))[1] is not None  # at 2
    # an unread ADS ratio: not comparable, never a gap
    check, got = _gap(_fact(1_000_000, ads_ratio_status="unread"), _reading(96_000_000))
    assert check.outcome == vc.NOT_COMPARABLE and got is None
    # no reading, a symbol the vendor does not list
    assert _gap(_fact(1_000_000), None)[1] is None
    assert _gap(_fact(1_000_000), {"read_on": TODAY, "listed": False})[1] is None


def test_an_ADS_row_is_compared_in_ADS_units():
    ads = dict(ads_ratio_status="known", ads_shares_per_ads=Decimal("10"))
    check, got = _gap(_fact(200_000_000, **ads), _reading(20_000_000))
    assert check.outcome == vc.AGREES and got is None  # 200,000,000 ordinary = 20,000,000 ADS
    check, got = _gap(_fact(200_000_000, **ads), _reading(2_000_000))
    assert check.outcome == vc.DIFFERS and got is not None
    f, _ = got
    assert (
        "20,000,000 ADS" in f.detail and "2,000,000 ADS" in f.detail and "factor of 10" in f.detail
    )
    assert "200,000,000" in f.detail and "10 ordinary shares per ADS" in f.detail


def _row(findings, vendor_key: str = "") -> au.AuditRow:
    r = au.AuditRow(
        security_id=UUID(int=1), ticker="ACME", fact_id=UUID(int=2), value=1_000_000, valid_from=COUNTED,
        source="10-q-cover", source_ref=None, ratified_by="auto", ads_ratio=None, ads_ratio_status=None,
    )  # fmt: skip
    r.findings = list(findings)
    r.vendor_key = vendor_key
    return r


def test_a_kept_vendor_gap_is_raised_again_only_when_massive_coms_number_changes():
    f96, key96 = au.vendor_gap(*_check_and_reading(96_000_000, TODAY))
    f96_later, key96_later = au.vendor_gap(
        *_check_and_reading(96_000_000, TODAY + timedelta(days=7))
    )
    f80, key80 = au.vendor_gap(*_check_and_reading(80_000_000, TODAY))
    kept = _row([f96, au.Finding("stale-18m", au.NORMAL, "old")], key96)
    note = kept.note()
    assert au.kept_match(kept, note)
    # read again a week later, the same number: the keep still covers it
    assert au.kept_match(
        _row([f96_later, au.Finding("stale-18m", au.NORMAL, "old")], key96_later), note
    )
    # Massive.com's number changed: raised again
    assert not au.kept_match(_row([f80, au.Finding("stale-18m", au.NORMAL, "old")], key80), note)
    # the gap is new on a row kept without it: raised again
    assert not au.kept_match(kept, _row([au.Finding("stale-18m", au.NORMAL, "old")]).note())
    # a row with no vendor-gap ignores a stray vendor key
    plain = _row([au.Finding("stale-18m", au.NORMAL, "old")])
    assert (
        plain.material_key()
        == _row([au.Finding("stale-18m", au.NORMAL, "old")], "123").material_key()
    )
    assert kept.attention == au.MUST_SEE and "Massive.com" in kept.must_see[1]


def test_a_split_that_rescales_the_stored_side_re_raises_a_keep():
    from domain.splits import ListedSplit

    reverse = ListedSplit(date(2026, 11, 2), date(2026, 11, 2), 10, 1, "confirmed")
    reading = _reading(96_000_000)
    plain = vc.compare_row(_fact(1_000_000), [], reading, today=TODAY, threshold_pct=1.0)
    scaled = vc.compare_row(_fact(1_000_000), [reverse], reading, today=TODAY, threshold_pct=1.0)
    assert scaled.split_factor == 10 and scaled.stored == 100_000
    (f1, k1), (f2, k2) = au.vendor_gap(plain, reading), au.vendor_gap(scaled, reading)
    assert k1 != k2 and k2 == "100000|96000000"
    kept = _row([f1], k1)
    assert not au.kept_match(_row([f2], k2), kept.note())
    assert "divided by the split factor 10" in f2.detail


def test_a_reading_taken_before_a_split_raises_nothing():
    from domain.splits import ListedSplit

    reverse = ListedSplit(date(2026, 11, 2), date(2026, 11, 2), 10, 1, "confirmed")
    reading = _reading(
        96_000_000, read_on=date(2026, 10, 1)
    )  # read before the split's first session
    check = vc.compare_row(_fact(1_000_000), [reverse], reading, today=TODAY, threshold_pct=1.0)
    assert (check.outcome, check.kind) == (vc.NOT_COMPARABLE, vc.KIND_READING_PREDATES_CHANGE)
    assert au.vendor_gap(check, reading) is None


def test_a_value_the_stale_tab_withholds_is_never_compared():
    from dataclasses import replace

    from domain.platform_values import derive_state

    state = derive_state(
        picked=_fact(1_000_000), candidate=None, candidate_decision=None, pinned=False
    )
    reading = _reading(96_000_000)
    shown = au.audit_vendor_check(state, [], reading, today=TODAY, threshold_pct=1.0)
    assert shown is not None and au.vendor_gap(shown, reading) is not None
    withheld = replace(state, withheld=True)
    assert au.audit_vendor_check(withheld, [], reading, today=TODAY, threshold_pct=1.0) is None
    summary = au.vendor_summary(None, reading, withheld=True)
    assert summary["outcome"] is None and "withholds" in summary["reason"]


def _check_and_reading(weighted, read_on):
    reading = _reading(weighted, read_on)
    return (
        vc.compare_row(_fact(1_000_000), [], reading, today=read_on, threshold_pct=1.0),
        reading,
    )


def test_the_audit_reads_the_stored_reading_and_raises_the_gap(db, tmp_path, pinned_today):
    ids = {}
    for t, cik, vendor in (("LOWGAP", 821, 96_000_000), ("NEAR", 822, 1_010_000)):
        sid = uuid4()
        ids[t] = sid
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (sid, DATA_TENANT_ID, t, f"{t} Corp", str(cik), date(2026, 1, 1)),
            )
        ingest_shares_outstanding(
            db, sid, shares=1_000_000, source="10-q-cover", source_ref=f"https://example.test/{t}",
            event_date=pinned_today - timedelta(days=60), ratified_by="auto", tenant_id=DATA_TENANT_ID,
        )  # fmt: skip
        vendor_share_repo.append_reading(
            db, security_id=sid, symbol=t, read_on=pinned_today, listed=True, weighted_shares=vendor
        )
    db.commit()
    before = _n(db, "vendor_share_reading")
    rep = au.audit(db, today=pinned_today, cache_dir=tmp_path / "cache", tickers=list(ids))
    assert _n(db, "vendor_share_reading") == before
    found = {r.ticker: r for r in rep.rows}
    gap = next(f for f in found["LOWGAP"].findings if f.check == au.VENDOR_GAP)
    assert "factor of 96" in gap.detail and found["LOWGAP"].attention == au.MUST_SEE
    assert found["LOWGAP"].vendor_key == "1000000|96000000"
    assert not any(f.check == au.VENDOR_GAP for f in found["NEAR"].findings)
    assert found["NEAR"].vendor["outcome"] == vc.AGREES
    doc = json.loads(json.dumps(au.to_json(rep)))
    assert {r["ticker"]: r["vendor"]["outcome"] for r in doc["rows"]} == {
        "LOWGAP": vc.DIFFERS,
        "NEAR": vc.AGREES,
    }


def _n(db, table: str) -> int:
    db.rollback()
    with db.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM {table}")  # noqa: S608 — a fixed name
        n = cur.fetchone()["n"]
    db.rollback()
    return n
