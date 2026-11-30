"""The age limit on a share count (``ingest.edgar.share_age``, steward W3: S20).

ATEYY's newest SEC count is its 20-F cover as of 2015-03-31 (174,546,476; 0001193125-15-234186), read here from the
real cover and companyfacts (``tests/fixtures/sec_extractor/steward_w3/covers/``). Time is the ``today`` parameter.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from domain.config import DEFAULT_EXTRACTOR_CONFIG
from domain.extraction import ExtractedFact, Tier
from ingest.edgar.annual_shares import extract_annual_shares
from ingest.edgar.share_age import NO_CURRENT_SEC_COUNT, apply_age_limit, past_age_limit

_FX = (
    Path(__file__).resolve().parent.parent / "fixtures" / "sec_extractor" / "steward_w3" / "covers"
)
_TODAY = date(2026, 11, 30)


def _ateyy(today: date) -> ExtractedFact:
    cf = json.loads((_FX / "cf-ATEYY.json").read_text(encoding="utf-8"))
    text = (_FX / "ATEYY-20f-cover.txt").read_text(encoding="utf-8")
    [fact] = extract_annual_shares(
        cf,
        text,
        annual_ref="https://www.sec.gov/Archives/edgar/data/1158838/000119312515234186/d838580d20f.htm",
        annual_form="20-F",
        report_date=date(2015, 3, 31),
        today=today,
    )
    return fact


def test_the_limit_is_eighteen_months():
    assert DEFAULT_EXTRACTOR_CONFIG.shares_max_age_days == 548


def test_past_the_limit_is_strictly_older():
    asof, limit = date(2025, 5, 31), 548
    assert not past_age_limit(asof, asof + timedelta(days=limit), limit)
    assert past_age_limit(asof, asof + timedelta(days=limit + 1), limit)


def test_ateyy_eleven_year_old_count_is_not_offered():
    """Before: ATEYY's candidate offered 174,546,476 as of 2015-03-31 in 2026. After: no value, FLAG,
    ``no-current-sec-count``; the old count, its date and its age stay in the note, and the located passage stays.
    """
    before = _ateyy(_TODAY)
    assert before.value == 174_546_476 and before.event_date == date(2015, 3, 31)
    after = apply_age_limit(before, _TODAY)
    assert after.value is None
    assert after.tier is Tier.FLAG
    assert after.flags == [*before.flags, NO_CURRENT_SEC_COUNT]
    assert after.event_date == before.event_date
    assert after.located_passages == before.located_passages
    assert after.note.startswith(
        "No current SEC count: the newest count read is 174,546,476 as of 2015-03-31, 4262 days old, past the "
        "548-day limit (about 18 months), so it is not offered."
    )
    assert before.note in after.note


def test_a_count_within_the_limit_is_unchanged():
    """The same filing read in mid-2016, about 15 months after its date: offered as before."""
    today = date(2016, 6, 30)
    fact = _ateyy(today)
    assert apply_age_limit(fact, today) == fact


def test_applying_twice_adds_nothing():
    once = apply_age_limit(_ateyy(_TODAY), _TODAY)
    assert apply_age_limit(once, _TODAY) == once
