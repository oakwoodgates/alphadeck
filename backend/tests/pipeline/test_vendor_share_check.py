"""``pipeline.vendor_share_check`` — the vendor share sweep by hand, DB-backed. COUNT THE TABLE.

No network: the vendor is a fake answering the REAL counts of ``tests/fixtures/massive/share_check/massive.json``
(read 2026-12-06). PCG, NKE and FMS are seeded with the counts and ADS ratio prod showed that day; ``ZZUR`` (an ADR
whose ratio is unread) and the symbol cases are direct-input contracts. The nightly-window probe is a seam, pinned
open unless a test closes it.
"""

from __future__ import annotations

import csv
import io
import json
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from domain.scopes import DATA_TENANT_ID
from ingest import CacheMiss
from ingest.massive_reference import MassiveReferenceError, ShareOverview, TickerOverview
from ingest.shares import ingest_shares_outstanding
from pipeline import vendor_share_check as vsc

MEASURED = json.loads(
    (
        Path(__file__).resolve().parents[1]
        / "fixtures"
        / "massive"
        / "share_check"
        / "massive.json"
    ).read_text(encoding="utf-8")
)
KEY = "sekrit-key-123"


def _answer(ticker: str, measured: str | None = None) -> ShareOverview:
    m = MEASURED[measured or ticker]
    count = m["weighted_shares_outstanding"]
    return ShareOverview(
        TickerOverview(ticker=ticker, active=m["active"], type=m["type"], delisted_utc=None),
        Decimal(count) if count is not None else None,
    )


class _Vendor:
    """The reader's seam: answers per symbol (a ``ShareOverview``, or an exception to raise), records the asks."""

    def __init__(self, answers: dict) -> None:
        self.answers = answers
        self.asked: list[tuple[str, date, bool]] = []

    def share_overview(self, symbol, *, day, allow_live):
        self.asked.append((symbol, day, allow_live))
        got = self.answers[symbol]
        if isinstance(got, BaseException):
            raise got
        return got

    @property
    def symbols(self) -> list[str]:
        return [a[0] for a in self.asked]


def _company(db, ticker: str | None, *, price_symbol: str | None = None) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, price_symbol, valid_from) "
            "VALUES (%s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, price_symbol, date(2025, 1, 1)),
        )
    return sid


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


def _counts(db) -> tuple[int, int]:
    """(readings, share-count rows): the sweep may add to the first and never to the second."""
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM vendor_share_reading")
        readings = cur.fetchone()["n"]
        cur.execute("SELECT count(*) AS n FROM fact_shares_outstanding")
        facts = cur.fetchone()["n"]
    db.rollback()
    return readings, facts


@pytest.fixture
def world(db, pinned_today, monkeypatch, tmp_path):
    """Five companies with a share count shown, one without. Returns (ids by ticker, the fake vendor, the CSV
    path, today)."""
    counted = pinned_today - timedelta(days=60)
    ids = {
        "ATEYY": _company(db, "ATEYY"),
        "FMS": _company(db, "FMS"),
        "NKE": _company(db, "NKE"),
        "PCG": _company(db, "PCG"),
        "ZZUR": _company(db, "ZZUR"),
        "NONE": _company(db, "NONE"),  # no share count: never covered, never asked for
    }
    _shares(db, ids["ATEYY"], 50_000_000, counted)
    _shares(
        db,
        ids["FMS"],
        259_509_365,
        counted,
        ads_ratio_status="known",
        ads_shares_per_ads=Decimal("0.5"),
    )
    _shares(db, ids["NKE"], 1_485_308_829, counted)
    _shares(db, ids["PCG"], 2_680_110_496, counted)
    _shares(db, ids["ZZUR"], 84_549_786, counted, ads_ratio_status="unread")
    db.commit()
    vendor = _Vendor(
        {
            "ATEYY": _answer("ATEYY"),
            "FMS": _answer("FMS"),
            "NKE": _answer("NKE"),
            "PCG": _answer("PCG"),
            "ZZUR": _answer("ZZUR", measured="API"),
        }
    )
    monkeypatch.setattr(vsc, "default_reference_source", lambda: vendor)
    monkeypatch.setattr(vsc, "_inside_the_window", lambda: None)
    return ids, vendor, tmp_path / "out.csv", pinned_today


@pytest.fixture(autouse=True)
def failed_reads(monkeypatch, tmp_path) -> Path:
    """The failed-reads memory, in tmp for every test here (never the checkout's ``data/``)."""
    path = tmp_path / "memory" / "failed_reads.json"
    monkeypatch.setattr(vsc, "FAILED_READS_PATH", path)
    return path


@pytest.fixture(autouse=True)
def no_sec_client(monkeypatch):
    """The filing search that ends a run (``pipeline/vendor_share_filing_search.py``) builds an SEC client only
    when a search is owed for a company WITH a CIK. No company here has one, so none may be built.
    """
    built: list[dict] = []
    monkeypatch.setattr(vsc, "EdgarClient", lambda **kw: built.append(kw))
    yield built
    assert built == []


def _main(csv_path: Path, *args: str) -> tuple[int, str]:
    out = io.StringIO()
    code = vsc.main([*args, "--csv", str(csv_path)], out=out)
    return code, out.getvalue()


def _csv(path: Path) -> dict[str, dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert [tuple(r) for r in rows[:1]] in ([], [vsc.CSV_FIELDS])
    return {r["ticker"]: r for r in rows}


# --- the dry run --------------------------------------------------------------------------------------------


def test_a_dry_run_reads_the_vendor_compares_writes_the_csv_and_stores_nothing(db, world):
    ids, vendor, path, today = world
    before = _counts(db)
    code, out = _main(path)
    assert code == 0
    assert "DRY-RUN (read-only connection; no reading stored)" in out
    assert _counts(db) == before == (0, 5)  # no reading stored, no share count touched
    assert vendor.symbols == ["ATEYY", "FMS", "NKE", "PCG", "ZZUR"]  # by ticker; NONE never asked
    assert all(day == today and live for _, day, live in vendor.asked)
    rows = _csv(path)
    assert set(rows) == {"ATEYY", "FMS", "NKE", "PCG", "ZZUR"}
    assert {t: r["outcome"] for t, r in rows.items()} == {
        "ATEYY": "no_reading",
        "FMS": "agrees",
        "NKE": "agrees",
        "PCG": "differs",
        "ZZUR": "not_comparable",
    }
    assert all(r["read"] == "this_run" and r["read_on"] == today.isoformat() for r in rows.values())
    pcg = rows["PCG"]
    assert (pcg["stored_shares"], pcg["vendor_shares"], pcg["stored_in_vendor_units"]) == (
        "2680110496",
        "2202429703",
        "2680110496",
    )
    assert float(pcg["gap_pct"]) == pytest.approx(21.69, abs=0.01)
    assert (pcg["source"], pcg["value_state"], pcg["vendor_type"]) == ("cover", "from_filing", "CS")
    assert pcg["as_of"] == (today - timedelta(days=60)).isoformat()
    fms = rows["FMS"]  # ordinary shares stored, ADS units compared
    assert (fms["stored_shares"], fms["ads_shares_per_ads"], fms["stored_in_vendor_units"]) == (
        "259509365",
        "0.5",
        "519018730",
    )
    assert float(fms["gap_pct"]) == 0.0
    assert (rows["ATEYY"]["vendor_shares"], rows["ATEYY"]["vendor_listed"]) == ("", "true")
    assert rows["ZZUR"]["gap_pct"] == "" and "ADR" in rows["ZZUR"]["note"]
    assert "agrees 2 · differs 1 · not_comparable 1 · no_reading 1" in out
    assert "PCG" in out and "+21.69%" in out and "no reading was stored" in out


# --- --apply, idempotency and resuming -----------------------------------------------------------------------


def test_apply_stores_one_reading_per_company_and_a_rerun_reads_and_writes_nothing(db, world):
    ids, vendor, path, today = world
    code, out = _main(path, "--apply")
    assert code == 0 and "APPLY" in out and "stored: 5 reading(s) written" in out
    assert _counts(db) == (5, 5)
    with db.cursor() as cur:
        cur.execute(
            "SELECT r.symbol, r.vendor, r.read_on, r.listed, r.type, r.weighted_shares, r.tenant_id "
            "FROM vendor_share_reading r WHERE r.security_id = %s",
            (ids["PCG"],),
        )
        (row,) = cur.fetchall()
    db.rollback()
    assert (row["symbol"], row["vendor"], row["read_on"], row["listed"], row["type"]) == (
        "PCG",
        "massive",
        today,
        True,
        "CS",
    )
    assert row["weighted_shares"] == 2_202_429_703 and row["tenant_id"] == DATA_TENANT_ID
    asked = len(vendor.asked)
    code, out = _main(path, "--apply")  # the same market day: every company already has its reading
    assert code == 0 and "stored: 0 reading(s) written" in out
    assert len(vendor.asked) == asked  # resumed: no vendor read at all
    assert _counts(db) == (5, 5)  # COUNTED: the re-run added no row
    rows = _csv(path)
    assert all(r["read"] == "stored_today" for r in rows.values())
    assert rows["PCG"]["outcome"] == "differs" and rows["NKE"]["outcome"] == "agrees"


def test_a_limit_bounds_the_reads_and_the_next_run_picks_up_where_it_stopped(db, world):
    ids, vendor, path, today = world
    code, out = _main(path, "--apply", "--limit", "2")
    assert code == 0 and vendor.symbols == ["ATEYY", "FMS"]
    assert _counts(db) == (2, 5)
    rows = _csv(path)
    assert {t: r["read"] for t, r in rows.items()} == {
        "ATEYY": "this_run",
        "FMS": "this_run",
        "NKE": "not_read",
        "PCG": "not_read",
        "ZZUR": "not_read",
    }
    assert rows["PCG"]["outcome"] == "no_reading" and rows["PCG"]["vendor_shares"] == ""
    code, _ = _main(path, "--apply", "--limit", "2")
    assert vendor.symbols == [
        "ATEYY",
        "FMS",
        "NKE",
        "PCG",
    ]  # the stored two were skipped, not re-read
    assert _counts(db) == (4, 5)


def test_an_earlier_days_reading_is_read_again_today_as_a_new_row(db, world):
    ids, vendor, path, today = world
    from repositories import vendor_share_repo

    vendor_share_repo.append_reading(
        db,
        security_id=ids["NKE"],
        symbol="NKE",
        read_on=today - timedelta(days=7),
        listed=True,
        weighted_shares=Decimal(1_400_000_000),
    )
    db.commit()
    code, _ = _main(path, "--apply", "--tickers", "NKE")
    assert code == 0 and vendor.symbols == ["NKE"]
    assert _counts(db) == (2, 5)  # last week's reading stays; today's is appended
    assert _csv(path)["NKE"]["vendor_shares"] == "1485308829"


# --- failures and the window -----------------------------------------------------------------------------------


def _boom(what: str = "HTTP 500 for x") -> MassiveReferenceError:
    return MassiveReferenceError(f"Massive.com ticker overview: {what}")


def test_a_failed_read_is_its_companys_alone_and_the_run_goes_on(db, world, failed_reads):
    """A symbol that fails in the middle: the company is listed ``failed`` with the failure's words, nothing is
    stored for it, every later company is read, and the run ends 0. Its next read is last."""
    ids, vendor, path, today = world
    vendor.answers["NKE"] = _boom()
    code, out = _main(path, "--apply")
    assert code == 0
    assert vendor.symbols == ["ATEYY", "FMS", "NKE", "PCG", "ZZUR"]
    assert _counts(db) == (4, 5)  # one row per company read; none for NKE
    rows = _csv(path)
    assert {t: r["read"] for t, r in rows.items()} == {
        "ATEYY": "this_run",
        "FMS": "this_run",
        "NKE": "failed",
        "PCG": "this_run",
        "ZZUR": "this_run",
    }
    assert rows["NKE"]["note"] == "the read failed: Massive.com ticker overview: HTTP 500 for x"
    assert rows["NKE"]["vendor_shares"] == "" and rows["NKE"]["outcome"] == "no_reading"
    assert "failed reads (nothing stored for them; read last next time), 1:" in out
    assert "STOPPED" not in out
    assert list(json.loads(failed_reads.read_text(encoding="utf-8"))) == [str(ids["NKE"])]
    order = [c.ticker for c in vsc.covered(db, today)]
    db.rollback()
    assert order[-1] == "NKE"  # its last read failed: read last, whatever its ticker
    # the same day again, the vendor answering: only NKE is asked, and it leaves the memory
    vendor.answers["NKE"] = _answer("NKE")
    code, _ = _main(path, "--apply")
    assert code == 0 and vendor.symbols[5:] == ["NKE"]
    assert _counts(db) == (5, 5)
    assert json.loads(failed_reads.read_text(encoding="utf-8")) == {}


def test_three_failed_reads_in_a_row_stop_the_run_and_keep_what_was_read(db, world):
    ids, vendor, path, today = world
    for t in ("FMS", "NKE", "PCG"):
        vendor.answers[t] = _boom()
    code, out = _main(path, "--apply")
    assert code == vsc.EXIT_FAILED and vsc.MAX_FAILURES_IN_A_ROW == 3
    assert vendor.symbols == ["ATEYY", "FMS", "NKE", "PCG"]  # ZZUR never asked: no retry storm
    assert _counts(db) == (1, 5)  # committed per company: what was read is kept
    assert (
        "STOPPED: 3 vendor reads failed in a row (the last: Massive.com ticker overview: "
        "HTTP 500 for x); the rest were not read" in out
    )
    rows = _csv(path)
    assert [rows[t]["read"] for t in ("FMS", "NKE", "PCG", "ZZUR")] == [
        "failed",
        "failed",
        "failed",
        "not_read",
    ]


def test_a_read_that_succeeds_between_failures_keeps_the_run_going(db, world):
    ids, vendor, path, today = world
    for t in ("ATEYY", "FMS", "PCG"):
        vendor.answers[t] = _boom()
    code, out = _main(path, "--apply")
    assert code == 0 and "STOPPED" not in out  # never three IN A ROW
    assert vendor.symbols == ["ATEYY", "FMS", "NKE", "PCG", "ZZUR"]
    assert _counts(db) == (2, 5)


def test_a_dry_run_keeps_no_memory_of_a_failed_read(db, world, failed_reads):
    ids, vendor, path, today = world
    vendor.answers["NKE"] = _boom()
    code, _ = _main(path)
    assert code == 0 and _csv(path)["NKE"]["read"] == "failed"
    assert not failed_reads.exists() and _counts(db) == (0, 5)


def test_an_unreadable_memory_holds_no_company_back(db, world, failed_reads):
    ids, vendor, path, today = world
    failed_reads.parent.mkdir(parents=True)
    failed_reads.write_text("not json", encoding="utf-8")
    assert vsc.load_failed_reads() == {}
    code, _ = _main(path, "--apply")
    assert code == 0 and vendor.symbols == ["ATEYY", "FMS", "NKE", "PCG", "ZZUR"]


def test_an_unexpected_failure_is_reported_by_its_type_only_never_its_text(db, world):
    ids, vendor, path, today = world
    vendor.answers["ATEYY"] = RuntimeError(f"connection failed for https://x?apiKey={KEY}")
    code, out = _main(path)
    assert code == 0 and "ATEYY: the read failed: RuntimeError" in out
    assert KEY not in out and KEY not in path.read_text(encoding="utf-8")
    assert vendor.symbols == ["ATEYY", "FMS", "NKE", "PCG", "ZZUR"] and _counts(db) == (0, 5)


def test_the_longest_wait_is_read_first_never_read_then_the_oldest_reading(db, world):
    """Not plain ticker order: a run cut short resumes with the companies that have waited longest."""
    from repositories import vendor_share_repo

    ids, vendor, path, today = world
    for ticker, age in (("ATEYY", 3), ("FMS", 10), ("PCG", 10)):
        vendor_share_repo.append_reading(
            db,
            security_id=ids[ticker],
            symbol=ticker,
            read_on=today - timedelta(days=age),
            listed=True,
            weighted_shares=Decimal(1_000),
        )
    db.commit()
    code, _ = _main(path, "--apply", "--limit", "3")
    assert code == 0 and vendor.symbols == [
        "NKE",
        "ZZUR",
        "FMS",
    ]  # never read; then the oldest, by ticker
    assert _counts(db) == (6, 5)
    code, _ = _main(path, "--apply")
    assert vendor.symbols[3:] == ["PCG", "ATEYY"]


@pytest.mark.parametrize("args", [(), ("--apply",)])
def test_it_refuses_to_start_inside_the_nightly_window(db, world, monkeypatch, args):
    ids, vendor, path, today = world
    monkeypatch.setattr(
        vsc, "_inside_the_window", lambda: "inside the nightly window (21:30-23:30)"
    )
    code, out = _main(path, *args)
    assert code == vsc.EXIT_BUSY and "REFUSED" in out and "nightly window" in out
    assert vendor.asked == [] and _counts(db) == (0, 5) and not path.exists()


def test_it_stops_cleanly_on_entering_the_window_mid_run(db, world, monkeypatch):
    ids, vendor, path, today = world
    calls = iter(
        [None, None, None]
    )  # the start check, then two reads; after that the window is open

    def window():
        return next(calls, "inside the nightly window (21:30-23:30)")

    monkeypatch.setattr(vsc, "_inside_the_window", window)
    code, out = _main(path, "--apply")
    assert code == vsc.EXIT_BUSY and "STOPPED: inside the nightly window" in out
    assert vendor.symbols == ["ATEYY", "FMS"] and _counts(db) == (2, 5)
    assert _csv(path)["PCG"]["read"] == "not_read"


def test_no_live_reads_the_cache_only_and_lists_what_is_not_cached(db, world):
    ids, vendor, path, today = world
    vendor.answers["FMS"] = CacheMiss("no cached Massive.com overview of FMS")
    vendor.answers["PCG"] = CacheMiss("written before the share count was kept")
    code, out = _main(path, "--apply", "--no-live")
    assert code == 0  # a cache miss is not a failure: the run goes on
    assert vendor.symbols == ["ATEYY", "FMS", "NKE", "PCG", "ZZUR"]
    assert all(live is False for _, _, live in vendor.asked)
    assert _counts(db) == (3, 5)
    rows = _csv(path)
    assert (rows["FMS"]["read"], rows["FMS"]["outcome"]) == ("not_cached", "no_reading")
    assert rows["NKE"]["read"] == "this_run" and "not_cached 2" in out


def test_no_key_reads_nothing(db, world, monkeypatch):
    ids, vendor, path, today = world
    monkeypatch.setattr(vsc, "default_reference_source", lambda: None)
    code, out = _main(path, "--apply")
    assert code == 0 and "no MASSIVE_API_KEY" in out
    assert vendor.asked == [] and _counts(db) == (0, 5) and not path.exists()


# --- which companies, which symbol ------------------------------------------------------------------------------


def test_tickers_names_exact_master_tickers_and_an_unknown_one_is_refused(db, world):
    ids, vendor, path, today = world
    code, _ = _main(path, "--tickers", "pcg, NKE")
    assert code == 0 and vendor.symbols == ["NKE", "PCG"] and set(_csv(path)) == {"NKE", "PCG"}
    # NONE has no share count shown; PC is not a ticker (never a prefix or fuzzy match)
    for unknown in ("NONE", "PC", "PCG,NOPE"):
        asked = len(vendor.asked)
        code, out = _main(path, "--tickers", unknown)
        assert code == vsc.EXIT_REFUSED and "REFUSED" in out and len(vendor.asked) == asked
    assert _main(path, "--limit", "-1")[0] == vsc.EXIT_REFUSED
    assert _main(path, "--tickers", " , ")[0] == vsc.EXIT_REFUSED
    assert _counts(db) == (0, 5)


def test_the_symbol_asked_for_is_the_securitys_own_vendor_symbol(db, world):
    """The price feed's resolution, exact: the vendor price symbol when one is set, else the ticker, a class
    share's dash a dot. A symbol the reader cannot ask for is listed as skipped with the reason, never guessed.
    """
    ids, vendor, path, today = world
    counted = today - timedelta(days=60)
    renamed = _company(db, "GGRP", price_symbol="BTLN")
    class_b = _company(db, "BRK-B")
    odd = _company(db, "BAD SYM")
    for sid in (renamed, class_b, odd):
        _shares(db, sid, 10_000_000, counted)
    db.commit()
    vendor.answers["BTLN"] = ShareOverview(None)  # the vendor's "not found"
    vendor.answers["BRK.B"] = _answer("BRK.B", measured="NKE")
    code, out = _main(path, "--apply", "--tickers", "GGRP,BRK-B,BAD SYM")
    assert code == 0 and vendor.symbols == ["BRK.B", "BTLN"]  # "BAD SYM" never asked
    rows = _csv(path)
    assert (rows["GGRP"]["symbol"], rows["GGRP"]["vendor_listed"], rows["GGRP"]["outcome"]) == (
        "BTLN",
        "false",
        "no_reading",
    )
    assert rows["BRK-B"]["symbol"] == "BRK.B"
    assert (rows["BAD SYM"]["read"], rows["BAD SYM"]["symbol"]) == ("skipped", "")
    assert "not one the Massive.com reader can ask for" in rows["BAD SYM"]["note"]
    assert "skipped (no symbol to ask for), 1:" in out
    assert _counts(db) == (
        2,
        8,
    )  # the not-listed answer is a stored reading too; the skipped one is not


def test_resolve_symbol_is_exact():
    assert vsc.resolve_symbol("PCG", None) == ("PCG", None)
    assert vsc.resolve_symbol("GGRP", "BTLN") == ("BTLN", None)
    assert vsc.resolve_symbol("brk-b", None) == ("BRK.B", None)
    assert vsc.resolve_symbol(None, None) == (None, vsc.SKIP_NO_SYMBOL)
    assert vsc.resolve_symbol(" ", "") == (None, vsc.SKIP_NO_SYMBOL)
    sym, why = vsc.resolve_symbol("BAD SYM", None)
    assert sym is None and "BAD SYM" in why


def test_help_states_the_six_hours(capsys):
    with pytest.raises(SystemExit) as stop:
        vsc.main(["--help"])
    assert stop.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "about 6 hours" in text and "Dry run by default" in text


# --- the steward's queue: covered whether or not a count shows, and read first ------------------------------------


def _user(db, role: str = "user") -> uuid.UUID:
    from tests.workspaces import new_workspace

    uid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO app_user (id, email, display_name, password_hash, role, workspace_id) "
            "VALUES (%s, %s, 'u', 'x', %s, %s)",
            (uid, f"{uid.hex}@example.test", role, new_workspace(db, "vendor-share-queue")),
        )
    return uid


def _candidate(db, sid: uuid.UUID, shares: int, counted: date, **cols) -> uuid.UUID:
    from repositories import platform_value_repo

    return platform_value_repo.append_candidate(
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
        **cols,
    )


@pytest.fixture
def queue_world(db, world):
    """``world`` plus the steward's share-count queue. Tickers sort AFTER the world's, so "the queue first" is not
    an accident of the alphabet.

    - ``ZQCAND``: no count shown, a share-count candidate awaiting the steward. The candidate is OVID's measured
      vendor count (the pilot found the vendor equal to OVID's newer candidate): it agrees.
    - ``ZQPEND``: a count shown (PCG's, which differs) and a NEWER candidate pending beside it, equal to the
      vendor's count: the shown count differs, the candidate agrees.
    - ``ZQFLAG``: a count shown (NKE's, which agrees) with an open flag from a user on the share count.
    - ``ZQAUD``: a count shown with an open audit finding on it.
    - ``ZQOLD``: a count shown dated past the age limit.
    - ``ZQNOSY``: awaiting, with a ticker the reader cannot ask for.
    - ``ZZCASH``: a count shown and an open user flag on its CASH only: not in the share-count queue.
    """
    from platform_values import flags

    ids, vendor, path, today = world
    counted = today - timedelta(days=60)
    for t in ("ZQCAND", "ZQPEND", "ZQFLAG", "ZQAUD", "ZQOLD", "ZQ NOSY", "ZZCASH"):
        ids[t] = _company(db, t)
    _candidate(db, ids["ZQCAND"], 188_731_914, counted)
    _shares(db, ids["ZQPEND"], 2_680_110_496, counted)
    _candidate(db, ids["ZQPEND"], 2_202_429_703, counted + timedelta(days=30))
    _shares(db, ids["ZQFLAG"], 1_485_308_829, counted)
    _shares(db, ids["ZQAUD"], 1_485_308_829, counted)
    _shares(db, ids["ZQOLD"], 1_485_308_829, today - timedelta(days=700))
    _candidate(db, ids["ZQ NOSY"], 5_000_000, counted)
    _shares(db, ids["ZZCASH"], 1_485_308_829, counted)
    user, steward = _user(db), _user(db, "super_admin")
    for ticker, value_type in (("ZQFLAG", "shares_outstanding"), ("ZZCASH", "cash_burn")):
        flags.raise_flag(
            db,
            user_id=user,
            security_id=ids[ticker],
            value_type=value_type,
            note=None,
            charge=lambda: True,
        )
    flags.raise_audit_finding(
        db,
        steward_user_id=steward,
        security_id=ids["ZQAUD"],
        value_type="shares_outstanding",
        note="Audit: [key ab] a test finding",
    )
    db.commit()
    vendor.answers.update(
        {
            "ZQCAND": _answer("ZQCAND", measured="OVID"),
            "ZQPEND": _answer("ZQPEND", measured="PCG"),
            "ZQFLAG": _answer("ZQFLAG", measured="NKE"),
            "ZQAUD": _answer("ZQAUD", measured="NKE"),
            "ZQOLD": _answer("ZQOLD", measured="NKE"),
            "ZZCASH": _answer("ZZCASH", measured="NKE"),
        }
    )
    return ids, vendor, path, today


QUEUE = ["ZQAUD", "ZQCAND", "ZQFLAG", "ZQOLD", "ZQPEND"]  # the askable queue companies, by ticker
REST = ["ATEYY", "FMS", "NKE", "PCG", "ZZCASH", "ZZUR"]


def test_the_queue_is_covered_with_or_without_a_count_and_read_before_everyone_else(
    db, queue_world
):
    ids, vendor, path, today = queue_world
    before = _counts(db)
    code, out = _main(path)
    assert code == 0 and _counts(db) == before  # a dry run: nothing stored
    assert vendor.symbols == QUEUE + REST  # the queue first, then the rest by ticker
    rows = _csv(path)
    assert set(rows) == {"ZQ NOSY", *QUEUE, *REST}
    assert {t: r["queue_reasons"] for t, r in rows.items() if r["in_queue"] == "true"} == {
        "ZQ NOSY": "candidate",
        "ZQAUD": "audit_finding",
        "ZQCAND": "candidate",
        "ZQFLAG": "user_flag",
        "ZQOLD": "past_age_limit",
        "ZQPEND": "candidate",
    }
    assert all(rows[t]["in_queue"] == "false" and rows[t]["queue_reasons"] == "" for t in REST)
    # no count shown: the company is still read; the shown comparison says so, the candidate is compared
    cand = rows["ZQCAND"]
    assert (cand["read"], cand["stored_shares"], cand["value_state"]) == (
        "this_run",
        "",
        "awaiting_steward",
    )
    assert (cand["outcome"], cand["gap_pct"]) == ("not_comparable", "")
    assert (cand["vendor_shares"], cand["candidate_shares"]) == ("188731914", "188731914")
    assert (cand["candidate_outcome"], float(cand["candidate_gap_pct"])) == ("agrees", 0.0)
    assert cand["candidate_as_of"] == (today - timedelta(days=60)).isoformat()
    # a count shown AND a newer candidate: two comparisons, each with its own outcome and gap
    pend = rows["ZQPEND"]
    assert (pend["outcome"], pend["candidate_outcome"]) == ("differs", "agrees")
    assert float(pend["gap_pct"]) == pytest.approx(21.69, abs=0.01)
    assert (pend["candidate_in_vendor_units"], float(pend["candidate_gap_pct"])) == (
        "2202429703",
        0.0,
    )
    # no candidate: the candidate comparison is blank, never an outcome
    for t in ("ZQFLAG", "ZQAUD", "ZQOLD", "PCG", "ZZCASH"):
        assert (rows[t]["candidate_outcome"], rows[t]["candidate_gap_pct"]) == ("", ""), t
        assert rows[t]["candidate_shares"] == ""
    assert (
        rows["ZQ NOSY"]["read"] == "skipped"
        and rows["ZQ NOSY"]["candidate_outcome"] == "no_reading"
    )
    assert "steward's queue: 6 companies · read 5 · remain 0 · no symbol to ask for 1" in out
    assert "awaiting candidate, outcomes of the 2 with a reading: agrees 2" in out
    assert (
        "count shown, outcomes of the 11 with a reading (threshold 1%): "
        "agrees 6 · differs 2 · not_comparable 2 · no_reading 1"
    ) in out
    assert "not_comparable: no_stored_count 1" in out


def test_flagged_reads_only_the_queue_and_a_rerun_adds_no_row(db, queue_world):
    ids, vendor, path, today = queue_world
    code, out = _main(path, "--flagged", "--apply")
    assert code == 0 and vendor.symbols == QUEUE
    assert set(_csv(path)) == {"ZQ NOSY", *QUEUE}  # nobody outside the queue is even listed
    assert _counts(db) == (5, 10) and "stored: 5 reading(s) written" in out
    with db.cursor() as cur:
        cur.execute(
            "SELECT weighted_shares FROM vendor_share_reading WHERE security_id = %s",
            (ids["ZQCAND"],),
        )
        assert [r["weighted_shares"] for r in cur.fetchall()] == [
            188_731_914
        ]  # no count shown, read
    db.rollback()
    code, out = _main(path, "--flagged", "--apply")
    assert code == 0 and vendor.symbols == QUEUE  # resumed: no second vendor read
    assert _counts(db) == (5, 10)  # COUNTED: the re-run added no row; no share count changed
    assert "steward's queue: 6 companies · read 5 · remain 0" in out
    rows = _csv(path)
    assert all(rows[t]["read"] == "stored_today" for t in QUEUE)
    assert rows["ZQCAND"]["candidate_outcome"] == "agrees"  # compared from the stored reading


def test_a_limited_run_serves_the_queue_first_and_the_summary_says_what_remains(db, queue_world):
    ids, vendor, path, today = queue_world
    code, out = _main(path, "--apply", "--limit", "3")
    assert code == 0 and vendor.symbols == QUEUE[:3]
    assert "steward's queue: 6 companies · read 3 · remain 2 · no symbol to ask for 1" in out
    code, out = _main(path, "--apply", "--limit", "3")
    assert vendor.symbols == QUEUE + REST[:1]  # the queue is finished before anyone else is read
    assert "steward's queue: 6 companies · read 5 · remain 0" in out
    assert _counts(db) == (6, 10)


def test_flagged_with_tickers_refuses_a_company_outside_the_queue(db, queue_world):
    ids, vendor, path, today = queue_world
    code, out = _main(path, "--flagged", "--tickers", "PCG")
    assert code == vsc.EXIT_REFUSED and "in the steward queue" in out and vendor.asked == []
    code, _ = _main(path, "--flagged", "--tickers", "ZQCAND")
    assert code == 0 and vendor.symbols == ["ZQCAND"]
    # without --flagged, a queue company with no count shown is a known ticker too
    code, _ = _main(path, "--tickers", "ZQCAND,PCG")
    assert code == 0 and vendor.symbols == ["ZQCAND", "ZQCAND", "PCG"]


def test_the_queue_is_the_stewards_own_reads(db, queue_world):
    """``steward_queue`` against the route's own union (``admin_platform_values._queue_rows``): every company the
    route lists with a share-count reason is in the sweep's queue, and nobody else."""
    from app.routers import admin_platform_values as route

    ids, vendor, path, today = queue_world
    mine = vsc.steward_queue(db, today)
    theirs = {
        r.security_id
        for r in route._queue_rows(db)
        if r.shares is not None
        or r.aged is not None
        or (r.open_flags is not None and r.open_flags.shares > 0)
        or (r.open_findings is not None and r.open_findings.shares > 0)
    }
    db.rollback()
    assert set(mine) == theirs == {ids[t] for t in ("ZQ NOSY", *QUEUE)}
    assert ids["ZZCASH"] in {
        r.security_id for r in route._queue_rows(db)
    }  # the cash flag: not ours
    db.rollback()
    assert mine[ids["ZQCAND"]].candidate["shares"] == 188_731_914
    assert mine[ids["ZQFLAG"]].candidate is None


def test_a_finding_on_a_replaced_count_is_no_reason_to_be_in_the_queue(db, queue_world):
    """ZQAUD's only reason is its audit finding. A newer count replaces the one the finding was about
    (``flags.is_replaced``): the finding stays open but is not owed, so ZQAUD leaves the sweep's queue, as it
    leaves the route's Audit findings card."""
    from app.routers import admin_platform_values as route

    ids, vendor, path, today = queue_world
    _shares(db, ids["ZQAUD"], 1_500_000_000, today - timedelta(days=5))
    db.commit()
    mine = vsc.steward_queue(db, today)
    rows = {r.security_id: r for r in route._queue_rows(db)}
    db.rollback()
    assert ids["ZQAUD"] not in mine
    aud = rows[ids["ZQAUD"]]
    assert aud.open_findings is None and len(aud.superseded) == 1  # the route's own split agrees
    assert set(mine) == {ids[t] for t in ("ZQ NOSY", *QUEUE) if t != "ZQAUD"}


def test_inside_the_queue_too_the_longest_wait_is_first_and_the_queue_still_precedes_the_rest(
    db, queue_world
):
    from repositories import vendor_share_repo

    ids, vendor, path, today = queue_world
    vendor_share_repo.append_reading(
        db,
        security_id=ids["ZQAUD"],
        symbol="ZQAUD",
        read_on=today - timedelta(days=5),
        listed=True,
        weighted_shares=Decimal(1_000),
    )
    db.commit()
    code, _ = _main(path, "--apply")
    assert code == 0
    # ZQAUD has a reading, so it follows the never-read queue companies, and still precedes every other company
    assert vendor.symbols == [*QUEUE[1:], "ZQAUD", *REST]
