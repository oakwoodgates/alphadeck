"""The steward's VENDOR SHARE EVIDENCE on the Admin reads (``docs/VENDOR_SHARE_CHECK.md``, "Where it shows"), proven
with REAL sign-ins (the ``world`` of ``test_admin_platform_values_queue_api.py``).

- ``vendor_check`` on every queue row and on the company read's share count: the latest stored reading and two
  comparisons (the count shown; the candidate awaiting the steward), in each state: agrees, differs, ADS units, not
  comparable, no count, not listed; no stored reading = null; the cash-and-burn value never carries one.
- ``GET /admin/platform-values/vendor-disagrees``: the companies whose count shown differs, largest absolute gap
  first; the header numbers add up; a plain user gets the siblings' refusal; nothing is written; a company leaves
  the list the moment its value is fixed.
- ``filing_search`` inside ``vendor_check``: the stored search of the reading's own count in the company's SEC
  filings (found with a link to each document, not found, not searched), null when that count was never searched.
- The number of SQL statements per request does not grow with the number of companies (both routes).

The counts are the pilot's measured pairs (PCG, NKE, API; ``tests/platform_values/test_vendor_check.py``), given as
direct inputs. DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

# ruff: noqa: F811 — ``world`` is the queue proof's fixture, imported and taken by name
from __future__ import annotations

import time
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from domain.market_time import market_tz
from domain.scopes import DATA_TENANT_ID
from ingest.shares import ingest_shares_outstanding
from repositories import platform_value_repo as repo
from repositories import split_repo, vendor_share_repo
from tests.app.test_admin_platform_values_queue_api import (  # noqa: F401 — ``world`` is a fixture
    QUEUE,
    _card,
    _company,
    _statements,
    world,
)

DISAGREES = "/admin/platform-values/vendor-disagrees"
TABLES = (
    "vendor_share_reading",
    "vendor_share_filing_search",
    "fact_shares_outstanding",
    "extraction_candidate",
    "platform_value_decision",
    "value_flag",
)
PCG_STORED, PCG_VENDOR = (
    2_680_110_496,
    2_202_429_703,
)  # the stored count is 477,680,793 higher: 21.69%
NKE = 1_485_308_829  # stored and vendor equal
API_ORDINARY, API_VENDOR_ADS = 338_199_144, 84_549_786  # 4 ordinary shares per ADS


def _shares(db, sid: uuid.UUID, shares: int, counted: date, **cols) -> None:
    ingest_shares_outstanding(
        db,
        sid,
        shares=shares,
        source="cover",
        source_ref=f"https://www.sec.gov/Archives/edgar/data/7/{sid}.htm",
        event_date=counted,
        ratified_by="auto",
        tenant_id=DATA_TENANT_ID,
        recorded_at=datetime.now(timezone.utc) - timedelta(hours=1),
        **cols,
    )
    db.commit()


def _candidate(db, sid: uuid.UUID, shares: int | None, counted: date) -> uuid.UUID:
    cid = repo.append_candidate(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        outcome="flag",
        flags=["dual-class"],
        source="cover",
        source_ref=f"https://www.sec.gov/Archives/edgar/data/7/{sid}-cand.htm",
        event_date=counted,
        shares=shares,
        located_passages=[],
    )
    db.commit()
    return cid


def _reading(db, sid: uuid.UUID, symbol: str, read_on: date, shares: int | None, **cols) -> None:
    fields = {"listed": True, "type": "CS", "active": True, "weighted_shares": shares, **cols}
    assert vendor_share_repo.append_reading(
        db, security_id=sid, symbol=symbol, read_on=read_on, **fields
    )
    db.commit()


def _counts(db) -> dict[str, int]:
    db.rollback()
    out = {}
    with db.cursor() as cur:
        for t in TABLES:
            cur.execute(f"SELECT count(*) AS n FROM {t}")  # noqa: S608 — a fixed list
            out[t] = cur.fetchone()["n"]
    db.rollback()
    return out


@pytest.fixture
def scene(world, db):
    """Eight companies, each on a card and in the queue through a waiting share-count candidate.

    ======  ============================  =========================  ==========================================
    ticker  count shown                   latest reading             candidate (newer, pending or awaiting)
    ======  ============================  =========================  ==========================================
    AGR     NKE's                         NKE's (equal)              no count offered -> no candidate comparison
    DIF     PCG's stored                  PCG's vendor               the vendor's own count -> agrees
    ADS     API's ordinary, 4 per ADS     API's, in ADS units        PCG's stored -> differs
    UNR     a count, ADS ratio unread     a count                    a count -> compared (the candidate is 1:1)
    NOC     a count                       listed, no count           a count -> no_reading
    NOL     a count                       not listed                 a count -> no_reading
    NEV     a count                       never read                 a count -> the object is null
    AWT     none (awaiting the steward)   PCG's vendor               the vendor's own count -> agrees
    ======  ============================  =========================  ==========================================
    """
    asof = world["asof"]
    counted, newer, read = (
        asof - timedelta(days=60),
        asof - timedelta(days=20),
        asof - timedelta(days=1),
    )
    ids = {t: _company(db, t) for t in ("AGR", "DIF", "ADS", "UNR", "NOC", "NOL", "NEV", "AWT")}
    _card(world, db, "a", [(sid, "Fuel") for sid in ids.values()])
    _shares(db, ids["AGR"], NKE, counted)
    _shares(db, ids["DIF"], PCG_STORED, counted)
    _shares(
        db,
        ids["ADS"],
        API_ORDINARY,
        counted,
        ads_ratio_status="known",
        ads_shares_per_ads=Decimal("4"),
    )
    _shares(db, ids["UNR"], 84_549_786, counted, ads_ratio_status="unread")
    for t in ("NOC", "NOL", "NEV"):
        _shares(db, ids[t], 50_000_000, counted)
    _candidate(db, ids["AGR"], None, newer)
    _candidate(db, ids["DIF"], PCG_VENDOR, newer)
    _candidate(db, ids["ADS"], PCG_STORED, newer)
    _candidate(db, ids["UNR"], 84_549_786, newer)
    for t in ("NOC", "NOL", "NEV"):
        _candidate(db, ids[t], 50_000_000, newer)
    _candidate(db, ids["AWT"], PCG_VENDOR, newer)
    _reading(db, ids["AGR"], "AGR", read, NKE)
    _reading(
        db, ids["DIF"], "DIF", read - timedelta(days=7), 1
    )  # an older reading: the latest wins
    _reading(db, ids["DIF"], "DIF", read, PCG_VENDOR)
    _reading(db, ids["ADS"], "ADS", read, API_VENDOR_ADS, type="ADRC")
    _reading(db, ids["UNR"], "UNR", read, 84_549_786)
    _reading(db, ids["NOC"], "NOC", read, None, type="ADRC")
    _reading(db, ids["NOL"], "NOL", read, None, listed=False, type=None, active=None)
    _reading(db, ids["AWT"], "AWT", read, PCG_VENDOR)
    return {"ids": ids, "read": read}


def _queue(world) -> dict[str, dict]:
    r = world["s"].get(QUEUE, params={"limit": 200})
    assert r.status_code == 200, r.text
    return {i["ticker"]: i for i in r.json()["items"]}


def test_every_queue_row_carries_the_reading_and_both_comparisons(world, db, scene):
    before = _counts(db)
    rows = _queue(world)
    assert set(rows) == set(scene["ids"])

    agr = rows["AGR"]["vendor_check"]
    assert agr["vendor"] == "Massive.com"
    assert (agr["symbol"], agr["read_on"]) == ("AGR", scene["read"].isoformat())
    assert (agr["listed"], agr["type"], agr["active"]) == (True, "CS", True)
    assert agr["weighted_shares"] == NKE
    assert agr["threshold_pct"] == 1.0
    assert agr["shown"] == {
        "outcome": "agrees",
        "stored_shares": NKE,
        "shares_per_ads": None,
        "split_factor": 1.0,
        "stored_in_vendor_units": NKE,
        "gap_pct": 0.0,
        "kind": None,
        "reason": None,
    }
    assert agr["candidate"] is None  # its candidate offers no count: nothing to compare

    dif = rows["DIF"]["vendor_check"]
    assert dif["weighted_shares"] == PCG_VENDOR  # the latest reading, not the older one
    assert dif["shown"]["outcome"] == "differs"
    assert dif["shown"]["stored_in_vendor_units"] == PCG_STORED
    assert dif["shown"]["gap_pct"] == pytest.approx(21.6888, abs=1e-3)
    assert dif["candidate"]["outcome"] == "agrees"
    assert dif["candidate"]["gap_pct"] == 0.0

    ads = rows["ADS"]["vendor_check"]
    assert (ads["weighted_shares"], ads["type"]) == (API_VENDOR_ADS, "ADRC")
    assert ads["shown"]["outcome"] == "agrees"
    assert ads["shown"]["stored_in_vendor_units"] == API_VENDOR_ADS  # 338,199,144 / 4
    assert (
        ads["shown"]["stored_shares"] == API_ORDINARY
    )  # the count as stored, the number the page shows
    assert ads["shown"]["shares_per_ads"] == 4.0
    assert ads["candidate"]["outcome"] == "differs"  # the candidate states no ADS ratio: 1:1
    assert ads["candidate"]["shares_per_ads"] is None

    unr = rows["UNR"]["vendor_check"]
    assert unr["shown"]["outcome"] == "not_comparable"
    assert unr["shown"]["kind"] == "unread"
    assert unr["shown"]["reason"]
    assert unr["shown"]["stored_in_vendor_units"] is None and unr["shown"]["gap_pct"] is None
    assert unr["shown"]["stored_shares"] is None and unr["shown"]["split_factor"] is None
    assert unr["candidate"]["outcome"] == "agrees"

    noc = rows["NOC"]["vendor_check"]
    assert (noc["listed"], noc["weighted_shares"], noc["type"]) == (True, None, "ADRC")
    assert (noc["shown"]["outcome"], noc["shown"]["kind"]) == ("no_reading", "no_count")
    assert (noc["candidate"]["outcome"], noc["candidate"]["kind"]) == ("no_reading", "no_count")

    nol = rows["NOL"]["vendor_check"]
    assert (nol["listed"], nol["weighted_shares"], nol["type"], nol["active"]) == (
        False,
        None,
        None,
        None,
    )
    assert (nol["shown"]["outcome"], nol["shown"]["kind"]) == ("no_reading", "not_listed")

    assert rows["NEV"]["vendor_check"] is None  # never read: no object, never an agreement

    awt = rows["AWT"]["vendor_check"]
    assert (awt["shown"]["outcome"], awt["shown"]["kind"]) == ("not_comparable", "no_stored_count")
    assert awt["candidate"]["outcome"] == "agrees"
    assert _counts(db) == before  # a read: nothing written


def _listed_split(db, sid: uuid.UUID, first_session: date, ratio_from: int, ratio_to: int) -> None:
    """An announced split on the list, in force from its first session (``ratio_from`` old shares become ``ratio_to``)."""
    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=sid,
        key_date=first_session,
        values={
            "effective_date": first_session,
            "ratio_from": ratio_from,
            "ratio_to": ratio_to,
            "status": "announced",
            "value_source": "sec",
            "sec_accession": f"0000000007-26-{first_session:%m%d}{ratio_from:02d}",
            "sec_form": "8-K",
            "sec_filed": first_session - timedelta(days=5),
            "sec_effective_date": first_session,
            "sec_date_kind": "trading",
            "sec_ratio_from": ratio_from,
            "sec_ratio_to": ratio_to,
            "note": "a listed split",
            "valid_from": first_session - timedelta(days=5),
        },
        action=split_repo.ACTION_DETECT,
        author=split_repo.AUTHOR_DETECT,
    )
    db.commit()


def test_a_converted_count_carries_the_count_as_stored_and_each_factor(world, db):
    """The reviewer's scenarios. ``stored_in_vendor_units`` is a CONVERTED count; the count as stored and each
    factor ride beside it, so the screen never labels the converted number as the value shown."""
    asof = world["asof"]
    counted, filed = asof - timedelta(days=60), asof - timedelta(days=45)
    split_day, read = asof - timedelta(days=30), asof - timedelta(days=1)
    accepted = datetime(filed.year, filed.month, filed.day, 21, 0, tzinfo=timezone.utc)
    ids = {t: _company(db, t) for t in ("FMSX", "SPLD", "SPLE", "BOTH", "PLAIN", "LATE")}
    _card(world, db, "a", [(sid, "Fuel") for sid in ids.values()])
    ads_half = {"ads_ratio_status": "known", "ads_shares_per_ads": Decimal("0.5")}
    # (i) an ADS of half a share, a candidate waiting
    _shares(db, ids["FMSX"], 259_509_365, counted, **ads_half)
    _candidate(db, ids["FMSX"], 500_000_000, asof - timedelta(days=20))
    _reading(db, ids["FMSX"], "FMSX", read, 500_000_000, type="ADRC")
    # (ii) and (iii): a 10-for-1 split listed since the count; the vendor's count differs, then equals
    for t, vendor in (("SPLD", 990_000_000), ("SPLE", 1_000_000_000)):
        _shares(db, ids[t], 100_000_000, counted, filing_accepted=accepted)
        _listed_split(db, ids[t], split_day, 1, 10)
        _reading(db, ids[t], t, read, vendor)
    # an ADS ratio and a 1-for-10 reverse split together
    _shares(db, ids["BOTH"], 2_595_093_650, counted, filing_accepted=accepted, **ads_half)
    _listed_split(db, ids["BOTH"], split_day, 10, 1)
    _reading(db, ids["BOTH"], "BOTH", read, 519_018_730, type="ADRC")
    # no conversion
    _shares(db, ids["PLAIN"], PCG_STORED, counted)
    _reading(db, ids["PLAIN"], "PLAIN", read, PCG_VENDOR)
    # a split whose first session is after the reading: not compared until the next read
    _shares(db, ids["LATE"], 100_000_000, counted, filing_accepted=accepted)
    _reading(db, ids["LATE"], "LATE", asof - timedelta(days=3), 100_000_000)
    _listed_split(db, ids["LATE"], asof - timedelta(days=2), 10, 1)

    got = {
        t: world["s"].get(f"/admin/platform-values/{sid}").json()["shares"]["vendor_check"]
        for t, sid in ids.items()
    }

    def terms(c: dict) -> tuple:
        return (
            c["outcome"],
            c["stored_shares"],
            c["shares_per_ads"],
            c["split_factor"],
            c["stored_in_vendor_units"],
        )

    assert terms(got["FMSX"]["shown"]) == ("differs", 259_509_365, 0.5, 1.0, 519_018_730)
    assert got["FMSX"]["shown"]["gap_pct"] == pytest.approx(3.803746)
    assert terms(got["FMSX"]["candidate"]) == ("agrees", 500_000_000, None, 1.0, 500_000_000)
    assert terms(got["SPLD"]["shown"]) == ("differs", 100_000_000, None, 0.1, 1_000_000_000)
    assert got["SPLD"]["shown"]["gap_pct"] == pytest.approx(1.010101)
    assert terms(got["SPLE"]["shown"]) == ("agrees", 100_000_000, None, 0.1, 1_000_000_000)
    assert terms(got["BOTH"]["shown"]) == ("agrees", 2_595_093_650, 0.5, 10.0, 519_018_730)
    assert terms(got["PLAIN"]["shown"]) == ("differs", PCG_STORED, None, 1.0, PCG_STORED)
    late = got["LATE"]["shown"]
    assert (late["outcome"], late["kind"]) == ("not_comparable", "reading_predates_change")
    assert late["reason"].startswith("a split or ADS ratio change took effect on or after the day")
    assert terms(late)[1:] == (None, None, None, None)
    # and it is not listed as a disagreement, nor counted as agreeing
    body = world["s"].get(DISAGREES).json()
    assert sorted(i["ticker"] for i in body["items"]) == ["FMSX", "PLAIN", "SPLD"]
    assert (body["agrees"], body["differs"], body["not_comparable"]) == (2, 3, 1)


HITS = [
    {
        "accession": "0000000007-26-000123",
        "document": "ex99-1.htm",
        "form": "6-K",
        "filed": "2026-09-16",
    },
    {"accession": "0000000007-26-000050", "document": None, "form": "20-F", "filed": None},
]


def _search(db, sid: uuid.UUID, count: int, status: str, **cols) -> None:
    assert vendor_share_repo.append_filing_search(
        db,
        security_id=sid,
        searched_count=count,
        searched_text=f"{count:,}",
        status=status,
        **cols,
    )
    db.commit()


def test_the_filing_search_of_the_readings_own_count_rides_the_vendor_check(world, db, scene):
    """DIF's count was found in two documents (7 hits in all), ADS's was not found, UNR's was not searched, and
    AWT's stored search is of an EARLIER count, so it is not shown. Every other company was never searched.
    """
    ids = scene["ids"]
    _search(db, ids["DIF"], PCG_VENDOR, "found", cik="0000000007", total_hits=7, hits=HITS)
    _search(db, ids["DIF"], 1, "not_searched", reason="an earlier count")  # the older reading's
    _search(db, ids["ADS"], API_VENDOR_ADS, "not_found", cik="0000000007", total_hits=0)
    _search(
        db,
        ids["UNR"],
        84_549_786,
        "not_searched",
        reason="the company has no CIK on the security master",
    )
    _search(db, ids["AWT"], PCG_VENDOR + 1, "not_found", cik="0000000007", total_hits=0)
    before = _counts(db)
    rows = _queue(world)

    dif = rows["DIF"]["vendor_check"]["filing_search"]
    assert (dif["searched_text"], dif["status"], dif["reason"], dif["total_hits"]) == (
        "2,202,429,703",
        "found",
        None,
        7,
    )
    # the market day the search was stored (transaction time, which the pinned market day does not move)
    stored = vendor_share_repo.filing_searches(db, [ids["DIF"]])[ids["DIF"]][0]["recorded_at"]
    db.rollback()
    assert dif["searched_on"] == stored.astimezone(market_tz()).date().isoformat()
    assert dif["hits"] == [
        {
            "form": "6-K",
            "filed": "2026-09-16",
            "accession": "0000000007-26-000123",
            # the document itself
            "url": "https://www.sec.gov/Archives/edgar/data/7/000000000726000123/ex99-1.htm",
        },
        {
            "form": "20-F",
            "filed": None,
            "accession": "0000000007-26-000050",
            # no document named: the filing's index
            "url": "https://www.sec.gov/Archives/edgar/data/7/000000000726000050/"
            "0000000007-26-000050-index.htm",
        },
    ]
    ads = rows["ADS"]["vendor_check"]["filing_search"]
    assert (ads["searched_text"], ads["status"], ads["total_hits"], ads["hits"]) == (
        "84,549,786",
        "not_found",
        0,
        [],
    )
    unr = rows["UNR"]["vendor_check"]["filing_search"]
    assert (unr["status"], unr["reason"], unr["total_hits"], unr["hits"]) == (
        "not_searched",
        "the company has no CIK on the security master",
        None,
        [],
    )
    assert (
        rows["AWT"]["vendor_check"]["filing_search"] is None
    )  # only an earlier count was searched
    for t in ("AGR", "NOC", "NOL"):
        assert rows[t]["vendor_check"]["filing_search"] is None, t
    assert rows["NEV"]["vendor_check"] is None
    # the same object on the company read and on the disagreements card
    company = world["s"].get(f"/admin/platform-values/{ids['DIF']}").json()
    assert company["shares"]["vendor_check"]["filing_search"] == dif
    listed = world["s"].get(DISAGREES).json()["items"]
    assert [i["vendor_check"]["filing_search"] for i in listed] == [dif]
    assert _counts(db) == before  # a read: nothing written, and no search is made by a request


def test_the_company_read_carries_it_on_the_share_count_only(world, db, scene):
    ids = scene["ids"]
    queue = _queue(world)
    for ticker in ("AGR", "DIF", "ADS", "UNR", "NOC", "NOL", "NEV", "AWT"):
        r = world["s"].get(f"/admin/platform-values/{ids[ticker]}")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["shares"]["vendor_check"] == queue[ticker]["vendor_check"], ticker
        assert body["cash_burn"]["vendor_check"] is None
    assert world["s"].get(f"/admin/platform-values/{ids['NEV']}").json()["shares"][
        "vendor_check"
    ] is (None)


def test_a_plain_user_gets_the_siblings_refusal(world, db, scene):
    before = _counts(db)
    for who in ("a", "b"):
        refused = world[who].get(DISAGREES)
        sibling = world[who].get(QUEUE)
        assert refused.status_code == sibling.status_code == 403
        assert refused.json() == sibling.json()
        assert "DIF" not in refused.text and "Massive" not in refused.text
    assert _counts(db) == before


def test_vendor_disagrees_lists_what_differs_largest_gap_first(world, db, scene):
    ids = scene["ids"]
    asof, read = world["asof"], scene["read"]
    counted = asof - timedelta(days=60)
    # two more that differ, one below the vendor's count and larger in absolute gap, one above and smaller;
    # neither is in the steward's queue or on a card: the list covers every company with a count shown
    low, mid = _company(db, "LOW"), _company(db, "MID")
    _shares(db, low, 50_000_000, counted)
    _reading(db, low, "LOW", read - timedelta(days=3), 100_000_000)  # -50%
    _shares(db, mid, 110_000_000, counted)
    _reading(db, mid, "MID", read, 100_000_000)  # +10%
    before = _counts(db)

    r = world["s"].get(DISAGREES)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [
        (i["ticker"], round(i["vendor_check"]["shown"]["gap_pct"], 1)) for i in body["items"]
    ] == [
        ("LOW", -50.0),
        ("DIF", 21.7),
        ("MID", 10.0),
    ]
    dif = body["items"][1]
    assert (dif["security_id"], dif["name"]) == (str(ids["DIF"]), "DIF Corp")
    assert dif["vendor_check"] == _queue(world)["DIF"]["vendor_check"]  # the same object
    assert dif["vendor_check"]["candidate"]["outcome"] == "agrees"
    assert body["items"][0]["vendor_check"]["candidate"] is None
    # the header: every company with a count shown (AWT shows none), and the five counts add up to it
    assert body["total"] == 3
    assert body["shown"] == 9
    assert (body["agrees"], body["differs"]) == (2, 3)  # AGR, ADS
    assert body["not_comparable"] == 1  # UNR
    assert body["no_vendor_count"] == 2  # NOC, NOL
    assert body["never_read"] == 1  # NEV
    assert (
        body["agrees"]
        + body["differs"]
        + body["not_comparable"]
        + body["no_vendor_count"]
        + body["never_read"]
        == body["shown"]
    )
    assert body["oldest_read_on"] == (read - timedelta(days=3)).isoformat()
    assert body["newest_read_on"] == read.isoformat()
    assert body["threshold_pct"] == 1.0
    assert body["market_day"] == asof.isoformat()

    paged = world["s"].get(DISAGREES, params={"limit": 1, "offset": 1}).json()
    assert [i["ticker"] for i in paged["items"]] == ["DIF"]
    assert paged["total"] == 3
    for bad in ({"limit": 0}, {"limit": 201}, {"offset": -1}, {"offset": 100_001}):
        assert world["s"].get(DISAGREES, params=bad).status_code == 422, bad
    assert _counts(db) == before  # computed on each read: nothing written


def test_a_company_leaves_the_list_the_moment_its_value_is_fixed(world, db, scene):
    ids = scene["ids"]
    s = world["s"]
    assert [i["ticker"] for i in s.get(DISAGREES).json()["items"]] == ["DIF"]
    readings = _counts(db)["vendor_share_reading"]
    fixed = s.post(
        f"/admin/platform-values/{ids['DIF']}/correct",
        json={
            "fact_type": "shares_outstanding",
            "shares": PCG_VENDOR,
            "source_ref": "https://www.sec.gov/Archives/edgar/data/7/fixed.htm",
            "event_date": (world["asof"] - timedelta(days=5)).isoformat(),
            "note": "10-Q cover states the count; Massive.com agrees",
        },
    )
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["shares"]["vendor_check"]["shown"]["outcome"] == "agrees"
    body = s.get(DISAGREES).json()
    assert body["items"] == [] and body["total"] == 0
    assert (body["agrees"], body["differs"]) == (3, 0)
    assert _counts(db)["vendor_share_reading"] == readings  # the fix wrote no reading


def test_nothing_read_yet_is_said_as_never_read_not_as_agreement(world, db):
    sid = _company(db, "SOLO")
    _shares(db, sid, 50_000_000, world["asof"] - timedelta(days=60))
    body = world["s"].get(DISAGREES).json()
    assert body["items"] == []
    assert (body["shown"], body["never_read"], body["agrees"]) == (1, 1, 0)
    assert body["oldest_read_on"] is None and body["newest_read_on"] is None


def test_the_statement_count_does_not_grow_with_the_companies(world, db, scene, monkeypatch):
    s = world["s"]
    company = f"/admin/platform-values/{scene['ids']['DIF']}"
    for path in (QUEUE, DISAGREES, company):
        assert s.get(path).status_code == 200  # warm-up: the session's first touch
    seen = _statements(monkeypatch)
    few = {}
    for path in (QUEUE, DISAGREES, company):
        seen.clear()
        assert s.get(path, params={"limit": 200} if path != company else None).status_code == 200
        few[path] = len(seen)
    counted, read = world["asof"] - timedelta(days=60), scene["read"]
    for n in range(
        30
    ):  # thirty more: each shows a count that differs, with a candidate and a split-free reading
        sid = _company(db, f"MORE{n}")
        _card(world, db, "a" if n % 2 else "b", [(sid, "Fuel")])
        _shares(db, sid, 120_000_000 + n, counted)
        _candidate(db, sid, 100_000_000, world["asof"] - timedelta(days=20))
        _reading(db, sid, f"MORE{n}", read, 100_000_000)
        _search(db, sid, 100_000_000, "found", cik="0000000007", total_hits=2, hits=HITS)
    for path in (QUEUE, DISAGREES, company):
        seen.clear()
        r = s.get(path, params={"limit": 200} if path != company else None)
        assert r.status_code == 200
        if path != company:
            assert len(r.json()["items"]) == (38 if path == QUEUE else 31)
        assert len(seen) == few[path], (path, seen)
    print(f"statements per request: {few}")


def test_vendor_disagrees_over_a_few_hundred_companies(world, db, monkeypatch, capsys):
    """300 companies with a count shown and a reading (every third differs): the statement count and the time of
    one request. A measurement with a loose ceiling, not a benchmark."""
    counted, read = world["asof"] - timedelta(days=60), world["asof"] - timedelta(days=1)
    with db.cursor() as cur:
        for n in range(300):
            sid = uuid.uuid4()
            cur.execute(
                "INSERT INTO security_master (id, tenant_id, ticker, name, valid_from) "
                "VALUES (%s, %s, %s, %s, '2026-01-01')",
                (sid, DATA_TENANT_ID, f"H{n:03d}", f"H{n:03d} Corp"),
            )
            ingest_shares_outstanding(
                db,
                sid,
                shares=100_000_000 + (5_000_000 + n if n % 3 == 0 else 0),
                source="cover",
                source_ref=f"https://www.sec.gov/Archives/edgar/data/7/{sid}.htm",
                event_date=counted,
                ratified_by="auto",
                tenant_id=DATA_TENANT_ID,
            )
            vendor_share_repo.append_reading(
                db,
                security_id=sid,
                symbol=f"H{n:03d}",
                read_on=read,
                listed=True,
                type="CS",
                active=True,
                weighted_shares=100_000_000,
            )
    db.commit()
    s = world["s"]
    assert s.get(DISAGREES).status_code == 200  # warm-up
    seen = _statements(monkeypatch)
    started = time.perf_counter()
    r = s.get(DISAGREES, params={"limit": 200})
    took = time.perf_counter() - started
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["shown"], body["differs"], body["agrees"]) == (300, 100, 200)
    assert len(body["items"]) == 100
    gaps = [abs(i["vendor_check"]["shown"]["gap_pct"]) for i in body["items"]]
    assert gaps == sorted(gaps, reverse=True)
    with capsys.disabled():
        print(
            f"\nvendor-disagrees over 300 companies: {len(seen)} statements, {took * 1000:.0f} ms"
        )
    assert took < 10
