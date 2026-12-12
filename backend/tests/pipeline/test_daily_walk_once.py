"""Walk each company once per nightly pass (``pipeline/walk_memo.py``, ``Settings.nightly_walk_once``).

Two kinds of test. The end-to-end ones run ``run_daily`` over the REAL ``ingest_thesis`` with only the wires
stubbed (SEC's ``httpx.get`` and the price source, the ``test_freeze_floor`` pattern), once with reuse on and once
with the kill switch, and COUNT THE TABLES: the facts stored must not depend on the switch. The others drive the
pass with a direct-input ``ingest_thesis`` stub that honors ``only_security_ids`` (the ``test_daily`` pattern) to
pin which members each thesis walks.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timezone
from functools import partial
from pathlib import Path

import httpx
import pytest

from db.session import DEFAULT_TENANT_ID
from domain.scopes import DATA_TENANT_ID, WORKSPACE_ANY
from domain.settings import get_settings
from ingest.edgar.client import EdgarClient
from ingest.skips import FORM4_OTHER_ISSUER, FORM4_UNPARSEABLE, IngestSkip, skip_key
from pipeline import daily
from pipeline import ingest_thesis as IT
from pipeline.cron_run_log import build_run_payload
from pipeline.edgar_coverage import DEFAULT_FREEZE_COMPLETED_FLOOR, coverage_of
from pipeline.ingest_thesis import NameResult, print_acceptance_line
from pipeline.walk_memo import WalkMemo, is_clean, reused_copy
from repositories import thesis_repo

_ASOF = date(2026, 6, 10)
_XML = (Path(__file__).resolve().parents[1] / "fixtures" / "edgar" / "form4_sample.xml").read_text(
    encoding="utf-8"
)


class _FakeLock:
    def release(self):
        pass


@pytest.fixture(autouse=True)
def _fake_run_lock(monkeypatch):
    monkeypatch.setattr(daily, "acquire_pass_lock", lambda **kw: _FakeLock())


def _walk_once(monkeypatch, on: bool) -> None:
    monkeypatch.setenv("ALPHADECK_NIGHTLY_WALK_ONCE", "true" if on else "false")
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _settings_reset():
    yield
    get_settings.cache_clear()


def _master(db, ticker: str, cik: str | None) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik, "2026-01-01"),
        )
    db.commit()
    return sid


def _thesis(db, name: str, members: list[tuple[str, uuid.UUID]]) -> uuid.UUID:
    tid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, %s)",
            (tid, DEFAULT_TENANT_ID, name, "n"),
        )
        for i, (ticker, sid) in enumerate(members):
            cur.execute(
                "INSERT INTO basket_member "
                "(id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (uuid.uuid4(), DEFAULT_TENANT_ID, tid, i, ticker, "—", sid),
            )
    db.commit()
    return tid


def _health(db, tid):
    with db.cursor() as cur:
        cur.execute(
            "SELECT ingest_fresh, ingest_errors FROM calls WHERE thesis_id=%s ORDER BY seq DESC LIMIT 1",
            (tid,),
        )
        return cur.fetchone()


# --- the end-to-end pass over the REAL ingest (wires stubbed) -------------------------------------------------


def _subs(cik: int) -> dict:
    """One company's submissions: its own Form 4, a Form 4 about ANOTHER issuer (a standing R8-A skip, so the
    skip inventory is not empty) and an 8-K. The own Form 4's listed acceptance time is a day after its filing
    date, so the acceptance clock sets it aside (its header carries none: bounded to the filing date).
    """
    rows = [
        (
            "4",
            f"ACC-{cik}",
            f"xslF345X05/ACC-{cik}.xml",
            "2026-06-02",  # the day after the sample's 2026-06-01 buy, so its rows are stored
            "",
            "2026-06-03T14:00:00.000Z",
        ),
        ("4", f"OTH-{cik}", f"xslF345X05/OTH-{cik}.xml", "2026-05-02", "", ""),
        ("8-K", f"EKA-{cik}", f"ek-{cik}.htm", "2026-05-03", "8.01", ""),
    ]
    return {
        "cik": str(cik),
        "filings": {
            "recent": {
                "form": [r[0] for r in rows],
                "accessionNumber": [r[1] for r in rows],
                "primaryDocument": [r[2] for r in rows],
                "filingDate": [r[3] for r in rows],
                "items": [r[4] for r in rows],
                "acceptanceDateTime": [r[5] for r in rows],
            }
        },
    }


def _sec_wire(monkeypatch) -> list[str]:
    sent: list[str] = []

    def _get(url, **kw):
        sent.append(url)
        req = httpx.Request("GET", url)
        if "/submissions/CIK" in url:
            cik = int(url.rsplit("CIK", 1)[1].split(".")[0])
            return httpx.Response(200, text=json.dumps(_subs(cik)), request=req)
        if "/Archives/" not in url:  # companyfacts and the rest: not served
            return httpx.Response(404, text="", request=req)
        cik = int(url.rsplit("/", 3)[1])
        issuer = 9999 if "OTH" in url else cik
        body = _XML.replace(
            "<issuerCik>0001234567</issuerCik>", f"<issuerCik>{issuer:010d}</issuerCik>"
        )
        return httpx.Response(200, text=body, request=req)

    monkeypatch.setattr(httpx, "get", _get)
    return sent


class _Prices:
    """Bars through 06-09 (fresh for the 06-10 as-of), except STALE's tape, which ended in April."""

    def __init__(self) -> None:
        self.pulls: list[str] = []

    def get_bars(self, ticker, *, allow_live=False, force_refresh=False):
        self.pulls.append(ticker)
        days = (
            (date(2026, 4, 1), date(2026, 4, 2))
            if ticker == "STALE"
            else (date(2026, 6, 8), date(2026, 6, 9))
        )
        return [
            {"d": d, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 100.0}
            for d in days
        ]


_TABLES = (
    "fact_insider_txn",
    "fact_price_eod",
    "fact_corporate_event",
    "fact_activist_stake",
    "fact_filing_index",
    "fact_fund_shares",
    "insider_txn_hold",
    "calls",
)


def _counts(db) -> dict[str, int]:
    out = {}
    with db.cursor() as cur:
        for t in _TABLES:
            cur.execute(f"SELECT count(*) AS n FROM {t}")
            out[t] = cur.fetchone()["n"]
    db.commit()
    return out


def _reset(db) -> None:
    with db.cursor() as cur:
        cur.execute(
            "TRUNCATE thesis, security_master, "
            + ", ".join(t for t in _TABLES if t != "calls")
            + " CASCADE"
        )
    db.commit()


def _pass(db, tmp_path, monkeypatch, *, on: bool, capsys):
    """Build the same universe from scratch and run one live pass over it. Theses run by name: ``a-first``
    holds SHRD, STALE and ONLA; ``b-second`` holds SHRD (twice: two segments), STALE and ONLB; ``c-third`` holds
    only SHRD and STALE, every company an earlier thesis walked."""
    _reset(db)
    _walk_once(monkeypatch, on)
    sent = _sec_wire(monkeypatch)
    prices = _Prices()
    monkeypatch.setattr(IT, "YahooPriceSource", lambda: prices)
    cache = tmp_path / ("on" if on else "off")
    monkeypatch.setattr(
        daily, "EdgarClient", partial(EdgarClient, cache_dir=cache, max_per_sec=1000)
    )
    shared = _master(db, "SHRD", "0000000101")
    stale = _master(db, "STALE", "0000000104")
    only_a = _master(db, "ONLA", "0000000102")
    only_b = _master(db, "ONLB", "0000000103")
    ids = {
        "a": _thesis(db, "a-first", [("SHRD", shared), ("STALE", stale), ("ONLA", only_a)]),
        "b": _thesis(
            db, "b-second", [("SHRD", shared), ("STALE", stale), ("ONLB", only_b), ("SHRD", shared)]
        ),
        "c": _thesis(db, "c-third", [("SHRD", shared), ("STALE", stale)]),
    }
    capsys.readouterr()
    results = daily.run_daily(db, asof=_ASOF, allow_live=True, user_agent="test ua")
    capsys.readouterr()
    by = {r.thesis_id: r for r in results}
    return {
        "by": {k: by[t] for k, t in ids.items()},
        "results": results,
        "counts": _counts(db),
        "health": {k: _health(db, t) for k, t in ids.items()},
        "pulls": list(prices.pulls),
        "subs_reads": sum(1 for u in sent if "/submissions/" in u),
    }


def _artifact(results) -> dict:
    now = datetime(2026, 6, 11, 3, 0, tzinfo=timezone.utc)
    return build_run_payload(results, asof=_ASOF, allow_live=True, started_at=now, finished_at=now)


def _per_thesis(payload, key):
    return {t["name"]: t[key] for t in payload["theses"]}


def test_the_tables_and_the_artifact_do_not_depend_on_the_switch(db, tmp_path, monkeypatch, capsys):
    off = _pass(db, tmp_path, monkeypatch, on=False, capsys=capsys)
    on = _pass(db, tmp_path, monkeypatch, on=True, capsys=capsys)

    # COUNT THE TABLES: the same facts and the same calls-of-record, whichever way the pass walked
    assert on["counts"] == off["counts"]
    assert on["counts"]["fact_insider_txn"] > 0 and on["counts"]["fact_filing_index"] > 0
    assert on["counts"]["fact_corporate_event"] > 0 and on["counts"]["calls"] == 3

    # each company walked ONCE with reuse on (one price pull, one submissions read per company); the kill switch
    # walks every basket row (SHRD 4 rows, STALE 3, ONLA 1, ONLB 1)
    assert sorted(on["pulls"]) == ["ONLA", "ONLB", "SHRD", "STALE"]
    assert sorted(off["pulls"]) == ["ONLA", "ONLB"] + ["SHRD"] * 4 + ["STALE"] * 3
    assert on["subs_reads"] == 4

    # one result per resolved basket row, in basket order, either way
    for k in "abc":
        assert [x.ticker for x in on["by"][k].ingested] == [x.ticker for x in off["by"][k].ingested]
    assert [x.reused for x in on["by"]["b"].ingested] == [True, True, False, True]
    assert all(x.reused for x in on["by"]["c"].ingested)
    assert not any(x.reused for r in off["results"] for x in r.ingested)

    # the run artifact: the ratio floor, the skip inventory and the stale tapes per thesis are the same
    pon, poff = _artifact(on["results"]), _artifact(off["results"])
    for key in ("edgar_companies", "edgar_companies_fresh", "ingest_skips", "names_ingested"):
        assert _per_thesis(pon, key) == _per_thesis(poff, key), key

    def stale(p):
        return {
            n: [(s["ticker"], s["kind"]) for s in v]
            for n, v in _per_thesis(p, "tape_stale").items()
        }

    assert (
        stale(pon)
        == stale(poff)
        == {
            "a-first": [("STALE", "price")],
            "b-second": [("STALE", "price")],
            "c-third": [("STALE", "price")],
        }
    )
    assert _per_thesis(pon, "ingest_skips")["c-third"] == [
        {"kind": FORM4_OTHER_ISSUER, "accession": "OTH-101"},
        {"kind": FORM4_OTHER_ISSUER, "accession": "OTH-104"},
    ]
    for key in ("form4_appended", "price_bars_appended", "filing_index_appended", "form4_skipped"):
        assert _per_thesis(pon, key) == _per_thesis(poff, key), key

    # every thesis recorded fresh; the pass's health does not page (the all-reused thesis made 0 EDGAR fetches)
    assert on["health"] == off["health"]
    assert on["health"]["c"] == {"ingest_fresh": True, "ingest_errors": 0}
    assert on["by"]["c"].recorded is True and on["by"]["c"].withheld_reason is None
    assert on["by"]["c"].edgar_fetches_completed == 0
    for run in (on, off):
        cov = coverage_of(run["results"], floor=DEFAULT_FREEZE_COMPLETED_FLOOR)
        assert (cov.fresh, cov.eligible, cov.starved) == (4, 4, False)
        h = daily.assess_health(run["results"], asof=_ASOF, allow_live=True, edgar_coverage=cov)
        assert h is None


def test_the_acceptance_and_filing_index_lines_count_each_filing_once(
    db, tmp_path, monkeypatch, capsys
):
    lines = {}
    for on in (False, True):
        run = _pass(db, tmp_path, monkeypatch, on=on, capsys=capsys)
        daily._print_filing_index(run["results"])
        print_acceptance_line(x for r in run["results"] for x in r.ingested)
        lines[on] = capsys.readouterr().out
    assert lines[True] == lines[False]
    # four companies: each its three filings indexed once, and its own Form 4's acceptance set aside once
    assert "filing index: +12 filing(s) indexed for 4 name(s)" in lines[True]
    assert "acceptance · 4 listed time(s) disagreed with the filing date" in lines[True]


def test_the_pass_prints_one_quiet_reuse_line(db, tmp_path, monkeypatch, capsys):
    run = _pass(db, tmp_path, monkeypatch, on=True, capsys=capsys)
    daily._report(run["results"])
    out = capsys.readouterr().out
    assert (
        "5 company walk(s) reused from an earlier thesis this pass (each company is walked once a pass; "
        "ALPHADECK_NIGHTLY_WALK_ONCE=false walks every basket in full)"
    ) in out
    off = _pass(db, tmp_path, monkeypatch, on=False, capsys=capsys)
    daily._report(off["results"])
    assert "reused" not in capsys.readouterr().out


# --- which members each thesis walks (a direct-input ingest stub) ---------------------------------------------


def _stub(monkeypatch, make):
    """An ``ingest_thesis`` that returns ``make(member)`` for each resolved member in scope, as the unit does,
    and records the scope each thesis asked for."""
    seen: list[tuple[str, frozenset | None]] = []

    def fake(conn, thesis_id, **kw):
        thesis = thesis_repo.get(conn, thesis_id, workspace=WORKSPACE_ANY)
        scope = kw.get("only_security_ids")
        seen.append((thesis.name, None if scope is None else frozenset(scope)))
        return [
            make(m)
            for m in thesis.basket
            if m.security_id is not None and (scope is None or m.security_id in scope)
        ]

    monkeypatch.setattr(daily, "ingest_thesis", fake)
    return seen


def _nr(m, **kw) -> NameResult:
    return NameResult(m.ticker, m.security_id, 0, 0, **kw)


@pytest.mark.parametrize(
    "dirty",
    [
        {"error": "price: timeout", "leg_errors": (("price", "timeout"),)},
        {"lock_busy": "held by a Workbench ingest"},
        {"sched13_identity_skipped": 1},
        {"filing_index_error": "index exploded"},
        {"price_fill_error": "MassiveBarsError: boom"},
        {"price_not_found": True, "error": "price: 404", "leg_errors": (("price", "404"),)},
    ],
    ids=["error", "lock_busy", "identity_skip", "filing_index_error", "fill_error", "404"],
)
def test_a_NOT_CLEAN_first_walk_is_walked_again_by_the_next_thesis(db, monkeypatch, dirty):
    _walk_once(monkeypatch, True)
    bad = _master(db, "BAD", "0000000201")
    good = _master(db, "GOOD", "0000000202")
    _thesis(db, "a-first", [("BAD", bad), ("GOOD", good)])
    _thesis(db, "b-second", [("BAD", bad), ("GOOD", good)])
    seen = _stub(monkeypatch, lambda m: _nr(m, **(dirty if m.ticker == "BAD" else {})))

    daily.run_daily(db, asof=_ASOF, allow_live=False)

    assert seen == [
        ("a-first", None),
        ("b-second", frozenset({bad})),
    ]  # GOOD reused, BAD walked again


def test_a_NEW_unparseable_form4_skip_is_retried_by_the_next_thesis_and_a_KNOWN_one_is_not(
    db, monkeypatch
):
    _walk_once(monkeypatch, True)
    new = _master(db, "NEW", "0000000301")
    old = _master(db, "OLD", "0000000302")
    _thesis(db, "a-first", [("NEW", new), ("OLD", old)])
    _thesis(db, "b-second", [("NEW", new), ("OLD", old)])

    def make(m):
        sk = IngestSkip(FORM4_UNPARSEABLE, f"{m.ticker}-ACC", m.security_id, m.ticker, "SGML")
        return _nr(m, form4_skipped=1, ingest_skips=(sk,))

    seen = _stub(monkeypatch, make)
    known = {skip_key(FORM4_UNPARSEABLE, "OLD-ACC")}

    out = {r.name: r for r in daily.run_daily(db, asof=_ASOF, allow_live=False, known_skips=known)}

    assert seen == [("a-first", None), ("b-second", frozenset({new}))]
    reused = [x for x in out["b-second"].ingested if x.reused]
    assert [(x.ticker, x.form4_skipped, x.ingest_skips[0].accession) for x in reused] == [
        ("OLD", 1, "OLD-ACC")  # a standing skip is a STATE fact: carried, so the inventory is whole
    ]


def test_a_name_in_an_ONBOARDING_window_is_walked_by_every_thesis(db, monkeypatch):
    _walk_once(monkeypatch, True)
    cold = _master(db, "COLD", "0000000401")
    warm = _master(db, "WARM", "0000000402")
    _thesis(db, "a-first", [("COLD", cold), ("WARM", warm)])
    _thesis(db, "b-second", [("COLD", cold), ("WARM", warm)])
    monkeypatch.setattr(
        daily, "_pending_onboarding", lambda conn: {(DATA_TENANT_ID, cold): "queued"}
    )
    seen = _stub(monkeypatch, lambda m: _nr(m))

    daily.run_daily(db, asof=_ASOF, allow_live=False)

    assert seen == [("a-first", None), ("b-second", frozenset({cold}))]


def test_the_kill_switch_walks_every_basket_in_full(db, monkeypatch):
    _walk_once(monkeypatch, False)
    sid = _master(db, "SHRD", "0000000501")
    _thesis(db, "a-first", [("SHRD", sid)])
    _thesis(db, "b-second", [("SHRD", sid)])
    seen = _stub(monkeypatch, lambda m: _nr(m))

    out = daily.run_daily(db, asof=_ASOF, allow_live=False)

    assert seen == [("a-first", None), ("b-second", None)]
    assert not any(x.reused for r in out for x in r.ingested)


def test_a_thesis_whose_ingest_RAISED_is_never_memoized(db, monkeypatch):
    _walk_once(monkeypatch, True)
    sid = _master(db, "SHRD", "0000000601")
    _thesis(db, "a-first", [("SHRD", sid)])
    _thesis(db, "b-second", [("SHRD", sid)])
    seen: list[str] = []

    def fake(conn, thesis_id, **kw):
        thesis = thesis_repo.get(conn, thesis_id, workspace=WORKSPACE_ANY)
        seen.append(thesis.name)
        assert "only_security_ids" not in kw
        if thesis.name == "a-first":
            raise RuntimeError("thesis-level fault")
        return [NameResult("SHRD", sid, 0, 0)]

    monkeypatch.setattr(daily, "ingest_thesis", fake)
    daily.run_daily(db, asof=_ASOF, allow_live=False)
    assert seen == ["a-first", "b-second"]


# --- the copy and the merge (pure) ----------------------------------------------------------------------------


def _full(sid) -> NameResult:
    return NameResult(
        "SHRD",
        sid,
        3,
        2,
        form4_skipped=1,
        form4_txn_rejected=1,
        price_bars_reversioned=4,
        price_bars_withheld=1,
        price_bars_held=2,
        price_bars_split_normalized={"vendor_raw": 5},
        price_split_first_night=("1:10 reverse split of 2026-05-01",),
        price_split_stamp="2026-06-10T22:40:00Z",
        price_split_stamped=7,
        price_split_provenance="prov.json",
        price_bars_filled=(date(2026, 6, 5),),
        price_fill_split="1:10",
        price_fill_deferred=True,
        fund_shares_appended=1,
        fund_shares_reversioned=1,
        form8k_appended=1,
        form8k_reversioned=1,
        sched13_appended=1,
        sched13_reversioned=1,
        tape_edge=date(2026, 6, 9),
        edgar_tickers=("SHRD",),
        ingest_skips=(IngestSkip(FORM4_OTHER_ISSUER, "OTH-1", sid, "SHRD", "owner"),),
        lock_waited_s=3.0,
        edgar_cik="0000000101",
        edgar_completed=2,
        acceptance_header=1,
        acceptance_bounded=1,
        filing_index_appended=9,
        filing_index_skipped=1,
        filing_index_skips=(("row 7", "no accession number"),),
        filing_index_accepted_set_aside=2,
    )


def test_a_reused_copy_carries_the_state_zeroes_the_events_and_is_its_own_object():
    sid = uuid.uuid4()
    memo = WalkMemo()
    memo.remember([_full(sid)], known_skips=None)
    kept = memo.walks[sid]
    c = reused_copy(kept)

    assert c is not kept and c.reused is True and kept.reused is False
    # events: zero (the first walk counted them)
    assert (
        c.form4_appended,
        c.price_bars_appended,
        c.price_bars_reversioned,
        c.form4_txn_rejected,
    ) == (0, 0, 0, 0)
    assert (
        c.fund_shares_appended,
        c.fund_shares_reversioned,
        c.form8k_appended,
        c.form8k_reversioned,
    ) == (0, 0, 0, 0)
    assert (
        c.sched13_appended,
        c.sched13_reversioned,
        c.acceptance_header,
        c.acceptance_bounded,
    ) == (0, 0, 0, 0)
    assert (c.filing_index_appended, c.filing_index_accepted_set_aside, c.lock_waited_s) == (
        0,
        0,
        0.0,
    )
    assert (c.price_split_first_night, c.price_split_stamp, c.price_split_stamped) == ((), None, 0)
    assert (c.price_bars_filled, c.price_fill_split) == ((), None)
    # state: carried (what a second walk reports again)
    assert (c.tape_edge, c.edgar_tickers, c.edgar_cik, c.edgar_completed) == (
        date(2026, 6, 9),
        ("SHRD",),
        "0000000101",
        2,
    )
    assert (c.form4_skipped, c.price_bars_withheld, c.price_bars_held, c.price_fill_deferred) == (
        1,
        1,
        2,
        True,
    )
    assert c.price_bars_split_normalized == {"vendor_raw": 5} and c.filing_index_skipped == 1
    assert c.ingest_skips == kept.ingest_skips and c.filing_index_skips == kept.filing_index_skips

    # mutating the copy never reaches the memo
    c.tape_edge = date(2000, 1, 1)
    c.price_bars_split_normalized["vendor_raw"] = 99
    assert kept.tape_edge == date(2026, 6, 9) and kept.price_bars_split_normalized == {
        "vendor_raw": 5
    }
    assert reused_copy(kept).price_bars_split_normalized == {"vendor_raw": 5}


def test_the_memo_is_a_snapshot_of_the_walk_not_the_walks_own_object():
    sid = uuid.uuid4()
    walked = _full(sid)
    memo = WalkMemo()
    memo.remember([walked], known_skips=None)
    walked.tape_edge = None
    walked.price_bars_split_normalized["vendor_raw"] = 0
    assert memo.walks[sid] is not walked and memo.walks[sid].tape_edge == date(2026, 6, 9)
    assert memo.walks[sid].price_bars_split_normalized == {"vendor_raw": 5}


def test_is_clean_wants_every_retry_condition_absent():
    sid = uuid.uuid4()
    assert is_clean(NameResult("A", sid, 0, 0), None)
    assert not is_clean(NameResult("A", sid, 0, 0, onboarding="queued"), None)
    assert not is_clean(NameResult("A", sid, 0, 0, onboarding_deferred=True), None)
    other = IngestSkip(FORM4_OTHER_ISSUER, "X", sid, "A", "owner")
    assert is_clean(NameResult("A", sid, 0, 0, ingest_skips=(other,)), None)
    unparseable = IngestSkip(FORM4_UNPARSEABLE, "Y", sid, "A", "SGML")
    assert not is_clean(NameResult("A", sid, 0, 0, ingest_skips=(unparseable,)), None)
    assert is_clean(
        NameResult("A", sid, 0, 0, ingest_skips=(unparseable,)), {skip_key(FORM4_UNPARSEABLE, "Y")}
    )


def test_a_company_in_two_segments_is_kept_only_when_both_walks_are_clean():
    sid = uuid.uuid4()
    memo = WalkMemo()
    memo.remember(
        [
            NameResult("A", sid, 1, 0),
            NameResult("A", sid, 0, 0, error="x", leg_errors=(("form4", "x"),)),
        ],
        None,
    )
    assert sid not in memo.walks
