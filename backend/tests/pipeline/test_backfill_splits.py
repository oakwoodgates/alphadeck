"""``pipeline.backfill_splits`` end to end on a real DB, over the REAL Massive.com pages and the REAL filings and
submissions index in ``tests/fixtures/splits`` (cache-only: no network). Every idempotency claim COUNTS THE
TABLE (``count(*)``), never the read — the read dedups, so a duplicate append would hide behind it.

The basket (``tests/split_fixtures.UNION``): BTOC / LRHC / OPAD / GGRP (8-K filers, with the item rows the
nightly stores) and MI (a 6-K filer, read from its submissions index)."""

from __future__ import annotations

import ast
import importlib.util
import io
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from db.session import DEFAULT_TENANT_ID
from domain import trading_days
from domain.settings import get_settings
from domain.splits import (
    STATUS_ANNOUNCED,
    STATUS_CONFIRMED,
    STATUS_NEEDS_REVIEW,
    STATUS_REJECTED,
    VIA_AUTO,
    CallOff,
    PolygonEvidence,
    SecEvidence,
    decide,
    is_applicable,
)
from ingest.edgar import split_calloff, split_filing
from ingest.edgar.client import EdgarClient
from ingest.edgar.split_filing import KnownSplit
from ingest.edgar.submissions import parse_item_codes
from ingest.polygon_splits import PolygonSplitSource
from pipeline import backfill_splits as bf
from repositories import split_history_repo, split_repo
from tests.split_801_fixtures import (
    ENHA_8K,
    ENHA_FIRST_SESSION,
    ENHA_POLYGON_DAY,
    OLD_ITEMS,
    enha_polygon,
    seed_enha,
    seed_member,
)
from tests.split_801_fixtures import SINCE as SINCE_8_01
from tests.split_fixtures import (
    FX,
    documents,
    edgar_cache,
    list_polygon_rows,
    list_polygon_source,
    polygon_source,
    seed_union,
    v1_row,
    v1_source,
)

SINCE = date(2025, 8, 1)  # the fixture pages' own query
ASOF = date(2026, 10, 20)


def _run(db, tmp_path, *, apply: bool, asof: date = ASOF, tickers=None):
    polygon, calls = polygon_source(tmp_path)
    edgar = EdgarClient(cache_dir=edgar_cache(tmp_path), allow_live=False)
    return (
        bf.backfill_splits(
            db,
            polygon=polygon,
            edgar=edgar,
            since=SINCE,
            asof=asof,
            apply=apply,
            allow_live=True,  # the fake Massive.com socket; the EDGAR client is cache-only
            tickers=tickers,
        ),
        calls,
    )


def _by(result) -> dict[tuple[str, date], bf.PlannedSplit]:
    return {(p.member.ticker, p.decision.key_date): p for p in result.planned}


def test_the_dry_run_plans_every_split_and_writes_nothing(db, tmp_path):
    seed_union(db)
    before = split_repo.count_rows(db)
    result, calls = _run(db, tmp_path, apply=False)
    db.rollback()
    assert split_repo.count_rows(db) == before == 0  # a dry run writes NOTHING
    plan = _by(result)
    # BTOC / OPAD / LRHC 09-08 / GGRP (priced as BTLN): the 8-K and Massive.com agree exactly -> auto-confirmed
    for key in [
        ("BTOC", date(2026, 10, 15)),
        ("OPAD", date(2026, 6, 9)),
        ("LRHC", date(2026, 9, 8)),
        ("GGRP", date(2026, 9, 28)),
    ]:
        p = plan[key]
        assert (p.decision.status, p.decision.confirmed_via) == (STATUS_CONFIRMED, VIA_AUTO), key
        assert p.action == bf.APPEND
    assert plan[("GGRP", date(2026, 9, 28))].decision.polygon.ticker == "BTLN"
    assert plan[("LRHC", date(2026, 9, 8))].decision.ratio_from == Decimal(6)
    # LRHC's two earlier Massive.com rows: no stored 8-K near them and its index is not cached -> review
    for d in (date(2026, 1, 26), date(2026, 4, 20)):
        p = plan[("LRHC", d)]
        assert p.decision.status == STATUS_NEEDS_REVIEW and p.decision.sec is None
        assert "filing index could not be read" in p.decision.note
    # MI: its window holds the range-only proxy (abstain) + 3 6-Ks not in the cache -> review, both counted
    mi = plan[("MI", date(2026, 5, 18))]
    assert mi.decision.status == STATUS_NEEDS_REVIEW
    assert mi.decision.sec.accession == "0001213900-26-046153"
    assert (mi.filings_read, mi.filings_unread) == (3, 3)
    assert result.count(bf.APPEND) == len(result.planned) == 7
    # Massive.com was asked for dates only
    assert all("ticker" not in u for u in calls)


def test_apply_appends_the_plan_and_a_rerun_appends_nothing(db, tmp_path):
    seed_union(db)
    first, _ = _run(db, tmp_path, apply=True)
    assert first.applied and first.appended == 7
    assert (first.rows_before, first.rows_after) == (0, 7)
    assert split_repo.count_rows(db) == 7
    # one version per split, all stamped by the DB in the one transaction
    stored = split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID)
    assert len(stored) == 7 and len({v.recorded_at for v in stored}) == 1
    assert all(v.author == split_repo.AUTHOR_BACKFILL for v in stored)
    # the re-run: the same inputs -> 0 appended; the TABLE is unchanged
    again, _ = _run(db, tmp_path, apply=True)
    assert again.appended == 0 and again.count(bf.UNCHANGED) == 7
    assert split_repo.count_rows(db) == 7


def test_an_operator_decision_is_never_overwritten(db, tmp_path):
    seed_union(db)
    _run(db, tmp_path, apply=True)
    mi = next(
        v for v in split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID) if v.ticker == "MI"
    )
    split_repo.reject(db, mi.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert split_repo.count_rows(db) == 8
    again, _ = _run(db, tmp_path, apply=True)
    assert again.appended == 0
    assert _by(again)[("MI", date(2026, 5, 18))].action == bf.OPERATOR_KEPT
    assert split_repo.count_rows(db) == 8
    now = {v.ticker: v for v in split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID)}
    assert now["MI"].status == STATUS_REJECTED


def test_new_knowledge_appends_a_new_version(db, tmp_path):
    """Run the night before BTOC's split (it is ANNOUNCED), then on the 20th (it took effect): the second run
    appends exactly that one change, as a new version — the first stays on the table."""
    seed_union(db)
    early, _ = _run(db, tmp_path, apply=True, asof=date(2026, 10, 14))
    assert _by(early)[("BTOC", date(2026, 10, 15))].decision.status == "announced"
    late, _ = _run(db, tmp_path, apply=True)
    p = _by(late)[("BTOC", date(2026, 10, 15))]
    assert late.appended == 1 and p.changed == ("status", "note")
    assert split_repo.count_rows(db) == 8
    hist = split_repo.history(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_id=p.member.security_id,
        key_date=p.decision.key_date,
    )
    assert [v.status for v in hist] == ["announced", "confirmed"]


def test_a_ticker_filter_scopes_the_run(db, tmp_path):
    seed_union(db)
    result, _ = _run(db, tmp_path, apply=False, tickers=["btoc"])
    assert {p.member.ticker for p in result.planned} == {"BTOC"} and result.members == 1


def test_the_report_names_both_sources_and_the_verdict(db, tmp_path):
    seed_union(db)
    result, _ = _run(db, tmp_path, apply=False)
    buf = io.StringIO()
    bf.report(result, out=buf)
    text = buf.getvalue()
    assert (
        "BTOC  1-for-16 reverse split  first session 2026-10-15  CONFIRMED (auto: SEC + Massive.com)"
        in text
    )
    assert "SEC 8-K 0001213900-26-108468 filed 2026-10-09: 16 -> 1, trading 2026-10-15" in text
    assert "SUMMARY: would append 7" in text


def test_no_polygon_key_is_the_off_switch(monkeypatch, capsys):
    monkeypatch.setattr(bf, "default_split_source", lambda: None)
    bf.main([])
    assert "OFF — no MASSIVE_API_KEY" in capsys.readouterr().out


def test_a_future_since_is_refused(monkeypatch):
    monkeypatch.setattr(bf, "default_split_source", lambda: object())
    with pytest.raises(SystemExit) as e:
        bf.main(["--since", "2099-01-01"])
    assert e.value.code == bf.EXIT_REFUSED


# --- Item 8.01 / 7.01 8-Ks (2026-10-23): ENHA, the split the reader missed ----------------------------------


def _enha_run(db, tmp_path, *, apply: bool, asof: date):
    return bf.backfill_splits(
        db,
        polygon=enha_polygon(tmp_path, today=asof),
        edgar=EdgarClient(cache_dir=edgar_cache(tmp_path), allow_live=False),
        since=SINCE_8_01,
        asof=asof,
        apply=apply,
        allow_live=True,  # the fake Massive.com socket; the EDGAR client is cache-only
        tickers=["ENHA"],
    )


def _enha_as_prod_holds_it(db, tmp_path, monkeypatch) -> None:
    """The version prod holds since 2026-10-20: the backfill, reading only items 3.03 / 5.03 (and no wide forms
    — the targeted reader came on 2026-10-24), saw none of ENHA's 8-Ks — Massive.com's 1-for-10 on 10-28, needs
    review, no SEC side."""
    with monkeypatch.context() as m:
        m.setattr(bf, "SPLIT_8K_ITEMS", OLD_ITEMS)
        m.setattr(bf, "WIDE_FORMS", frozenset())
        r = _enha_run(db, tmp_path, apply=True, asof=date(2026, 10, 20))
    (p,) = r.planned
    assert (p.decision.status, p.decision.sec, p.filings_read) == (STATUS_NEEDS_REVIEW, None, 0)
    assert p.decision.note == (
        "Massive.com only — no SEC filing read in the window states this split (0 filing(s) read)."
    )


def test_an_item_8_01_8k_attaches_its_reading_to_the_listed_split(db, tmp_path, monkeypatch):
    """ENHA's Item 8.01 8-K states the 1-for-10 and its first trading session, 2026-10-29. Read now, it
    attaches to the split already listed (the backfill wrote its newest version, still needs review): ONE new
    version carrying the SEC side, Massive.com's values kept until the operator decides — the two sources are one
    session apart, so review offers both. A re-run appends nothing (the TABLE is counted)."""
    sid = seed_enha(db)
    _enha_as_prod_holds_it(db, tmp_path, monkeypatch)
    assert split_repo.count_rows(db) == 1
    r = _enha_run(db, tmp_path, apply=True, asof=date(2026, 10, 23))
    (p,) = r.planned
    assert (p.action, r.appended, split_repo.count_rows(db)) == (bf.APPEND, 1, 2)
    assert {"sec_accession", "sec_effective_date", "sec_date_kind", "note"} <= set(p.changed)
    # the three 8.01 / 7.01 8-Ks in the window are read; only one states a split
    assert (p.filings_read, p.filings_unread) == (3, 0)
    (v,) = split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID, security_ids=[sid])
    assert (v.key_date, v.status, v.value_source) == (
        ENHA_POLYGON_DAY,
        STATUS_NEEDS_REVIEW,
        "polygon",
    )
    assert (v.effective_date, v.ratio_from, v.ratio_to) == (
        ENHA_POLYGON_DAY,
        Decimal(10),
        Decimal(1),
    )
    assert (v.sec_accession, v.sec_form, v.sec_filed) == (ENHA_8K, "8-K", date(2026, 10, 19))
    assert (v.sec_effective_date, v.sec_date_kind) == (ENHA_FIRST_SESSION, "trading")
    assert (v.sec_ratio_from, v.sec_ratio_to) == (Decimal(10), Decimal(1))
    assert v.valid_from == date(2026, 10, 19)  # public from the 8-K, not from Massive.com's date
    assert "the SEC filing states the first session 2026-10-29, Massive.com 2026-10-28" in v.note
    assert split_repo.confirm_options(v) == ["sec", "polygon"]
    assert split_repo.confirm_values(v, "sec") == (Decimal(10), Decimal(1), ENHA_FIRST_SESSION)
    # the same inputs again: nothing appended, the TABLE does not grow
    again = _enha_run(db, tmp_path, apply=True, asof=date(2026, 10, 23))
    assert (again.appended, again.count(bf.UNCHANGED), split_repo.count_rows(db)) == (0, 1, 2)


@pytest.mark.parametrize("today", [date(2026, 10, 23), date(2026, 10, 28)])
def test_confirming_the_sec_values_lists_enha_announced_for_its_real_first_session(
    db, tmp_path, monkeypatch, today
):
    """The operator's "Confirm SEC values" on any day before 10-29 re-dates the split to the session the 8-K
    states and lands it ANNOUNCED (not in force until 10-29); the backfill never touches it again.
    """
    sid = seed_enha(db)
    _enha_as_prod_holds_it(db, tmp_path, monkeypatch)
    _enha_run(db, tmp_path, apply=True, asof=date(2026, 10, 23))
    (v,) = split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID, security_ids=[sid])
    c = split_repo.confirm(db, v.id, source="sec", tenant_id=DEFAULT_TENANT_ID, today=today)
    db.commit()
    assert (c.key_date, c.effective_date, c.status) == (
        ENHA_POLYGON_DAY,
        ENHA_FIRST_SESSION,
        STATUS_ANNOUNCED,
    )
    assert (c.confirmed_via, c.value_source, c.author) == ("operator", "sec", "operator")
    assert not is_applicable(c.status, c.effective_date, on=date(2026, 10, 28))
    assert is_applicable(c.status, c.effective_date, on=ENHA_FIRST_SESSION)
    n = split_repo.count_rows(db)
    again = _enha_run(db, tmp_path, apply=True, asof=today)
    assert (again.appended, again.count(bf.OPERATOR_KEPT), split_repo.count_rows(db)) == (0, 1, n)


# --- 2026-10-24: how each filing is read, and the targeted wide-form reader ---------------------------------


@pytest.mark.parametrize(
    ("form", "items", "screen"),
    [
        ("6-K", None, bf.SCREEN_RESTATED),
        ("6-K/A", None, bf.SCREEN_RESTATED),
        ("8-K", ("3.03", "5.03", "9.01"), bf.SCREEN_RESTATED),  # a charter 8-K (MEDS's)
        ("8-K", None, bf.SCREEN_RESTATED),  # items not resolved yet
        ("8-K", ("8.01", "9.01"), bf.SCREEN_CATCH_ALL),  # unchanged since 2026-10-23
        ("8-K/A", ("7.01", "9.01"), bf.SCREEN_CATCH_ALL),
        ("1-A/A", None, bf.SCREEN_NONE),
        ("10-Q", None, bf.SCREEN_WIDE),
        ("F-6 POS", None, bf.SCREEN_WIDE),
        ("DEF 14C", None, bf.SCREEN_WIDE),
    ],
)
def test_each_filing_is_read_its_way(form, items, screen):
    assert bf.screen_of(bf.FilingRef("a", form, date(2026, 1, 1), items)) == screen


DFNS_CIK = "0001787518"
DFNS_10Q = "0001185185-26-003604"  # filed 2026-08-18: 1-for-125, first session 2026-07-20
LIST_ASOF = date(2026, 10, 24)


def _list_run(db, tmp_path, cache, *, tickers, apply=False):
    return bf.backfill_splits(
        db,
        polygon=list_polygon_source(tmp_path, today=LIST_ASOF),
        edgar=EdgarClient(cache_dir=cache, allow_live=False),
        since=date(2025, 3, 1),
        asof=LIST_ASOF,
        apply=apply,
        allow_live=True,  # the fake Massive.com socket; the EDGAR client is cache-only
        tickers=tickers,
    )


def _dfns_8ks() -> list[tuple[str, str, date, list]]:
    """DFNS's 8-Ks in the S1 window of its 2026-07-20 split, as its REAL submissions index lists them."""
    subs = json.loads((FX / "submissions" / f"CIK{DFNS_CIK}.json").read_text(encoding="utf-8"))
    r = subs["filings"]["recent"]
    out = []
    for i, form in enumerate(r["form"]):
        filed = date.fromisoformat(r["filingDate"][i])
        if form == "8-K" and date(2026, 3, 22) <= filed <= date(2026, 7, 30):
            out.append(
                (r["accessionNumber"][i], form, filed, parse_item_codes(r["items"][i]) or [])
            )
    return out


def test_dfns_is_confirmed_by_the_8k_that_revised_its_ratio(db, tmp_path):
    """DFNS: Massive.com lists 1-for-125 on 2026-07-20. Its 8-K of 07-13 states 1-for-50 (superseded); the 8-K of
    07-16 raised it to 1-for-125 and restated the 1-for-50 beside it, so the reader abstained ("two ratios") and
    the list carried the 07-13 filing, disagreeing. It now reads the revised ratio: the two sources agree.
    """
    seed_member(db, "DFNS", DFNS_CIK, _dfns_8ks())
    r = _list_run(db, tmp_path, edgar_cache(tmp_path), tickers=["DFNS"])
    (p,) = r.planned
    d = p.decision
    assert (d.status, d.confirmed_via) == (STATUS_CONFIRMED, VIA_AUTO)
    assert (d.ratio_from, d.ratio_to, d.effective_date) == (
        Decimal(125),
        Decimal(1),
        date(2026, 7, 20),
    )
    assert (d.sec.accession, d.sec.form) == ("0001213900-26-078551", "8-K")
    assert d.valid_from == date(2026, 7, 16)  # public from the filing
    assert p.wide_read == 0  # its own window agreed: the wide forms are never read


def test_a_wide_form_is_the_second_source_when_the_window_holds_none(db, tmp_path):
    """The targeted reader: with none of DFNS's 8-Ks readable (a reader that never saw them), its S1 window holds
    no agreement — so the company's wide forms filed [first session - 60, + 120] are read once, and its 10-Q
    (filed 08-18: "The Reverse Stock Split became effective …", 1-for-125, first session 07-20) agrees exactly:
    auto-confirmed by S1's own rule. The periodic report is read from its PRIMARY document alone."""
    seed_member(db, "DFNS", DFNS_CIK, [])
    cache = edgar_cache(tmp_path, only={DFNS_10Q}, submissions={DFNS_CIK})
    r = _list_run(db, tmp_path, cache, tickers=["DFNS"], apply=True)
    (p,) = r.planned
    d = p.decision
    assert (d.status, d.confirmed_via, d.sec.accession, d.sec.form) == (
        STATUS_CONFIRMED,
        VIA_AUTO,
        DFNS_10Q,
        "10-Q",
    )
    assert d.valid_from == date(
        2026, 7, 20
    )  # the 10-Q came after the first session: public from it
    assert "could not be read" in d.note  # the window's unread 8-Ks are named, never hidden
    assert (
        p.wide_read == 1 and p.wide_unread == 3
    )  # its three 424B3s in the window are not cached here
    assert (cache / "forms" / DFNS_10Q / "t3def10q063026.htm").exists()
    (v,) = split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID)
    assert (v.status, v.sec_form, v.sec_effective_date) == ("confirmed", "10-Q", date(2026, 7, 20))
    again = _list_run(db, tmp_path, cache, tickers=["DFNS"], apply=True)
    assert (again.appended, split_repo.count_rows(db)) == (0, 1)  # COUNT THE TABLE


def test_a_wide_form_that_does_not_agree_is_named_never_attached(db, tmp_path):
    """OFAL: Massive.com lists 1-for-10 on 2026-07-31; no 8-K in its window is readable here. Its 10-K (filed 07-14)
    states the 1-for-10 its shareholders approved, undated (through the restatement screen: read bare it is a
    split on 2024-08-29, a reorganization's date). Not an agreement — the split stays Massive.com-only for review,
    and the note names what the 10-K said; the 10-K is not attached as the split's SEC evidence."""
    seed_member(db, "OFAL", "0002036307", [])
    cache = edgar_cache(tmp_path, only={"0001493152-26-033093"}, submissions={"0002036307"})
    r = _list_run(db, tmp_path, cache, tickers=["OFAL"])
    (p,) = r.planned
    d = p.decision
    assert (d.status, d.sec, d.value_source) == (STATUS_NEEDS_REVIEW, None, "polygon")
    assert (
        "none agrees — 10-K 0001493152-26-033093 (filed 2026-07-14): 1-for-10 reverse split, no date"
        in d.note
    )


def test_mi_its_20f_restates_an_old_split_and_is_named_as_such(db, tmp_path):
    """MI (the S1 basket): its window holds only the range-only proxy. The targeted reader reads its 20-F
    (filed 2026-05-01), which restates the 2024 one-for-fifty — through the restatement screen a past split's
    ratio, so the review card keeps the proxy as its evidence and names the 20-F."""
    seed_union(db)
    result, _ = _run(db, tmp_path, apply=False, tickers=["MI"])
    (mi,) = result.planned
    assert mi.decision.status == STATUS_NEEDS_REVIEW
    assert mi.decision.sec.accession == "0001213900-26-046153"
    assert (mi.filings_read, mi.filings_unread, mi.wide_read, mi.wide_unread) == (3, 3, 1, 1)
    assert (
        "Wide forms read: 1 (1 unread), none agrees — 20-F 0001213900-26-050939 (filed 2026-05-01): no ratio "
        "(only a past split's ratio is stated), no date." in mi.decision.note
    )


SDCO_CIK = "0001331421"


def _renamed(db, sid, old: str, new: str) -> None:
    """The rename the weekly company-list refresh records (``security_ticker_history``, 0066)."""
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_ticker_history (tenant_id, security_id, old_ticker, new_ticker, source) "
            "VALUES (%s, %s, %s, %s, 'test')",
            (DEFAULT_TENANT_ID, sid, old, new),
        )
    db.commit()


def test_a_split_listed_under_the_companys_former_ticker_is_matched(db, tmp_path):
    """SDCO traded as HLLK until its rename, and Massive.com lists its 1-for-500 of 2025-04-24 under HLLK (the row
    prod's list carries). Matched only by today's ticker, the split was never seen ("stored splits not seen this
    run 1" on dev); with the company's own former ticker it is decided and planned."""
    sid = seed_member(db, "SDCO", SDCO_CIK, [])
    cache = edgar_cache(tmp_path, only=set(), submissions=set())
    assert (
        _list_run(db, tmp_path, cache, tickers=["SDCO"]).planned == []
    )  # the control: no history row
    _renamed(db, sid, "HLLK", "SDCO")
    (m,) = bf.union_members(db, tickers=["SDCO"])
    assert m.former_tickers == ("HLLK",) and "HLLK" in m.symbols
    r = _list_run(db, tmp_path, cache, tickers=["SDCO"])
    (p,) = r.planned
    assert p.member.security_id == sid
    assert (p.decision.polygon.ticker, p.decision.key_date) == ("HLLK", date(2025, 4, 24))
    assert (p.decision.ratio_from, p.decision.ratio_to) == (Decimal(500), Decimal(1))
    assert p.action == bf.APPEND


def test_a_former_ticker_matches_only_its_own_company(db, tmp_path):
    """The former tickers are read PER SECURITY: SDCO's HLLK never reaches another company, even one with its own
    rename history — a ticker a different company once used (or uses) is never this company's."""
    sdco = seed_member(db, "SDCO", SDCO_CIK, [])
    other = seed_member(db, "OTHR", "0000000009", [])
    _renamed(db, sdco, "HLLK", "SDCO")
    _renamed(db, other, "OLDX", "OTHR")
    members = bf.union_members(db)
    by_sid = {m.security_id: m for m in members}
    assert by_sid[other].former_tickers == ("OLDX",)
    matched = bf.match_polygon(list_polygon_rows(), members)
    assert [r.ticker for r in matched[by_sid[sdco]]] == ["HLLK"]
    assert by_sid[other] not in matched


def test_an_apply_from_the_full_history_marks_the_members_it_covered(db, tmp_path):
    """``backfill_splits --apply`` from 2024-10-01 (or earlier) records each member it covered as filled, so the
    newcomer job (``pipeline/split_history.py``) never re-fills them; a run from a later ``--since`` marks
    nothing (a partial history)."""
    ids = seed_union(db)
    polygon, _ = polygon_source(tmp_path)
    edgar = EdgarClient(cache_dir=edgar_cache(tmp_path), allow_live=False)
    kw = {"polygon": polygon, "edgar": edgar, "asof": ASOF, "apply": True, "allow_live": True}
    bf.backfill_splits(db, since=SINCE, **kw)
    assert split_history_repo.count(db) == 0
    bf.backfill_splits(db, since=bf.DEFAULT_SINCE, **kw)
    marks = split_history_repo.get(db, tenant_id=DEFAULT_TENANT_ID, security_ids=ids.values())
    assert set(marks) == set(ids.values())
    assert {m.source for m in marks.values()} == {split_history_repo.SOURCE_CLI}
    assert all(m.complete for m in marks.values())


# --- D2 (platform fixes W2-3): distributions set aside automatically -------------------------------------------


def test_the_distribution_cap_is_read_from_the_settings(monkeypatch):
    for var in (
        "ALPHADECK_SPLIT_DISTRIBUTION_AUTO_SET_ASIDE",
        "ALPHADECK_SPLIT_DISTRIBUTION_MAX_FACTOR",
    ):
        monkeypatch.delenv(var, raising=False)
    get_settings.cache_clear()
    try:
        assert bf.distribution_cap() == Decimal("1.5")
        monkeypatch.setenv("ALPHADECK_SPLIT_DISTRIBUTION_MAX_FACTOR", "1.25")
        get_settings.cache_clear()
        assert bf.distribution_cap() == Decimal("1.25")
        monkeypatch.setenv("ALPHADECK_SPLIT_DISTRIBUTION_AUTO_SET_ASIDE", "false")
        get_settings.cache_clear()
        assert bf.distribution_cap() is None  # off: every one waits for review, as before
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


_GPUS = PolygonEvidence("E-gpus", "GPUS", date(2026, 9, 15), Decimal(1), Decimal("1.04066734"))


def _wide(
    ratio: tuple[str, str] | None, eff: date | None, kind: str | None = "trading", **kw
) -> SecEvidence:
    return SecEvidence(
        "0001214659-26-010549",
        "10-Q",
        date(2026, 11, 12),
        "u",
        Decimal(ratio[0]) if ratio else None,
        Decimal(ratio[1]) if ratio else None,
        effective_date=eff,
        date_kind=kind if eff else None,
        about_a_split=True,
        **kw,
    )


def test_the_wide_forms_still_look_at_a_distribution_set_aside():
    """The targeted wide-form reader is a confirmation search: a wide form that agrees exactly confirms a row D2
    set aside; one that states its ratio (or an agreeing date) without agreeing sends it back to review; one about
    a different split, or an abstain, leaves it set aside with the wide forms named on the note."""
    aside = decide(_GPUS, [], asof=ASOF, distribution_max_factor=Decimal("1.5"))
    assert aside.status == STATUS_REJECTED

    def wide(s: SecEvidence):
        return bf.with_wide(aside, _GPUS, [], 0, [s], 0, asof=ASOF)

    agrees = wide(_wide(("1", "1.04066734"), date(2026, 9, 15)))
    assert (agrees.status, agrees.confirmed_via) == (STATUS_CONFIRMED, VIA_AUTO)
    states_it = wide(_wide(("1", "1.04066734"), date(2026, 10, 6), "legal"))
    assert states_it.status == STATUS_NEEDS_REVIEW and states_it.note.startswith("Massive.com only")
    assert "Wide forms read: 1, none agrees" in states_it.note
    for other in (
        _wide(
            ("5", "1"), date(2026, 8, 25)
        ),  # GPUS's real 10-Q: its 1-for-5 of 08-25, a different split
        _wide(None, None, abstain_reason="more than one ratio stated: 25->1, 35->1"),
    ):
        kept = wide(other)
        assert kept.status == STATUS_REJECTED and kept.note.startswith("Set aside automatically")
        assert "Wide forms read: 1, none agrees" in kept.note


def test_the_backfill_sets_a_distribution_aside_and_a_rerun_appends_nothing(db, tmp_path):
    from tests.pipeline.test_detect_splits import SCCO_DAY, _backfill_scco

    sid = seed_member(db, "SCCO", None, [])
    first = _backfill_scco(db, tmp_path, asof=date(2026, 11, 5))
    (p,) = first.planned
    assert (p.decision.status, p.action, first.appended) == (STATUS_REJECTED, bf.APPEND, 1)
    (v,) = split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID, security_ids=[sid])
    assert (v.key_date, v.author, v.status) == (
        SCCO_DAY,
        split_repo.AUTHOR_BACKFILL,
        STATUS_REJECTED,
    )
    assert split_repo.is_auto_set_aside(v)
    out = io.StringIO()
    bf.report(first, out=out)
    assert (
        "SCCO  1.0106-for-1 forward split  first session 2026-11-03  REJECTED  -> APPEND (new)"
        in out.getvalue()
    )
    again = _backfill_scco(db, tmp_path, asof=date(2026, 11, 6))
    assert (again.planned[0].action, again.appended) == (bf.UNCHANGED, 0)
    assert split_repo.count_rows(db) == 1


# --- W2-7 (2026-11-25): every filing is read knowing the splits CONFIRMED on the list ------------------------------

_CONFIRMED_GPUS = (
    bf.ConfirmedSplit(Decimal(35), Decimal(1), date(2024, 11, 25), "0001214659-24-018757"),
    bf.ConfirmedSplit(Decimal(5), Decimal(1), date(2026, 8, 25), "0001214659-26-010099"),
)


def test_a_filing_is_read_knowing_the_confirmed_splits_in_effect_by_its_date():
    """GPUS's two splits confirmed on prod's list (each with the 8-K that confirmed it): its 8-K of 2024-11-26 is read
    knowing the 1-for-35 (first session the day before), never the 1-for-5 of 2026; the 8-K a split rests on is
    never read as restating it; a split counts from its first session's day."""
    k35 = KnownSplit(Decimal(35), Decimal(1), date(2024, 11, 25))
    ref = bf.FilingRef("0001214659-24-019590", "8-K", date(2024, 11, 26), ("7.01", "9.01"))
    assert bf.known_for(ref, _CONFIRMED_GPUS) == (k35,)
    own = bf.FilingRef("0001214659-24-018757", "8-K", date(2024, 11, 26), ("8.01",))
    assert bf.known_for(own, _CONFIRMED_GPUS) == ()
    on_the_day = bf.FilingRef("a", "6-K", date(2024, 11, 25), None)
    assert bf.known_for(on_the_day, _CONFIRMED_GPUS) == (k35,)
    assert bf.known_for(bf.FilingRef("b", "6-K", date(2024, 11, 24), None), _CONFIRMED_GPUS) == ()
    later = bf.FilingRef("c", "10-Q", date(2026, 11, 12), None)
    assert [k.ratio_from for k in bf.known_for(later, _CONFIRMED_GPUS)] == [Decimal(35), Decimal(5)]
    # the reader's key and the memo's: unchanged with none, apart for each set
    assert bf._known_tag(()) == ""
    assert bf._known_tag((k35,)).startswith(".known-")
    assert bf._known_tag((k35,)) != bf._known_tag(bf.known_for(later, _CONFIRMED_GPUS))


GPUS_CIK = "0000896493"
GPUS_8K = ("0001214659-24-019590", "8-K", date(2024, 11, 26), ["7.01", "9.01"])
# the Massive.com row prod's split list carries for GPUS on 2024-12-13 (its stored polygon_* columns, as the steward
# review read them on 2026-11-25): a 1.139-for-1 "split" — the record date of a special dividend of preferred stock
GPUS_ROW = {
    "execution_date": "2024-12-13",
    "id": "E7ddab3bcad6fba17213ca85804fa7dae06d13c39b288f766cd3ecd88318c08ac",
    "split_from": 1,
    "split_to": 1.139,
    "ticker": "GPUS",
}


def _gpus_backfill(db, tmp_path, *, asof: date) -> bf.BackfillResult:
    body = json.dumps({"results": [GPUS_ROW], "status": "OK"})
    source = PolygonSplitSource(
        api_key="test-key-not-real",
        cache_dir=tmp_path / f"polygon_gpus_{asof.isoformat()}",
        fetch=lambda url: body,
        today=lambda: asof,
    )
    return bf.backfill_splits(
        db,
        polygon=source,
        edgar=EdgarClient(cache_dir=edgar_cache(tmp_path), allow_live=False),
        since=bf.DEFAULT_SINCE,
        asof=asof,
        apply=False,
        allow_live=True,  # the fake Massive.com socket; the EDGAR client is cache-only
        tickers=["GPUS"],
    )


def _gpus_1_for_35_confirmed(db, sid) -> None:
    """GPUS's 1-for-35 of 2024-11-25 as prod's list holds it: confirmed by its 8-K of 2024-11-12 and Massive.com."""
    split_repo.append_version(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_id=sid,
        key_date=date(2024, 11, 25),
        values={
            "effective_date": date(2024, 11, 25),
            "ratio_from": Decimal(35),
            "ratio_to": Decimal(1),
            "status": STATUS_CONFIRMED,
            "confirmed_via": VIA_AUTO,
            "value_source": "both",
            "sec_accession": "0001214659-24-018757",
            "sec_form": "8-K",
            "sec_filed": date(2024, 11, 12),
            "sec_url": "https://www.sec.gov/Archives/edgar/data/896493/000121465924018757/"
            "0001214659-24-018757-index.htm",
            "sec_effective_date": date(2024, 11, 25),
            "sec_date_kind": "trading",
            "sec_ratio_from": Decimal(35),
            "sec_ratio_to": Decimal(1),
            "polygon_id": "P5f3ae5139b41e11bf6ae70ea59dea64f66cd2b68c782af8210ed291b62f9f5fd",
            "polygon_ticker": "GPUS",
            "polygon_execution_date": date(2024, 11, 25),
            "polygon_split_from": Decimal(35),
            "polygon_split_to": Decimal(1),
            "note": "SEC 8-K 0001214659-24-018757 (filed 2024-11-12): 1-for-35 reverse split, first session "
            "2024-11-25 and Massive.com agree. 2 SEC filings state it; the earliest is kept.",
            "valid_from": date(2024, 11, 12),
        },
        action=split_repo.ACTION_BACKFILL,
        author=split_repo.AUTHOR_BACKFILL,
    )
    db.commit()


def test_gpus_a_split_on_the_list_restated_no_longer_keeps_a_distribution_in_review(db, tmp_path):
    """GPUS 2024-12-13 (plan §2): its window holds the 8-K of 2024-11-26, which restates \"the one-for-thirty-five
    reserve stock split that was effectuated on November 25, 2024\" — with no direction word, an abstain, so D2's
    \"no SEC filing mentions a split\" never held and the distribution waited for review. Read knowing the 1-for-35
    the list holds confirmed, the 8-K restates a past split (no news): the row is set aside."""
    sid = seed_member(db, "GPUS", GPUS_CIK, [GPUS_8K])
    asof = date(2026, 11, 25)
    (before,) = _gpus_backfill(db, tmp_path, asof=asof).planned
    assert before.decision.status == STATUS_NEEDS_REVIEW
    assert before.decision.note.startswith(
        "Massive.com only to confirm: SEC 8-K 0001214659-24-019590 (filed 2024-11-26) mentions a split but the "
        "extractor abstained — a ratio is stated but not whether the split is reverse or forward."
    )
    _gpus_1_for_35_confirmed(db, sid)
    (after,) = _gpus_backfill(db, tmp_path, asof=asof).planned
    d = after.decision
    assert (d.key_date, d.status, d.sec, d.value_source) == (
        date(2024, 12, 13),
        STATUS_REJECTED,
        None,
        "polygon",
    )
    assert d.note.startswith(
        "Set aside automatically: a 1.139-for-1 forward 'split' listed by Massive.com only"
    )
    assert (after.action, after.filings_read, after.filings_unread) == (bf.APPEND, 1, 0)
    assert split_repo.count_rows(db) == 1  # a dry run: only the confirmed 1-for-35 is stored


# --- W6-1: the reader on /stocks/v1/splits — Massive.com's label is evidence, never content ------------------------


def _run_v1(db, tmp_path, *, apply: bool, asof: date = ASOF):
    polygon, _ = v1_source(tmp_path, today=asof)
    return bf.backfill_splits(
        db,
        polygon=polygon,
        edgar=EdgarClient(cache_dir=edgar_cache(tmp_path), allow_live=False),
        since=SINCE,
        asof=asof,
        apply=apply,
        allow_live=True,  # the fake Massive.com socket; the EDGAR client is cache-only
    )


def _planned_values(result) -> dict[tuple[str, date], tuple]:
    """Each planned split's action and the values it would append, the label aside."""
    out = {}
    for p in result.planned:
        vals = dict(p.values)
        vals.pop("polygon_adjustment_type")
        out[(p.member.ticker, p.decision.key_date)] = (p.action, vals)
    return out


def test_the_v1_reader_plans_what_the_v3_reader_planned_apart_from_the_label(
    db, tmp_path, monkeypatch
):
    """The same union, a dry run each: on the v3 endpoint (the path setting's fallback, the real v3 pages) and on
    the v1 endpoint (the real v1 rows): the same 7 splits, the same verdicts and values; only the label differs.
    """
    from domain.settings import get_settings

    seed_union(db)
    monkeypatch.setenv("ALPHADECK_POLYGON_SPLITS_PATH", "/v3/reference/splits")
    get_settings.cache_clear()
    try:
        v3, calls = _run(db, tmp_path, apply=False)
    finally:
        monkeypatch.delenv("ALPHADECK_POLYGON_SPLITS_PATH")
        get_settings.cache_clear()
    assert "/v3/reference/splits?" in calls[0]
    db.rollback()
    v1 = _run_v1(db, tmp_path, apply=False)
    db.rollback()
    assert _planned_values(v1) == _planned_values(v3) and len(v1.planned) == 7
    assert {p.decision.polygon.adjustment_type for p in v3.planned} == {None}
    assert {p.decision.polygon.adjustment_type for p in v1.planned} == {"reverse_split"}


def test_a_v1_rerun_over_a_list_the_v3_reader_filled_appends_nothing(db, tmp_path):
    """The union listed by the v3 reader (no label on the 7 rows: 4 confirmed, 3 needs review), then the v1 reader:
    the same 7 splits, each now labelled, plan UNCHANGED, because the label is not content (the backfill
    re-versions any backfill-authored split whose content changed, confirmed ones included)."""
    seed_union(db)
    first, _ = _run(db, tmp_path, apply=True)
    assert first.appended == 7
    assert {
        v.polygon_adjustment_type
        for v in split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID)
    } == {None}
    again = _run_v1(db, tmp_path, apply=True)
    assert again.appended == 0 and again.count(bf.UNCHANGED) == 7
    assert split_repo.count_rows(db) == 7
    assert {
        v.polygon_adjustment_type
        for v in split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID)
    } == {None}


def test_a_list_the_v1_reader_fills_carries_the_label(db, tmp_path):
    seed_union(db)
    first = _run_v1(db, tmp_path, apply=True)
    assert first.appended == 7
    stored = split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID)
    assert {v.polygon_adjustment_type for v in stored} == {"reverse_split"}
    # a v3 fallback night over it: the label is not content either way
    again, _ = _run(db, tmp_path, apply=True)
    assert again.appended == 0 and split_repo.count_rows(db) == 7


# --- W6-2 (decision W6-a): Massive.com's stock-dividend label, through the backfill's plan ---------------------------
#
# GPUS 2024-12-13 as the v1 reader serves it (1 -> 1.139, labelled ``stock_dividend``) and the filing its stored note
# names: an 8-K that mentions a split the extractor could not read. Prod lists it ``needs_review`` (the backfill's).

_GPUS_8K = SecEvidence(
    "0001214659-24-019590",
    "8-K",
    date(2024, 11, 26),
    "u",
    abstain_reason="a ratio is stated but not whether the split is reverse or forward",
    about_a_split=True,
)


class _GpusReader:
    """The S1 window holds GPUS's abstaining 8-K; the wide forms hold nothing. No I/O."""

    def __init__(self, cik: str):
        self.submissions = {cik: {"read": True}}

    def index(self, m):
        return None

    def refs(self, conn, m, lo, hi):
        return {_GPUS_8K.accession: None}  # a SecReader returns accession -> FilingRef

    def wide_refs(self, m, lo, hi):
        return {}

    def read(self, m, refs, *, confirmed=()):
        return ([_GPUS_8K] if refs else []), 0


def _gpus_member(sid=None) -> bf.Member:
    import uuid

    return bf.Member(DEFAULT_TENANT_ID, sid or uuid.uuid4(), "GPUS", None, "0000000001")


def test_the_label_override_is_read_from_the_settings(monkeypatch):
    var = "ALPHADECK_SPLIT_DISTRIBUTION_LABEL_OVERRIDES_ABSTAIN"
    monkeypatch.delenv(var, raising=False)
    get_settings.cache_clear()
    try:
        assert bf.distribution_label_overrides_abstain() is True
        monkeypatch.setenv(var, "false")
        get_settings.cache_clear()
        assert bf.distribution_label_overrides_abstain() is False
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_the_plan_sets_gpus_aside_by_its_label_and_keeps_its_8k_as_the_evidence(monkeypatch):
    # no DB here: the list holds no confirmed split for GPUS (W2-7's read of it, stubbed)
    monkeypatch.setattr(bf, "confirmed_splits", lambda conn, m: ())
    row = v1_row("GPUS", "2024-12-13")
    m = _gpus_member()
    for flag, status in ((True, STATUS_REJECTED), (False, STATUS_NEEDS_REVIEW)):
        (p,) = bf.plan_members(
            None,
            _GpusReader(m.cik),
            {m: [row]},
            asof=ASOF,
            distribution_max_factor=Decimal("1.5"),
            label_overrides_abstain=flag,
        )
        assert (p.decision.status, p.decision.sec, p.filings_read) == (status, _GPUS_8K, 1), flag
        assert p.decision.polygon.adjustment_type == "stock_dividend"
    # D2 off: nothing is set aside, labelled or not
    (p,) = bf.plan_members(
        None,
        _GpusReader(m.cik),
        {m: [row]},
        asof=ASOF,
        distribution_max_factor=None,
        label_overrides_abstain=True,
    )
    assert p.decision.status == STATUS_NEEDS_REVIEW


def test_the_backfill_passes_the_label_setting_to_its_plan(db, tmp_path, monkeypatch):
    from tests.pipeline.test_detect_splits import _backfill_scco

    seen: list[bool] = []
    plan = bf.plan_members

    def spy(*a, **kw):
        seen.append(kw["label_overrides_abstain"])
        return plan(*a, **kw)

    monkeypatch.setattr(bf, "plan_members", spy)
    seed_member(db, "SCCO", None, [])
    var = "ALPHADECK_SPLIT_DISTRIBUTION_LABEL_OVERRIDES_ABSTAIN"
    monkeypatch.delenv(var, raising=False)
    get_settings.cache_clear()
    try:
        _backfill_scco(db, tmp_path, asof=date(2026, 11, 5))
        monkeypatch.setenv(var, "false")
        get_settings.cache_clear()
        _backfill_scco(db, tmp_path, asof=date(2026, 11, 6))
    finally:
        get_settings.cache_clear()
    assert seen == [True, False]


def test_a_backfill_rerun_sets_gpus_aside_once_and_never_touches_an_operator_rejection(db):
    """The measured effect (plan §0.13, §3 W6-2): GPUS 2024-12-13, listed ``needs_review`` by the backfill, is
    re-versioned once as a set-aside (its status and note change; its evidence stays); CYCU 2025-12-15, which the
    steward rejected, is the steward's: ``OPERATOR_KEPT``, never re-decided."""
    row = v1_row("GPUS", "2024-12-13")
    cap = Decimal("1.5")
    before = decide(row, [_GPUS_8K], asof=ASOF, distribution_max_factor=cap)  # W2-3's verdict
    assert before.status == STATUS_NEEDS_REVIEW
    gpus = seed_member(db, "GPUS", None, [])
    stored = split_repo.append_version(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_id=gpus,
        key_date=row.execution_date,
        values=split_repo.decision_values(before),
        action=split_repo.ACTION_BACKFILL,
        author=split_repo.AUTHOR_BACKFILL,
    )
    db.commit()
    after = decide(
        row, [_GPUS_8K], asof=ASOF, distribution_max_factor=cap, label_overrides_abstain=True
    )
    p = bf.PlannedSplit(member=_gpus_member(gpus), decision=after, stored=None, action=bf.APPEND)
    bf.plan_against_stored([p], {gpus: [stored]})
    assert (p.action, p.stored.id, p.changed) == (bf.APPEND, stored.id, ("status", "note"))
    # once: the set-aside version, stored, plans UNCHANGED on the next run
    aside = split_repo.append_version(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_id=gpus,
        key_date=row.execution_date,
        values=p.values,
        action=split_repo.ACTION_BACKFILL,
        author=split_repo.AUTHOR_BACKFILL,
    )
    db.commit()
    assert split_repo.is_auto_set_aside(aside) and aside.sec_accession == _GPUS_8K.accession
    again = bf.PlannedSplit(
        member=_gpus_member(gpus), decision=after, stored=None, action=bf.APPEND
    )
    bf.plan_against_stored([again], {gpus: [aside]})
    assert again.action == bf.UNCHANGED
    # CYCU: the steward's rejection stands, whatever the label rule now says
    cycu_row = PolygonEvidence(
        "E-CYCU-2025-12-15",
        "CYCU",
        date(2025, 12, 15),
        Decimal(1),
        Decimal("1.008"),
        "stock_dividend",
    )
    cycu_8k = SecEvidence(
        "0001493152-25-016033",
        "8-K",
        date(2025, 9, 29),
        "u",
        abstain_reason="only an authorized range of ratios (3:1) — no ratio set",
        about_a_split=True,
    )
    cycu = seed_member(db, "CYCU", None, [])
    listed = split_repo.append_version(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_id=cycu,
        key_date=cycu_row.execution_date,
        values=split_repo.decision_values(
            decide(cycu_row, [cycu_8k], asof=ASOF, distribution_max_factor=cap)
        ),
        action=split_repo.ACTION_BACKFILL,
        author=split_repo.AUTHOR_BACKFILL,
    )
    db.commit()
    rejected = split_repo.reject(db, listed.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    tonight = decide(
        cycu_row, [cycu_8k], asof=ASOF, distribution_max_factor=cap, label_overrides_abstain=True
    )
    assert (
        tonight.status == STATUS_REJECTED
    )  # the rule now agrees with the steward, and still writes nothing
    kept = bf.PlannedSplit(
        member=bf.Member(DEFAULT_TENANT_ID, cycu, "CYCU", None, "0000000002"),
        decision=tonight,
        stored=None,
        action=bf.APPEND,
    )
    bf.plan_against_stored([kept], {cycu: [rejected]})
    assert (kept.action, kept.stored.id) == (bf.OPERATOR_KEPT, rejected.id)
    assert split_repo.count_rows(db) == 4


# --- F10 (framework completion P4): the call-off on the evidence, in the memo, and the memo's key -----------------

AIRI_CIK = "0001009891"
# AIRI's 8-K of 2026-11-19 (Items 8.01 / 9.01): “would not be effecting the reverse stock split … at a ratio of 1-for-5”
AIRI_8K = bf.FilingRef("0001213900-26-122096", "8-K", date(2026, 11, 19), ("8.01", "9.01"))


def test_read_filing_carries_the_calloff_and_its_memo_serves_it_back(tmp_path):
    edgar = EdgarClient(cache_dir=edgar_cache(tmp_path, only={AIRI_8K.accession}), allow_live=False)
    memo = tmp_path / "memo"
    s = bf.read_filing(edgar, AIRI_CIK, AIRI_8K, memo_dir=memo)
    assert not s.has_ratio and s.about_a_split
    assert s.abstain_reason == "called off: decision (5->1 stated)"
    c = s.calloff
    assert isinstance(c, CallOff)
    assert (c.kind, c.ratio_from, c.ratio_to, c.document) == (
        "decision",
        Decimal(5),
        Decimal(1),
        "8-K ea0312829-8k_airindustries.htm",
    )
    assert "would not be effecting the reverse stock split" in c.passage
    (path,) = memo.iterdir()
    assert json.loads(path.read_text(encoding="utf-8"))["calloff"]["kind"] == "decision"
    # served from the memo, with no filing to read: the same evidence
    nothing = EdgarClient(cache_dir=tmp_path / "empty", allow_live=False)
    assert bf.read_filing(nothing, AIRI_CIK, AIRI_8K, memo_dir=memo) == s


def test_the_memo_round_trips_a_calloff_and_reads_one_written_without_it(tmp_path):
    x = bf.extract_for(documents("0001213900-26-122096.txt"), AIRI_8K)
    assert x.calloff is not None
    path = tmp_path / "m.json"
    bf._memo_save(path, x)
    assert bf._memo_load(path) == x
    raw = json.loads(path.read_text(encoding="utf-8"))
    del raw["calloff"]  # a memo written before the call-off was (its key never matches today's)
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert bf._memo_load(path) == replace(x, calloff=None)


def test_the_memo_key_moves_when_any_reader_module_moves():
    """``EXTRACTOR_VERSION`` hashes the reader, the complete-submission splitter it parses with, the call-off reader and
    the session calendar the reader dates by."""
    assert bf.READER_MODULES == (split_filing, bf.submission, split_calloff, trading_days)
    sources = [Path(m.__file__).read_bytes() for m in bf.READER_MODULES]
    assert bf.EXTRACTOR_VERSION == bf.reader_version(sources)
    assert len(bf.EXTRACTOR_VERSION) == 12
    for i in range(len(sources)):
        moved = [s + b"\n" if j == i else s for j, s in enumerate(sources)]
        assert bf.reader_version(moved) != bf.EXTRACTOR_VERSION, bf.READER_MODULES[i].__name__


def _imports(path: Path) -> list[tuple[str, str | None, int]]:
    """``(module, name, line)`` for every import in the file: ``name`` None for ``import m`` and for ``from p import
    m`` where ``p.m`` is a module."""
    out: list[tuple[str, str | None, int]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out.extend((a.name, None, node.lineno) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module, f"{path.name}:{node.lineno}: a relative import"
            for a in node.names:
                try:
                    sub = importlib.util.find_spec(f"{node.module}.{a.name}")
                except (ImportError, AttributeError, ValueError):
                    sub = None
                if sub is not None:
                    out.append((f"{node.module}.{a.name}", None, node.lineno))
                else:
                    out.append((node.module, a.name, node.lineno))
    return out


def test_the_reader_reads_no_first_party_code_the_memo_key_does_not_hash():
    """Every first-party import of every reader module is a reader module (hashed into ``EXTRACTOR_VERSION``) or a
    constant from ``READER_CONSTANTS_ONLY`` (``domain.splits``' ``PAST_RATIO_ONLY``): a memo can never outlive a change
    to code the reading ran."""
    backend = Path(bf.__file__).resolve().parents[1]
    hashed = {m.__name__ for m in bf.READER_MODULES}
    assert bf.READER_CONSTANTS_ONLY == ("domain.splits",)
    for mod in bf.READER_MODULES:
        path = Path(mod.__file__)
        for module, name, line in _imports(path):
            top = module.split(".")[0]
            if not ((backend / top).is_dir() or (backend / f"{top}.py").exists()):
                continue  # the standard library
            where = f"{path.name}:{line}: {module}" + (f".{name}" if name else "")
            if module in hashed:
                continue
            assert module in bf.READER_CONSTANTS_ONLY, f"{where} is not hashed into the memo key"
            assert (
                name is not None and name.isupper()
            ), f"{where}: only a constant may come from {module}"
