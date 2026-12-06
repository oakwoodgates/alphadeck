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


def test_one_failed_read_stops_the_run_and_keeps_what_was_read(db, world):
    ids, vendor, path, today = world
    vendor.answers["NKE"] = MassiveReferenceError("Massive.com ticker overview: HTTP 500 for x")
    code, out = _main(path, "--apply")
    assert code == vsc.EXIT_FAILED
    assert vendor.symbols == ["ATEYY", "FMS", "NKE"]  # PCG and ZZUR never asked: no retry storm
    assert _counts(db) == (2, 5)  # committed per company: what was read is kept
    assert "STOPPED: a vendor read failed (Massive.com ticker overview: HTTP 500 for x)" in out
    rows = _csv(path)
    assert rows["FMS"]["outcome"] == "agrees"
    assert [rows[t]["read"] for t in ("NKE", "PCG", "ZZUR")] == ["not_read"] * 3
    assert "the read failed" in rows["NKE"]["note"]


def test_an_unexpected_failure_is_reported_by_its_type_only_never_its_text(db, world):
    ids, vendor, path, today = world
    vendor.answers["ATEYY"] = RuntimeError(f"connection failed for https://x?apiKey={KEY}")
    code, out = _main(path)
    assert code == vsc.EXIT_FAILED and "RuntimeError" in out
    assert KEY not in out and KEY not in path.read_text(encoding="utf-8")
    assert vendor.symbols == ["ATEYY"] and _counts(db) == (0, 5)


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
