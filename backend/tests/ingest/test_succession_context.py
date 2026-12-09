"""S31 relevance — ``ingest.edgar.succession.succession_context``: what a successor issuer's OWN submissions say around
its newest succession report (rule 2's periodic report before it, whether the ``recent`` window reaches before it,
rule 3's Form 15 / 25 after it).

The real shapes come first (``tests/fixtures/edgar/successor_cik_2026_10.json`` and ``successor_xom_2026_12.json``,
recorded EDGAR submissions): none of the three successors carries its history on its own CIK. UROY's successor
filed its 10-K on the SAME day as its 8-K12B (strictly before is the rule, so it does not count); REAX's successor
filed an S-4 and 424B3s first (a shell's registration, never a periodic report); XOM's successor filed nothing
before its 8-K12B. The boundary cases after them are direct-input contracts: placeholder forms, dates and
accessions in the shape EDGAR's ``filings.recent`` arrays use, built to pin one rule each."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from ingest.edgar.succession import (
    CARRY_ON_FORMS,
    EXIT_FORMS,
    PERIODIC_FORMS,
    succession_context,
    succession_filings,
)
from tests import successor_cik_fixtures as fx

_XOM = Path(__file__).resolve().parents[1] / "fixtures" / "edgar" / "successor_xom_2026_12.json"


_UNSET = object()


def _doc(
    rows: list[tuple[str, str]], *, older_pages: bool = False, tickers: object = _UNSET
) -> dict:
    """A submissions doc (direct input): ``rows`` = ``(form, filingDate)``, newest first, placeholder accessions.
    ``tickers`` = the doc's own ``tickers`` array (left out of the doc when not given: unknown)."""
    extra = {} if tickers is _UNSET else {"tickers": tickers}
    return {
        "cik": "0000000001",
        **extra,
        "filings": {
            "recent": {
                "form": [f for f, _ in rows],
                "filingDate": [d for _, d in rows],
                "accessionNumber": [f"0000000001-26-{i:06d}" for i in range(len(rows))],
            },
            "files": [{"name": "CIK0000000001-submissions-001.json"}] if older_pages else [],
        },
    }


# --- the recorded shapes ------------------------------------------------------------------------------


def test_UROY_successor_a_10K_filed_the_SAME_day_is_not_earlier_history():
    doc = fx.successor_doc("UROY")
    ctx = succession_context(doc)
    assert ctx is not None and (ctx.succession.form, ctx.succession.filed) == (
        "8-K12B",
        date(2026, 7, 28),
    )
    assert ctx.own_history is None  # 10-K 2026-07-28: same day, not strictly before
    assert ctx.window_reaches is True  # no older pages: the window is the whole record
    assert ctx.exit_filing is None


def test_REAX_successor_a_shells_S4_and_424B3_before_the_report_do_not_count():
    ctx = succession_context(fx.successor_doc("REAX"))
    assert ctx is not None and ctx.succession.filed == date(2026, 8, 24)
    assert ctx.own_history is None and ctx.window_reaches is True and ctx.exit_filing is None


def test_XOM_successor_nothing_before_its_8K12B():
    doc = json.loads(_XOM.read_text(encoding="utf-8"))["successor_submissions"]
    ctx = succession_context(doc)
    assert ctx is not None and ctx.succession.filed == date(2026, 7, 1)
    assert (ctx.own_history, ctx.window_reaches, ctx.exit_filing) == (None, True, None)


def test_a_doc_with_no_succession_report_has_no_context():
    assert succession_context(fx.stored_doc("HLLK")) is None


# --- rule 2: a periodic report strictly before ---------------------------------------------------------


def test_a_10K_the_day_before_is_own_history_and_the_newest_such_report_is_kept():
    doc = _doc([("8-K12B", "2023-06-01"), ("10-Q", "2023-05-31"), ("10-K", "2019-03-01")])
    ctx = succession_context(doc)
    assert ctx is not None and ctx.own_history is not None
    assert (ctx.own_history.form, ctx.own_history.filed) == ("10-Q", date(2023, 5, 31))


@pytest.mark.parametrize("form", ["S-4", "8-K", "425", "3", "4", "5", "6-K", "424B3", "NT 10-K"])
def test_a_shells_pre_succession_filings_are_not_history(form):
    ctx = succession_context(_doc([("8-K12B", "2026-03-02"), (form, "2026-01-15")]))
    assert ctx is not None and ctx.own_history is None


@pytest.mark.parametrize("form", ["10-K", "10-K/A", "10-Q", "20-F", "40-F", "10-KSB", "10-K405"])
def test_every_periodic_form_counts(form):
    assert form in PERIODIC_FORMS
    ctx = succession_context(_doc([("8-K12B", "2026-03-02"), (form, "2026-03-01")]))
    assert ctx is not None and ctx.own_history is not None and ctx.own_history.form == form


def test_the_NEWEST_succession_report_is_the_one_judged():
    """A CIK that was itself a successor in 2005 and filed a new succession report in 2023: its 10-K of 2010 is
    history on its own CIK BEFORE the newest report."""
    doc = _doc([("8-K12B", "2023-06-01"), ("10-K", "2010-03-01"), ("8-K12G3", "2005-01-10")])
    ctx = succession_context(doc)
    assert ctx is not None and ctx.succession.filed == date(2023, 6, 1)
    assert ctx.own_history is not None and ctx.own_history.filed == date(2010, 3, 1)


def test_a_window_that_starts_on_or_after_the_report_with_older_pages_cannot_tell():
    on_day = succession_context(
        _doc([("8-K", "2026-04-01"), ("8-K12B", "2026-03-02")], older_pages=True)
    )
    assert on_day is not None and on_day.own_history is None and on_day.window_reaches is False
    before = succession_context(
        _doc([("8-K12B", "2026-03-02"), ("8-K", "2026-03-01")], older_pages=True)
    )
    assert before is not None and before.window_reaches is True


# --- rule 3: a Form 15 / 25 on or after the report -----------------------------------------------------


@pytest.mark.parametrize(
    "form", ["15-12B", "15-12G", "15-15D", "15F-12B", "25", "25-NSE", "15-12G/A"]
)
def test_an_exit_form_on_the_report_day_marks_the_wrong_direction(form):
    assert form in EXIT_FORMS
    ctx = succession_context(_doc([(form, "2026-03-02"), ("8-K12B", "2026-03-02")]))
    assert ctx is not None and ctx.exit_filing is not None and ctx.exit_filing.form == form


def test_an_exit_form_the_day_before_the_report_does_not():
    ctx = succession_context(_doc([("8-K12B", "2026-03-02"), ("15-12B", "2026-03-01")]))
    assert ctx is not None and ctx.exit_filing is None


def test_the_oldest_exit_after_the_report_is_the_evidence():
    ctx = succession_context(
        _doc([("25", "2026-05-01"), ("15-12B", "2026-04-01"), ("8-K12B", "2026-03-02")])
    )
    assert ctx is not None and ctx.exit_filing is not None
    assert (ctx.exit_filing.form, ctx.exit_filing.filed) == ("15-12B", date(2026, 4, 1))


def test_the_context_names_the_reports_the_ingest_already_read():
    doc = fx.successor_doc("UROY")
    assert succession_context(doc, succession_filings(doc)) == succession_context(doc)


# --- an amendment never moves the anchor (direct input) ------------------------------------------------


def test_a_later_amendment_does_not_turn_the_successors_first_10Q_into_earlier_history():
    doc = _doc([("8-K12B/A", "2024-06-10"), ("10-Q", "2024-05-10"), ("8-K12B", "2024-01-02")])
    ctx = succession_context(doc)
    assert (
        ctx is not None and ctx.succession.form == "8-K12B/A"
    )  # rule 1 and the ack key keep the newest
    assert ctx.own_history is None  # the 10-Q came AFTER the succession itself


def test_an_exit_form_between_the_report_and_its_amendment_still_marks_the_wrong_direction():
    doc = _doc(
        [
            ("8-K12B/A", "2021-02-10"),
            ("15-12B", "2021-01-15"),
            ("8-K12B", "2021-01-02"),
            ("10-K", "2020-03-01"),
        ]
    )
    ctx = succession_context(doc)
    assert ctx is not None
    assert ctx.exit_filing is not None and ctx.exit_filing.form == "15-12B"


def test_only_amendments_in_the_window_prove_no_earlier_history():
    doc = _doc([("8-K12B/A", "2024-06-10"), ("10-Q", "2024-05-10")], older_pages=True)
    ctx = succession_context(doc)
    assert ctx is not None and ctx.own_history is None


# --- rule 3's stand-down: the company carried on under its CIK (operator decision 2026-12-09) ---------------
#
# The shapes below were read from SEC's records for the measured cases (2026-12-09): the forms, their order and the
# exit and report dates as stated. The succession report's own date, the older periodic reports, the accessions and
# the ticker symbol are PLACEHOLDERS (direct input), each before or beside the stated dates as the case needs.

_TICK = ["ABCD"]  # placeholder symbol: the doc's own ``tickers`` list names one


def _reorg(*, tickers: object = _TICK, older_pages: bool = False) -> dict:
    """A same-CIK holding-company reorganization (a CIK filing since 1994): Form 25 and Form 15 on 2023-02-10, the
    next 10-Q on 2023-04-28."""
    return _doc(
        [
            ("10-Q", "2023-04-28"),
            ("15-12B", "2023-02-10"),
            ("25", "2023-02-10"),
            ("8-K12B", "2023-02-09"),
            ("10-K", "2022-02-25"),
            ("10-K", "1994-03-30"),
        ],
        tickers=tickers,
        older_pages=older_pages,
    )


def test_CARRY_ON_FORMS_are_the_periodic_forms_without_amendments():
    assert CARRY_ON_FORMS == {
        "10-K",
        "10-K405",
        "10-KSB",
        "10-KT",
        "10-Q",
        "10-QSB",
        "10-QT",
        "20-F",
        "40-F",
    }
    assert CARRY_ON_FORMS < PERIODIC_FORMS


def test_same_CIK_reorganization_a_10Q_weeks_after_the_exit_forms_with_a_ticker_is_not_the_wrong_direction():
    ctx = succession_context(_reorg())
    assert ctx is not None
    assert ctx.exit_filing is not None and ctx.exit_filing.filed == date(2023, 2, 10)  # still shown
    assert ctx.latest_exit is not None and ctx.latest_exit.filed == date(2023, 2, 10)
    assert ctx.reporting_after_exit is not None
    assert (ctx.reporting_after_exit.form, ctx.reporting_after_exit.filed) == (
        "10-Q",
        date(2023, 4, 28),
    )
    assert not ctx.wrong_direction
    assert ctx.own_history is not None and ctx.own_history.filed == date(
        2022, 2, 25
    )  # rule 2 then quiets


def test_older_pages_never_hide_a_report_after_the_exit_so_the_stand_down_holds():
    """``recent`` holds the NEWEST filings: whatever came after an exit form found in it is in it too."""
    ctx = succession_context(_reorg(older_pages=True))
    assert ctx is not None and not ctx.wrong_direction


def test_a_report_ONE_day_after_the_exit_form_stands_the_flag_down():
    ctx = succession_context(
        _doc(
            [("10-Q", "2026-05-02"), ("25", "2026-05-01"), ("8-K12B", "2026-04-20")],
            tickers=_TICK,
        )
    )
    assert ctx is not None and ctx.reporting_after_exit is not None and not ctx.wrong_direction


def test_a_report_the_SAME_day_as_the_exit_form_does_not():
    ctx = succession_context(
        _doc(
            [("10-Q", "2026-05-01"), ("25", "2026-05-01"), ("8-K12B", "2026-04-20")],
            tickers=_TICK,
        )
    )
    assert ctx is not None and ctx.reporting_after_exit is None and ctx.wrong_direction


def _two_exits(between: str | None, after: list[str]) -> dict:
    """The first exit form retires the old shares (2023); a later Form 25 retires a class of warrants on
    2026-06-17."""
    rows = [("10-Q", d) for d in after]
    rows += [("25", "2026-06-17")]
    rows += [("10-Q", between)] if between else []
    rows += [("15-12B", "2023-02-10"), ("25", "2023-02-10"), ("8-K12B", "2023-02-09")]
    return _doc(rows, tickers=_TICK)


def test_two_exit_forms_10Qs_after_the_NEWEST_stand_the_flag_down():
    ctx = succession_context(_two_exits("2025-11-07", ["2026-08-07", "2026-11-06"]))
    assert ctx is not None and not ctx.wrong_direction
    assert ctx.exit_filing is not None and ctx.exit_filing.filed == date(2023, 2, 10)  # oldest
    assert ctx.latest_exit is not None and ctx.latest_exit.filed == date(2026, 6, 17)  # newest
    assert ctx.reporting_after_exit is not None
    assert ctx.reporting_after_exit.filed == date(2026, 8, 7)  # the FIRST report after the newest


def test_two_exit_forms_a_report_only_BETWEEN_them_keeps_the_flag_up():
    ctx = succession_context(_two_exits("2025-11-07", []))
    assert ctx is not None and ctx.reporting_after_exit is None and ctx.wrong_direction


def test_a_real_exit_25NSE_then_15_12G_nothing_after_no_ticker_is_the_wrong_direction():
    ctx = succession_context(
        _doc(
            [
                ("15-12G", "2026-03-23"),
                ("25-NSE", "2026-03-12"),
                ("8-K", "2026-03-02"),
                ("8-K12B", "2025-09-15"),
                ("10-Q", "2025-08-14"),
            ],
            tickers=[],
        )
    )
    assert ctx is not None and ctx.wrong_direction and ctx.reporting_after_exit is None
    assert ctx.latest_exit is not None and ctx.latest_exit.form == "15-12G"


def test_a_fresh_exit_with_the_last_10Q_before_it_keeps_the_flag_up_while_the_ticker_is_listed():
    """Exit form 16 days before the pass, the last 10-Q before it: no report due yet, so it stays loud."""
    ctx = succession_context(
        _doc(
            [("25", "2026-11-23"), ("10-Q", "2026-11-06"), ("8-K12B", "2026-10-01")],
            tickers=_TICK,
        )
    )
    assert ctx is not None and ctx.wrong_direction


@pytest.mark.parametrize(
    "tickers", [[], [""], None, _UNSET], ids=["none", "blank", "null", "absent"]
)
def test_reports_continue_but_no_ticker_listed_or_unknown_keeps_the_flag_up(tickers):
    ctx = succession_context(
        _doc(
            [("10-Q", "2023-04-28"), ("25", "2023-02-10"), ("8-K12B", "2023-02-09")],
            tickers=tickers,
        )
    )
    assert ctx is not None and ctx.reporting_after_exit is None and ctx.wrong_direction


@pytest.mark.parametrize("amendment", ["10-K/A", "10-Q/A", "20-F/A"])
def test_an_amendment_alone_after_the_exit_form_does_not_stand_the_flag_down(amendment):
    ctx = succession_context(
        _doc(
            [(amendment, "2023-04-28"), ("25", "2023-02-10"), ("8-K12B", "2023-02-09")],
            tickers=_TICK,
        )
    )
    assert ctx is not None and ctx.reporting_after_exit is None and ctx.wrong_direction


def test_a_partial_recent_list_keeps_the_flag_up():
    """Fewer filing dates than forms: which exit form is newest, and what came after it, cannot be known."""
    doc = _reorg()
    doc["filings"]["recent"]["filingDate"].pop()
    ctx = succession_context(doc)
    assert ctx is not None and ctx.exit_filing is not None and ctx.wrong_direction


def test_an_exit_form_with_an_unreadable_date_keeps_the_flag_up():
    doc = _doc(
        [("10-Q", "2023-04-28"), ("25", ""), ("15-12B", "2023-02-10"), ("8-K12B", "2023-02-09")],
        tickers=_TICK,
    )
    ctx = succession_context(doc)
    assert ctx is not None and ctx.exit_filing is not None and ctx.wrong_direction


def test_a_new_CIK_successor_with_an_old_exit_form_and_later_reports_stands_the_flag_down():
    """A real successor on a NEW CIK (8-K12B, no history before it) that later retired a class (Form 25) and kept
    filing 10-Qs: rule 3 stands down and rule 2 finds no earlier history (the row falls to rule 1).
    """
    ctx = succession_context(
        _doc(
            [
                ("10-Q", "2025-05-09"),
                ("10-K", "2025-03-03"),
                ("25", "2024-11-15"),
                ("10-Q", "2024-11-08"),
                ("8-K12B", "2024-07-01"),
                ("S-4", "2024-03-15"),
            ],
            tickers=_TICK,
        )
    )
    assert ctx is not None and not ctx.wrong_direction and ctx.own_history is None
    assert ctx.reporting_after_exit is not None and ctx.reporting_after_exit.form == "10-K"
