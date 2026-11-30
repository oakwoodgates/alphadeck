"""``domain.splits.adr_termination_reason`` (steward platform plan W4, S4): a Massive.com row set aside as an ADR
termination only on the full conjunction, because a wrong set-aside could hide a real split.

AZN: Massive.com lists a "1-for-2 reverse split" on 2026-02-02, the day AZN's ADR program ended (its 20-F of
2026-02-24: "... the American Depositary Receipt (ADR) programme was terminated on February 2, 2026"; its 6-K of
2026-01-20: the ADSs represent the ordinary shares "on a two-for-one basis"), and the stored tape steps x1.02. The tape
values below are that shape (a continuous tape); every negative changes one condition."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

from domain.splits import (
    ADR_TERMINATION_ASIDE,
    AdrTerminationEvidence,
    PolygonEvidence,
    SecEvidence,
    TapeEvidence,
    adr_termination_reason,
)

FIRST = date(2026, 2, 2)
POLY = PolygonEvidence(
    id="azn-2026-02-02",
    ticker="AZN",
    execution_date=FIRST,
    split_from=Decimal(2),
    split_to=Decimal(1),
    adjustment_type="reverse_split",
)
ENDED = AdrTerminationEvidence(
    accession="0001104659-26-019130",
    form="20-F",
    filed=date(2026, 2, 24),
    effective_date=FIRST,
    passage=(
        "The delisting became effective on January 30, 2026, and the American Depositary Receipt (ADR) programme "
        "was terminated on February 2, 2026."
    ),
)
PAIR = frozenset({1, 2})


def tape(step: float, served_before: bool = True) -> TapeEvidence:
    return TapeEvidence(
        session=FIRST,
        prior=date(2026, 1, 30),
        prior_close=100.0,
        close=100.0 * step,
        prior_volume=1_000_000.0,
        volume=1_100_000.0,
        prior_served_before=served_before,
    )


def reason(**over):
    args = dict(
        polygon=POLY,
        sec=[],
        terminations=[ENDED],
        stated_ratios=[],
        stated_pairs=[PAIR],
        first_served=tape(1.02),
        stored=tape(1.02),
    )
    args.update(over)
    return adr_termination_reason(
        args["polygon"],
        args["sec"],
        args["terminations"],
        args["stated_ratios"],
        args["stated_pairs"],
        first_served=args["first_served"],
        stored=args["stored"],
    )


def test_azn_is_set_aside_with_its_sentence_ratio_and_both_steps():
    why = reason()
    assert why is not None and why.startswith(ADR_TERMINATION_ASIDE)
    assert "programme was terminated on February 2, 2026" in why
    assert "on a 2-for-1 basis" in why and "1-for-2 reverse split" in why
    assert "as stored x1.02" in why and "as first served x1.02" in why
    assert "Restore returns it to review" in why


def test_an_exact_stated_ratio_converts_too():
    assert reason(stated_pairs=[], stated_ratios=[Fraction(1, 2)]) is not None


@pytest.mark.parametrize(
    "over",
    [
        {"terminations": []},  # no termination sentence located
        {
            "terminations": [replace(ENDED, effective_date=date(2026, 1, 20))]
        },  # its date too far from the row
        {"stated_pairs": []},  # no ADS ratio stated at all
        {"stated_pairs": [frozenset({1, 3})]},  # a ratio that is not Massive.com's factor
        {
            "stated_pairs": [],
            "stated_ratios": [Fraction(2)],
        },  # 2 shares per ADS converts the other way
        {"first_served": tape(2.0)},  # the tape stepped as served: a real step
        {"stored": tape(2.0)},  # the stored tape steps: applying the split is right
        {"stored": tape(1.3)},  # neither a step nor flat: no set-aside on doubt
        {"first_served": None},  # no bar to read
        {"stored": replace(tape(1.02), session=date(2026, 2, 3))},  # a bar on another day
        {
            "polygon": replace(POLY, split_from=Decimal(3), split_to=Decimal(2))
        },  # x1.5: the tape cannot tell
    ],
)
def test_any_missing_condition_keeps_it_in_review(over):
    assert reason(**over) is None


def test_a_filing_that_states_or_relates_to_the_split_keeps_it_in_review():
    states = SecEvidence(
        accession="0001654954-26-000824",
        form="6-K",
        filed=FIRST,
        url="https://www.sec.gov/x",
        ratio_from=Decimal(2),
        ratio_to=Decimal(1),
        effective_date=FIRST,
        date_kind="trading",
        about_a_split=True,
    )
    assert reason(sec=[states]) is None
    abstained = SecEvidence(
        accession="0001654954-26-000795",
        form="6-K",
        filed=FIRST,
        url="https://www.sec.gov/y",
        about_a_split=True,
        abstain_reason="no ratio read",
    )
    assert reason(sec=[abstained]) is None
