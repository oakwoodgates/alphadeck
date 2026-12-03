"""The one-company pick list (S32): order and labels only, never a pick, never a changed candidate set.

Pure: rows are built in memory. Every ticker, company name and CIK here is invented (the CIKs are ``00019900xx``
placeholders); each set keeps the SHAPE of a real case in the SEC company file: dash-letter share classes, a
dual-class Nasdaq issuer, plain-ticker tracking stocks under one CIK, an ADR beside its F-suffix foreign ordinary, a
SPAC unit and warrant, a plain-ticker preferred and warrant. The rule under test: a label needs a positive reading of
the SEC ticker form, and where the form can't tell the label is "other" and nothing is put first as the common (a
flag beats a wrong value marked correct).
"""

from __future__ import annotations

import uuid
from collections import Counter

from db.session import DEFAULT_TENANT_ID
from domain.security import Security
from securities.sec_tickers import line_form
from workbench.pick_list import line_kinds, one_company_cik, order_one_company


def _row(ticker: str, cik: str | None, name: str, exchange: str | None = None) -> Security:
    return Security(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        ticker=ticker,
        name=name,
        cik=cik,
        exchange=exchange,
    )


def _rows(cik: str, name: str, *lines: tuple[str, str | None]) -> list[Security]:
    """Exact-name rows as ``exact_name_matches`` returns them: alphabetical by ticker."""
    return sorted((_row(t, cik, name, e) for t, e in lines), key=lambda s: s.ticker or "")


def _by_ticker(rows: list[Security], kinds: dict) -> dict[str, str]:
    return {s.ticker: kinds.get(s.id) for s in rows}


def _ids(rows: list[Security]) -> Counter:
    return Counter(s.id for s in rows)


_HARBOR = ("0001990001", "Harborline Shipping Inc.")


# --- the sets the operator named --------------------------------------------------------------------------------


def test_common_preferred_and_warrant_puts_the_common_first():
    """A NYSE issuer with its common XHBR, a Series B preferred XHBR-PB and warrants XHBR-WS. The only plain line is
    the common, so it goes first, labeled common; the others say what they are."""
    exact = _rows(*_HARBOR, ("XHBR-PB", "NYSE"), ("XHBR-WS", "NYSE"), ("XHBR", "NYSE"))
    ordered, kinds, note = order_one_company(exact, [])
    assert [s.ticker for s in ordered] == ["XHBR", "XHBR-PB", "XHBR-WS"]
    assert _by_ticker(ordered, kinds) == {
        "XHBR": "common",
        "XHBR-PB": "preferred",
        "XHBR-WS": "warrant",
    }
    assert note is not None and "common line is listed first" in note and "0001990001" in note


def test_spac_common_unit_and_warrant():
    """A SPAC on Nasdaq (the unit and the warrant listed BEFORE the common, as the SEC file sometimes does): the
    common goes first, then the unit, then the warrant."""
    exact = _rows(
        "0001990002",
        "Quarry Acquisition Corp",
        ("QRYAU", "Nasdaq"),
        ("QRYA", "Nasdaq"),
        ("QRYAW", "Nasdaq"),
    )
    ordered, kinds, _note = order_one_company(exact, [])
    assert [s.ticker for s in ordered] == ["QRYA", "QRYAU", "QRYAW"]
    assert [kinds[s.id] for s in ordered] == ["common", "unit", "warrant"]


def test_nasdaq_dual_class_is_never_common_and_neither_goes_first():
    """A dual-class Nasdaq issuer (DLCO and DLCOL, a fifth-letter class): the ticker form can't tell a class from a
    tracker or another listing, so both read "other", neither is called common, and the order is the given ticker
    order (no class favored; ``is_primary`` would have picked one by SEC file order)."""
    exact = _rows("0001990003", "Dualco Inc.", ("DLCOL", "Nasdaq"), ("DLCO", "Nasdaq"))
    ordered, kinds, note = order_one_company(exact, [])
    assert [s.ticker for s in ordered] == ["DLCO", "DLCOL"]
    assert set(kinds.values()) == {"other"}
    assert note is not None and "none is listed first" in note and "tracking stocks" in note


def test_nyse_dash_class_pair_reads_as_share_classes():
    """NYSE dash-letter classes (XMPL-A, XMPL-B), and a bare class A beside its dash-letter class B (KLMN, KLMN-B):
    the SEC's class form is a positive reading, and the bare ticker it extends is a class too. No line is the
    common."""
    xmpl = _rows("0001990004", "Example Holdings Inc", ("XMPL-A", "NYSE"), ("XMPL-B", "NYSE"))
    ordered, kinds, note = order_one_company(xmpl, [])
    assert [s.ticker for s in ordered] == ["XMPL-A", "XMPL-B"]
    assert set(kinds.values()) == {"share_class"}
    assert note is not None and "share classes" in note and "none is listed first" in note

    klmn = _rows("0001990005", "Kelmont Homes Corp", ("KLMN", "NYSE"), ("KLMN-B", "NYSE"))
    _ordered, kinds, _note = order_one_company(klmn, [])
    assert set(kinds.values()) == {"share_class"}


_TRACKERS = ("TRKA", "TRKB", "TRKC", "TRMA", "TRMK")


def test_tracking_stocks_under_one_cik_are_never_common():
    """Tracking stocks: several economically different plain-ticker stocks under one CIK. None may be labeled
    common and none may be favored: every line reads "other", in the given ticker order."""
    exact = _rows("0001990006", "Tracker Media Corp", *[(t, "Nasdaq") for t in _TRACKERS])
    ordered, kinds, note = order_one_company(exact, [])
    assert [s.ticker for s in ordered] == [s.ticker for s in exact]  # unchanged order
    assert "common" not in kinds.values()
    assert set(kinds.values()) == {"other"}
    assert note is not None and "5 of them read as plain shares" in note


def test_unknown_lines_say_other_never_a_guess():
    """A NYSE preferred (NGRT-PA) beside two OTC lines (NGRL, NGRP): the form names the preferred and can't read
    the two OTC lines, so they say "other" and nothing is listed first as the common."""
    exact = _rows(
        "0001990007",
        "Northgate Realty Income",
        ("NGRT-PA", "NYSE"),
        ("NGRL", "OTC"),
        ("NGRP", "OTC"),
    )
    ordered, kinds, note = order_one_company(exact, [])
    assert _by_ticker(ordered, kinds) == {"NGRT-PA": "preferred", "NGRL": "other", "NGRP": "other"}
    assert [s.ticker for s in ordered] == [
        "NGRL",
        "NGRP",
        "NGRT-PA",
    ]  # the share lines, then the preferred
    assert note is not None and "listed first as the common" in note


def test_adr_beside_its_foreign_ordinary_is_not_called_common():
    """A Nasdaq ADR (XOPT) beside its OTC F-suffix foreign ordinary (XOPTF): two plain lines, so neither is the
    common."""
    exact = _rows("0001990008", "Example Optics NV", ("XOPT", "Nasdaq"), ("XOPTF", "OTC"))
    _ordered, kinds, _note = order_one_company(exact, [])
    assert set(kinds.values()) == {"other"}


def test_plain_ticker_preferred_and_warrant_are_never_misread_as_common():
    """A Nasdaq issuer whose class B, preferred and warrant all carry plain five-letter tickers (XFD, XFDBB, XFDBP,
    XFDBW; no XFDB line, so the W is not a sibling suffix). The form can't tell them apart: all four read "other",
    none is called common, and none goes first."""
    exact = _rows(
        "0001990013",
        "Example Foods Inc.",
        ("XFD", "Nasdaq"),
        ("XFDBB", "Nasdaq"),
        ("XFDBP", "Nasdaq"),
        ("XFDBW", "Nasdaq"),
    )
    ordered, kinds, note = order_one_company(exact, [])
    assert set(kinds.values()) == {"other"}
    assert [s.ticker for s in ordered] == ["XFD", "XFDBB", "XFDBP", "XFDBW"]
    assert note is not None and "none is listed first" in note


# --- the guards: only one company, only a permutation --------------------------------------------------------


def test_homonyms_across_companies_are_left_exactly_as_given():
    """Two companies sharing a name: not one company, so no label, no note, and the order is untouched."""
    exact = [_row("KSTR", "0001990009", "Kestrel"), _row("KSTT", "0001990010", "Kestrel")]
    net = [_row("KSTX", "0001990011", "Kestrel Extra")]
    ordered, kinds, note = order_one_company(exact, net)
    assert ordered == [*exact, *net] and kinds == {} and note is None


def test_a_row_without_a_cik_is_not_one_company():
    exact = [_row("XLKE", None, "Example Lake Corp"), _row("XLKEW", None, "Example Lake Corp")]
    assert one_company_cik(exact) is None
    ordered, kinds, note = order_one_company(exact, [])
    assert ordered == exact and kinds == {} and note is None


def test_a_single_exact_row_is_not_one_company():
    assert one_company_cik([_row("XHBR", *_HARBOR)]) is None


def test_the_net_keeps_its_order_after_the_company_and_the_list_is_a_permutation():
    """The ranked substring net stays after the company's lines in its own order; the result holds exactly the
    rows it was given (no row added, dropped or cut: the candidate set and the pick cap are untouched, #9).
    """
    exact = _rows(*_HARBOR, ("XHBR-WS", "NYSE"), ("XHBR", "NYSE"), ("XHBR-PB", "NYSE"))
    net = [
        _row("XHBN", _HARBOR[0], "Harborline Shipping Inc. old name", "NYSE"),  # a same-CIK net row
        _row("XHBG", "0001990012", "Harbor Gate Systems", "Nasdaq"),
    ]
    ordered, kinds, _note = order_one_company(exact, net)
    assert _ids(ordered) == _ids([*exact, *net]) and len(ordered) == len(exact) + len(net)
    assert ordered[len(exact) :] == net  # the net, in its own order
    # the same-CIK net row is labeled, and a second plain line means no line is the common
    assert kinds[net[0].id] == "other" and "common" not in kinds.values()
    assert net[1].id not in kinds


def test_a_line_with_no_ticker_reads_other():
    rows = [_row("XHBR", *_HARBOR), _row("", *_HARBOR)]
    rows[1] = rows[1].model_copy(update={"ticker": None})
    kinds = line_kinds(rows)
    assert kinds[rows[1].id] == "other" and kinds[rows[0].id] == "common"


# --- the shared ticker-form reader (the canonical-primary rank reads it too) ---------------------------------


def test_line_form_reads_the_sec_conventions():
    assert line_form("XPRF-PA", ["XPRF"]) == "preferred"
    assert line_form("QRYAW", ["QRYA", "QRYAU"]) == "warrant"
    assert line_form("XHBR-WS", ["XHBR"]) == "warrant"
    assert line_form("QRYAU", ["QRYA"]) == "unit"
    assert line_form("XUNT.U", ["XUNT"]) == "unit"
    assert line_form("XABCR", ["XABC"]) == "right"
    assert line_form("XMPL-B", ["XMPL-A"]) == "class"
    assert line_form("XVOT-V", ["XVOT"]) == "class"
    # sibling-relative: a ticker ending in W reads as a warrant only beside its base, and a lone dash-W/U/R is
    # never a class
    assert line_form("XQVW", ["XQV"]) == "warrant"
    assert line_form("XQVW", []) == "plain"
    assert line_form("XQZW-W", []) == "plain"
    assert line_form("DLCOL", ["DLCO"]) == "plain"
    assert line_form("TRKA", ["TRKB", "TRMA"]) == "plain"
