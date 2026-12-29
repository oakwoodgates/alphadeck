"""Where a tail-sweep line lands in a run (``discovery_v2._place_tail_sweep``): no DB, no model.

Invariant #9: a row leaves only for one that carries its text. Invariant #11: only an exact ticker binds.
Company names and tickers here are made up.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from workbench.discovery_v2 import (
    CandidatePayload,
    MultiNetRunReport,
    _CandidateAccum,
    _place_tail_sweep,
)

IDS = {t: uuid4() for t in ("ACMQ", "BETQ")}  # the company master


def _place(text, *, fund=(), found=()):
    """``(bound by ticker, unresolved rows, report)``. ``fund`` are unresolved holdings, ``found`` the tickers
    another net already found."""
    accums = {
        IDS[t]: _CandidateAccum(security_id=IDS[t], ticker=t, discovery_sources={"efts"})
        for t in found
    }
    held = [
        CandidatePayload(
            name=name,
            ticker=ticker,
            state="unresolved",
            discovery_sources=["etf_holdings"],
            evidence_json={"etf_weights": [{"etf_ticker": "FNDQ"}]},
        )
        for name, ticker in fund
    ]
    report = MultiNetRunReport()
    rows = _place_tail_sweep(
        text, accums, held, lambda wanted: {t: IDS[t] for t in wanted if t in IDS}, report
    )
    return {a.ticker: a for a in accums.values()}, rows, report


def _keys(rows):
    return [(r.name, r.ticker) for r in rows]


BARE = "- Acme Bio (NO US TICKER) — private"


@pytest.mark.parametrize(
    "text, found",
    [
        (f"{BARE}\n- Acme Bio (ACMQ) — widgets", ()),
        (f"- Acme Bio (ACMQ) — widgets\n{BARE}", ()),
        (f"{BARE}\nACME BIO (ACMQ) — widgets", ()),
        (f"{BARE}\nAcme Bio (ACMQ) — widgets", ("ACMQ",)),  # another net found the company
    ],
)
def test_the_unresolved_twin_of_a_bound_name_leaves_its_text_on_the_bound_row(text, found):
    bound, rows, _ = _place(text, found=found)
    assert rows == []
    assert (bound["ACMQ"].tail_role, bound["ACMQ"].tail_line) == ("widgets; private", BARE)


def test_a_folded_twin_leaves_the_counts_too():
    bound, rows, report = _place(
        "- Acme Bio — widgets\nBeta Bio (BETQ)\nBeta Bio (BETQ) — gadgets\n- Acme Bio (ACMQ) — parts"
    )
    assert rows == [] and set(bound) == {"ACMQ", "BETQ"}
    assert bound["ACMQ"].tail_line == "- Acme Bio — widgets"
    assert report.tail_unparsed_count == 0
    assert report.tail_unbulleted_lines == ["Beta Bio (BETQ) — gadgets"]


@pytest.mark.parametrize(
    "twin, key",
    [
        ("- Acme Bio (ZZAQ) — other", ("Acme Bio", "ZZAQ")),
        ("- Acme Bio (TSX: ABQ) — other", ("Acme Bio", None)),
        ("- Acme Bio (TSX: ACMQ) — other", ("Acme Bio", None)),  # another market's symbol
        ("- Acme Bio — other (ZZAQ)", ("Acme Bio", None)),  # unread, and it shows a symbol
        ("- Acme Biologics (NO US TICKER) — other", ("Acme Biologics", None)),  # not the exact name
    ],
)
def test_a_twin_that_may_be_another_company_keeps_its_row(twin, key):
    bound, rows, _ = _place(f"{twin}\n- Acme Bio (ACMQ) — widgets")
    assert _keys(rows) == [key] and bound["ACMQ"].tail_line is None


def test_a_bound_name_never_removes_a_fund_holding():
    _, rows, _ = _place(f"{BARE}\n- Acme Bio (ACMQ) — widgets", fund=[("ACME BIO", None)])
    assert _keys(rows) == [("ACME BIO", None)]
    assert rows[0].evidence_json["tail_sweep_role"] == "private"


@pytest.mark.parametrize("mark", ["- ", ""])
def test_two_unlisted_tickers_of_one_name_are_two_rows(mark):
    _, rows, report = _place(f"{mark}Acme Bio (ZZAQ) — one\n{mark}Acme Bio (ZZBQ) — two")
    assert _keys(rows) == [("Acme Bio", "ZZAQ"), ("Acme Bio", "ZZBQ")]
    assert [r.evidence_json["tail_sweep_role"] for r in rows] == ["one", "two"]
    assert report.tail_unbulleted_count == (0 if mark else 2)


@pytest.mark.parametrize("second", ["- ", ""])
def test_two_foreign_listings_of_one_name_share_the_one_row_the_inbox_can_store(second):
    _, rows, _ = _place(f"- Acme Bio (TSX: ABQ) — one\n{second}Acme Bio (ASX: ABZ) — two")
    assert _keys(rows) == [("Acme Bio", None)]
    evidence = rows[0].evidence_json
    assert evidence["tail_sweep_listing"] == "TSX: ABQ; ASX: ABZ"
    assert evidence["tail_sweep_role"] == "one; two"


@pytest.mark.parametrize(
    "line, holding, listing, unread",
    [
        ("- Acme Bio (NO US TICKER) — widgets", ("ACME BIO", None), "NO US TICKER", 0),
        ("Acme Bio (NO US TICKER) — widgets", ("ACME BIO", None), "NO US TICKER", 0),
        ("- Acme Bio (TSX: ABQ) — widgets", ("ACME BIO", None), "TSX: ABQ", 0),
        ("- Acme Bio (TSX: ABQ) — widgets", ("ACME BIO", "ABQ"), "TSX: ABQ", 0),
        ("- Acme Bio (ZZAQ) — widgets", ("ACME BIO", "ZZAQ"), None, 0),
        ("- Acme Bio — widgets", ("ACME BIO", "ZZAQ"), None, 1),
    ],
)
def test_a_sweep_line_adds_its_text_to_the_fund_holding_it_names(line, holding, listing, unread):
    _, rows, report = _place(line, fund=[holding])
    assert _keys(rows) == [holding]
    assert rows[0].discovery_sources == ["etf_holdings", "tail_sweep"]
    evidence = rows[0].evidence_json
    assert evidence["etf_weights"] == [{"etf_ticker": "FNDQ"}]
    assert (evidence["tail_sweep_role"], evidence["tail_sweep_line"]) == ("widgets", line)
    assert evidence.get("tail_sweep_listing") == listing
    assert report.tail_unparsed_count == unread


@pytest.mark.parametrize(
    "line, holding, key",
    [
        ("- Acme Bio (ZZAQ) — widgets", ("ACME BIO", None), ("Acme Bio", "ZZAQ")),
        ("- Acme Bio (ZZAQ) — widgets", ("ACME BIO", "ZZBQ"), ("Acme Bio", "ZZAQ")),
        ("- Acme Bio (TSX: ABQ) — widgets", ("ACME BIO", "ZZBQ"), ("Acme Bio", None)),
    ],
)
def test_a_symbol_the_fund_holding_does_not_have_is_its_own_row(line, holding, key):
    _, rows, _ = _place(line, fund=[holding])
    assert _keys(rows) == [holding, key]
    assert rows[0].discovery_sources == ["etf_holdings"]


def test_one_line_with_several_companies_counts_as_one_line():
    line = "Acme Bio (ACMQ), Beta Bio (BETQ) and Gamma (ZZAQ) — widgets"
    bound, rows, report = _place(line)
    assert set(bound) == {"ACMQ", "BETQ"} and _keys(rows) == [("Gamma", "ZZAQ")]
    assert (report.tail_unbulleted_count, report.tail_unbulleted_lines) == (1, [line])


@pytest.mark.parametrize(
    "text, fund, before",
    [
        # ``before``: the rows the run made when each line gave one entry, as (name, ticker, text)
        (f"{BARE}\n- Acme Bio (ACMQ) — widgets", (), [("Acme Bio", None, "private")]),
        ("Acme Bio (ACMQ)\nAcme Bio (ACMQ) — widgets", (), [("Acme Bio", None, "Acme Bio (ACMQ)")]),
        ("- Acme Bio (ZZAQ) — one\n- Acme Bio (ZZBQ) — two", (), [("Acme Bio", "ZZAQ", "one")]),
        (
            "Acme Bio (ZZAQ) — one\nAcme Bio (PRIVATE) — two",
            (),
            [("Acme Bio", "ZZAQ", "one"), ("Acme Bio", None, "two")],
        ),
        (
            "- Acme Bio (TSX: ABQ) — one\n- Acme Bio (ASX: ABZ) — two",
            (),
            [("Acme Bio", None, "one")],
        ),
        ("- Acme Bio (ZZAQ) — one", [("ACME BIO", None)], [("ACME BIO", None, "")]),
        ("- Acme Bio (PRIVATE) — one", [("ACME BIO", "ZZAQ")], [("ACME BIO", "ZZAQ", "")]),
    ],
)
def test_no_row_a_run_made_before_is_lost(text, fund, before):
    """Each is still a row, or its text is on the row that replaced it (invariant #9)."""
    bound, rows, _ = _place(text, fund=fund)
    texts = [f"{a.tail_role} {a.tail_line}" for a in bound.values()]
    texts += [" ".join(str(v) for v in r.evidence_json.values()) for r in rows]
    for name, ticker, words in before:
        assert (name, ticker) in _keys(rows) or any(words in t for t in texts)
