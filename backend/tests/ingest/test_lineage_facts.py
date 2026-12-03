"""S31 PR 2 — a successor issuer's companyfacts over its CIK lineage (``ingest/edgar/lineage_facts.py``).

Direct-input contract tests. No recorded companyfacts exists for either CIK of the one real succession in the repo's
fixtures (XOM: only its submissions and one Form 4 are recorded), so each document here is the minimal companyfacts
shape the merge reads, under fictional 00019900xx CIKs, stating exactly the rows each rule judges. Nothing claims a
fact about any real company.

Pinned:
- the overlap rule: the current CIK first, one copy of a filing both documents hold (a co-filed report), and the
  parse's first-wins dedup keeping the current CIK's row on a same-day tie;
- a predecessor's revenue joins the series, each quarter at its own filing date (no re-dating);
- the share basis: ``proven`` only when a filing of the CURRENT CIK the predecessor does not hold restates a
  predecessor share instant at the same count; ``differs`` on any other count; ``unproven`` with no pair; a
  co-filed report is never its own second source;
- share-denominated rows (counts and per-share units) join only on ``proven``; USD rows always join.
"""

from __future__ import annotations

from datetime import date

from ingest.edgar.lineage_facts import (
    DIFFERS,
    PROVEN,
    UNPROVEN,
    merge_companyfacts,
    share_basis,
)
from ingest.fundamentals import (
    SHARES_OUT_METRIC,
    extract_share_points,
    select_revenue,
)

CURRENT = "0001990011"
PRED = "0001990012"


def _rev(start: str, end: str, val: float, filed: str, accn: str, form: str = "10-Q") -> dict:
    return {"start": start, "end": end, "val": val, "accn": accn, "filed": filed, "form": form}


def _sh(end: str, val: float, filed: str, accn: str, form: str = "10-Q") -> dict:
    return {"end": end, "val": val, "accn": accn, "filed": filed, "form": form}


def _doc(
    cik: str,
    rev: list[dict] = (),
    shares: list[dict] = (),
    eps: list[dict] = (),
    issued: list[dict] = (),
) -> dict:
    gaap: dict = {"Revenues": {"label": "Revenues", "units": {"USD": list(rev)}}}
    if shares:
        gaap["CommonStockSharesOutstanding"] = {"units": {"shares": list(shares)}}
    if issued:
        gaap["CommonStockSharesIssued"] = {"units": {"shares": list(issued)}}
    if eps:
        gaap["EarningsPerShareBasic"] = {"units": {"USD/shares": list(eps)}}
    return {"cik": int(cik), "entityName": f"Placeholder {cik}", "facts": {"us-gaap": gaap}}


# --- the share basis -----------------------------------------------------------------------------------------------


def test_a_restated_instant_at_the_same_count_proves_one_for_one():
    pred = _doc(PRED, shares=[_sh("2025-12-31", 1_000.0, "2026-02-20", "0001990012-26-000001")])
    cur = _doc(CURRENT, shares=[_sh("2025-12-31", 1_000.0, "2026-11-01", "0001990011-26-000007")])
    b = share_basis(cur, pred, PRED)
    assert b.status == PROVEN and b.joins
    assert b.pair is not None and b.pair.end == "2025-12-31" and b.pair.agrees


def test_a_restated_instant_at_another_count_differs_and_names_both_filings():
    pred = _doc(PRED, shares=[_sh("2025-12-31", 1_000.0, "2026-02-20", "0001990012-26-000001")])
    # one new share for every two old: the successor restates the comparative at half
    cur = _doc(CURRENT, shares=[_sh("2025-12-31", 500.0, "2026-11-01", "0001990011-26-000007")])
    b = share_basis(cur, pred, PRED)
    assert b.status == DIFFERS and not b.joins
    assert b.pair is not None
    assert (b.pair.predecessor_value, b.pair.current_value) == (1_000.0, 500.0)
    assert b.pair.predecessor_accession == "0001990012-26-000001"
    assert b.pair.current_accession == "0001990011-26-000007"


def test_one_differing_pair_outweighs_agreeing_ones():
    pred = _doc(
        PRED,
        shares=[
            _sh("2025-06-30", 900.0, "2025-08-01", "0001990012-25-000003"),
            _sh("2025-12-31", 1_000.0, "2026-02-20", "0001990012-26-000001"),
        ],
    )
    cur = _doc(
        CURRENT,
        shares=[
            _sh("2025-06-30", 900.0, "2026-11-01", "0001990011-26-000007"),
            _sh("2025-12-31", 2_000.0, "2026-11-01", "0001990011-26-000007"),
        ],
    )
    assert share_basis(cur, pred, PRED).status == DIFFERS


def test_no_shared_date_is_unproven():
    pred = _doc(PRED, shares=[_sh("2025-12-31", 1_000.0, "2026-02-20", "0001990012-26-000001")])
    cur = _doc(CURRENT, shares=[_sh("2026-09-30", 1_010.0, "2026-11-01", "0001990011-26-000007")])
    b = share_basis(cur, pred, PRED)
    assert b.status == UNPROVEN and b.pair is None and not b.joins


def test_a_cofiled_report_listed_under_both_ciks_is_not_a_second_source():
    """The successor's document may carry the predecessor's own last report (one accession, two CIKs, like XOM's
    0000034088-26-000093): equal by construction, so it proves nothing."""
    acc = "0001990012-26-000005"
    pred = _doc(PRED, shares=[_sh("2026-06-30", 1_000.0, "2026-08-03", acc)])
    cur = _doc(CURRENT, shares=[_sh("2026-06-30", 1_000.0, "2026-08-03", acc)])
    assert share_basis(cur, pred, PRED).status == UNPROVEN


# --- the merge -----------------------------------------------------------------------------------------------------


def test_no_predecessor_document_returns_the_current_document_as_is():
    cur = _doc(CURRENT, rev=[_rev("2026-07-01", "2026-09-30", 50.0, "2026-11-01", "c1")])
    out = merge_companyfacts(cur, [(PRED, None)])
    assert out.doc == cur and out.bases == ()
    assert merge_companyfacts(cur).doc == cur


def test_predecessor_revenue_joins_each_quarter_at_its_own_filing():
    pred = _doc(
        PRED,
        rev=[
            _rev("2026-01-01", "2026-03-31", 40.0, "2026-05-01", "0001990012-26-000002"),
            _rev("2026-04-01", "2026-06-30", 45.0, "2026-08-03", "0001990012-26-000005"),
        ],
    )
    cur = _doc(
        CURRENT, rev=[_rev("2026-07-01", "2026-09-30", 50.0, "2026-11-01", "0001990011-26-000007")]
    )
    alone = select_revenue(cur).points
    merged = select_revenue(merge_companyfacts(cur, [(PRED, pred)]).doc).points
    assert [p.period_end for p in alone] == [
        date(2026, 9, 30)
    ]  # the company born on the succession
    assert [(p.period_end, p.filed, p.accession) for p in merged] == [
        (date(2026, 3, 31), date(2026, 5, 1), "0001990012-26-000002"),
        (date(2026, 6, 30), date(2026, 8, 3), "0001990012-26-000005"),
        (date(2026, 9, 30), date(2026, 11, 1), "0001990011-26-000007"),
    ]


def test_a_filing_both_documents_hold_is_kept_once():
    row = _rev("2026-04-01", "2026-06-30", 45.0, "2026-08-03", "0001990012-26-000005")
    pred = _doc(PRED, rev=[row])
    cur = _doc(CURRENT, rev=[dict(row)])
    rows = merge_companyfacts(cur, [(PRED, pred)]).doc["facts"]["us-gaap"]["Revenues"]["units"][
        "USD"
    ]
    assert rows == [row]


def test_the_current_ciks_row_wins_a_same_day_tie():
    """Two filings of one day report one quarter (each registrant its own 10-Q): the current CIK's is read."""
    pred = _doc(
        PRED, rev=[_rev("2026-04-01", "2026-06-30", 45.0, "2026-08-03", "0001990012-26-000005")]
    )
    cur = _doc(
        CURRENT, rev=[_rev("2026-04-01", "2026-06-30", 46.0, "2026-08-03", "0001990011-26-000003")]
    )
    (q,) = select_revenue(merge_companyfacts(cur, [(PRED, pred)]).doc).points
    assert (q.value, q.accession) == (46.0, "0001990011-26-000003")


def test_share_rows_join_only_on_a_proven_basis_and_usd_rows_always_join():
    pred_rows = [
        _sh("2025-06-30", 990.0, "2025-08-01", "0001990012-25-000003"),
        _sh("2025-12-31", 1_000.0, "2026-02-20", "0001990012-26-000001"),
    ]
    pred_eps = [_rev("2025-01-01", "2025-12-31", 1.5, "2026-02-20", "0001990012-26-000001", "10-K")]
    pred_rev = [
        _rev("2025-10-01", "2025-12-31", 44.0, "2026-02-20", "0001990012-26-000001", "10-K")
    ]
    pred = _doc(PRED, rev=pred_rev, shares=pred_rows, eps=pred_eps)

    proven_cur = _doc(
        CURRENT, shares=[_sh("2025-12-31", 1_000.0, "2026-11-01", "0001990011-26-000007")]
    )
    merged = merge_companyfacts(proven_cur, [(PRED, pred)])
    assert merged.held_out == ()
    got = sorted(
        (p.period_end, p.filed)
        for p in extract_share_points(merged.doc)
        if p.metric_key == SHARES_OUT_METRIC
    )
    # the predecessor's counts joined, each at its own filing; the successor's restatement is its own version
    assert got == [
        (date(2025, 6, 30), date(2025, 8, 1)),
        (date(2025, 12, 31), date(2026, 2, 20)),
        (date(2025, 12, 31), date(2026, 11, 1)),
    ]
    assert "EarningsPerShareBasic" in merged.doc["facts"]["us-gaap"]

    unproven_cur = _doc(
        CURRENT, shares=[_sh("2026-09-30", 1_010.0, "2026-11-01", "0001990011-26-000007")]
    )
    held = merge_companyfacts(unproven_cur, [(PRED, pred)])
    assert [b.status for b in held.held_out] == [UNPROVEN]
    assert [p.period_end for p in extract_share_points(held.doc)] == [date(2026, 9, 30)]
    # a per-share unit is share-based too: held out with the counts
    assert "EarningsPerShareBasic" not in held.doc["facts"]["us-gaap"]
    # revenue is not share-based: it joins either way
    assert [q.period_end for q in select_revenue(held.doc).points] == [date(2025, 12, 31)]
