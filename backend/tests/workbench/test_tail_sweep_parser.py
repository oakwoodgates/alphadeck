"""The tail-sweep line parser (``discovery_v2._parse_tail_sweep_lines``): direct input, no DB, no model.

Invariant #9: a bullet line the parser cannot read is never skipped. It becomes an unresolved name with its raw
line kept, and it is counted. Company names and tickers here are made up.
"""

from __future__ import annotations

import pytest

from workbench.discovery_v2 import _parse_tail_sweep_lines, _tail_lines_left_out


def _one(line: str):
    entries, unparsed = _parse_tail_sweep_lines(line)
    assert len(entries) == 1, entries
    return entries[0], unparsed


@pytest.mark.parametrize(
    "line, name, ticker, role",
    [
        ("- Acme Bio (ACMB) — makes widgets", "Acme Bio", "ACMB", "makes widgets"),
        ("- Acme Bio (NASDAQ: ACMB) — makes widgets", "Acme Bio", "ACMB", "makes widgets"),
        ("- Acme Bio (NYSE:ACMB) — makes widgets", "Acme Bio", "ACMB", "makes widgets"),
        ("- Acme Bio (OTC: ACMBF) — makes widgets", "Acme Bio", "ACMBF", "makes widgets"),
        ("- Acme Bio (ADR: ACMY) — makes widgets", "Acme Bio", "ACMY", "makes widgets"),
        ("- Acme Bio (ACMB, NASDAQ) — makes widgets", "Acme Bio", "ACMB", "makes widgets"),
        ("- Acme Bio (NYSE American: ACMB) – makes widgets", "Acme Bio", "ACMB", "makes widgets"),
        ("- Zeta-Quorn Labs (ZQL) — makes widgets", "Zeta-Quorn Labs", "ZQL", "makes widgets"),
        ("- Zeta-Quorn Labs (ZQL) – en dash role", "Zeta-Quorn Labs", "ZQL", "en dash role"),
        ("- Zeta-Quorn Labs (ZQL): colon role", "Zeta-Quorn Labs", "ZQL", "colon role"),
        ("- Zeta-Quorn Labs (ZQL) - hyphen role", "Zeta-Quorn Labs", "ZQL", "hyphen role"),
        ("* **Acme Bio** (ACMB) — bold name", "Acme Bio", "ACMB", "bold name"),
        ("1. Acme Bio (ACMB) — numbered", "Acme Bio", "ACMB", "numbered"),
        ("- Acme Bio (ACM.B) — share class", "Acme Bio", "ACM.B", "share class"),
        ("- Acme Bio (ACMB)", "Acme Bio", "ACMB", None),
        ("- Acme Bio (NASDAQ: ACMB; TSX: ACM) — dual", "Acme Bio", "ACMB", "dual"),
        ("- Acme Bio (NASDAQ: ACMB, TSX: ACM) — dual", "Acme Bio", "ACMB", "dual"),
    ],
)
def test_ticker_forms_parse(line, name, ticker, role):
    e, unparsed = _one(line)
    assert (e.name, e.ticker, e.role) == (name, ticker, role)
    assert e.raw is None and unparsed == []


@pytest.mark.parametrize("marker", ["PRIVATE", "DELISTED", "NO US TICKER", "private", "N/A"])
def test_no_ticker_markers_are_no_ticker(marker):
    e, unparsed = _one(f"- Quill Grove Labs ({marker}) — supplies parts")
    assert e.name == "Quill Grove Labs" and e.ticker is None
    assert e.listing == marker and e.role == "supplies parts"
    assert unparsed == []  # a stated marker is the format, not a parse failure


def test_marker_after_the_role_still_splits_name_and_role():
    e, _ = _one("- Quill Grove Labs — supplies parts (PRIVATE)")
    assert (e.name, e.ticker, e.role, e.listing) == (
        "Quill Grove Labs",
        None,
        "supplies parts",
        "PRIVATE",
    )


def test_a_non_us_listing_is_kept_as_evidence_never_bound():
    """A symbol under a non-US exchange is another market's symbol: binding it to a US row of the same symbol
    would guess an identity (#11). It stays a name with no ticker and the listing kept."""
    e, unparsed = _one("- Norrland Minerals (TSX: NRM) — refiner")
    assert e.ticker is None and e.listing == "TSX: NRM" and e.name == "Norrland Minerals"
    assert unparsed == []


def test_a_hyphenated_name_is_not_cut_at_its_hyphen():
    e, _ = _one("- Bio-Quorn Holdings (BQH) — x")
    assert e.name == "Bio-Quorn Holdings" and e.ticker == "BQH"


def test_heading_and_prose_lines_are_ignored():
    entries, unparsed = _parse_tail_sweep_lines(
        "## Foreign ADRs\nForeign ADRs:\nNothing new in this corner.\n- Acme Bio (ACMB) — x\n---"
    )
    assert [e.name for e in entries] == ["Acme Bio"] and unparsed == []


def test_a_garbage_bullet_is_kept_unresolved_and_counted():
    raw = "- some partner of a larger group (ticker unclear, maybe OTC) — clinic network"
    entries, unparsed = _parse_tail_sweep_lines(f"- Acme Bio (ACMB) — x\n{raw}")
    assert len(entries) == 2
    g = entries[1]
    assert g.ticker is None and g.raw == raw and g.name == "some partner of a larger group"
    assert unparsed == [raw]


def test_a_bullet_with_no_parenthetical_is_kept_and_counted():
    entries, unparsed = _parse_tail_sweep_lines("- Acme Bio — makes widgets")
    (e,) = entries
    assert (e.name, e.ticker, e.role) == ("Acme Bio", None, "makes widgets")
    assert unparsed == ["- Acme Bio — makes widgets"]


def test_a_long_unparsed_line_is_clipped():
    raw = "- " + "word " * 100
    entries, unparsed = _parse_tail_sweep_lines(raw)
    assert len(unparsed[0]) == 200 and entries[0].raw == unparsed[0]
    assert len(entries[0].name) <= 120


def test_dedup_by_ticker_then_name():
    entries, _ = _parse_tail_sweep_lines(
        "- Acme Bio (ACMB) — x\n- Acme Biosciences (NASDAQ: ACMB) — y\n- Quill (PRIVATE)\n- quill (DELISTED)"
    )
    assert [(e.name, e.ticker) for e in entries] == [("Acme Bio", "ACMB"), ("Quill", None)]


def test_the_last_parenthetical_before_the_separator_is_the_ticker():
    e, _ = _one("- Acme Bio (ADR) (ACMY) — x")
    # the type label beside the ticker is dropped from the name too, so the name can match the master's
    assert (e.name, e.ticker) == ("Acme Bio", "ACMY")


@pytest.mark.parametrize("sym", ["NA", "USA", "IPO", "ADR", "ETF", "NONE"])
def test_a_short_upper_case_word_is_a_ticker_as_at_base(sym):
    """Listed US symbols (NA, USA, IPO are) bind as tickers, as the base parser bound them; no word is refused."""
    e, unparsed = _one(f"- Nano Labs ({sym}) — x")
    assert e.ticker == sym and unparsed == []


@pytest.mark.parametrize(
    "line, name, ticker",
    [
        ("- Acme Robotics (AI) (ACMB) — x", "Acme Robotics (AI)", "ACMB"),
        ("- Acme (UK) Ltd (ACMB)", "Acme (UK) Ltd", "ACMB"),
        ("- Acme (private until its listing) (ACMB)", "Acme (private until its listing)", "ACMB"),
    ],
)
def test_an_earlier_label_parenthetical_stays_in_the_name(line, name, ticker):
    e, unparsed = _one(line)
    assert (e.name, e.ticker) == (name, ticker) and unparsed == []


@pytest.mark.parametrize(
    "line",
    [
        "- Acme (ACMB) (ADR) — x",
        "- Acme (ACMB) (ADR)",
        "- Acme (ADR) (ACMB) — x",
        "- Acme (NASDAQ: ACMB) (ADS) — x",
        "- Acme (ACMB) (ETF) — x",
    ],
)
def test_a_type_label_beside_a_ticker_never_becomes_the_ticker(line):
    """``(ADR)`` after the real ticker used to win as the LAST parenthetical, so ACMB was never looked up and a
    listed symbol ADR would have bound another company (#11). Beside another ticker a type label is dropped.
    """
    e, unparsed = _one(line)
    assert (e.name, e.ticker) == ("Acme", "ACMB") and unparsed == []


def test_a_type_label_standing_alone_still_binds_as_at_base():
    e, unparsed = _one("- Acme Holdings (ADR) — x")
    assert (e.name, e.ticker) == ("Acme Holdings", "ADR") and unparsed == []


def test_a_ticker_only_after_the_separator_is_never_bound():
    """It could name another company in the role (#11): the line stays unread, its raw text kept."""
    raw = "- Acme Clinics — a partner of Beta Holdings (BETA)"
    e, unparsed = _one(raw)
    assert e.ticker is None and e.name == "Acme Clinics" and e.raw == raw and unparsed == [raw]


def test_a_lowercase_none_is_unread_not_a_ticker():
    e, unparsed = _one("- Quill Labs (None) — x")
    assert e.ticker is None and len(unparsed) == 1


def test_duplicate_unread_lines_count_once():
    entries, unparsed = _parse_tail_sweep_lines("- Quill Labs — one\n- Quill Labs — two")
    assert len(entries) == 1 and len(unparsed) == 1


def test_empty_input():
    assert _parse_tail_sweep_lines(None) == ([], [])
    assert _parse_tail_sweep_lines("   ") == ([], [])


def test_the_prompt_states_the_format_the_parser_reads():
    """The prompt's own format lines parse cleanly: the stated marker is a no-ticker marker, not a ticker."""
    from llm.prompt_loader import load_prompt

    p = load_prompt("tail_sweep")
    assert "- Company Name (TICKER) — one-line role" in p
    assert "(NO US TICKER)" in p
    e, unparsed = _one("- Company Name (NO US TICKER) — private; one-line role")
    assert e.ticker is None and e.listing == "NO US TICKER" and unparsed == []


@pytest.mark.parametrize(
    "line",
    [
        "Acme Bio (ACMB) — makes widgets",
        "**Acme Bio (ACMB):** makes widgets",
        "Acme Bio (NASDAQ: ACMB), a widget maker.",
        "Acme Bio (formerly Beta Bio) (ACMB) - makes widgets",
        "Acme Bio (ACMB) (ADR)",
        "Acme Bio (NO US TICKER) — private; makes widgets",
        "| Acme Bio | ACMB | makes widgets |",
    ],
)
def test_a_company_line_with_no_bullet_is_named_and_makes_no_entry(line):
    assert _parse_tail_sweep_lines(line) == ([], [])
    assert _tail_lines_left_out(line, []) == [line]


@pytest.mark.parametrize(
    "line",
    [
        "",
        "Foreign companies (ADR)",
        "Brand-new listings (IPO):",
        "Mentioned for completeness (private):",
        "Nothing new in this corner.",
        "The sweep of brand-new listings turned up no names that were not (ACMB) already there",
        "| Company | Ticker | Role |",
        "|---|---|---|",
        "- Acme Bio (ACMB) — makes widgets",  # a bullet: the parser's own
    ],
)
def test_a_heading_a_sentence_or_a_bullet_is_not_a_left_out_line(line):
    assert _tail_lines_left_out(line, []) == []


def test_a_left_out_company_is_named_once_and_never_when_the_run_has_it():
    text = "Acme Bio (ACMB) — one\nAcme Bio (ACMB) — two\nZeta Quorn (ZQL) — three"
    assert _tail_lines_left_out(text, ["zql"]) == ["Acme Bio (ACMB) — one"]
    assert _tail_lines_left_out(None, []) == []
