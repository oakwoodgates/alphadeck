"""The deterministic tiering guard for model-proposed terms (no DB, no network).

The load-bearing property: SIGNAL is reserved for the operator's own terms, so a model proposal is NEVER SIGNAL —
the guard only DROPS junk (generic/regulatory terms + short collision abbreviations) or demotes it to BROAD (it
corroborates but never places a company alone).
"""

from __future__ import annotations

import pytest

from domain.enums import TermTier
from workbench.term_set import assign_tier


@pytest.mark.parametrize(
    "term, expected",
    [
        # BROAD — every surviving keyword-gen proposal (specific compounds, mechanisms, phrases). NONE is
        # SIGNAL: that tier is the operator's seeds alone. They contribute only via the ≥2-distinct net.
        ("psilocybin", TermTier.BROAD),
        ("ibogaine", TermTier.BROAD),
        ("esketamine", TermTier.BROAD),
        (
            "neuroplastogen",
            TermTier.BROAD,
        ),  # the broad psychedelic PHRASE that swung PLACED — now BROAD
        (
            "5-MeO-DMT",
            TermTier.BROAD,
        ),  # hyphenated specific -> NOT the short-abbrev rule, so it survives
        ("5-HT2A", TermTier.BROAD),
        ("psychedelic", TermTier.BROAD),
        ("psychedelic medicine", TermTier.BROAD),
        ("depression", TermTier.BROAD),
        (
            "substance use disorder",
            TermTier.BROAD,
        ),  # the term that placed Con Edison — BROAD, never alone
        (
            "post-traumatic stress disorder",
            TermTier.BROAD,
        ),  # the full indication phrase survives (the bare "PTSD" abbrev drops, below)
        ("ketamine", TermTier.BROAD),
        ("psychedelic therapy", TermTier.BROAD),
        ("ketamine-assisted therapy", TermTier.BROAD),
        # DROP — short collision abbreviations (any case): pure noise, and two would ≥2-combine into a junk
        # placement (Goodyear/Northrop hitting LSD+MDMA). The operator seeds the real compounds as SIGNAL; a
        # bare disease abbrev (PTSD/OCD) drops too — collision-prone — while its full phrase stays BROAD.
        ("MDMA", None),
        ("DMT", None),
        ("LSD", None),
        ("dmt", None),  # lowercase too
        ("PTSD", None),  # 4-char abbrev -> collision-prone -> DROP (full phrase above stays BROAD)
        ("OCD", None),
        # DROP — pure generic / regulatory / process terms
        ("clinical trial", None),
        ("FDA approval", None),
        ("drug development", None),
        ("therapeutic", None),
        ("mental health treatment", None),
        ("therapeutic compound", None),
    ],
)
def test_assign_tier(term, expected):
    assert assign_tier(term) == expected


def test_assign_tier_never_returns_signal():
    """The Option-3 invariant, pinned: no keyword-gen term — however specific — is ever SIGNAL. SIGNAL is the
    operator's own terms alone, which bypass this guard."""
    for term in ("psilocybin", "5-MeO-DMT", "neuroplastogen", "psychedelic", "ketamine", "MDMA"):
        assert assign_tier(term) is not TermTier.SIGNAL


def test_assign_tier_normalizes_case_and_whitespace():
    assert assign_tier("  Clinical Trial  ") is None  # DROP match is case/space-insensitive
    assert assign_tier("Psilocybin") is TermTier.BROAD  # a survivor is BROAD, never SIGNAL
    assert assign_tier("   ") is None  # blank -> drop
