"""A quarter derived across the two operating-cash tags (W6, steward platform plan 2026-11-30): the guards of
``extract._across_tags_prior``. Real companyfacts only (``fixtures/sec_extractor/burn_flags/<TICKER>-cf.json``); the
subtraction is offered flagged (``ytd-derived-across-tags``, never AUTO) only when the plain total and the
continuing-operations tag are proven to measure the same thing; any doubt keeps ``ytd-raw``.

Population on 2026-11-30 (the 19 companies whose burn candidate was ``ytd-raw``): of them only KULR, NNDM, ORBT and WMS
(and SECZ/AMSC, whose current tag is the plain one) carry both tags. ORBT alone passes, on a 2014 quarter.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from domain.config import ExtractorConfig
from domain.extraction import Tier
from ingest.edgar import extract as ex
from tests.ingest.test_extract_burn_flags import FILINGS, TODAY, _pure, _raw

_FX = Path(__file__).resolve().parent.parent / "fixtures" / "sec_extractor" / "burn_flags"
_CFG = ExtractorConfig()


def _facts(ticker: str) -> dict:
    return json.loads((_FX / f"{ticker}-cf.json").read_text(encoding="utf-8"))["facts"]


def test_orbt_passes_every_guard_on_a_2014_quarter():
    """ORBT's 2014 second-quarter 10-Q moved to the continuing tag (483,000 for 2014-01-01 to 06-30); its first-quarter
    10-Q has the plain total for the same start (-855,000). No discontinued concept exists and the two tags agree on
    2013's first half (1,459,000 under both): the quarter is 483,000 - (-855,000)."""
    q = ex._quarter(_facts("ORBT"), _CFG)
    assert q is not None and q.basis == ex.YTD_DERIVED_ACROSS_TAGS
    assert q.value == 1_338_000
    assert (q.start, q.end, q.ytd_start) == ("2014-03-31", "2014-06-30", "2014-01-01")
    assert (q.concept, q.prior_concept, q.prior_value) == (ex._OCF_CONTINUING, ex._OCF, -855_000)
    assert q.prior_accn == "0001140361-14-021433"


def test_kulr_stays_ytd_raw_because_the_tags_disagree_on_a_shared_period():
    """KULR's 2025 nine months: -31,039,539 plain (as first filed) against -22,577,445 continuing (recast for the
    Auto-Vibe discontinued operations): the plain H1 2026 total (-17,690,781) includes cash the continuing nine months
    exclude."""
    q = ex._quarter(_facts("KULR"), _CFG)
    assert q is not None and q.basis == "ytd-raw" and q.value == -32_278_672


def test_nndm_stays_ytd_raw_with_discontinued_cash_flow_tagged():
    q = ex._quarter(_facts("NNDM"), _CFG)
    assert q is not None and q.basis == "ytd-raw" and q.value == -30_953_000


def test_wms_stays_ytd_raw_because_discontinued_concepts_are_tagged():
    q = ex._quarter(_facts("WMS"), _CFG)
    assert q is not None and q.basis == "ytd-raw" and q.value == 458_247_000


def test_wms_without_its_discontinued_concepts_would_pass_so_that_guard_is_the_blocker():
    """Guard isolation, NOT an outcome: the real rows with the discontinued-named concepts removed. The two tags agree on
    WMS's 2025-04-01 to 2025-09-30 (509,843,000 under both), so only the discontinued guard refuses the real file.
    """
    facts = _facts("WMS")
    us = {
        n: v
        for n, v in facts["us-gaap"].items()
        if "discontinuedoperations" not in n.lower() and "disposalgroup" not in n.lower()
    }
    q = ex._quarter({"us-gaap": us}, _CFG)
    assert q is not None and q.basis == ex.YTD_DERIVED_ACROSS_TAGS
    assert q.value == 458_247_000 - 260_395_000


def test_a_plain_current_tag_is_never_derived_across_tags():
    """Direction (d): the plain total is the statement's total; AMSC (plain current, continuing rows from 2016-18) and
    its 2026-01-01 mis-tagged six months stay ``ytd-raw`` exactly as before."""
    q = ex._quarter(_facts("AMSC"), _CFG)
    assert q is not None and q.concept == ex._OCF and q.basis == "ytd-raw"


def test_the_note_and_flag_of_the_offer_wiring_only(monkeypatch):
    """The caller's branch, with the guard bypassed (KULR is NOT a pass: ``test_kulr_stays_ytd_raw...``): the offer is
    a FLAG, never AUTO, and the note names both tags, the prior's accession and the check to make.
    """
    plain = next(
        r
        for r in ex._rows(_facts("KULR"), "us-gaap", ex._OCF, "USD")
        if r.get("start") == "2026-01-01" and r["end"] == "2026-06-30"
    )
    monkeypatch.setattr(ex, "_across_tags_prior", lambda facts, concept, row: plain)
    c = _pure("KULR", tenq_raw=_raw("KULR"), tenq_filed=date.fromisoformat(FILINGS["KULR"][3]))
    assert c.flags == [ex.YTD_DERIVED_ACROSS_TAGS]
    assert c.tier is Tier.FLAG
    assert c.quarterly_burn_usd == -(-32_278_672 - -17_690_781)
    assert "0001104659-26-095924" in c.note and ex._OCF in c.note
    assert "FLAGS: ytd-derived-across-tags" in c.note
    assert TODAY["KULR"][3] == [
        "ytd-raw"
    ]  # the real, unbypassed result is pinned in test_extract_burn_flags
