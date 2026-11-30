"""W7 (S2) — PEER FILINGS as a suggestion basis for a held insider row (``domain.insider_holds.suggest``, step 4):
the same trade (code and positive price) in OTHER insiders' filings of the same issuer, accepted within
``PEER_FILING_DAYS`` of the held row's filing. The peers are ONE source: they make a suggestion agree only when the
filing's own suggestion gives the same date; peers that disagree with each other are no basis; peers that
contradict an agreeing suggestion take its agreement away (rule zero: a one-click approval removed is the safe
direction).

THE REAL CASE: three VTGN Form 4s, committed unedited (``tests/fixtures/edgar/held/vtgn_espp/``). Dotson's
(``-007686``) writes its ESPP purchase ``2022-07-30``; Smith's (``-007687``) and Singh's (``-007688``) write the same
plan purchase (code A, 5,000 at 0.7480) ``2022-06-30``; all three give period of report 2022-06-30 and are signed
2022-07-15.

DIRECT INPUT, not SEC's: the acceptance instant. The filing-index pages were not read, so SEC's acceptance is not
in evidence; the documents' file names and their signature dates say 2022-07-15, UNVERIFIED. ``ACCEPTED`` is that
date at 20:00 UTC, passed in as an input to the peer-matching contract. Every other assertion about the filings is
what the XML itself says.

The negative contracts change ONE field of a real peer row (labeled at each test): a direct-input contract, never
a claimed real filing.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from domain.insider_holds import (
    BASIS_ARITHMETIC,
    BASIS_FOOTNOTE,
    BASIS_ONE_ROW,
    BASIS_PEER_FILINGS,
    PEER_FILING_DAYS,
    peer_matches,
    suggest,
)
from ingest.edgar.form4 import filing_held_rows, hold_evidence, hold_row, parse_form4

VTGN_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "edgar" / "held" / "vtgn_espp"
DOTSON = "0001415889-22-007686"
SMITH = "0001415889-22-007687"
SINGH = "0001415889-22-007688"
# DIRECT INPUT (see the module docstring): the documents' file names and signature dates, not SEC's acceptance
ACCEPTED = datetime(2022, 7, 15, 20, tzinfo=timezone.utc)


def vtgn_xml(acc: str) -> str:
    return (VTGN_DIR / f"{acc}.xml").read_text(encoding="utf-8")


def vtgn_hold(accepted: datetime = ACCEPTED) -> dict[str, Any]:
    """Dotson's held row as the ingest would hold it (``hold_row``), with the direct-input acceptance."""
    xml = vtgn_xml(DOTSON)
    (t,) = parse_form4(xml)
    ev = hold_evidence(xml)
    return {
        "id": "hold-dotson",
        "tenant_id": "data",
        "security_id": "vtgn",
        "accession": DOTSON,
        "txn_seq": 0,
        "form": "4",
        "recorded_at": datetime(2026, 11, 1, tzinfo=timezone.utc),
        "row": hold_row(t, ev.txn_dates[0]),
        "period_of_report_as_filed": ev.period_of_report,
        "signature_date_as_filed": ev.signature_date,
        "filed": None,
        "accepted": accepted,
    }


def vtgn_peers(accepted: datetime = ACCEPTED) -> list[dict[str, Any]]:
    """Smith's and Singh's purchase rows in the stored-row shape the queue reads (``valid_from`` = the date written)."""
    out = []
    for acc in (SMITH, SINGH):
        for seq, t in enumerate(parse_form4(vtgn_xml(acc))):
            out.append(
                {
                    "accession": acc,
                    "txn_seq": seq,
                    "valid_from": t["txn_date"],
                    "txn_code": t["txn_code"],
                    "price": t["price"],
                    "rpt_owner_cik": t["rpt_owner_cik"],
                    "insider_name": t["insider_name"],
                    "issuer_cik": t["issuer_cik"],
                    "accepted": accepted,
                }
            )
    return out


def test_the_filings_say_what_the_case_rests_on():
    """Only what the XML proves: three owners, code A, 5,000 at 0.748, and the dates each filing writes."""
    rows = {acc: parse_form4(vtgn_xml(acc)) for acc in (DOTSON, SMITH, SINGH)}
    assert {acc: len(r) for acc, r in rows.items()} == {DOTSON: 1, SMITH: 1, SINGH: 1}
    (d,), (sm,), (si,) = rows[DOTSON], rows[SMITH], rows[SINGH]
    assert len({d["rpt_owner_cik"], sm["rpt_owner_cik"], si["rpt_owner_cik"]}) == 3
    assert {d["issuer_cik"], sm["issuer_cik"], si["issuer_cik"]} == {"1411685"}
    for t in (d, sm, si):
        assert (t["txn_code"], t["shares"], t["price"]) == ("A", 5000.0, 0.748)
    assert d["txn_date"] == date(2022, 7, 30)
    assert sm["txn_date"] == si["txn_date"] == date(2022, 6, 30)
    for acc in (DOTSON, SMITH, SINGH):
        ev = hold_evidence(vtgn_xml(acc))
        assert (ev.period_of_report, ev.signature_date) == ("2022-06-30", "2022-07-15")
    # with the direct-input acceptance, Dotson's row is dated after its filing: held; the peers' rows are not
    assert set(filing_held_rows(rows[DOTSON], DOTSON, vtgn_xml(DOTSON), ACCEPTED)) == {0}
    for acc in (SMITH, SINGH):
        assert filing_held_rows(rows[acc], acc, vtgn_xml(acc), ACCEPTED) == {}


def test_without_peers_the_one_row_period_of_report_does_not_agree():
    """Today's suggestion, unchanged: the one-row filing's period of report, agreeing only by the setting."""
    s = suggest(vtgn_hold(), row_count=1)
    assert (s.date, s.agrees, s.basis) == (date(2022, 6, 30), False, BASIS_ONE_ROW)


def test_two_peer_filings_with_the_same_trade_make_the_period_of_report_agree():
    s = suggest(vtgn_hold(), peers=vtgn_peers(), row_count=1)
    assert (s.date, s.agrees, s.basis) == (date(2022, 6, 30), True, BASIS_PEER_FILINGS)
    assert SMITH in s.words and SINGH in s.words and "a second source" in s.words


def test_peers_never_agree_on_their_own_when_the_filing_gives_no_date():
    """Row count unknown (never read as one-row): the filing's own dates give nothing, so the peers' date is
    offered as one source and does not agree."""
    s = suggest(vtgn_hold(), peers=vtgn_peers(), row_count=None)
    assert (s.date, s.agrees, s.basis) == (date(2022, 6, 30), False, BASIS_PEER_FILINGS)
    assert "does not agree on its own" in s.words


def test_peers_that_disagree_with_each_other_are_no_basis():
    """DIRECT INPUT: Singh's row dated 2022-07-01 (inside the window) instead of the 2022-06-30 it writes."""
    peers = vtgn_peers()
    peers[1] = {**peers[1], "valid_from": date(2022, 7, 1)}
    s = suggest(vtgn_hold(), peers=peers, row_count=1)
    assert (s.date, s.agrees, s.basis) == (date(2022, 6, 30), False, BASIS_ONE_ROW)
    assert "disagree, so they are no basis" in s.words
    # and with the filing's own date given nothing, they offer nothing either
    w = suggest(vtgn_hold(), peers=peers, row_count=None)
    assert (w.date, w.agrees, w.basis) == (None, False, None)


def test_peers_contradicting_an_agreeing_suggestion_take_its_agreement_away():
    """DIRECT INPUT: both peers dated 2022-07-01 (inside the window). With the one-row setting on, the filing's own suggestion
    agrees; the peers' different date removes the one click and both dates are shown."""
    base = suggest(vtgn_hold(), row_count=1, one_row_por_agrees=True)
    assert (base.date, base.agrees) == (date(2022, 6, 30), True)
    peers = [{**p, "valid_from": date(2022, 7, 1)} for p in vtgn_peers()]
    s = suggest(vtgn_hold(), peers=peers, row_count=1, one_row_por_agrees=True)
    assert (s.date, s.agrees, s.basis) == (date(2022, 6, 30), False, BASIS_ONE_ROW)
    assert "2022-07-01" in s.words and "2022-06-30" in s.words


def test_peers_corroborating_an_agreeing_suggestion_keep_its_basis():
    s = suggest(vtgn_hold(), peers=vtgn_peers(), row_count=1, one_row_por_agrees=True)
    assert (s.date, s.agrees, s.basis) == (date(2022, 6, 30), True, BASIS_ONE_ROW)
    assert "also the same trade" in s.words


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"price": 0.0}, id="a-zero-price"),
        pytest.param({"price": None}, id="no-price"),
        pytest.param({"price": 0.749}, id="another-price"),
        pytest.param({"txn_code": "P"}, id="another-code"),
        pytest.param({"rpt_owner_cik": "1388853"}, id="the-held-rows-own-owner"),
        pytest.param(
            {"rpt_owner_cik": None, "insider_name": "dotson jerrold duane"}, id="own-owner-by-name"
        ),
        pytest.param({"issuer_cik": "0000000001"}, id="another-issuer"),
        pytest.param({"accession": DOTSON}, id="the-held-rows-own-filing"),
        pytest.param({"accepted": None}, id="no-acceptance"),
        pytest.param(
            {"accepted": ACCEPTED + timedelta(days=PEER_FILING_DAYS + 1)}, id="filed-4-days-later"
        ),
        pytest.param(
            {"accepted": ACCEPTED - timedelta(days=PEER_FILING_DAYS + 1)}, id="filed-4-days-earlier"
        ),
        pytest.param({"valid_from": date(2022, 7, 16)}, id="dated-after-the-filing"),
        pytest.param({"valid_from": date(2022, 6, 29)}, id="dated-before-the-period-of-report"),
    ],
)
def test_a_row_that_is_not_the_same_trade_is_no_peer(change):
    """DIRECT INPUT: one field of BOTH real peer rows changed; neither is then a peer, and the suggestion is
    exactly today's."""
    peers = [{**p, **change} for p in vtgn_peers()]
    hold = vtgn_hold()
    assert peer_matches(hold, peers, suggest(hold, row_count=1)) == []
    assert suggest(hold, peers=peers, row_count=1) == suggest(hold, row_count=1)


@pytest.mark.parametrize("days", [-PEER_FILING_DAYS, PEER_FILING_DAYS])
def test_a_peer_filed_at_the_edge_of_the_window_counts(days):
    peers = [{**p, "accepted": ACCEPTED + timedelta(days=days)} for p in vtgn_peers()]
    s = suggest(vtgn_hold(), peers=peers, row_count=1)
    assert (s.agrees, s.basis) == (True, BASIS_PEER_FILINGS)


@pytest.mark.parametrize("price", [0.0, None])
def test_a_held_row_with_no_positive_price_has_no_peers(price):
    """DIRECT INPUT: Dotson's price set to 0 / none (a grant's), and the peers' with it."""
    hold = vtgn_hold()
    hold["row"] = {**hold["row"], "price": price}
    peers = [{**p, "price": price} for p in vtgn_peers()]
    assert suggest(hold, peers=peers, row_count=1) == suggest(hold, row_count=1)


def test_peers_never_settle_a_filing_that_writes_several_dates():
    """DIRECT INPUT: a held row whose footnote writes its month and day in two years, both fitting (no period of
    report). The filing is ambiguous; peers on one of the dates are still one source: no agreement.
    """
    hold = vtgn_hold()
    hold["period_of_report_as_filed"] = None
    hold["row"] = {
        **hold["row"],
        "txn_footnotes": ["Purchased on July 30, 2021 under the plan first offered July 30, 2020."],
    }
    base = suggest(hold, row_count=1)
    assert (base.date, base.agrees, base.basis, base.ambiguous) == (
        date(2021, 7, 30),
        False,
        BASIS_FOOTNOTE,
        True,
    )
    peers = [{**p, "valid_from": date(2021, 7, 30)} for p in vtgn_peers()]
    s = suggest(hold, peers=peers, row_count=1)
    assert (s.date, s.agrees, s.basis) == (date(2021, 7, 30), False, BASIS_FOOTNOTE)
    assert "is dated 2021-07-30" in s.words


def test_peers_make_an_arithmetic_date_with_no_period_of_report_agree():
    """DIRECT INPUT: written 2022-07-10 (before the filing) and no period of report: the arithmetic gives
    2022-07-10 without agreeing; two peers on 2022-07-10 are the second source."""
    hold = vtgn_hold()
    hold["period_of_report_as_filed"] = None
    hold["row"] = {**hold["row"], "txn_date_as_filed": "2022-07-10", "txn_date": "2022-07-10"}
    base = suggest(hold)
    assert (base.date, base.agrees, base.basis) == (date(2022, 7, 10), False, BASIS_ARITHMETIC)
    peers = [{**p, "valid_from": date(2022, 7, 10)} for p in vtgn_peers()]
    s = suggest(hold, peers=peers)
    assert (s.date, s.agrees, s.basis) == (date(2022, 7, 10), True, BASIS_PEER_FILINGS)
