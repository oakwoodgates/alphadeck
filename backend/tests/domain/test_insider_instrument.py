"""The non-common-security title rule (``domain.insider_instrument.is_non_common_title``), as a contract on the
string it reads. Each title is a shape the SEC title field carries; the real titles of the committed fixtures are
read from the filings themselves, so they cannot drift from what was filed."""

from __future__ import annotations

from pathlib import Path

import pytest

from domain.insider_instrument import head_of, is_non_common_title, other_security_label
from ingest.edgar.form4 import parse_form4

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "edgar"

SCREENED = [
    "Series A Preferred Stock",
    "Series A Preferred Stock convertible into Common Stock",
    "8.00% Series B Cumulative Perpetual Preferred Stock",
    "Pfd Series C",
    "Preference Shares",
    "5.00% Convertible Senior Notes due 2028",
    "Senior Notes",
    "Convertible Debentures",
    "Bonds",
    "Warrants",
    "Warrants to purchase Common Stock",
    "Rights",
    "Contingent Value Rights",
    "Units, each consisting of one share of Class A common stock and one-half of one redeemable warrant",
    "Depositary Shares, each representing a 1/1000th interest in a share of Series A Preferred Stock",
    "Depositary Shares (each representing 1/40th of a share of 6.5% Series A Preferred Stock)",
]

KEPT = [
    None,
    "",
    "Common Stock",
    "Common Shares",
    "Class A Common Stock",
    "Class B Common Stock",
    "Comman Stock",  # a typo: positively names nothing non-common
    "ResMed Common Stock",  # an issuer-name prefix
    "Shares of Beneficial Interest",
    "Common Units",
    "Units representing limited partner interests",
    "Units",  # a partnership's bare "Units": ambiguous, kept
    "Ordinary Shares",
    "American Depositary Shares, each representing two Ordinary Shares",
    "Common Stock and associated Preferred Stock Purchase Rights",
    "Common Stock (and associated Preferred Share Purchase Rights)",
    "Common Stock (see Note 1)",
    "Common Stock Warrants",  # names common AND warrants: ambiguous, kept
    "Restricted Stock Units",
    "Series A Common Stock",
]


@pytest.mark.parametrize("title", SCREENED)
def test_a_title_that_names_a_non_common_instrument_is_screened(title):
    assert is_non_common_title(title) is True


@pytest.mark.parametrize("title", KEPT)
def test_a_common_or_ambiguous_title_is_kept(title):
    assert is_non_common_title(title) is False


@pytest.mark.parametrize(
    ("name", "screened"),
    [
        ("form4_preferred_placement_0000912282-26-000910.xml", True),
        ("form4_par_preferred_0000897069-26-001838.xml", True),
        ("form4_common_cluster_0000912282-26-000833.xml", False),
    ],
)
def test_the_real_filed_titles(name, screened):
    titles = {r["security_title"] for r in parse_form4((FIX / name).read_text(encoding="utf-8"))}
    assert titles and all(is_non_common_title(t) is screened for t in titles)


def test_the_head_is_cut_at_the_first_connective_and_drops_parentheses():
    assert (
        head_of("Series A Preferred Stock convertible into Common Stock")
        == "series a preferred stock"
    )
    assert (
        head_of("Common Stock (and associated Preferred Share Purchase Rights)") == "common stock"
    )
    assert head_of("Warrants to purchase Common Stock") == "warrants"


def test_the_label_names_count_and_dollars_only_when_present():
    rows = [
        {"security_title": "Series D Convertible Preferred Stock", "usd": 16_700_000.0},
        {"security_title": "Common Stock", "usd": 5.0},
    ]
    assert other_security_label(rows) == "1 non-common-security txn ($16,700,000) screened"
    assert other_security_label(rows[1:]) is None
