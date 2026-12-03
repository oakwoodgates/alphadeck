"""S31 PR 2 — platform-value extraction over a successor issuer's CIK lineage.

Pinned:
- the filer rule (``ingest.edgar.extract.lineage_filer``) on the RECORDED XOM pair
  (``tests/fixtures/edgar/successor_xom_2026_12.json``): the successor lists its own 10-Q, so the extractor reads
  the current CIK and the predecessor changes nothing; on direct-input placeholders (00019900xx): a successor with
  no periodic filing yet reads its newest predecessor's, a lineage of one fetches nothing;
- ``from_predecessor``: every value read from a predecessor's filing is FLAG with ``predecessor-filing`` (never
  AUTO, and never the annual auto rule), with the reason in its note; the current CIK's result is untouched;
- ``extract_one`` on a linked company: the attempt's inputs key covers the whole lineage, so the gate (which reads
  the stored filing index, holding the predecessor's filings since PR 1) does not find the company due again the
  next night; a predecessor-only company's values reach the steward's queue as a candidate, never a fact. Tables
  are COUNTED.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from domain.config import DEFAULT_EXTRACTOR_CONFIG
from domain.extraction import ExtractedFact, ExtractionResult, Tier
from domain.market_time import market_today
from domain.platform_values import annual_shares_auto_eligible
from ingest.edgar.extract import PREDECESSOR_FILING, from_predecessor, lineage_filer
from platform_values import extraction as ex
from repositories import predecessor_link_repo
from tests.platform_values.test_extraction_run import (
    NO_CACHE,
    FakeClient,
    FakeExtractor,
    _attempts,
    _card,
    _cash,
    _company,
    _counts,
    _filing,
    _item,
    _now,
    _old,
    _shares,
    _subs,
)
from tests.workspaces import new_workspace

_XOM = json.loads(
    (
        Path(__file__).resolve().parents[1] / "fixtures" / "edgar" / "successor_xom_2026_12.json"
    ).read_text(encoding="utf-8")
)

CURRENT = "0001990031"
PRED = "0001990032"


@pytest.fixture
def fake_extract(monkeypatch):
    def install(results: dict[int, ExtractionResult]) -> FakeExtractor:
        fake = FakeExtractor(results)
        monkeypatch.setattr(ex, "extract_with_annual_fallback", fake)
        return fake

    return install


class _Subs:
    """A client serving submissions by CIK and recording every read."""

    def __init__(self, subs: dict[int, dict]) -> None:
        self.subs = subs
        self.reads: list[int] = []

    def get_json(self, url: str, cache_key: str, **_: Any) -> dict:
        cik = int(cache_key.split("CIK")[1].split(".")[0])
        self.reads.append(cik)
        return self.subs.get(cik, {"filings": {"recent": {}}})


# --- the filer rule ------------------------------------------------------------------------------------------------


def test_the_recorded_xom_successor_lists_its_own_10q_so_the_current_cik_is_read():
    succ, pred = _XOM["successor_cik"], _XOM["predecessor_cik"]
    client = _Subs(
        {int(succ): _XOM["successor_submissions"], int(pred): _XOM["predecessor_submissions"]}
    )
    assert lineage_filer(client, (succ, pred)) == int(succ)
    assert client.reads == [int(succ)]  # the predecessor's index is not even read


def test_a_lineage_of_one_reads_nothing():
    client = _Subs({})
    assert lineage_filer(client, (CURRENT,)) == int(CURRENT)
    assert client.reads == []


def test_a_successor_with_no_periodic_filing_reads_its_newest_predecessor():
    old = _now() - timedelta(days=200)
    newer = _now() - timedelta(days=40)
    client = _Subs(
        {
            int(CURRENT): _subs([("8-K12B", "0001990031-26-000001", _now() - timedelta(days=30))]),
            int(PRED): _subs(
                [("10-K", "0001990032-26-000001", old), ("10-Q", "0001990032-26-000004", newer)]
            ),
            int("0001990033"): _subs([("10-Q", "0001990033-25-000009", old)]),
        }
    )
    assert lineage_filer(client, (CURRENT, PRED, "0001990033")) == int(PRED)
    # no CIK of the lineage lists one: the current CIK (the extractor's own empty reasons apply)
    bare = _Subs({int(CURRENT): _subs([("8-K", "0001990031-26-000002", newer)])})
    assert lineage_filer(bare, (CURRENT, PRED)) == int(CURRENT)


# --- the predecessor's values are offered, never applied -----------------------------------------------------------


def test_from_predecessor_flags_every_value_and_leaves_the_current_result_alone():
    auto = _shares("https://www.sec.gov/Archives/edgar/data/1990032/x/d.htm")
    cash = _cash("https://www.sec.gov/Archives/edgar/data/1990032/x/d.htm")
    result = ExtractionResult(facts=[auto, cash])
    assert from_predecessor(result, int(CURRENT), int(CURRENT)) is result

    out = from_predecessor(result, int(PRED), int(CURRENT))
    assert [f.tier for f in out.facts] == [Tier.FLAG, Tier.FLAG]
    assert all(PREDECESSOR_FILING in f.flags for f in out.facts)
    assert all(f"CIK {int(PRED)}" in f.note and "exchange ratio" in f.note for f in out.facts)
    assert [f.value for f in out.facts] == [auto.value, None]  # the number is offered as read
    assert [f.tier for f in result.facts] == [Tier.AUTO, Tier.AUTO]  # the input is not mutated


def test_a_predecessor_annual_cover_never_meets_the_annual_auto_rule():
    today = market_today()
    cover = ExtractedFact(
        fact_type="shares_outstanding",
        tier=Tier.FLAG,
        source="annual-cover",
        source_ref="https://www.sec.gov/Archives/edgar/data/1990032/x/f20f.htm",
        event_date=today - timedelta(days=30),
        value=10_000_000.0,
        flags=["annual-cover", "statements-agree"],
    )
    cap = DEFAULT_EXTRACTOR_CONFIG.annual_shares_auto_max_age_days
    assert annual_shares_auto_eligible(cover, today, cap)  # the control: eligible from its own CIK
    (flagged,) = from_predecessor(ExtractionResult(facts=[cover]), int(PRED), int(CURRENT)).facts
    assert not annual_shares_auto_eligible(flagged, today, cap)


# --- extract_one over the lineage ----------------------------------------------------------------------------------


def _linked_company(db, *, own_10q: bool):
    w = new_workspace(db, "W")
    sid = _company(db, "SUCC", CURRENT)
    _card(db, w, [(sid, "Reactors")])
    pred_k, pred_q, own_q = (
        "0001990032-26-000001",
        "0001990032-26-000004",
        "0001990031-26-000007",
    )
    # the stored filing index holds the predecessor's filings too (PR 1's filing-index leg walks the lineage)
    _filing(db, sid, "10-K", pred_k, _old() - timedelta(days=90))
    _filing(db, sid, "10-Q", pred_q, _old() - timedelta(days=30))
    current = [("8-K12B", "0001990031-26-000001", _old() - timedelta(days=20))]
    if own_10q:
        _filing(db, sid, "10-Q", own_q, _old())
        current.append(("10-Q", own_q, _old()))
    db.commit()
    predecessor_link_repo.link(
        db, sid, predecessor_cik=PRED, expected_successor=CURRENT, basis="test: steward confirmed"
    )
    db.commit()
    client = FakeClient(
        NO_CACHE,
        {
            int(CURRENT): _subs(current),
            int(PRED): _subs(
                [
                    ("10-K", pred_k, _old() - timedelta(days=90)),
                    ("10-Q", pred_q, _old() - timedelta(days=30)),
                ]
            ),
        },
    )
    return sid, client


def test_the_attempt_keys_the_whole_lineage_so_a_linked_company_is_not_due_again(db, fake_extract):
    sid, client = _linked_company(db, own_10q=True)
    ref = "https://www.sec.gov/Archives/edgar/data/1990031/000199003126000007/d.htm"
    fake = fake_extract({int(CURRENT): ExtractionResult(facts=[_shares(ref)])})
    item = _item(db, sid)
    assert item.reason == "never"

    res = ex.extract_one(db, item, client=client, wait_s=0, run_kind="backfill")
    assert res.status == "done"
    assert fake.calls == [int(CURRENT)]  # the company's own 10-Q: the current CIK is read
    (attempt,) = _attempts(db, sid)
    # the key names the predecessor's 10-K (the successor has none): the gate's stored index agrees
    assert attempt["inputs_key"] == (
        f"{int(CURRENT)}|10-Q:0001990031-26-000007|10-K:0001990032-26-000001|20-F:|40-F:"
    )
    assert [i.security_id for i in ex.work_list(db, include_never=True).items] == []


def test_a_successor_with_no_periodic_filing_offers_its_predecessors_values_to_the_steward(
    db, fake_extract
):
    sid, client = _linked_company(db, own_10q=False)
    ref = "https://www.sec.gov/Archives/edgar/data/1990032/000199003226000004/d.htm"
    fake = fake_extract({int(PRED): ExtractionResult(facts=[_shares(ref), _cash(ref)])})
    before = _counts(db, sid)
    res = ex.extract_one(db, _item(db, sid), client=client, wait_s=0, run_kind="backfill")
    after = _counts(db, sid)
    assert res.status == "done", [(a["status"], a["error"]) for a in _attempts(db, sid)]
    assert fake.calls == [int(PRED)]
    # never a fact: two candidates for the steward, one attempt
    assert after["fact_shares_outstanding"] == before["fact_shares_outstanding"]
    assert after["fact_cash_burn"] == before["fact_cash_burn"]
    assert after["extraction_candidate"] == before["extraction_candidate"] + 2
    assert after["platform_extraction_attempt"] == before["platform_extraction_attempt"] + 1
    db.rollback()
    with db.cursor() as cur:
        cur.execute(
            "SELECT outcome, flags FROM extraction_candidate WHERE security_id = %s", (sid,)
        )
        rows = cur.fetchall()
    db.rollback()
    assert {r["outcome"] for r in rows} == {"flag"}
    assert all(PREDECESSOR_FILING in r["flags"] for r in rows)
