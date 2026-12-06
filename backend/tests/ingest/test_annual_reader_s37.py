"""Annual statements: the S37 regressions (steward issue log 2026-12-04, the annual cash and burn reader).

The rule for every fix: a reading the code cannot be sure of becomes NO VALUE with a flag and the candidate
rows quoted, never a picked number; every figure keeps its located passage
(docs/EXTRACTOR_ANNUAL.md, "The annual-statements runway path").

- Note references printed with no space after the comma (CNCK "4,11,25") are references, never a figure.
- companyfacts is FRESHER only when its period ends after the report date (NXE's 2023 tag).
- Two un-prefixed operating totals with different figures: no burn, both rows quoted (ELVA).
- A companyfacts year counts both ends: 2025-01-01 to 2025-12-31 is 365 days.
- A cash row is valued only when an operating cash flow total follows it in the same statement set (BVN,
  GRFS); a sentence-case "Consolidated statements of financial position" is a title (AERO).
- Deposits, short-term investments and marketable securities lines are added as before (D1, D6); plain
  deposit labels and a dash-first cell now count too (INVZ, GDS, TIGR), and a worded parenthetical no longer
  hides a figure (INMD). Every other current investment line is quoted with its amount and share of cash under
  ``investments-unconfirmed``, never added.
- A continuing- or discontinued-operations operating cash flow that differs from the total keeps the total
  as read, flagged ``discontinued-operations`` (EVGN, DCX, NBIS, PHG).

The fixtures are the cleaned statement text of each cached filing, cut verbatim (README.md in the fixture
folder) and the filer's companyfacts trimmed to the concepts this reader reads. OFFLINE: no network, no
database.
"""

from __future__ import annotations

import json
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
    / "s37-2026-12-04"
)
_TODAY = date(2026, 12, 4)  # the issue-log date: staleness in the notes is deterministic
_FY2025 = date(2025, 12, 31)
_Q = 365.25 / 4
_UNCONFIRMED = "investments-unconfirmed"


def _run(name: str, *, report_date: date = _FY2025, form: str = "20-F"):
    text = (_FX / f"{name}-20f-fin.txt").read_text(encoding="utf-8")
    cf = json.loads((_FX / f"cf-{name}.json").read_text(encoding="utf-8"))
    facts, reason = extract_annual_runway(
        cf,
        text,
        annual_ref=f"https://sec.gov/{name}",
        annual_form=form,
        report_date=report_date,
        today=_TODAY,
    )
    assert reason is None and len(facts) == 1, (name, reason)
    f = facts[0]
    assert f.tier is Tier.FLAG and f.source == "annual-statements"  # ALWAYS a flag
    return f


def _unconfirmed(f) -> str:
    return " ".join(p for p in f.note.split("INVESTMENTS UNCONFIRMED")[1:])


# ---------------------------------------------------------------------------------------------------------
# the wrong values (seven rows)
# ---------------------------------------------------------------------------------------------------------


def test_cnck_note_list_without_spaces_is_never_the_cash():
    """CNCK: "Cash and cash equivalents 4,11,25 ¥ 8,584 ¥ 9,458". Before: ¥25M (the note "25"). After: the
    notes 4, 11 and 25 are stripped, the 2026 column reads ¥9,458M; the burn is unchanged."""
    f = _run("CNCK", report_date=date(2026, 3, 31))
    assert f.statement_currency == "JPY"
    assert f.cash_usd == 9_458_000_000.0  # was 25,000,000
    assert f.quarterly_burn_usd == pytest.approx(620_000_000 / 365 * _Q)  # unchanged
    # its current "Other financial assets" line is quoted, not added
    assert f.flags == ["annual-statements", _UNCONFIRMED]
    assert "“Other financial assets” line of 430,000,000 in the 2026 column" in f.note


def test_bvn_associate_statements_are_never_the_cash():
    """BVN: the consolidated row ("6(a) and 2.4(c) 529,839") cannot be read; the next readable row was Cerro
    Verde's (an associate) at F-111, 1,088,073, which no operating cash flow total of ours follows. After:
    no cash value, ``cash-unread`` and ``table-unverified``."""
    f = _run("BVN")
    assert f.cash_usd is None  # was 1,088,073,000
    assert {"cash-unread", "table-unverified"} <= set(f.flags)
    assert "CASH UNREAD: no readable cash row is followed by an operating cash flow total" in f.note
    assert f.quarterly_burn_usd == pytest.approx(-577_320_000 / 365 * _Q)  # generative, unchanged


def test_nxe_stale_companyfacts_is_never_fresher():
    """NXE: the statement's cash is not read; companyfacts' ``CashAndCashEquivalents`` stops at 2023-12-31
    (290,743k) and was taken as "fresher". After: only a row ending after the report date is fresher, so no
    cash value, ``cash-unread``."""
    f = _run("NXE", form="40-F")
    assert f.cash_usd is None  # was 290,743,000
    assert f.flags == ["annual-statements", "cash-unread"]
    assert "OLDER and was not used" not in f.note
    # the companyfacts-matched year is 365 days (both ends), never 364
    assert f.quarterly_burn_usd == pytest.approx(47_512_000 / 365 * _Q)


def test_grfs_investees_table_is_never_the_cash():
    """GRFS: before, €2M from the Grifols Canada Plasma column of an equity-accounted investees table.
    After: no row followed by an operating cash flow total is readable: no cash value, ``cash-unread``.
    """
    f = _run("GRFS")
    assert f.cash_usd is None  # was 2,000,000
    assert f.flags == ["annual-statements", "table-unverified", "cash-unread"]


def test_fmst_balance_sheet_cash_with_a_currency_symbol_is_read():
    """FMST: the balance sheet prints "Cash $ 6,342,205", which the bare label refused, so a Note 7
    roll-forward's "Cash 225,000" was read. After: the bare label accepts the symbol and the balance-sheet row,
    followed by its cash-flow statement, is the cash."""
    f = _run("FMST", report_date=date(2026, 3, 31))
    assert f.cash_usd == 6_342_205.0  # was 225,000
    # its "Marketable securities (Note 5) 1,262,376" sits under a bare "Non-Current" heading: never cash (D2)
    assert f.investments_usd is None
    assert f.flags == ["annual-statements"]
    assert f.located_passages[1].excerpt.count("Cash $ 6,342,205") == 1


def test_elva_two_operating_totals_withhold_the_burn():
    """ELVA: "Cash provided by operating activities 8,839" (before working capital) precedes "Cash from
    operating activities 1,717" (the total); the first was read. After: no burn, both rows quoted and passed
    as passages; both positive, so the cash-generative state stays."""
    f = _run("ELVA", report_date=date(2025, 9, 30), form="40-F")
    assert f.cash_usd == 6_358_000.0
    assert f.quarterly_burn_usd is None  # was -2,211,264 (from 8,839)
    assert f.flags == ["annual-statements", "operating-total-ambiguous"]
    assert "Cash provided by operating activities 8,839" in f.note
    assert "Cash from operating activities 1,717" in f.note
    assert "CASH-GENERATIVE" in f.note
    assert [p.kind for p in f.located_passages].count("cash-flow") == 2


def test_aero_sentence_case_statement_beats_the_rounded_summary():
    """AERO: "Consolidated statements of financial position" was not taken as a statement title, so the
    rounded selected-data table (1,024.2 in millions) won. After: the audited 1,024,245 thousand."""
    f = _run("AERO")
    assert f.cash_usd == 1_024_245_000.0  # was 1,024,200,000
    assert f.flags == ["annual-statements"]


# ---------------------------------------------------------------------------------------------------------
# deposits counted; every other current investment line quoted, never added
# ---------------------------------------------------------------------------------------------------------


def test_invz_bank_deposits_count_beside_the_marketable_securities():
    """INVZ: before, the marketable securities (9,466k) were added and the "Bank deposits" (54,010k) were
    not (the label set had no plain "bank deposits"). After: both count."""
    f = _run("INVZ")
    assert f.investments_usd == 54_010_000.0 + 9_466_000.0
    assert f.cash_usd == 8_638_000.0 + 54_010_000.0 + 9_466_000.0  # was 18,104,000
    assert f.flags == ["annual-statements"]
    assert "bank deposits 54,010,000" in f.note and "marketable securities 9,466,000" in f.note


def test_inmd_marketable_securities_with_a_worded_parenthetical_count():
    """INMD: "Marketable securities (amortized cost of $ 83,542 and $ 268,129 , as of December 31, 2025 and
    2024, respectively) 83,632 267,688" is its own current line, but the parenthetical kept the figure out
    of reach, so it was silently left out. After: added like any marketable securities line (D6). PR #769 review
    round 4: its "Short-term bank deposits 169,159" row sits below the securities row's worded parenthetical, which
    is not a cash-family label, so the deposits are quoted, never added (they were)."""
    f = _run("INMD")
    assert f.investments_usd == 83_632_000.0  # was 169,159,000 + 83,632,000
    assert f.cash_usd == 302_543_000.0 + 83_632_000.0  # was 555,334,000
    assert f.flags == ["annual-statements", "investments-unconfirmed"]
    assert "“Short-term bank deposits” row was seen" in f.note
    assert (
        "marketable securities 83,632,000 (from the balance sheet's “Marketable securities” row)"
        in (f.note)
    )
    assert "83,542" not in f.note.split("Table: ")[0]  # the amortized cost is never a figure


def test_gds_dash_first_time_deposits_count():
    """GDS: "Time deposits — 667,736" (nothing for 2024) failed the value gate. After: counted."""
    f = _run("GDS")
    assert f.statement_currency == "CNY"
    assert f.investments_usd == 667_736_000.0
    assert f.cash_usd == 14_305_958_000.0 + 667_736_000.0  # was 14,305,958,000
    assert _UNCONFIRMED not in f.flags


def test_tigr_term_deposits_are_read_but_quoted_past_segregated_cash():
    """TIGR: "Term deposits 1,075,260 2,061,474" was not a deposits label; S37 counted it. PR #769 review round 4:
    "Cash-segregated for regulatory purpose" sits between it and the cash row and is not a cash-family row, so the
    deposits are quoted, never added (791,016,893 + 2,061,474 before)."""
    f = _run("TIGR")
    assert f.investments_usd is None
    assert f.cash_usd == 791_016_893.0
    assert f.flags == ["annual-statements", "investments-unconfirmed"]
    assert "“Cash-segregated for regulatory purpose” sits between" in f.note


@pytest.mark.parametrize(
    ("name", "cash", "line"),
    [
        ("LKFT", 87_868_000.0, "“Current financial investments” line of 2,910,180,000"),
        ("ZIM", 1_051_700_000.0, "“Other investments” line of 735,100,000"),
        ("BNTX", 7_675_400_000.0, "“Other financial assets” line of 7,201,800,000"),
        ("CPA", 382_554_000.0, "“Investments” line of 955,604,000"),
        (
            "DLO",
            719_897_000.0,
            "“Financial assets at fair value through profit or loss” line of 99,089,000",
        ),
        ("EMBJ", 1_949_800_000.0, "“Financial investments” line of 676,100,000"),
        ("HIMX", 257_504_000.0, "“Financial assets at amortized cost” line of 2,714,000"),
        (
            "API",
            75_446_000.0 + 84_460_000.0,  # its short-term investments quoted (round 4)
            "“Short-term financial products issued by banks” line of 55,000,000",
        ),
        (
            "CGEN",
            90_597_000.0 + 45_759_000.0,
            "“Investment in marketable securities” line of 9,284,000",
        ),
    ],
)
def test_other_current_investments_are_quoted_never_added(name, cash, line):
    """A current investment line whose label is not a deposits, short-term investments or marketable
    securities label: cash stays as read (plus the lines that do count), the line is quoted with its amount
    and share of cash, ``investments-unconfirmed``. (CGEN's "Investment in marketable securities" falls under
    the long-standing "investment in" veto, which keeps cash-flow purchase lines out: quoted, not added.)
    """
    f = _run(name)
    assert f.cash_usd == cash
    assert _UNCONFIRMED in f.flags
    assert line in _unconfirmed(f)
    assert (
        "was NOT added to cash: only a deposits, short-term investments or marketable securities"
        in (f.note)
    )


def test_api_bank_deposits_count_and_its_short_term_investments_are_quoted():
    """API: the 84,460k short-term bank deposits sit right under cash and count; the bank financial products line
    (55,000k) is quoted. PR #769 review round 4: the 4,583k short-term investments row sits below that line, which is
    not a cash-family row, so it is quoted too (89,043k was added). companyfacts' ShortTermInvestments still owns
    that row's figure, so it raises no false ``figures-disagree`` against the bank deposits."""
    f = _run("API")
    assert f.investments_usd == 84_460_000.0  # was 84,460,000 + 4,583,000
    assert "“Short-term investments” row was seen" in f.note
    assert "figures-disagree" not in f.flags


def test_himx_both_fair_value_and_amortized_cost_lines_are_quoted():
    """HIMX: 2,714k at amortized cost and 26,004k at fair value (mostly a money-market fund), both quoted."""
    f = _run("HIMX")
    assert "“Financial assets at fair value through profit or loss” line of 26,004,000" in f.note


def test_dnn_equity_and_uranium_lines_are_quoted():
    """DNN: its current "investments" are equity stakes (11,961k) and uranium (61,560k): quoted, never cash;
    the non-current lines are not."""
    f = _run("DNN", form="40-F")
    assert f.cash_usd == 465_918_000.0
    assert f.flags == ["annual-statements", _UNCONFIRMED]
    quoted = _unconfirmed(f)
    assert "Investments-equity instruments (note 6)” line of 11,961,000" in quoted
    assert "Investments-uranium (note 6)” line of 61,560,000" in quoted
    assert f.note.count("INVESTMENTS UNCONFIRMED") == 2  # the non-current lines are not quoted
    assert "line of 128,716,000" not in f.note


@pytest.mark.parametrize("name", ["SIMO", "NBIS", "GNS"])
def test_companyfacts_deposits_note_is_neutral(name):
    """SIMO, NBIS, GNS: companyfacts tags deposits that the filing counts inside cash and equivalents (or that
    are prepaids). The note states what was seen, never that it is missing."""
    f = _run(name)
    assert "NOT counted — check the balance sheet" not in f.note
    assert "was not added to cash" in f.note
    assert "the filing may already count it inside cash and equivalents" in f.note
    assert _UNCONFIRMED not in f.flags


# ---------------------------------------------------------------------------------------------------------
# discontinued operations: the total kept as read, flagged, both figures named
# ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "read", "other"),
    [
        ("EVGN", "-13,502,000", "discontinued operations -2,115,000"),
        ("DCX", "-54,589,000", "discontinued operations -45,960,000"),
        ("NBIS", "384,800,000", "continuing operations 401,900,000"),
        ("PHG", "1,172,000,000", "discontinued operations -10,000,000"),
    ],
)
def test_discontinued_operations_are_flagged_and_both_figures_named(name, read, other):
    f = _run(name)
    assert "discontinued-operations" in f.flags
    assert f"the operating cash flow read is {read} and was kept as read" in f.note
    assert other in f.note


def test_inclusive_year_on_the_companyfacts_matched_span():
    """SIMO's operating cash flow is matched by companyfacts for 2025-01-01 → 2025-12-31: 365 days, the same
    year the period phrase reads (was 364, 0.27% high)."""
    f = _run("SIMO")
    assert "over 365 days" in f.note
    assert f.quarterly_burn_usd == pytest.approx(-61_360_000 / 365 * _Q)


# ---------------------------------------------------------------------------------------------------------
# the S37 review: restricted cash is never the cash; a same-date companyfacts figure stands in for an unread one
# ---------------------------------------------------------------------------------------------------------


def _usd_statements(bs_rows: str, years: str = "2024 2025") -> str:
    """A synthetic US-dollar balance sheet followed by its cash-flow statement (the reviewer's shape)."""
    return (
        "F-3 EXAMPLE INC. CONSOLIDATED BALANCE SHEETS (in thousands of U.S. dollars) December 31, "
        f"{years} Current assets: {bs_rows} Other receivables 1,000 900 Total current assets 20,000 21,000"
        "\n\n[… trimmed …]\n\n"
        "F-6 EXAMPLE INC. CONSOLIDATED STATEMENTS OF CASH FLOWS (in thousands of U.S. dollars) Year ended "
        f"December 31, {years} Cash flows from operating activities: Loss for the year ( 3,500 ) ( 2,500 ) "
        "Net cash used in operating activities ( 3,000 ) ( 2,000 ) Cash flows from investing activities: "
        "Purchases of equipment ( 100 ) ( 90 )"
    )


def _run_text(text: str, cf: dict):
    facts, reason = extract_annual_runway(
        cf,
        text,
        annual_ref="https://sec.gov/SYN",
        annual_form="20-F",
        report_date=_FY2025,
        today=_TODAY,
    )
    assert reason is None and len(facts) == 1, reason
    return facts[0]


_NO_FACTS: dict = {"facts": {}}


def test_restricted_cash_below_never_displaces_the_cash_row():
    """The reviewer's input: "Cash and cash equivalents 10,000 12,345" then "Restricted cash and cash
    equivalents 1,400 1,500", a cash-flow statement after, companyfacts reproducing neither. Before the fix
    the restricted row disqualified the row above it and 1,500 (restricted) was valued; main read 12,345.
    """
    f = _run_text(
        _usd_statements(
            "Cash and cash equivalents 10,000 12,345 Restricted cash and cash equivalents 1,400 1,500"
        ),
        _NO_FACTS,
    )
    assert f.cash_usd == 12_345_000.0
    assert "cash-row-ambiguous" not in f.flags and "cash-unread" not in f.flags


def test_restricted_cash_above_is_never_the_cash():
    """The same, with the restricted row printed first: the unrestricted row is still the cash."""
    f = _run_text(
        _usd_statements("Restricted cash 1,400 1,500 Cash and cash equivalents 10,000 12,345"),
        _NO_FACTS,
    )
    assert f.cash_usd == 12_345_000.0
    assert "cash-row-ambiguous" not in f.flags


def test_two_unrestricted_cash_rows_in_one_statement_withhold_the_cash():
    """Two unrestricted cash rows with different figures in one balance sheet and companyfacts reproducing
    neither: position cannot say which is the statement's, so no cash, ``cash-row-ambiguous``, both quoted
    (never the later row by default)."""
    f = _run_text(
        _usd_statements(
            "Cash and cash equivalents 10,000 12,345 Short-term deposits 100 200 "
            "Cash and cash equivalents 9,000 11,000"
        ),
        _NO_FACTS,
    )
    assert f.cash_usd is None
    assert "cash-row-ambiguous" in f.flags and "cash-unread" not in f.flags
    note = f.note.split("CASH ROW AMBIGUOUS:")[1]
    assert "12,345" in note and "11,000" in note
    assert f.quarterly_burn_usd == pytest.approx(2_000_000 / 365 * _Q)  # the burn is untouched


def _cf_same_date(cash: float, ocf: float) -> dict:
    def row(val: float, start: str | None = None) -> dict:
        r = {
            "end": "2025-12-31",
            "val": val,
            "accn": "synthetic",
            "form": "20-F",
            "filed": "2026-04-01",
        }
        if start:
            r["start"] = start
        return r

    return {
        "facts": {
            "us-gaap": {
                "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [row(cash)]}},
                "NetCashProvidedByUsedInOperatingActivities": {
                    "units": {"USD": [row(ocf, "2025-01-01")]}
                },
            }
        }
    }


def test_a_same_date_companyfacts_figure_stands_in_for_an_unread_statement_figure():
    """Headers that never print the report year make both statement figures ``column-ambiguous``;
    companyfacts carries both quantities for the report date itself. As on main, those stand in for the
    unread figures (only an OLDER row never does: NXE)."""
    f = _run_text(
        _usd_statements("Cash and cash equivalents 10,000 12,345", years="2023 2024"),
        _cf_same_date(7_777_000, -1_825_000),
    )
    assert "column-ambiguous" in f.flags
    assert f.cash_usd == 7_777_000.0
    assert f.quarterly_burn_usd == pytest.approx(1_825_000 / 365 * _Q)
    assert "the statement's own figure could not be read" in f.note
    assert "cash-unread" not in f.flags


@pytest.mark.parametrize("dash", ["— —", "- -"])
def test_a_restricted_row_with_dash_cells_above_never_hides_the_cash_row(dash):
    """The second review's input: "Restricted cash — — Cash and cash equivalents 10,000 12,345" (and the
    hyphen form). The restricted row's empty cells end ITS row; the cash row's own label says nothing
    restricted, so it is the cash (main read 12,345,000; the first fix-up returned no candidate at all).
    """
    f = _run_text(
        _usd_statements(f"Restricted cash {dash} Cash and cash equivalents 10,000 12,345"),
        _NO_FACTS,
    )
    assert f.cash_usd == 12_345_000.0
    assert f.quarterly_burn_usd == pytest.approx(2_000_000 / 365 * _Q)  # the burn is still read


def test_a_label_restricted_after_the_match_is_never_the_cash():
    """ "Cash and cash equivalents, restricted" is restricted cash by its own label: the unrestricted row
    above it is the cash."""
    f = _run_text(
        _usd_statements(
            "Cash and cash equivalents 10,000 12,345 Cash and cash equivalents, restricted 1,400 1,500"
        ),
        _NO_FACTS,
    )
    assert f.cash_usd == 12_345_000.0
    assert "cash-row-ambiguous" not in f.flags


def test_us_gaap_including_restricted_disclosure_is_the_cash_line():
    """ "Cash and cash equivalents (including restricted cash of $1,200) 10,000 12,345" is the company's
    cash line; the parenthetical is a disclosure. Before: the parenthetical kept the figures out of reach
    (no cash site). After: the line is the cash, its "$1,200" never a figure."""
    f = _run_text(
        _usd_statements(
            "Cash and cash equivalents (including restricted cash of $1,200) 10,000 12,345"
        ),
        _NO_FACTS,
    )
    assert f.cash_usd == 12_345_000.0
    assert "cash-unread" not in f.flags


def test_us_gaap_combined_closing_line_is_never_the_cash():
    """The cash-flow statement's combined closing line "Cash, cash equivalents and restricted cash, end of
    period" is not a cash site (it carries restricted cash): with a balance-sheet row the balance sheet is the
    cash; alone, no cash row is located at all, so there is no candidate (``financials-in-exhibit``, as on
    main), never the combined figure."""
    closing = " Cash, cash equivalents and restricted cash, end of period 11,745 13,845"
    with_bs = _run_text(
        _usd_statements("Cash and cash equivalents 10,000 12,345") + closing, _NO_FACTS
    )
    assert with_bs.cash_usd == 12_345_000.0
    facts, reason = extract_annual_runway(
        _NO_FACTS,
        _usd_statements("Accounts receivable 10,000 12,345") + closing,
        annual_ref="https://sec.gov/SYN",
        annual_form="20-F",
        report_date=_FY2025,
        today=_TODAY,
    )
    assert facts == [] and reason == "financials-in-exhibit"


@pytest.mark.parametrize("dash", ["–", "-", "—"])
def test_a_dash_inside_a_restricted_label_is_punctuation(dash):
    """The third review's input: "Cash 10,000 12,345 Restricted cash – cash and cash equivalents 1,400
    1,500". One dash beside a two-column row is punctuation inside ONE label, so that row is restricted
    cash and dropped; the "Cash" row is the cash (the second fix-up read 1,500,000)."""
    f = _run_text(
        _usd_statements(
            f"Cash 10,000 12,345 Restricted cash {dash} cash and cash equivalents 1,400 1,500"
        ),
        _NO_FACTS,
    )
    assert f.cash_usd == 12_345_000.0
    assert "cash-row-ambiguous" not in f.flags


def test_investments_never_attach_to_a_restricted_row():
    """The same with a following "Marketable securities 3,000 4,000" row: the securities attach to the
    "Cash" row, never to the restricted row (the second fix-up read 5,500,000). PR #769 review round 4: the
    restricted row's label, "Restricted cash – cash and cash equivalents", is not one cash-family label, so the
    securities below it are quoted, never added (they were added to the "Cash" row)."""
    f = _run_text(
        _usd_statements(
            "Cash 10,000 12,345 Restricted cash – cash and cash equivalents 1,400 1,500 "
            "Marketable securities 3,000 4,000"
        ),
        _NO_FACTS,
    )
    assert f.investments_usd is None
    assert f.cash_usd == 12_345_000.0  # never 16,345,000 or 5,500,000
    assert "investments-unconfirmed" in f.flags


def test_a_dashed_restricted_label_beside_a_plain_cash_row_is_not_ambiguous():
    """With a plain "Cash and cash equivalents" row present the restricted row is still dropped: the plain row
    is the cash, not ``cash-row-ambiguous``."""
    f = _run_text(
        _usd_statements(
            "Cash and cash equivalents 10,000 12,345 "
            "Restricted cash – cash and cash equivalents 1,400 1,500"
        ),
        _NO_FACTS,
    )
    assert f.cash_usd == 12_345_000.0
    assert "cash-row-ambiguous" not in f.flags


def test_one_dash_before_a_one_column_cash_row_is_ambiguous():
    """ "Restricted cash — Cash and cash equivalents 12,345" in a one-column table: the dash may be the
    restricted row's empty cell or punctuation inside one restricted label. It cannot be told apart: no
    cash, ``cash-row-ambiguous``, the row quoted — never a guess."""
    text = (
        "F-3 EXAMPLE INC. CONSOLIDATED BALANCE SHEETS (in thousands of U.S. dollars) December 31, 2025 "
        "Current assets: Restricted cash — Cash and cash equivalents 12,345 Other receivables 900 "
        "Total current assets 21,000\n\n[… trimmed …]\n\n"
        "F-6 EXAMPLE INC. CONSOLIDATED STATEMENTS OF CASH FLOWS (in thousands of U.S. dollars) Year ended "
        "December 31, 2025 Cash flows from operating activities: Loss for the year ( 2,500 ) "
        "Net cash used in operating activities ( 2,000 ) Cash flows from investing activities: "
        "Purchases of equipment ( 90 )"
    )
    f = _run_text(text, _NO_FACTS)
    assert f.cash_usd is None
    assert "cash-row-ambiguous" in f.flags and "cash-unread" not in f.flags
    assert "Cash and cash equivalents 12,345" in f.note.split("CASH ROW AMBIGUOUS:")[1]


@pytest.mark.parametrize("cells", ["$ — $ —", "(—) (—)", "$ (—) $ (—)"])
def test_dash_cells_with_a_currency_symbol_or_parentheses_fit_the_grid(cells):
    """The fourth review (a regression of the grid rule): "Restricted cash $ — $ — Cash and cash equivalents
    $ 10,000 $ 12,345". A currency symbol or parentheses around a dash is part of the cell: two dash cells
    beside two values end the restricted row, and the cash row is clean (main read 12,345,000; the third
    fix-up returned no candidate)."""
    values = "$ 10,000 $ 12,345" if "$" in cells else "10,000 12,345"
    f = _run_text(
        _usd_statements(f"Restricted cash {cells} Cash and cash equivalents {values}"), _NO_FACTS
    )
    assert f.cash_usd == 12_345_000.0
    assert "cash-row-ambiguous" not in f.flags


def test_a_dash_in_the_report_year_cell_is_never_the_prior_year():
    """ "Cash and cash equivalents 10,000 —": the 2025 cell is empty, so the row has no report-year value.
    Never the 2024 figure (main read 10,000,000): no value, ``cash-unread``."""
    f = _run_text(_usd_statements("Cash and cash equivalents 10,000 —"), _NO_FACTS)
    assert f.cash_usd is None
    assert "cash-unread" in f.flags


@pytest.mark.parametrize(
    "label",
    [
        "Customer cash and cash equivalents",
        "Client cash and cash equivalents",
        "Segregated cash and cash equivalents",
        "Fiduciary cash and cash equivalents",
        "Pledged cash and cash equivalents",
        "Escrowed cash and cash equivalents",
        "Cash and cash equivalents held in trust",
        "Cash and cash equivalents held for customers",
        "Restricted deposits held as collateral for letters of credit and bank guarantees, classified as "
        "cash and cash equivalents",
        "Restricted cash under Rule 15c3-3 cash and cash equivalents",
    ],
)
def test_encumbered_cash_is_never_the_company_cash(label):
    """Cash the company cannot spend — a customer's, segregated, fiduciary, pledged, in escrow, in trust, held
    as collateral — is judged by its whole own label, like restricted cash (main read the encumbered row):
    the bare "Cash" row above is the cash. A digit inside the label ("Rule 15c3-3") never cuts it short.
    """
    f = _run_text(_usd_statements(f"Cash 10,000 12,345 {label} 90,000 95,000"), _NO_FACTS)
    assert f.cash_usd == 12_345_000.0
    assert "cash-row-ambiguous" not in f.flags


def test_excluding_restricted_cash_is_a_disclosure():
    """ "Cash and cash equivalents (excluding restricted cash) 10,000 12,345" is the company's cash line, like
    "(including restricted cash of ...)" (main returned no candidate)."""
    f = _run_text(
        _usd_statements("Cash and cash equivalents (excluding restricted cash) 10,000 12,345"),
        _NO_FACTS,
    )
    assert f.cash_usd == 12_345_000.0
