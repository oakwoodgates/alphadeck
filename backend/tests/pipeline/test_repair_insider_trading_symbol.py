"""The filing symbol (``issuer_trading_symbol``, migration 0224): captured by the parser and the ingest, and
backfilled onto rows stored before it by ``pipeline.repair_insider_trading_symbol`` — on REAL filings stored the
way the pre-0224 ingest stored them (no symbol; one with no title either, as before 0041).

COUNT THE TABLE: the dry run writes nothing; ``--apply`` appends exactly the planned versions; a re-run appends
nothing; the same filing under two securities of one CIK repairs both without colliding (the 0037 shape); an
uncached filing stays as stored. The measurement reports the rows whose symbol differs from the member's ticker.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

import ingest.edgar.form4 as form4
from db.session import DEFAULT_TENANT_ID
from pipeline import repair_insider_trading_symbol as repair

FAR = datetime(2100, 1, 1, tzinfo=timezone.utc)
FIX = Path(__file__).resolve().parents[1] / "fixtures" / "edgar"
FILINGS = {
    "0000912282-26-000833": "form4_common_cluster_0000912282-26-000833.xml",
    "0000912282-26-000910": "form4_preferred_placement_0000912282-26-000910.xml",
}


def _xml(acc: str) -> str:
    return (FIX / FILINGS[acc]).read_text(encoding="utf-8")


def _filed_symbol() -> str:
    (sym,) = {r["issuer_trading_symbol"] for a in FILINGS for r in form4.parse_form4(_xml(a))}
    return sym


def _security(db, ticker: str) -> uuid.UUID:
    cik = form4.parse_form4(_xml("0000912282-26-000833"))[0]["issuer_cik"]
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik, f"{ticker} (fixture)", "2020-01-01"),
        )
    db.commit()
    return sid


def _count(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_insider_txn")
        return cur.fetchone()["n"]


def _latest(db, sid) -> list[dict]:
    return [r for r in repair.latest_rows(db, DEFAULT_TENANT_ID, [sid])]


@pytest.fixture
def cache(tmp_path):
    for acc in FILINGS:
        d = tmp_path / "forms" / acc
        d.mkdir(parents=True)
        (d / "form4.xml").write_text(_xml(acc), encoding="utf-8")
    return tmp_path


@pytest.fixture
def bare(db, monkeypatch):
    """Both filings stored the pre-0224 way (no symbol) under two securities of the SAME CIK; the placement
    also without its title (the pre-0041 shape)."""
    real = form4.parse_form4

    def pre_0224(doc):
        rows = [{**r, "issuer_trading_symbol": None} for r in real(doc)]
        if "Preferred" in doc:
            rows = [{**r, "security_title": None} for r in rows]
        return rows

    sids = [_security(db, "TSTA"), _security(db, "TSTB")]
    with monkeypatch.context() as m:
        m.setattr(form4, "parse_form4", pre_0224)
        for sid in sids:
            for acc in FILINGS:
                form4.ingest_form4(db, sid, _xml(acc), acc)
    db.commit()
    return sids


# --- the capture ------------------------------------------------------------------------------------------


def test_the_parser_reads_the_filing_symbol_on_every_row():
    rows = form4.parse_form4(_xml("0000912282-26-000910"))
    assert rows and all(r["issuer_trading_symbol"] for r in rows)
    assert len({r["issuer_trading_symbol"] for r in rows}) == 1


def test_an_absent_or_empty_symbol_parses_to_none():
    doc = _xml("0000912282-26-000833")
    sym = _filed_symbol()
    for variant in (
        doc.replace(f"<issuerTradingSymbol>{sym}</issuerTradingSymbol>", ""),
        doc.replace(
            f"<issuerTradingSymbol>{sym}</issuerTradingSymbol>",
            "<issuerTradingSymbol> </issuerTradingSymbol>",
        ),
    ):
        assert variant != doc
        assert all(r["issuer_trading_symbol"] is None for r in form4.parse_form4(variant))


def test_the_ingest_stores_the_symbol(db):
    sid = _security(db, "TSTA")
    form4.ingest_form4(db, sid, _xml("0000912282-26-000833"), "0000912282-26-000833")
    db.commit()
    rows = _latest(db, sid)
    assert len(rows) == 5 and {r["issuer_trading_symbol"] for r in rows} == {_filed_symbol()}


# --- the repair: count the table ----------------------------------------------------------------------------


def test_the_dry_run_plans_and_writes_nothing(db, bare, cache):
    before = _count(db)
    res = repair.run_repair(db, cache_dir=cache, apply=False, log=lambda *_: None)
    db.rollback()
    assert _count(db) == before == 12
    assert res.rows_missing == 12 and res.accessions == 2
    assert (res.rows_versioned, res.symbols_filled, res.titles_filled) == (12, 12, 2)


def test_apply_appends_exactly_the_plan_and_a_rerun_appends_nothing(db, bare, cache):
    before = _count(db)
    res = repair.run_repair(db, cache_dir=cache, apply=True, log=lambda *_: None)
    assert (
        _count(db) - before == res.rows_versioned == 12
    )  # both securities of one CIK, no collision
    for sid in bare:
        rows = _latest(db, sid)
        assert {r["issuer_trading_symbol"] for r in rows} == {_filed_symbol()}
        assert all(r["security_title"] for r in rows)
        assert all(r["supersedes"] is not None for r in rows)
    again = repair.run_repair(db, cache_dir=cache, apply=True, log=lambda *_: None)
    assert again.rows_versioned == 0 and _count(db) == before + 12


def test_an_uncached_filing_stays_as_stored(db, bare, tmp_path):
    d = tmp_path / "forms" / "0000912282-26-000833"
    d.mkdir(parents=True)
    (d / "form4.xml").write_text(_xml("0000912282-26-000833"), encoding="utf-8")
    before = _count(db)
    res = repair.run_repair(db, cache_dir=tmp_path, apply=True, log=lambda *_: None)
    assert res.not_cached == ["0000912282-26-000910"]
    assert _count(db) - before == res.rows_versioned == 10
    placement = [r for r in _latest(db, bare[0]) if r["accession"] == "0000912282-26-000910"]
    assert placement and all(r["issuer_trading_symbol"] is None for r in placement)


# --- the measurement (read-only) ----------------------------------------------------------------------------


def test_the_measurement_groups_rows_whose_symbol_differs_from_the_ticker(db, bare, cache):
    res = repair.run_repair(db, cache_dir=cache, apply=False, log=lambda *_: None)
    db.rollback()
    sym = _filed_symbol().upper()
    assert res.symbol_mismatch_rows == {(sym, "TSTA"): 6, (sym, "TSTB"): 6}
    assert {k: len(v) for k, v in res.symbol_mismatch_filings.items()} == {
        (sym, "TSTA"): 2,
        (sym, "TSTB"): 2,
    }
    # the title screen's hits after the fill: the placement row on each security
    assert sum(res.title_screen_rows.values()) == 2


def test_a_symbol_equal_to_the_ticker_is_not_a_mismatch(db, cache):
    sid = _security(db, _filed_symbol().upper())
    for acc in FILINGS:
        form4.ingest_form4(db, sid, _xml(acc), acc)
    db.commit()
    res = repair.run_repair(db, cache_dir=cache, apply=False, log=lambda *_: None)
    db.rollback()
    assert res.rows_with_symbol == 6 and not res.symbol_mismatch_rows


def test_symbol_key_ignores_punctuation_and_case():
    assert repair.symbol_key("brk.b") == repair.symbol_key("BRK-B") == "BRKB"
    assert repair.symbol_key(None) == ""
