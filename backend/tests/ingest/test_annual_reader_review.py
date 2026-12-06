"""Annual cash: the PR #767 review findings (2026-12-05) on the annual cash and burn reader
(docs/EXTRACTOR_ANNUAL.md, "The annual-statements runway path"). Cash is always offered to the steward (FLAG); these
pin that the number offered is never wrong:

- A long-term or non-current deposits line is never cash: "Long-term deposits" no longer reads as "term deposits"
  (Silynxcom's 20-F added its non-current 101 to its 2,982 of cash), and a deposits row is added only in the cash
  row's own neighborhood: with anything but cash-family rows between it and the cash row (a receivable, fixed assets,
  a section heading) it is quoted under ``investments-unconfirmed``, never added.
- On a convenience grid (RMB columns and a US$ column) a deposits row is read in the cash value's own column, never
  by its last figure; a dash there adds nothing.
- A rounded companyfacts share-count match is bounded (``cover_statements``, in ``test_cover_statements.py``).
- The operating total: a dash in its report-year cell is no burn, never the prior year; companyfacts' continuing-
  or discontinued-operations rows are compared only with the statement's currency and unit scale read.

The fixtures are the cleaned statement text of each cached filing, cut verbatim (README.md in the fixture folder).
OFFLINE: no network, no database.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from domain.extraction import Tier
from ingest.edgar.annual_runway import extract_annual_runway

_FX = (
    Path(__file__).resolve().parent.parent
    / "fixtures"
    / "sec_extractor"
    / "annual"
    / "review-2026-12-05"
)
_TODAY = date(2026, 12, 5)
_FY2025 = date(2025, 12, 31)
_UNCONFIRMED = "investments-unconfirmed"


def _run(text: str, *, report_date: date = _FY2025, form: str = "20-F"):
    facts, reason = extract_annual_runway(
        None,
        text,
        annual_ref="https://sec.gov/review",
        annual_form=form,
        report_date=report_date,
        today=_TODAY,
    )
    assert reason is None and len(facts) == 1, reason
    f = facts[0]
    assert f.tier is Tier.FLAG and f.source == "annual-statements"
    return f


def _text(name: str) -> str:
    return (_FX / f"{name}-20f-fin.txt").read_text(encoding="utf-8")


# --- long-term and non-current deposits ------------------------------------------------------------------------------


def test_silynxcom_long_term_deposits_are_never_added_to_cash():
    """Silynxcom's 20-F for 2025 (0001213900-26-050328) prints "Non-current assets ... Long-term deposits 101 77"
    below its current assets. The deposits pattern matched "term deposits" inside it, the pre-veto saw only "Long-",
    and the cash read 3,083 (2,982 + 101). Now the cash is the cash row alone."""
    text = _text("SILYNXCOM")
    assert (
        "Non-current assets Property, plant & equipment, net 8 156 161 Long-term deposits 101 77"
        in " ".join(text.split())
    )
    f = _run(text)
    assert f.cash_usd == 2_982
    assert "term deposits" not in f.note.lower().replace("long-term deposits", "")
    assert "Cash 2,982 as of 2025-12-31 (statement)." in f.note


_BS = (
    "Consolidated Statements of Financial Position As of December 31 2025 2024 "
    "{before}"
    "Current assets Cash and cash equivalents 4,000 3,000 {under}Trade receivables 900 800 {after}"
    "Total current assets 6,000 5,000 Total assets 9,000 8,000 "
    "Consolidated Statements of Cash Flows For the year ended December 31, 2025 2024 "
    "Net loss (2,500) (2,000) Net cash used in operating activities (2,000) (1,800) "
)


def test_a_deposits_row_in_the_non_current_section_is_quoted_never_added():
    """CONTRACT (direct inputs, stated): an IFRS balance sheet lists non-current first. A plain "Bank deposits" row
    under "Non-current assets", before the "Current assets" heading the cash row sits under, was added to cash (no
    section check for deposits). It is now quoted under ``investments-unconfirmed`` with the reason, never added; the
    same row under the cash row's own heading still counts."""
    noncurrent = _BS.format(
        before="Non-current assets Property and equipment 1,000 900 Bank deposits 500 400 ",
        under="",
        after="",
    )
    f = _run(noncurrent)
    assert f.cash_usd == 4_000
    assert _UNCONFIRMED in f.flags
    assert "“Bank deposits” row was seen" in f.note and "sits between it and the cash row" in f.note
    current = _BS.format(before="", under="Bank deposits 500 400 ", after="")
    g = _run(current)
    assert g.cash_usd == 4_500 and _UNCONFIRMED not in g.flags
    # PR #769 review round 4: any row that is not a cash-family row between them, even a current one ("Other
    # current assets", "Non-current assets held for sale", "Trade receivables"), leaves the row quoted: the accepted
    # cost of identifying the cash row's neighborhood positively (these were added before)
    for line in ("Other current assets 90 80 ", "Non-current assets held for sale 70 60 ", ""):
        h = _run(_BS.format(before="", under="", after=f"{line}Bank deposits 500 400 "))
        assert h.cash_usd == 4_000 and _UNCONFIRMED in h.flags, line


def test_long_term_deposit_labels_never_match():
    for label in (
        "Long-term deposits",
        "Long term deposits",
        "Long-term bank deposits",
        "Non-current term deposits",
    ):
        f = _run(_BS.format(before="", under=f"{label} 500 400 ", after=""))
        assert f.cash_usd == 4_000, label


# --- a dash-first deposits row beside a convenience-translation column --------------------------------------------

_RMB = (
    "CONSOLIDATED BALANCE SHEETS (In thousands of RMB, except share data and per share data, or otherwise noted) "
    "As of December 31, Note 2024 2025 2025 RMB RMB US$ Assets Current assets Cash and cash equivalents 4 7,867,659 "
    "14,305,958 2,045,000 {dep} Accounts receivable, net 5 3,021,956 2,467,358 352,800 Total current assets "
    "11,613,071 18,000,000 2,574,000 Total assets 20,000,000 25,000,000 3,575,000 CONSOLIDATED STATEMENTS OF CASH "
    "FLOWS (In thousands of RMB) For the years ended December 31, 2024 2025 2025 RMB RMB US$ Net loss (500,000) "
    "(600,000) (85,800) Net cash used in operating activities (400,000) (300,000) (42,900) "
)


def test_a_dash_first_deposits_row_is_read_in_the_cash_columns_currency():
    """CONTRACT (direct inputs, stated; GDS's real "Time deposits — 667,736" row shape with a US$ convenience column
    beside it): the dash-first gate let the row through and its last figure, the US$ 95,500, was added to RMB cash.
    The row is now read in the cash value's own column (RMB 667,736); never a figure of another currency column.
    """
    f = _run(_RMB.format(dep="Time deposits — 667,736 95,500"))
    assert "convenience-column" in f.flags
    assert "time deposits 667,736,000" in f.note and "95,500,000" not in f.note
    assert "Cash 14,973,694,000 as of 2025-12-31" in f.note


def test_a_dash_in_the_cash_column_adds_nothing_and_a_short_row_is_quoted():
    """CONTRACT (direct inputs, stated): a dash in the report year's RMB column is an empty cell even when the
    convenience column prints a figure; a row that prints fewer figures than the cash row cannot be placed and is
    quoted, never added."""
    for dep in ("Time deposits 667,736 — 95,500", "Time deposits — — 95,500"):
        f = _run(_RMB.format(dep=dep))
        assert "Cash 14,305,958,000 as of 2025-12-31 (statement)." in f.note, dep
        assert _UNCONFIRMED not in f.flags, dep
        assert "reads a dash in the 2025 column: nothing is added for it" in f.note, dep
    short = _run(_RMB.format(dep="Time deposits — 95,500"))
    assert "Cash 14,305,958,000 as of 2025-12-31 (statement)." in short.note
    assert _UNCONFIRMED in short.flags and "convenience translation is never counted" in short.note


# --- the operating total: a dash in its report-year cell, and continuing operations with the unit unread ------------

_ASC = (
    "Consolidated Statements of Financial Position As of December 31 2024 2025 Current assets Cash and cash "
    "equivalents 3,000 4,000 Trade receivables 800 900 Total current assets 5,000 6,000 Total assets 8,000 9,000 "
    "Consolidated Statements of Cash Flows For the year ended December 31, 2024 2025 Net loss (2,000) (2,500) "
    "Net cash used in operating activities {ocf} Net cash used in investing activities (100) (200) "
)


def test_a_dash_in_the_operating_totals_report_year_cell_is_never_the_prior_year():
    """CONTRACT (direct inputs, stated): "Net cash used in operating activities (1,800) —" under "2024 2025" read
    the 2024 figure as the 2025 burn (the cash row had the dash guard, the operating total did not). It is now no
    burn, the passages left for the steward; a full row still reads its 2025 figure."""
    f = _run(_ASC.format(ocf="(1,800) —"))
    assert f.quarterly_burn_usd is None
    assert "-1,800" not in f.note and "Operating cash flow -1,800" not in f.note
    g = _run(_ASC.format(ocf="(1,800) (2,000)"))
    assert "Operating cash flow -2,000 over 365 days" in g.note


def test_continuing_operations_in_companyfacts_are_not_compared_with_an_unread_unit():
    """CONTRACT (direct inputs, stated): the statement names no currency and no unit scale, so its -2,000 is as
    printed; companyfacts' continuing-operations row (-2,000,000 USD, the same figure in units) differed from it and
    raised ``discontinued-operations``. Unread currency or scale: not compared, said in the note, no flag.
    """
    cf = {
        "facts": {
            "us-gaap": {
                "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations": {
                    "units": {
                        "USD": [
                            {
                                "start": "2025-01-01",
                                "end": "2025-12-31",
                                "val": -2_000_000,
                                "accn": "0000000000-26-000001",
                                "fy": 2025,
                                "fp": "FY",
                                "form": "20-F",
                                "filed": "2026-04-30",
                            }
                        ]
                    }
                }
            }
        }
    }
    facts, reason = extract_annual_runway(
        cf,
        _ASC.format(ocf="(1,800) (2,000)"),
        annual_ref="https://sec.gov/review",
        annual_form="20-F",
        report_date=_FY2025,
        today=_TODAY,
    )
    assert reason is None
    (f,) = facts
    assert "currency-unread" in f.flags and "unit-scale-unread" in f.flags
    assert "discontinued-operations" not in f.flags
    assert "not compared: the statement's currency or unit scale is unread" in f.note


# --- the PR #769 review: dash and spacing variants, "Fixed-term deposits", a state from an unread year ----------------


@pytest.mark.parametrize(
    "label",
    [
        "Long–term deposits",  # an en dash
        "Long—term deposits",  # an em dash
        "Long- term deposits",  # a hyphen and a space
        "Long -term deposits",
        "Long  term deposits",
        "Long-term fixed deposits",
        "Long–term time deposits",
    ],
)
def test_a_long_term_deposit_spelled_with_another_dash_or_spacing_is_never_cash(label):
    """CONTRACT (direct inputs, stated; no real instance found in the dev cache): with no section heading between it and
    the cash row, these spellings escaped the long-term guard and the deposit was added to cash with no flag.
    """
    f = _run(_BS.format(before="", under=f"{label} 500 400 ", after=""))
    assert f.cash_usd == 4_000, label


@pytest.mark.parametrize(
    "label", ["Fixed-term deposits", "Short-term fixed-term deposits", "Fixed–term deposits"]
)
def test_fixed_term_deposits_are_read_like_time_deposits(label):
    """CONTRACT (direct inputs, stated): "Fixed-term deposits" matched no deposits label and was dropped with no word.
    A current one is now counted like "Time deposits", in the cash row's own column."""
    f = _run(_BS.format(before="", under=f"{label} 500 400 ", after=""))
    assert f.cash_usd == 4_500 and f.investments_usd == 500, label


def test_a_non_current_fixed_term_deposit_is_quoted_never_added():
    f = _run(
        _BS.format(before="", under="Non-current assets Fixed-term deposits 500 400 ", after="")
    )
    assert f.cash_usd == 4_000
    assert "investments-unconfirmed" in f.flags and "Fixed-term deposits" in f.note


@pytest.mark.parametrize("ocf", ["(1,800) —", "1,800 —"], ids=["prior-negative", "prior-positive"])
def test_a_dash_in_the_report_year_operating_cell_reads_no_state(ocf):
    """CONTRACT (direct inputs, stated): after the dash fix the burn was None, but the state (BURNING or
    CASH-GENERATIVE) still came from the prior year's sign. No state is read from a year the burn was not read from:
    the fact keeps its cash, no state, and the note says why."""
    f = _run(_ASC.format(ocf=ocf))
    assert f.quarterly_burn_usd is None and f.cash_usd == 4_000
    assert "BURNING" not in f.note and "CASH-GENERATIVE" not in f.note
    assert "is a dash" in f.note


# --- PR #769 review round 4: the cash row's own neighborhood, identified positively ------------------------------------


@pytest.mark.parametrize("label", ["Fixed-term deposits", "Term deposits"])
@pytest.mark.parametrize(
    "line",
    [
        # the reviewer's labels, which the old list of non-current lines missed
        "Property and equipment 700 600 ",
        "Equipment, net 700 600 ",
        "Fixed assets 700 600 ",
        # and the old list's own
        "Property, plant and equipment, net 700 600 ",
        "Right-of-use assets 700 600 ",
        "Goodwill 700 600 ",
        # an unrecognized line, a current one, a section heading
        "Crypto assets 700 600 ",
        "Inventories 700 600 ",
        "Non-current assets ",
    ],
)
def test_a_deposits_row_past_any_non_cash_row_is_quoted_never_added(label, line):
    """CONTRACT (direct inputs, stated): a deposits row is added only when every row between it and the cash row is a
    cash-family row. Anything else between them, recognized or not, leaves it quoted under
    ``investments-unconfirmed``: no list of non-current labels is complete ("Property and equipment", "Equipment, net"
    and "Fixed assets" escaped the old one and the row was added)."""
    f = _run(_BS.format(before="", under=f"{line}{label} 500 400 ", after=""))
    assert f.cash_usd == 4_000, (label, line)
    assert _UNCONFIRMED in f.flags and label in f.note
    assert "sits between it and the cash row" in f.note


@pytest.mark.parametrize(
    "rows",
    [
        "",  # directly under the cash row
        "Short-term investments 300 200 ",
        "Restricted cash 50 40 ",
        "Restricted cash, current 50 40 ",
        "Marketable securities 300 200 ",
        "Treasury bills 300 200 ",
        "Short-term deposits 300 200 ",
    ],
)
def test_a_deposits_row_with_only_cash_family_rows_above_it_is_added(rows):
    f = _run(_BS.format(before="", under=f"{rows}Bank deposits 500 400 ", after=""))
    assert "bank deposits 500" in f.note.lower(), rows
    assert "“Bank deposits” row was seen" not in f.note, rows


def test_a_two_dash_deposits_row_is_quoted_never_skipped():
    """The review's row shape "— — 667,736 91,477" (two dash cells first) failed the value gate and was dropped with no
    word. It now reaches the column check: four figures against the cash row's three cannot be placed in the cash
    value's column, so it is quoted, never added and never silent."""
    f = _run(_RMB.format(dep="Time deposits — — 667,736 91,477"))
    assert "Cash 14,305,958,000 as of 2025-12-31 (statement)." in f.note
    assert _UNCONFIRMED in f.flags and "Time deposits — — 667,736 91,477" in f.note


def test_a_real_current_deposit_past_other_rows_is_quoted_the_accepted_cost():
    """Molecular Partners' 20-F for 2025 (0001745114-26-000009; its balance sheet through "Total current assets" and
    its cash-flow statement's heading and operating total, each cut verbatim from the cached document): its IFRS
    current section prints "Short-term time deposits" above "Other current assets" and "Trade and other receivables",
    then the cash row. The deposit is current, but rows that are not cash sit between them, so it is quoted, never
    added (CHF 93,058 thousand before, the cash row's 82,653 thousand now)."""
    text = (
        "Consolidated Statement of Financial Position as of December 31, Note 2025 2024 in CHF thousands Assets "
        "Property, plant and equipment 6 5,229 4,198 Intangible assets 7 2 49 Total non-current assets 5,231 4,247 "
        "Short-term time deposits 11 10,405 85,565 Other current assets 9 1,985 2,525 Trade and other receivables "
        "10 1,834 2,317 Cash and cash equivalents 11 82,653 63,874 Total current assets 96,876 154,281 "
        "Consolidated Statement of Cash Flows for the year ended December 31, Note 2025 2024 2023 in CHF thousands "
        "Net cash (used in) from operating activities ( 51,257 ) ( 59,248 ) ( 59,005 ) "
    )
    f = _run(text)
    assert f.cash_usd == 82_653_000
    assert _UNCONFIRMED in f.flags
    assert "“Short-term time deposits” row was seen" in f.note
    assert "“Other current assets” sits between it and the cash row" in f.note
