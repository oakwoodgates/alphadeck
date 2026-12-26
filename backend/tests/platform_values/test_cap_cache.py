"""The steward queue's per-company cap cache (``platform_values.cap_cache``, used by ``market_cap.live_caps``).

A cell is served again only while the company's change stamp, the market day and the hard generation are what they
were when it was computed. These tests prove the cache is cleared by EVERY writer of a cap input, through the real
writer: populate the cache, write, and the next ``live_caps`` recomputes that company (and only it) and returns the
new cell:

- price bars, appended under the company write lock (the nightly's, the fast lane's and the per-name pull's path);
- the share count, by the machine writer (``machine.record_extraction``) and the steward's (``steward.correct``),
  including the ADS ratio and the count's share basis, which ride on the count's row;
- the split list (``split_repo``: a detected split at needs_review, confirm, revoke, and the detector's demote);
- the steward's withhold (``steward.stale_decide``).

And: a new market day, a nightly pass and a data repair each clear the cache; the statement count does not depend
on what the cache holds. DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import psycopg
import pytest

from db.bitemporal import append_fact
from db.write_lock import acquire_company_lock
from domain.extraction import ExtractedFact, ExtractionResult, Tier
from domain.market_time import market_today
from domain.scopes import DATA_TENANT_ID
from domain.trading_days import is_scheduled_day
from ingest.prices.eod_loader import ingest_prices
from ingest.shares import ingest_shares_outstanding
from platform_values import cap_cache, machine, market_cap, steward
from repositories import data_repair_repo, split_repo
from tests.session_days import last_session_through

STEWARD = "steward@example.test"
REF = "https://www.sec.gov/Archives/edgar/data/7/0001-q3.htm"
NEW_REF = "https://www.sec.gov/Archives/edgar/data/7/0002-q4.htm"
COUNT = 10_000_000.0


@pytest.fixture
def no_wait(monkeypatch):
    from domain.settings import get_settings

    monkeypatch.setenv("ALPHADECK_INGEST_LOCK_REQUEST_WAIT_S", "0")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def today() -> date:
    return market_today()


@pytest.fixture
def computed(monkeypatch) -> list[list[uuid.UUID]]:
    """Every ``_compute_caps`` call's companies (the ones the cache could not serve), in order."""
    seen: list[list[uuid.UUID]] = []
    real = market_cap._compute_caps

    def spy(conn, ids, *, asof):
        seen.append(list(ids))
        return real(conn, ids, asof=asof)

    monkeypatch.setattr(market_cap, "_compute_caps", spy)
    return seen


def _company(db, ticker: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, '0000000007', '2020-01-01')",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp"),
        )
    db.commit()
    return sid


def _count(db, sid, today: date, *, days: int = 30, n: float = COUNT, ref: str = REF) -> None:
    d = today - timedelta(days=days)
    ingest_shares_outstanding(
        db,
        sid,
        shares=n,
        source="cover",
        source_ref=ref,
        event_date=d,
        ratified_by="auto",
        tenant_id=DATA_TENANT_ID,
        filing_accepted=datetime.combine(d + timedelta(days=5), time(16), tzinfo=timezone.utc),
    )
    db.commit()


def _tape(db, sid, today: date, close: float = 10.0, days: int = 40) -> None:
    """One bar per market session in the ``days`` calendar days before ``today``."""
    for k in range(days, 0, -1):
        d = today - timedelta(days=k)
        if not is_scheduled_day(d):
            continue
        append_fact(
            db,
            "fact_price_eod",
            {
                "tenant_id": DATA_TENANT_ID,
                "security_id": sid,
                "d": d,
                "close": close,
                "volume": 1000.0,
                "valid_from": d,
            },
        )
    db.commit()


def _company_with_cap(db, today: date, ticker: str, **count) -> uuid.UUID:
    sid = _company(db, ticker)
    _count(db, sid, today, **count)
    _tape(db, sid, today)
    return sid


def _caps(db, ids, today: date) -> dict[uuid.UUID, market_cap.CapCell]:
    out = market_cap.live_caps(db, ids, asof=today)
    db.rollback()
    return out


def _warm(db, ids, today, computed) -> dict[uuid.UUID, market_cap.CapCell]:
    """Populate the cache, and prove the next read serves every company from it."""
    first = _caps(db, ids, today)
    computed.clear()
    assert _caps(db, ids, today) == first
    assert computed == [[]]  # nothing computed: the reads ran over no company
    computed.clear()
    return first


# --- the cache itself -----------------------------------------------------------------------------------------


def test_a_warm_cache_serves_every_company_and_the_statement_count_does_not_move(
    db, today, computed, monkeypatch
):
    a = _company_with_cap(db, today, "CCA")
    b = _company_with_cap(db, today, "CCB")
    seen: list[str] = []
    real = psycopg.Cursor.execute

    def counting(self, query, *args, **kwargs):
        seen.append(str(query)[:60])
        return real(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, "execute", counting)
    cold = _caps(db, [a, b], today)
    n_cold = len(seen)
    assert cold[a].value == 100_000_000.0 and cold[b].value == 100_000_000.0
    assert computed == [[a, b]]
    seen.clear()
    assert _caps(db, [a, b], today) == cold
    assert len(seen) == n_cold, seen  # warm: the same statements, over no company
    assert computed[-1] == []
    seen.clear()
    assert _caps(db, [], today) == {}
    assert len(seen) == n_cold, seen  # no company at all: the same statements


def test_a_new_market_day_recomputes_and_the_cache_holds_one_day(db, today, computed):
    a = _company_with_cap(db, today, "DAY")
    _warm(db, [a], today, computed)
    nxt = today + timedelta(days=1)
    market_cap.live_caps(db, [a], asof=nxt)
    db.rollback()
    assert computed == [[a]]
    computed.clear()
    # back on the first day: nothing of it was kept (one scope at a time)
    _caps(db, [a], today)
    assert computed == [[a]]


def test_a_data_repair_clears_every_cell(db, today, computed):
    a = _company_with_cap(db, today, "REPA")
    b = _company_with_cap(db, today, "REPB")
    _warm(db, [a, b], today, computed)
    data_repair_repo.journal(db, tool="test", summary="a repair", rows_changed=1)
    _caps(db, [a, b], today)
    assert computed == [[a, b]]


def test_a_nightly_pass_starting_or_finishing_clears_every_cell(db, today, computed, monkeypatch):
    from pipeline import cache_generation

    run = {"v": ("2026-12-07T22:30:00Z", "finished", "2026-12-07T22:50:00Z")}
    monkeypatch.setattr(cache_generation, "latest_run_identity", lambda: run["v"])
    a = _company_with_cap(db, today, "RUN")
    _warm(db, [a], today, computed)
    run["v"] = ("2026-12-08T22:30:00Z", "running", None)
    _caps(db, [a], today)
    assert computed == [[a]]
    computed.clear()
    run["v"] = ("2026-12-08T22:30:00Z", "finished", "2026-12-08T22:51:00Z")
    _caps(db, [a], today)
    assert computed == [[a]]


def test_a_stamp_is_the_count_and_sum_so_a_late_commit_of_a_lower_seq_moves_it():
    """Two transactions stamp one company; the one with the LOWER seq commits last. ``max(seq)`` would not move, the
    sum and the count do, so the cell is dropped."""
    c = cap_cache.CapCache()
    sid = uuid.uuid4()
    gen, day = ("g",), date(2026, 12, 8)
    assert c.take(day, gen, {sid: (1, 11)}, [sid]) == {}
    c.put(day, gen, {sid: ((1, 11), "cell")})
    assert c.take(day, gen, {sid: (1, 11)}, [sid]) == {sid: "cell"}
    assert (
        c.take(day, gen, {sid: (2, 21)}, [sid]) == {}
    )  # seq 10 committed after 11: same max, new sum
    assert len(c) == 0
    c.put(day, gen, {sid: ((2, 21), "new")})
    c.take(day, ("moved",), {sid: (2, 21)}, [sid])  # a generation move drops every cell
    assert len(c) == 0
    c.put(day, gen, {sid: ((2, 21), "late")})  # computed under the old generation: never stored
    assert len(c) == 0


# --- every writer of a cap input stamps the company ------------------------------------------------------------


def test_price_bars_written_under_the_company_lock_recompute_the_company(db, today, computed):
    a = _company_with_cap(db, today, "PXA")
    b = _company_with_cap(db, today, "PXB")
    _warm(db, [a, b], today, computed)
    d = last_session_through(today - timedelta(days=1))  # the tape's newest bar, restated
    with acquire_company_lock(
        db, a, wait_s=5
    ):  # the price leg's own path: bars appended under the lock
        ingest_prices(
            db,
            a,
            [{"d": d, "open": 20.0, "high": 20.0, "low": 20.0, "close": 20.0, "volume": 1000.0}],
            tenant_id=DATA_TENANT_ID,
        )
        db.commit()
    got = _caps(db, [a, b], today)
    assert computed == [[a]]  # only the company that changed
    assert got[a].value == 200_000_000.0 and got[a].close == 20.0
    assert got[b].value == 100_000_000.0


def test_the_machine_writer_recomputes_the_company(db, today, computed):
    a = _company_with_cap(db, today, "MACH")
    _warm(db, [a], today, computed)
    fact = ExtractedFact(
        fact_type="shares_outstanding",
        tier=Tier.AUTO,
        source="10-q-cover",
        source_ref=NEW_REF,
        event_date=today - timedelta(days=10),
        value=30_000_000.0,
        note="Cover-page shares outstanding (single class).",
    )
    out = machine.record_extraction(
        db, a, ExtractionResult(facts=[fact]), wait_s=0, fact_types=("shares_outstanding",)
    )
    assert out["shares_outstanding"].applied, out
    got = _caps(db, [a], today)
    assert computed == [[a]]
    assert got[a].shares == 30_000_000.0 and got[a].value == 300_000_000.0


def test_a_steward_correction_recomputes_the_company(db, today, computed, no_wait):
    a = _company_with_cap(db, today, "STW")
    _warm(db, [a], today, computed)
    steward.correct(
        db,
        a,
        "shares_outstanding",
        {"shares": 50_000_000},
        source_ref=NEW_REF,
        event_date=today - timedelta(days=10),
        by=STEWARD,
        note="test: the filing cover states this count; vendor agrees",
    )
    got = _caps(db, [a], today)
    assert computed == [[a]]
    assert got[a].value == 500_000_000.0


def test_a_steward_ads_ratio_recomputes_the_company(db, today, computed, no_wait):
    """100M ordinary shares: $1B 1:1; the steward reads 10 per ADS on the same filing: $100M."""
    a = _company_with_cap(db, today, "ADSC", n=100_000_000.0)
    first = _warm(db, [a], today, computed)
    assert first[a].value == 1_000_000_000.0
    steward.correct(
        db,
        a,
        "shares_outstanding",
        {"shares": 100_000_000, "ads_ratio": Decimal(10), "ads_ratio_status": "known"},
        source_ref=REF,
        event_date=today - timedelta(days=30),
        by=STEWARD,
        note="test: the filing cover states this count; vendor agrees",
    )
    got = _caps(db, [a], today)
    assert computed == [[a]]
    assert got[a].value == 100_000_000.0 and got[a].ads_ratio == 10


def test_a_steward_share_basis_recomputes_the_company(db, today, computed, no_wait):
    """A 2-for-1 split confirmed between the count and its filing: the count's basis is not settled, so the cap is
    withheld. The steward states the count is on its own (pre-split) day's basis: the cap is known again.
    """
    a = _company(db, "BASIS")
    _tape(db, a, today)
    first_session = today - timedelta(days=28)
    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=a,
        key_date=first_session,
        values={
            "effective_date": first_session,
            "ratio_from": Decimal(1),
            "ratio_to": Decimal(2),
            "status": "confirmed",
            "confirmed_via": "operator",
            "value_source": "sec",
            "valid_from": first_session,
        },
        action=split_repo.ACTION_BACKFILL,
        author=split_repo.AUTHOR_BACKFILL,
    )
    db.commit()
    _count(
        db, a, today
    )  # dated 30 days back, filed 25 days back: the split's first session is between
    first = _warm(db, [a], today, computed)
    assert (first[a].value, first[a].gap) == (None, "basis_unsettled")
    count_day = today - timedelta(days=30)
    steward.correct(
        db,
        a,
        "shares_outstanding",
        {"shares": COUNT, "count_basis_date": count_day},
        source_ref=REF,
        event_date=count_day,
        by=STEWARD,
        note="test: the filing cover states this count; vendor agrees",
    )
    got = _caps(db, [a], today)
    assert computed == [[a]]
    assert got[a].value is not None and got[a].split_factor is not None


def test_a_steward_withhold_recomputes_the_company(db, today, computed, no_wait):
    a = _company_with_cap(db, today, "HOLD", days=700)
    first = _warm(db, [a], today, computed)
    assert first[a].value is not None
    steward.stale_decide(
        db, a, action="withhold", reason="deregistered", note="too old", by=STEWARD
    )
    got = _caps(db, [a], today)
    assert computed == [[a]]
    assert (got[a].value, got[a].gap) == (None, "withheld")


def test_every_split_list_write_recomputes_the_company(db, today, computed):
    a = _company_with_cap(db, today, "SPLT")
    _warm(db, [a], today, computed)
    when = today - timedelta(days=200)
    v = split_repo.append_version(  # the detector's write: a split at needs_review
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=a,
        key_date=when,
        values={
            "effective_date": when,
            "ratio_from": Decimal(1),
            "ratio_to": Decimal(2),
            "status": "needs_review",
            "value_source": "sec",
            "valid_from": when,
            "sec_ratio_from": Decimal(1),
            "sec_ratio_to": Decimal(2),
            "sec_effective_date": when,
        },
        action=split_repo.ACTION_DETECT,
        author=split_repo.AUTHOR_BACKFILL,
    )
    db.commit()
    got = _caps(db, [a], today)
    assert computed == [[a]] and (got[a].value, got[a].gap) == (None, "flagged")
    computed.clear()

    v = split_repo.confirm(db, v.id, source="sec", tenant_id=DATA_TENANT_ID, today=today)
    db.commit()
    got = _caps(db, [a], today)
    assert computed == [[a]] and got[a].value is not None
    confirmed = got[a]
    computed.clear()

    v = split_repo.revoke(db, v.id, tenant_id=DATA_TENANT_ID)
    db.commit()
    got = _caps(db, [a], today)
    assert computed == [[a]] and got[a].value is not None
    computed.clear()

    v = split_repo.restore(db, v.id, tenant_id=DATA_TENANT_ID)  # back to confirmed
    db.commit()
    assert _caps(db, [a], today)[a] == confirmed
    assert computed == [[a]]
    computed.clear()

    # the nightly detector's demote (a split called off, or withdrawn by Massive.com): back to review
    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=a,
        key_date=v.key_date,
        values=split_repo.demoted_values(v, "called off"),
        action=split_repo.ACTION_DEMOTE,
        author=split_repo.AUTHOR_BACKFILL,
    )
    db.commit()
    got = _caps(db, [a], today)
    assert computed == [[a]] and (got[a].value, got[a].gap) == (None, "flagged")
