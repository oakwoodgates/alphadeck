"""The filing symbol (``issuer_trading_symbol``, migration 0224) captured by the parser and the ingest, and the
NARROW title repair ``pipeline.repair_insider_trading_symbol``: it versions only the stored NULL-title rows whose
cached filing states a title that makes a title screen fire, on REAL filings (the three #755 fixtures).

THE EQUIVALENCE: per issuer, a security stored the pre-0041/0224 way (no title, no symbol on the rows the test
strips) and then narrow-repaired reads exactly like a security ingested with every field the filing states (what a
full fill of every NULL converges to): the conviction score, the sell signal, the display flow, every row's buy and
sell character and the Ticker Lookup filings tags, on several nights.

COUNT THE TABLE: the dry run writes nothing; ``--apply`` appends exactly the planned versions; a re-run appends
nothing (``count(*)``, not the as-of read); an uncached filing stays as stored.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

import ingest.edgar.form4 as form4
from db.session import DEFAULT_TENANT_ID
from domain.config import DEFAULT_CONFIG
from domain.insider_instrument import OTHER_SECURITY
from pipeline import repair_insider_trading_symbol as repair
from signals import insider_conviction, insider_sell
from signals.base import PointInTimeData
from signals.display import insider_flow

FAR = datetime(2100, 1, 1, tzinfo=timezone.utc)
FIX = Path(__file__).resolve().parents[1] / "fixtures" / "edgar"
COMMON = "0000912282-26-000833"  # five open-market buys of "Common Shares"
PLACEMENT = (
    "0000912282-26-000910"  # the same issuer: one buy of "Series D Convertible Preferred Stock"
)
PAR = "0000897069-26-001838"  # another issuer: one buy of a cumulative preferred at its par
FILINGS = {
    COMMON: "form4_common_cluster_0000912282-26-000833.xml",
    PLACEMENT: "form4_preferred_placement_0000912282-26-000910.xml",
    PAR: "form4_par_preferred_0000897069-26-001838.xml",
}
NAME = "Fixture Co"  # one master name for every security, so no reader sees a difference there


def _xml(acc: str) -> str:
    return (FIX / FILINGS[acc]).read_text(encoding="utf-8")


def _cik(acc: str) -> str:
    return form4.parse_form4(_xml(acc))[0]["issuer_cik"]


def _filed_symbol() -> str:
    (sym,) = {
        r["issuer_trading_symbol"] for a in (COMMON, PLACEMENT) for r in form4.parse_form4(_xml(a))
    }
    return sym


def _security(db, ticker: str, cik: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik, NAME, "2020-01-01"),
        )
    db.commit()
    return sid


def _count(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_insider_txn")
        return cur.fetchone()["n"]


def _store(db, monkeypatch, sid, filings: dict[str, bool]) -> None:
    """Ingest each filing under ``sid`` through the real ``ingest_form4``, stored without the symbol (pre-0224)
    and, where ``filings[acc]`` is False, without the title too (pre-0041)."""
    real = form4.parse_form4
    for acc, keep_title in filings.items():

        def pre(doc, keep_title=keep_title):
            rows = [{**r, "issuer_trading_symbol": None} for r in real(doc)]
            return rows if keep_title else [{**r, "security_title": None} for r in rows]

        with monkeypatch.context() as m:
            m.setattr(form4, "parse_form4", pre)
            form4.ingest_form4(db, sid, _xml(acc), acc)
    db.commit()


@pytest.fixture
def cache(tmp_path):
    for acc in FILINGS:
        d = tmp_path / "forms" / acc
        d.mkdir(parents=True)
        (d / "form4.xml").write_text(_xml(acc), encoding="utf-8")
    return tmp_path


@pytest.fixture
def tape(db, monkeypatch):
    """The mixed stored tape. Bare securities, as the ingest stored them before 0041/0224:

    - ``a`` (issuer 1): the common buys and the placement, both without a title (common NULL + non-common NULL);
    - ``b`` (issuer 1): the common buys WITH their title, the placement without (common titled + non-common NULL);
    - ``c`` (issuer 2): the par preferred without a title (non-common NULL);
    - ``d`` (issuer 2): the par preferred WITH its title (non-common titled: never a target).

    Full securities, ingested with every field the filing states: ``full1`` (issuer 1), ``full2`` (issuer 2).
    """
    c1, c2 = _cik(COMMON), _cik(PAR)
    s = {
        "a": _security(db, "TSTA", c1),
        "b": _security(db, "TSTB", c1),
        "c": _security(db, "TSTC", c2),
        "d": _security(db, "TSTD", c2),
        "full1": _security(db, "TSTE", c1),
        "full2": _security(db, "TSTF", c2),
    }
    _store(db, monkeypatch, s["a"], {COMMON: False, PLACEMENT: False})
    _store(db, monkeypatch, s["b"], {COMMON: True, PLACEMENT: False})
    _store(db, monkeypatch, s["c"], {PAR: False})
    _store(db, monkeypatch, s["d"], {PAR: True})
    for sid, accs in ((s["full1"], (COMMON, PLACEMENT)), (s["full2"], (PAR,))):
        for acc in accs:
            form4.ingest_form4(db, sid, _xml(acc), acc)
    db.commit()
    return s


QUIET = {"log": lambda *_: None}


# --- the capture ------------------------------------------------------------------------------------------


def test_the_parser_reads_the_filing_symbol_on_every_row():
    rows = form4.parse_form4(_xml(PLACEMENT))
    assert rows and all(r["issuer_trading_symbol"] for r in rows)
    assert len({r["issuer_trading_symbol"] for r in rows}) == 1


def test_an_absent_or_empty_symbol_parses_to_none():
    doc = _xml(COMMON)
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
    sid = _security(db, "TSTA", _cik(COMMON))
    form4.ingest_form4(db, sid, _xml(COMMON), COMMON)
    db.commit()
    rows = repair.latest_null_title_rows(db, DEFAULT_TENANT_ID, [sid])
    assert rows == []  # titled on ingest: never a target
    with db.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT issuer_trading_symbol FROM fact_insider_txn WHERE security_id = %s",
            (sid,),
        )
        assert [r["issuer_trading_symbol"] for r in cur.fetchall()] == [_filed_symbol()]


# --- which rows: the title screens ----------------------------------------------------------------------------


def test_title_screens_on_the_real_rows():
    placement = form4.parse_form4(_xml(PLACEMENT))[0]
    common = form4.parse_form4(_xml(COMMON))[0]
    assert repair.title_screens(placement) == {OTHER_SECURITY}
    assert repair.title_screens(common) == frozenset()
    # a NULL title fires no screen: any screen the filed title fires is a change
    assert repair.title_screens({**placement, "security_title": None}) == frozenset()


def test_the_foreign_ordinary_screen_reads_the_title_too():
    """The title also drives the foreign-ordinary screen (with a stored foreign symbol), on code P and S. Real
    parsed rows: the home-market ordinary buy and sale fire it, the depositary buys do not, and each fires
    nothing with its title NULL."""
    mixed = form4.parse_form4((FIX / "form4_tsm_mixed.xml").read_text(encoding="utf-8"))
    ordinary = form4.parse_form4((FIX / "form4_pbr_ordinary.xml").read_text(encoding="utf-8"))
    fired = [repair.title_screens(r) for r in [*mixed, *ordinary]]
    assert fired == [
        frozenset(),
        frozenset(),
        {repair.FOREIGN_ORDINARY},
        {repair.FOREIGN_ORDINARY},
        {repair.FOREIGN_ORDINARY},
    ]
    assert [r["txn_code"] for r in ordinary] == ["S", "P"]
    assert all(
        repair.title_screens({**r, "security_title": None}) == frozenset()
        for r in [*mixed, *ordinary]
    )


def test_a_non_common_title_on_any_code_changes_the_filings_tag():
    """Direct-input contract: the Ticker Lookup filings page tags a whole Form 4 from ANY of its rows, so the
    repair reads the non-common screen on every code (a code-A grant of preferred included)."""
    from dashboards.filings import TAG_OTHER_SECURITY, Who, rows_from_insider_txns

    grant = {
        "accession": "0000000000-26-000001",
        "txn_code": "A",
        "valid_from": date(2026, 3, 2),
        "shares": 100.0,
        "insider_name": "A",
        "recorded_at": datetime(2026, 3, 3, tzinfo=timezone.utc),
        "security_title": "Series A Preferred Stock",
    }
    who = Who(uuid.uuid4(), "TST")
    (titled,) = rows_from_insider_txns([grant], who)
    (bare,) = rows_from_insider_txns([{**grant, "security_title": None}], who)
    assert TAG_OTHER_SECURITY in titled.tags and TAG_OTHER_SECURITY not in bare.tags
    assert repair.title_screens(grant) == {OTHER_SECURITY}
    # the foreign-ordinary screen is read on P and S only
    fsym = {"issuer_foreign_symbol": "9999.TW", "security_title": "Common Shares (9999.TW)"}
    assert repair.title_screens({**grant, **fsym}) == frozenset()
    assert repair.title_screens({**grant, **fsym, "txn_code": "P"}) == {repair.FOREIGN_ORDINARY}


# --- the repair: count the table ----------------------------------------------------------------------------


def test_the_dry_run_writes_nothing_and_lists_every_title(db, tape, cache):
    before = _count(db)
    res = repair.run_repair(db, cache_dir=cache, apply=False, **QUIET)
    db.rollback()
    assert _count(db) == before == 5 + 1 + 5 + 1 + 1 + 1 + 5 + 1 + 1
    # NULL-title rows: a 5 common + 1 placement, b 1 placement, c 1 par
    assert (res.rows_null_title, res.accessions) == (8, 3)
    assert (res.rows_versioned, res.symbols_filled) == (3, 3)
    assert (res.left_null_no_screen, res.filing_states_no_title) == (5, 0)
    placement = form4.parse_form4(_xml(PLACEMENT))[0]["security_title"]
    par = form4.parse_form4(_xml(PAR))[0]["security_title"]
    assert res.title_list() == [
        {"title": placement, "rows": 2, "by_code": {"P": 2}, "screens": [OTHER_SECURITY]},
        {"title": par, "rows": 1, "by_code": {"P": 1}, "screens": [OTHER_SECURITY]},
    ]
    assert json.loads(json.dumps(res.as_json(), default=str))["titles"] == res.title_list()


def test_the_cli_dry_run_prints_and_writes_the_full_title_list(db, tape, cache, tmp_path, capsys):
    out = tmp_path / "report.json"
    before = _count(db)
    repair.main(["--cache-dir", str(cache), "--report-json", str(out)])
    assert _count(db) == before
    printed = capsys.readouterr().out
    assert "DRY-RUN" in printed and "every title the apply writes: 2 distinct, 3 rows" in printed
    assert "[P:2] [other_security]  Series D Convertible Preferred Stock" in printed
    report = json.loads(out.read_text(encoding="utf-8"))
    assert [(e["title"], e["rows"]) for e in report["titles"]] == [
        ("Series D Convertible Preferred Stock", 2),
        ("9.25% Series B Cumulative Redeemable Preferred Stock", 1),
    ]


def test_apply_versions_the_narrow_set_and_a_rerun_appends_nothing(db, tape, cache):
    before = _count(db)
    with db.cursor() as cur:
        cur.execute("SELECT now() AS t")
        started = cur.fetchone()["t"]
    db.commit()
    res = repair.run_repair(db, cache_dir=cache, apply=True, **QUIET)
    assert _count(db) - before == res.rows_versioned == 3
    with db.cursor() as cur:
        cur.execute(
            "SELECT v.security_id, v.accession, v.security_title, v.issuer_trading_symbol, v.recorded_at, "
            "o.recorded_at AS old_recorded_at, now() AS db_now FROM fact_insider_txn v "
            "JOIN fact_insider_txn o ON o.id = v.supersedes"
        )
        versions = cur.fetchall()
    assert sorted((v["security_id"], v["accession"]) for v in versions) == sorted(
        [(tape["a"], PLACEMENT), (tape["b"], PLACEMENT), (tape["c"], PAR)]
    )
    assert all(v["security_title"] and v["issuer_trading_symbol"] for v in versions)
    # recorded_at is the database's now at the repair, never backdated: after the stored row and the run's start
    assert all(
        v["old_recorded_at"] < v["recorded_at"] and started <= v["recorded_at"] <= v["db_now"]
        for v in versions
    )
    # the common rows on ``a`` stay NULL: a common title changes no screen
    left = repair.latest_null_title_rows(db, DEFAULT_TENANT_ID, [tape["a"]])
    assert {r["accession"] for r in left} == {COMMON} and len(left) == 5

    after_first = _count(db)
    again = repair.run_repair(db, cache_dir=cache, apply=True, **QUIET)
    assert again.rows_versioned == 0 and again.left_null_no_screen == 5
    assert _count(db) == after_first == before + 3  # count(*), not the as-of read


def test_an_uncached_filing_stays_as_stored(db, tape, tmp_path):
    d = tmp_path / "forms" / COMMON
    d.mkdir(parents=True)
    (d / "form4.xml").write_text(_xml(COMMON), encoding="utf-8")
    before = _count(db)
    res = repair.run_repair(db, cache_dir=tmp_path, apply=True, **QUIET)
    assert sorted(res.not_cached) == sorted([PAR, PLACEMENT])
    assert _count(db) - before == res.rows_versioned == 0


# --- the equivalence: narrow == full on every reader -----------------------------------------------------------


NIGHTS = {
    "full1": [
        date(2026, 6, 12),
        date(2026, 6, 15),
        date(2026, 6, 30),
        date(2026, 7, 15),
        date(2026, 9, 1),
    ],
    "full2": [date(2026, 10, 8), date(2026, 10, 15), date(2026, 12, 1)],
}
PAIRS = {"a": "full1", "b": "full1", "c": "full2", "d": "full2"}


def _event(ev, sid) -> str | None:
    return (
        None
        if ev is None
        else json.dumps(ev.model_dump(mode="json"), sort_keys=True).replace(str(sid), "SID")
    )


def _outcomes(db, sid, asof: date) -> dict:
    """Everything a title screen reaches, on one security and night, with the security id taken out."""
    from dashboards.filings import Who, rows_from_insider_txns

    pit = PointInTimeData(db, asof=asof, known_at=FAR, basket=[sid], workspace=DEFAULT_TENANT_ID)
    rows = pit.insider_txns(sid)
    flow = insider_flow.display(pit, sid, asof)
    filings = rows_from_insider_txns(rows, Who(sid, "TST", None, NAME))
    keep = ("form", "accession", "headline", "detail", "tags", "routine", "usd")
    return {
        "conviction": _event(insider_conviction.detect(pit, sid, asof), sid),
        "sell": _event(insider_sell.detect(pit, sid, asof), sid),
        "flow": None if flow is None else json.dumps(flow.model_dump(mode="json"), sort_keys=True),
        "buy_character": sorted(
            (r["accession"], r["txn_seq"], insider_flow._screen(r, {}, NAME))
            for r in rows
            if r["txn_code"] == "P"
        ),
        # the sell screen's per-row classification (the #755 filings hold no sale, so it is read on every row)
        "sell_character": sorted(
            (r["accession"], r["txn_seq"], insider_sell._screen(r, {}, NAME, DEFAULT_CONFIG))
            for r in rows
        ),
        "filings": sorted((tuple((k, str(asdict(f)[k])) for k in keep) for f in filings)),
    }


def test_the_narrow_apply_reads_exactly_like_a_full_fill(db, tape, cache):
    def all_outcomes():
        return {
            (bare, asof): _outcomes(db, tape[bare], asof)
            for bare, full in PAIRS.items()
            for asof in NIGHTS[full]
        }

    full = {
        (bare, asof): _outcomes(db, tape[PAIRS[bare]], asof)
        for bare in PAIRS
        for asof in NIGHTS[PAIRS[bare]]
    }
    before = all_outcomes()
    # not vacuous: before the repair the bare tapes read differently (the placement night fires a cluster that
    # the full fill screens; the par preferred counts as a $1M buy)
    assert before != full
    assert before[("a", date(2026, 6, 30))]["conviction"] is not None
    assert full[("a", date(2026, 6, 30))]["conviction"] is None
    assert before[("c", date(2026, 10, 8))]["conviction"] is not None

    res = repair.run_repair(db, cache_dir=cache, apply=True, **QUIET)
    assert res.rows_versioned == 3
    after = all_outcomes()
    for key in after:
        assert after[key] == full[key], key
    # and the readers did see the screens (the full side is not trivially empty)
    assert any(OTHER_SECURITY in str(o["buy_character"]) for o in full.values())
    assert any(o["conviction"] is not None for o in full.values())
