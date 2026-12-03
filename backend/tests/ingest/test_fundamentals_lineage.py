"""S31 PR 2 — the fundamentals ingest follows a successor issuer's confirmed predecessor CIK.

The real fetch -> merge -> parse -> store path (``ingest.fundamentals.ingest_fundamentals_for_security`` and the
nightly's ``pipeline.ingest_fundamentals.ingest_fundamentals_for_securities``) over a cache-only client on a tmp EDGAR
cache. Direct-input documents under fictional 00019900xx CIKs (no recorded companyfacts exists for a real
succession; ``tests/ingest/test_lineage_facts.py`` says why). Every write is checked by COUNTING THE TABLE.

Pinned:
- with no link the read is exactly as before; a standing link joins the predecessor's revenue, each quarter dated
  at its own filing (``valid_from``), never at the link;
- the predecessor's share counts are held out (and reported) unless the basis is shown 1:1; then they join;
- a re-run appends nothing (count the table);
- an undone link stops new predecessor rows; the rows already stored stay (append-only);
- a predecessor with no companyfacts (a 404) adds nothing and fails nothing; any other failure fails the name;
- the nightly's pass memo pulls a predecessor once and reports the held-out names.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from db.session import DEFAULT_TENANT_ID
from domain.security import Security
from ingest.edgar.client import EdgarClient
from ingest.edgar.lineage_facts import UNPROVEN
from ingest.fundamentals import (
    REVENUE_METRIC,
    SHARES_OUT_METRIC,
    ingest_fundamentals_for_security,
)
from pipeline.ingest_fundamentals import PassMemo, ingest_fundamentals_for_securities
from repositories import predecessor_link_repo

T = DEFAULT_TENANT_ID
CURRENT = "0001990021"
PRED = "0001990022"


def _rev(start: str, end: str, val: float, filed: str, accn: str) -> dict:
    return {"start": start, "end": end, "val": val, "accn": accn, "filed": filed, "form": "10-Q"}


def _sh(end: str, val: float, filed: str, accn: str) -> dict:
    return {"end": end, "val": val, "accn": accn, "filed": filed, "form": "10-Q"}


def _doc(cik: str, rev: list[dict], shares: list[dict]) -> dict:
    return {
        "cik": int(cik),
        "facts": {
            "us-gaap": {
                "Revenues": {"units": {"USD": rev}},
                "CommonStockSharesOutstanding": {"units": {"shares": shares}},
            }
        },
    }


PRED_DOC = _doc(
    PRED,
    [
        _rev("2026-01-01", "2026-03-31", 40.0, "2026-05-01", "0001990022-26-000002"),
        _rev("2026-04-01", "2026-06-30", 45.0, "2026-08-03", "0001990022-26-000005"),
    ],
    [
        _sh("2025-12-31", 1_000.0, "2026-02-20", "0001990022-26-000001"),
        _sh("2026-06-30", 1_005.0, "2026-08-03", "0001990022-26-000005"),
    ],
)


def _current_doc(*, restates: float | None) -> dict:
    """The successor's first 10-Q: Q3 revenue and its own share count; ``restates`` = the 2025-12-31 comparative
    it reports (``None``: none, the basis is unproven)."""
    shares = [_sh("2026-09-30", 1_010.0, "2026-11-01", "0001990021-26-000007")]
    if restates is not None:
        shares.append(_sh("2025-12-31", restates, "2026-11-01", "0001990021-26-000007"))
    return _doc(
        CURRENT,
        [_rev("2026-07-01", "2026-09-30", 50.0, "2026-11-01", "0001990021-26-000007")],
        shares,
    )


def _cache(tmp_path: Path, docs: dict[str, dict | None]) -> EdgarClient:
    fc = tmp_path / "companyfacts"
    fc.mkdir(parents=True, exist_ok=True)
    for cik, doc in docs.items():
        if doc is not None:
            (fc / f"CIK{int(cik):010d}.json").write_text(json.dumps(doc), encoding="utf-8")
    return EdgarClient(cache_dir=tmp_path, allow_live=False)


def _sec(db, ticker: str = "SUCX", cik: str = CURRENT) -> Security:
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) VALUES (%s, %s, %s, %s, %s)",
            (sid, T, ticker, cik, "2026-01-01"),
        )
    db.commit()
    return Security(id=sid, tenant_id=T, ticker=ticker, cik=cik)


def _link(db, sid: UUID, pred: str = PRED, current: str = CURRENT):
    link = predecessor_link_repo.link(
        db, sid, predecessor_cik=pred, expected_successor=current, basis="test: steward confirmed"
    )
    db.commit()
    return link


def _rows(db, sid: UUID, metric: str) -> list[tuple[date, date, str]]:
    with db.cursor() as cur:
        cur.execute(
            "SELECT period_end, valid_from, accession FROM fact_fundamentals "
            "WHERE security_id = %s AND metric_key = %s ORDER BY period_end, valid_from",
            (sid, metric),
        )
        return [(r["period_end"], r["valid_from"], r["accession"]) for r in cur.fetchall()]


def _count(db, sid: UUID) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_fundamentals WHERE security_id = %s", (sid,))
        return cur.fetchone()["n"]


def _ingest(db, sec: Security, client: EdgarClient):
    res = ingest_fundamentals_for_security(db, sec, client=client, tenant_id=T)
    db.commit()
    return res


def test_without_a_link_the_successor_reads_only_its_own_cik(db, tmp_path):
    sec = _sec(db)
    client = _cache(tmp_path, {CURRENT: _current_doc(restates=None), PRED: PRED_DOC})
    res = _ingest(db, sec, client)
    assert _rows(db, sec.id, REVENUE_METRIC) == [
        (date(2026, 9, 30), date(2026, 11, 1), "0001990021-26-000007")
    ]
    assert res.held_out == ()


def test_a_link_joins_predecessor_revenue_at_its_own_filings_and_holds_unproven_shares_out(
    db, tmp_path
):
    sec = _sec(db)
    _link(db, sec.id)
    client = _cache(tmp_path, {CURRENT: _current_doc(restates=None), PRED: PRED_DOC})

    res = _ingest(db, sec, client)
    assert _rows(db, sec.id, REVENUE_METRIC) == [
        (date(2026, 3, 31), date(2026, 5, 1), "0001990022-26-000002"),
        (date(2026, 6, 30), date(2026, 8, 3), "0001990022-26-000005"),
        (date(2026, 9, 30), date(2026, 11, 1), "0001990021-26-000007"),
    ]
    # no filing of the successor restates a predecessor count: its counts stay out, and the result says so
    assert _rows(db, sec.id, SHARES_OUT_METRIC) == [
        (date(2026, 9, 30), date(2026, 11, 1), "0001990021-26-000007")
    ]
    assert [(b.predecessor_cik, b.status) for b in res.held_out] == [(PRED, UNPROVEN)]

    n = _count(db, sec.id)
    again = _ingest(db, sec, client)
    assert _count(db, sec.id) == n and again.appended == 0  # COUNT the table: nothing twice


def test_a_proven_basis_joins_the_predecessor_share_counts(db, tmp_path):
    sec = _sec(db)
    _link(db, sec.id)
    client = _cache(tmp_path, {CURRENT: _current_doc(restates=1_000.0), PRED: PRED_DOC})
    res = _ingest(db, sec, client)
    assert res.held_out == ()
    assert _rows(db, sec.id, SHARES_OUT_METRIC) == [
        (date(2025, 12, 31), date(2026, 2, 20), "0001990022-26-000001"),
        (date(2025, 12, 31), date(2026, 11, 1), "0001990021-26-000007"),
        (date(2026, 6, 30), date(2026, 8, 3), "0001990022-26-000005"),
        (date(2026, 9, 30), date(2026, 11, 1), "0001990021-26-000007"),
    ]


def test_a_differing_basis_keeps_the_predecessor_counts_out(db, tmp_path):
    sec = _sec(db)
    _link(db, sec.id)
    client = _cache(tmp_path, {CURRENT: _current_doc(restates=500.0), PRED: PRED_DOC})
    res = _ingest(db, sec, client)
    assert [b.status for b in res.held_out] == ["differs"]
    assert [r[2] for r in _rows(db, sec.id, SHARES_OUT_METRIC)] == [
        "0001990021-26-000007",
        "0001990021-26-000007",
    ]


def test_an_undone_link_stops_new_predecessor_rows_and_keeps_the_stored_ones(db, tmp_path):
    sec = _sec(db)
    link = _link(db, sec.id)
    client = _cache(tmp_path, {CURRENT: _current_doc(restates=None), PRED: PRED_DOC})
    _ingest(db, sec, client)
    stored = _count(db, sec.id)

    predecessor_link_repo.undo(db, link.id, basis="test: wrong predecessor")
    db.commit()
    # the predecessor files one more quarter after the undo: it is not read
    later = json.loads(json.dumps(PRED_DOC))
    later["facts"]["us-gaap"]["Revenues"]["units"]["USD"].append(
        _rev("2026-07-01", "2026-09-30", 47.0, "2026-11-02", "0001990022-26-000009")
    )
    client = _cache(tmp_path, {PRED: later})
    res = _ingest(db, sec, client)
    assert res.appended == 0 and res.held_out == ()
    assert _count(db, sec.id) == stored  # append-only: the stored rows stay


def test_a_predecessor_with_no_companyfacts_adds_nothing_and_fails_nothing(db, tmp_path):
    sec = _sec(db)
    _link(db, sec.id)
    client = _cache(tmp_path, {CURRENT: _current_doc(restates=None)})
    (tmp_path / "companyfacts" / f"CIK{int(PRED):010d}.json.404").write_text("", encoding="utf-8")

    class _Absent:
        cache_dir = tmp_path

        def get_json(self, url, key, **_):
            if str(int(PRED)) in key or PRED in key:
                err = RuntimeError("404")
                err.response = type("R", (), {"status_code": 404})()  # type: ignore[attr-defined]
                raise err
            return client.get_json(url, key)

    res = ingest_fundamentals_for_security(db, sec, client=_Absent(), tenant_id=T)  # type: ignore[arg-type]
    db.commit()
    assert res.held_out == ()
    assert [r[2] for r in _rows(db, sec.id, REVENUE_METRIC)] == ["0001990021-26-000007"]


def test_any_other_predecessor_failure_fails_the_name(db, tmp_path):
    sec = _sec(db)
    _link(db, sec.id)
    client = _cache(
        tmp_path, {CURRENT: _current_doc(restates=None)}
    )  # the predecessor is not cached
    with pytest.raises(
        Exception
    ):  # noqa: B017 — the cache-only client's own miss, whatever its class
        ingest_fundamentals_for_security(db, sec, client=client, tenant_id=T)
    db.rollback()
    assert _count(db, sec.id) == 0


def test_the_nightly_pulls_a_predecessor_once_per_pass_and_reports_held_out_names(db, tmp_path):
    a = _sec(db, "SUCA")
    b = _sec(db, "SUCB")  # a second class of the same successor: one CIK, one predecessor
    _link(db, a.id)
    _link(db, b.id)
    client = _cache(tmp_path, {CURRENT: _current_doc(restates=None), PRED: PRED_DOC})
    reads: list[str] = []

    class _Recording(EdgarClient):
        def get_json(self, url, key, **kw):
            reads.append(key)
            return super().get_json(url, key, **kw)

    rec = _Recording(cache_dir=client.cache_dir, allow_live=False)
    memo = PassMemo()
    out = ingest_fundamentals_for_securities(db, [a, b], client=rec, tenant_id=T, memo=memo)
    assert [r.error for r in out] == [None, None]
    assert [len(r.held_out) for r in out] == [1, 1]
    # the second security read both documents from the copy this pass already holds, not through the live client
    assert reads == [
        f"companyfacts/CIK{int(CURRENT):010d}.json",
        f"companyfacts/CIK{int(PRED):010d}.json",
    ]
    assert int(PRED) in memo.companies and memo.companies[int(PRED)] is None


# --- the hand re-ingest reads what the nightly reads ---------------------------------------------------------------


def test_the_reingest_cli_plans_nothing_over_what_the_nightly_stored_for_a_linked_name(
    db, tmp_path
):
    """``pipeline.reingest_fundamentals`` parses the SAME merged document (``lineage_document``): over a linked
    name the nightly just stored, it plans zero versions (a plan from the current CIK alone could flip the revenue
    label the merge chose, or re-plan what the merge already holds). A predecessor not cached makes the company
    unloadable there, never a partial plan."""
    from pipeline import reingest_fundamentals as RF
    from tests.pipeline.test_reingest_fundamentals import _thesis

    sec = _sec(db)
    _link(db, sec.id)
    _thesis(db, [(sec.ticker, sec.id)])
    client = _cache(tmp_path, {CURRENT: _current_doc(restates=1_000.0), PRED: PRED_DOC})
    _ingest(db, sec, client)

    dry = RF.reingest_fundamentals(db, apply=False, client=client)
    (plan,) = [c for c in dry.companies if c.security_id == sec.id]
    assert plan.error is None and plan.planned == []

    (tmp_path / "companyfacts" / f"CIK{int(PRED):010d}.json").unlink()
    dry = RF.reingest_fundamentals(db, apply=False, client=client)
    (plan,) = [c for c in dry.companies if c.security_id == sec.id]
    assert plan.planned == [] and plan.error and f"predecessor CIK {PRED}" in plan.error
