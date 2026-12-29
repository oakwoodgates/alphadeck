"""The tail-sweep line parser (``discovery_v2._parse_tail_sweep_lines``): direct input, no DB, no model.

Invariant #9: a bullet line the parser cannot read is never skipped. It becomes an unresolved name with its raw
line kept, and it is counted. Company names and tickers here are made up.
"""

from __future__ import annotations

import pytest

from workbench.discovery_v2 import _parse_tail_sweep_lines, _parse_unbulleted_lines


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


def _loose(text, known=()):
    return _parse_unbulleted_lines(text, known)


@pytest.mark.parametrize(
    "line, name, ticker, listing, role",
    [
        ("Acme Bio (ACMB) — makes widgets", "Acme Bio", "ACMB", None, "makes widgets"),
        ("**Acme Bio (ACMB):** makes widgets", "Acme Bio", "ACMB", None, "makes widgets"),
        ("Acme Bio (NASDAQ: ACMB), a widget maker.", "Acme Bio", "ACMB", None, "a widget maker."),
        (
            "Acme Bio (formerly Beta Bio) (ACMB) - makes widgets",
            "Acme Bio (formerly Beta Bio)",
            "ACMB",
            None,
            "makes widgets",
        ),
        ("Acme Bio (ACMB) (ADR)", "Acme Bio", None, "ACMB", None),
        ("Acme Bio (ACMB)", "Acme Bio", None, "ACMB", None),
        ("Acme Bio (NASDAQ: ACMB).", "Acme Bio", None, "ACMB", None),
        ("**Small widget reactors (ACMB):**", "Small widget reactors", None, "ACMB", None),
        ("Acme Bio (ACMB) —", "Acme Bio", None, "ACMB", None),
        (
            "Acme Bio (NO US TICKER) — private; makes widgets",
            "Acme Bio",
            None,
            "NO US TICKER",
            "private; makes widgets",
        ),
        ("Acme Bio (TSX: ABQ)", "Acme Bio", None, "TSX: ABQ", None),
        ("Acme Bio (ABQ, TSX)", "Acme Bio", None, "TSX: ABQ", None),
        ("| Acme Bio | ACMB | makes widgets |", "Acme Bio", "ACMB", None, "makes widgets"),
        ("| 1 | Acme Bio | ACMB | widgets |", "Acme Bio", "ACMB", None, "widgets"),
        ("| Foreign | Acme Bio | ACMB |", "Foreign · Acme Bio", "ACMB", None, None),
        ("| Acme Bio | ACMB | private label maker |", "Acme Bio", "ACMB", None, None),
        ("| Acme Bio | TSX: ABQ | widgets |", "Acme Bio", None, "TSX: ABQ", "widgets"),
        ("| Acme Bio | private | widgets |", "Acme Bio", None, "private", "widgets"),
    ],
)
def test_a_company_line_with_no_bullet_is_an_entry_with_its_raw_line(
    line, name, ticker, listing, role
):
    assert _parse_tail_sweep_lines(line) == ([], [])
    (e,) = _loose(line)
    assert (e.name, e.ticker, e.listing) == (name, ticker, listing)
    assert e.raw == line and e.unread is False
    if role is not None:
        assert e.role == role


@pytest.mark.parametrize(
    "line",
    [
        "",
        "Foreign companies (ADR)",
        "Brand-new listings (IPO):",
        "Mentioned for completeness (private):",
        "Mentioned for completeness (status: private):",
        "Acme Bio (NO US TICKER)",  # the known limit: a marker alone reads as a heading
        "Nothing new in this corner.",
        "The sweep of brand-new listings turned up no names that were not (ACMB) already there",
        "| Company | Ticker | Role |",
        "|---|---|---|",
        "- Acme Bio (ACMB) — makes widgets",  # a bullet: the parser's own
    ],
)
def test_a_heading_a_sentence_or_a_bullet_is_not_an_unbulleted_company(line):
    assert _loose(line) == []


def test_an_unbulleted_company_is_read_once_and_never_when_the_run_has_it():
    text = "Acme Bio (ACMB) — one\nAcme Bio (ACMB) — two\nZeta Quorn (ZQL) — three"
    assert [e.raw for e in _loose(text, ["zql"])] == ["Acme Bio (ACMB) — one"]
    assert _loose(None) == []


def test_a_heading_with_a_symbol_never_hides_the_company_that_has_it():
    head, line = "Small widget reactors (ACMB):", "Acme Bio (ACMB) — makes widgets"
    assert [(e.name, e.ticker) for e in _loose(f"{head}\n{line}")] == [
        ("Small widget reactors", None),
        ("Acme Bio", "ACMB"),
    ]
    assert _loose(head, ["ACMB"]) == []  # the run already has the symbol


def test_two_symbols_in_a_table_row_are_unread_and_never_a_ticker():
    (e,) = _loose("| Acme Bio | TSX | ABQ | widgets |")
    assert e.unread and e.ticker is None  # taking either would guess an identity (invariant #11)
    assert e.name == "Acme Bio · TSX · ABQ" and e.raw == "| Acme Bio | TSX | ABQ | widgets |"


def test_a_tables_header_decides_the_symbol():
    head = "| Company | Exchange | Ticker | Role |\n|---|---|---|---|\n"
    (e,) = _loose(head + "| Acme Bio | NASDAQ | ACMB | widgets |")
    assert (e.ticker, e.unread) == ("ACMB", False)
    (e,) = _loose(head + "| Acme Bio | ZZX | — | widgets |")  # the ticker cell holds none
    assert e.ticker is None and e.unread
    # the header rules its own table only
    assert _loose(head + "\n| Beta Bio | ZZX | BTAB | x |")[0].unread
    (e,) = _loose("| Ticker | Company |\n|---|---|\n| ACMB | Acme Bio |")
    assert (e.name, e.ticker) == ("Acme Bio", "ACMB")


# --- a line that names several companies --------------------------------------------------------------------


def _read(text):
    """Every entry of a reply, bullets first, as ``(name, ticker or listing, role)``."""
    entries = _parse_tail_sweep_lines(text)[0]
    entries += _parse_unbulleted_lines(text, [e.ticker for e in entries if e.ticker])
    return [(e.name, e.ticker or e.listing, e.role) for e in entries]


ABC = [
    ("Acme Bio", "ACMB", "widgets"),
    ("Beta Bio", "BETB", "widgets"),
    ("Gamma", "GMMB", "widgets"),
]
AB = ABC[:2]


@pytest.mark.parametrize(
    "line, before, expected",
    [
        # ``before`` is the symbol the line gave when it made one entry; it must still be read
        ("- Acme Bio (ACMB), Beta Bio (BETB) and Gamma (GMMB) — widgets", "GMMB", ABC),
        ("Acme Bio (ACMB), Beta Bio (BETB) and Gamma (GMMB) — widgets", "ACMB", ABC),
        ("- Acme Bio (ACMB); Beta Bio (BETB) — widgets", "BETB", AB),
        ("- Acme Bio (ACMB) & Beta Bio (BETB): widgets", "BETB", AB),
        ("- Acme Bio (ACMB) / Beta Bio (NASDAQ: BETB) — widgets", "BETB", AB),
        ("Acme Bio (ACMB) and Beta Bio (BETB) — widgets", "BETB", AB),
        ("- Acme Bio (ACMB) (ADR), and Beta Bio (BETB) (ADR) — widgets", "BETB", AB),
        ("| Acme Bio (ACMB), Beta Bio (BETB) | widgets |", None, AB),
        ("| 1 | Acme Bio (ACMB) and Beta Bio (BETB) | widgets |", None, AB),
        (
            "- Acme Bio (ACMB), Beta Bio (TSX: ABQ), Gamma (NO US TICKER) — widgets",
            "NO US TICKER",
            [ABC[0], ("Beta Bio", "TSX: ABQ", "widgets"), ("Gamma", "NO US TICKER", "widgets")],
        ),
        (
            "- Acme Bio (ACMB) — widgets; Beta Bio (BETB) — gadgets",
            "ACMB",
            [ABC[0], ("Beta Bio", "BETB", "gadgets")],
        ),
        (
            "Acme Bio (ACMB) — widgets; and Beta Bio (TSX: ABQ) — gadgets",
            "ACMB",
            [ABC[0], ("Beta Bio", "TSX: ABQ", "gadgets")],
        ),
        (
            "- Acme Bio (ACMB), Beta (UK) Ltd (BETB) — widgets",
            "BETB",
            [ABC[0], ("Beta (UK) Ltd", "BETB", "widgets")],
        ),
        # no role on a line with no bullet: the first binds as before, the other is evidence only
        (
            "Acme Bio (ACMB), Beta Bio (BETB)",
            "ACMB",
            [("Acme Bio", "ACMB", "Beta Bio"), ("Beta Bio", "BETB", None)],
        ),
    ],
)
def test_every_company_a_line_names_is_an_entry(line, before, expected):
    read = _read(line)
    assert read == expected
    assert before is None or before in [symbol for _, symbol, _ in read]


def test_a_second_company_on_a_line_with_no_role_never_binds():
    first, second = _loose("Acme Bio (ACMB), Beta Bio (BETB)")
    assert first.ticker == "ACMB"
    assert (second.ticker, second.listing) == (None, "BETB")


@pytest.mark.parametrize(
    "line, name, symbol",
    [
        ("- Acme (AIQ), Inc. (ACMB) — x", "Acme (AIQ), Inc.", "ACMB"),
        ("- Acme Bio (ACMB), Class B (ACMC) — x", "Acme Bio (ACMB), Class B", "ACMC"),
        ("- Acme Bio (ACMB) / ADR (ACMY) — x", "Acme Bio (ACMB) / ADR", "ACMY"),
        ("- Acme Bio (ACMB), Foreign Line (ADR) — x", "Acme Bio , Foreign Line", "ACMB"),
        ("- Acme Bio (ACMB) — a partner of Beta Bio (BETB)", "Acme Bio", "ACMB"),
        ("- Acme Bio (ACMB) — widgets; supplies Beta Bio (BETB) — gadgets", "Acme Bio", "ACMB"),
        ("- Acme Bio (ACMB) — widgets; Beta Bio (BETB) buys them", "Acme Bio", "ACMB"),
        # the known limits: one symbol list for several names
        ("- Acme and Beta (ACMB, BETB) — x", "Acme and Beta", "BETB: ACMB"),
        ("- Acme and Beta (ACMB / BETB) — x", "Acme and Beta", "ACMB"),
        ("- Acme Bio (ACMB) (ACMBF) — x", "Acme Bio (ACMB)", "ACMBF"),
    ],
)
def test_one_companys_line_is_not_split(line, name, symbol):
    e, _ = _one(line)
    assert (e.name, e.ticker or e.listing) == (name, symbol)


def test_a_repeated_ticker_is_one_entry_with_both_roles():
    (e,), _ = _parse_tail_sweep_lines("- Acme Bio (ACMB) — one\n- Acme (ACMB) — two")
    assert (e.name, e.role) == ("Acme Bio", "one; two")
    (e,) = _loose("Acme Bio (ACMB) — one\nAcme (ACMB) — two")
    assert (e.name, e.role) == ("Acme Bio", "one; two")


def test_one_name_with_no_ticker_keeps_the_text_of_every_line():
    (e,), _ = _parse_tail_sweep_lines(
        "- Acme Bio (TSX: ABQ) — one\n- acme bio (ASX: ABZ) — two\n- Acme Bio (PRIVATE) — one"
    )
    assert (e.listing, e.role) == ("TSX: ABQ; ASX: ABZ; PRIVATE", "one; two")
    (e,) = _loose("Acme Bio (TSX: ABQ) — one\nAcme Bio (ASX: ABZ) — two")
    assert (e.listing, e.role) == ("TSX: ABQ; ASX: ABZ", "one; two")
    assert e.line == "Acme Bio (TSX: ABQ) — one / Acme Bio (ASX: ABZ) — two"
