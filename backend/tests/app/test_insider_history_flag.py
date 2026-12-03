"""The steward's INSIDER HISTORY data flag (migration 0226): a company whose stored insider history, before a
cutoff, holds trades in other securities of the same issuer (tracking stocks under one SEC filer).

Proved on a generic fixture (ticker ``ZZTRA``, two Form 4 buys: one before the cutoff, one after):

- the Admin set / read / undo / set again, each an APPEND counted on the table, and its refusals;
- the data flag (``insider_history_mixed``) reaches the insider cells only while their window holds a day before
  the cutoff, lists in the panel after that, and an Undo leaves every read exactly as before the set;
- the filings rows (every filings page's shared reader) and Ticker Lookup tag the Form 4 row before the cutoff and
  not the one after;
- the call is byte-identical with and without the flag (a flag, never a call input).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

import pytest

from dashboards.cache import CACHE
from dashboards.filings import read_filing_rows
from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID
from domain.data_flags import IN_DOUBT, INSIDER, INSIDER_HISTORY_MIXED
from domain.insider_history_flag import TAG
from domain.thesis import BasketMember, Segment, Thesis
from pipeline.call_for_thesis import call_for_thesis
from pipeline.data_flags import read_flags
from repositories import thesis_repo

UTC = timezone.utc
CUTOFF = date(2025, 6, 1)
BEFORE_ACC = "0001990001-25-000001"
AFTER_ACC = "0001990001-25-000002"
ROUTE = "/admin/insider-history-flags"
NOTE = "One filer, several tracking stocks; the other stocks split off on the cutoff."


def _buy(db, sid, acc: str, traded: date, accepted: datetime) -> None:
    append_fact(
        db,
        "fact_insider_txn",
        {
            "tenant_id": DEFAULT_TENANT_ID,
            "security_id": sid,
            "insider_name": "Jane Roe",
            "insider_role": "Director",
            "txn_code": "P",
            "shares": 1000,
            "price": 10.0,
            "usd": 10000,
            "accession": acc,
            "txn_seq": 0,
            "valid_from": traded,
            "accepted": accepted,
            "recorded_at": datetime(2025, 12, 1, tzinfo=UTC),
        },
    )


@pytest.fixture
def world(db):
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (
                sid,
                DEFAULT_TENANT_ID,
                "ZZTRA",
                "0001990001",
                "Example Tracker Co Series A",
                "2020-01-01",
            ),
        )
    _buy(db, sid, BEFORE_ACC, date(2025, 3, 10), datetime(2025, 3, 11, 21, tzinfo=UTC))
    _buy(db, sid, AFTER_ACC, date(2025, 9, 10), datetime(2025, 9, 11, 21, tzinfo=UTC))
    db.commit()
    CACHE.clear()
    yield sid
    CACHE.clear()


def _count(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM insider_history_data_flag")
        return cur.fetchone()["n"]


def _set(client, cutoff: date = CUTOFF, note: str = NOTE, ticker: str = "ZZTRA"):
    return client.post(ROUTE, json={"ticker": ticker, "cutoff": cutoff.isoformat(), "note": note})


def _flags(db, sid, asof: date):
    return read_flags(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_ids=[sid],
        tickers={sid: "ZZTRA"},
        asof=asof,
        known_at=None,
        clock="record",
        stale_days=10,
    )[sid]


def _mixed(db, sid, asof: date):
    return [f for f in _flags(db, sid, asof).flags if f.kind == INSIDER_HISTORY_MIXED]


# --- the steward's set / read / undo / set again ------------------------------------------------------------


def test_set_read_undo_and_set_again_each_append_one_row(client, db, world):
    assert _count(db) == 0 and client.get(ROUTE).json() == {"flags": []}

    r = _set(client)
    assert r.status_code == 200, r.text
    (row,) = r.json()["flags"]
    assert (row["ticker"], row["cutoff"], row["note"], row["standing"]) == (
        "ZZTRA",
        "2025-06-01",
        NOTE,
        True,
    )
    assert row["security_id"] == str(world) and row["set_by"] == "steward@test.invalid"
    assert "before 2025-06-01" in row["reason"] and "steward@" not in row["reason"]
    assert _count(db) == 1
    assert client.get(ROUTE).json()["flags"] == r.json()["flags"]

    # a second set while one stands is refused and writes nothing
    again = _set(client, cutoff=date(2025, 7, 1))
    assert again.status_code == 409 and "undo it first" in again.json()["detail"]
    assert _count(db) == 1

    u = client.post(f"{ROUTE}/{row['id']}/undo")
    assert u.status_code == 200, u.text
    (undone,) = u.json()["flags"]
    assert undone["id"] == row["id"] and undone["standing"] is False
    assert undone["undone_by"] == "steward@test.invalid" and undone["undone_at"]
    assert _count(db) == 2

    twice = client.post(f"{ROUTE}/{row['id']}/undo")
    assert twice.status_code == 409 and _count(db) == 2

    reset = _set(client, cutoff=date(2025, 7, 1))
    assert reset.status_code == 200, reset.text
    standing, old = reset.json()["flags"]  # standing first, the undone row kept, grayed (WB#2)
    assert (standing["cutoff"], standing["standing"]) == ("2025-07-01", True)
    assert standing["id"] != row["id"] and (old["id"], old["standing"]) == (row["id"], False)
    assert _count(db) == 3


def test_refusals_write_nothing(client, db, world):
    assert _set(client, ticker="ZZNOP").status_code == 404
    blank = _set(client, note="   ")
    assert blank.status_code == 422
    assert client.post(f"{ROUTE}/{uuid.uuid4()}/undo").status_code == 404
    assert _count(db) == 0


def test_the_table_is_append_only(client, db, world):
    _set(client)
    with db.cursor() as cur, pytest.raises(Exception, match="append-only|not allowed|UPDATE"):
        cur.execute("UPDATE insider_history_data_flag SET note = 'x'")
    db.rollback()


# --- the data flag ------------------------------------------------------------------------------------------


def test_the_data_flag_reaches_the_insider_cells_only_while_their_window_reads_before_the_cutoff(
    client, db, world
):
    assert _mixed(db, world, date(2025, 5, 15)) == []
    _set(client)

    (before,) = _mixed(db, world, date(2025, 5, 15))
    assert before.level == IN_DOUBT and before.affects == (INSIDER,)
    assert before.until == CUTOFF and before.dates == () and before.since is None
    assert before.columns == ("ins_30d", "ins_90d")
    assert "before 2025-06-01" in before.reason and NOTE in before.reason
    assert "Undo" in before.clears
    # a month after the cutoff: only the 90-day window still reads a day before it
    assert _mixed(db, world, date(2025, 7, 1))[0].columns == ("ins_90d",)
    # the 90-day window's oldest day is the cutoff itself: nothing before it, no cell
    assert _mixed(db, world, date(2025, 8, 29))[0].columns == ()
    later = _flags(db, world, date(2026, 1, 5))
    (flag,) = [f for f in later.flags if f.kind == INSIDER_HISTORY_MIXED]
    # listed in the panel, reaching no cell, so it marks no row (WB#3; the fixture has no tape, so the stopped
    # feed's own flag is what marks this row)
    assert flag.columns == ()
    assert not any(f.columns for f in later.flags if f.kind != "price_feed_stopped")


def test_the_data_flag_rides_the_wire_with_until(client, db, world):
    thesis = Thesis(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        name="Tracker card",
        narrative="x",
        segments=[Segment(label="Core")],
        basket=[BasketMember(ticker="ZZTRA", role="the name", security_id=world, segment="Core")],
    )
    thesis_repo.upsert(db, thesis)
    db.commit()
    _set(client)
    r = client.get(f"/theses/{thesis.id}/data-flags", params={"asof": "2025-05-15"})
    assert r.status_code == 200, r.text
    (member,) = r.json()["members"]
    (flag,) = [f for f in member["flags"] if f["kind"] == INSIDER_HISTORY_MIXED]
    assert flag["until"] == "2025-06-01" and flag["columns"] == ["ins_30d", "ins_90d"]
    assert flag["label"] == "insider history mixes other securities" and member["marked"] is True


def test_an_undo_leaves_every_read_exactly_as_before_the_set(client, db, world):
    asof = date(2025, 10, 1)
    before_flags = _flags(db, world, asof)
    before_rows = read_filing_rows(
        db, [world], asof, None, "record", days=365, workspace=DEFAULT_TENANT_ID
    )[world]
    r = _set(client)
    client.post(f"{ROUTE}/{r.json()['flags'][0]['id']}/undo")
    CACHE.clear()
    assert _flags(db, world, asof) == before_flags
    after_rows = read_filing_rows(
        db, [world], asof, None, "record", days=365, workspace=DEFAULT_TENANT_ID
    )[world]
    assert sorted(after_rows, key=lambda x: x.accession or "") == sorted(
        before_rows, key=lambda x: x.accession or ""
    )


# --- the filings rows and Ticker Lookup -------------------------------------------------------------------


def _tags(rows) -> dict[str, tuple[str, ...]]:
    return {r.accession: r.tags for r in rows if r.kind == "form4"}


def test_the_form4_row_before_the_cutoff_is_tagged_and_the_one_after_is_not(client, db, world):
    asof = date(2025, 10, 1)
    rows = read_filing_rows(
        db, [world], asof, None, "record", days=365, workspace=DEFAULT_TENANT_ID
    )[world]
    assert all(TAG not in t for t in _tags(rows).values())
    _set(client)
    CACHE.clear()
    rows = read_filing_rows(
        db, [world], asof, None, "record", days=365, workspace=DEFAULT_TENANT_ID
    )[world]
    tags = _tags(rows)
    assert TAG in tags[BEFORE_ACC] and TAG not in tags[AFTER_ACC]


def test_ticker_lookup_carries_the_flag_and_tags_the_row_before_the_cutoff(client, db, world):
    url = f"/dashboards/ticker-lookup/{world}"
    page = client.get(url, params={"asof": "2025-10-01"})
    assert page.status_code == 200, page.text
    assert page.json()["insider_history_flag"] is None

    _set(client)
    page = client.get(url, params={"asof": "2025-10-01"}).json()
    flag = page["insider_history_flag"]
    assert (flag["cutoff"], flag["note"]) == ("2025-06-01", NOTE)
    assert "before 2025-06-01" in flag["reason"] and "Undo" in flag["clears"]
    rows = {r["accession"]: r["tags"] for d in page["filings"]["days"] for r in d["rows"]}
    assert TAG in rows[BEFORE_ACC] and TAG not in rows[AFTER_ACC]


# --- the call never reads it -----------------------------------------------------------------------------


def test_the_call_is_byte_identical_with_and_without_the_flag(client, db, world):
    thesis = Thesis(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        name="Tracker card",
        narrative="x",
        segments=[Segment(label="Core")],
        basket=[BasketMember(ticker="ZZTRA", role="the name", security_id=world, segment="Core")],
    )
    thesis_repo.upsert(db, thesis)
    db.commit()
    asofs = (date(2025, 3, 20), date(2025, 9, 20))

    def calls() -> list[str]:
        return [call_for_thesis(db, thesis.id, d, record=False).model_dump_json() for d in asofs]

    without = calls()
    _set(client)
    assert calls() == without
