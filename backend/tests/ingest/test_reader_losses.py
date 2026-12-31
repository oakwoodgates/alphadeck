"""What each SEC filing reader leaves out is counted, and its reading is the same with and without the count.

Fixtures are recorded filings already in the repo, or made-up text and XML.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest

from ingest.edgar import ads_ratio, annual_shares, inline_xbrl, nport, statement_sources
from ingest.edgar import extract as ex
from ingest.edgar import interim_6k as i6
from ingest.edgar.annual_runway import extract_annual_runway
from ingest.edgar.form4 import ingest_form4
from ingest.edgar.form4a import ingest_amendments, ingest_form4a
from ingest.edgar.schedule13 import ingest_schedule13, parse_structured_cover
from ingest.edgar.split_filing import FilingDocument, extract_split, extract_split_screened
from skips.kinds import (
    CASH_PART_UNREAD,
    FORM4_ROWS_UNDATED,
    FORM4A_SUPERSEDE_UNDATED,
    SCHEDULE13_STAKE_UNREAD,
    SHARE_COUNT_PART_UNREAD,
)
from skips.tally import Skip, SkipTally

_FX = Path(__file__).resolve().parent.parent / "fixtures"
_FORM4 = (_FX / "edgar" / "form4_sample.xml").read_text(encoding="utf-8")
_COVER = (_FX / "schedule13" / "cmps_schedule13da_primary_doc.xml").read_text(encoding="utf-8")
_ACC = "0000000000-26-000001"


def _tally() -> SkipTally[Skip]:
    return SkipTally()


def _rows(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_insider_txn")
        return cur.fetchone()["n"]


# --- Form 4 and 4/A ----------------------------------------------------------------------------------------------


def _undated(xml: str) -> str:
    """The sample with its buy's transaction date blank."""
    out = xml.replace("<value>2026-06-01</value>", "<value></value>")
    assert out != xml
    return out


def test_a_form4_trade_with_no_date_is_counted_and_the_dated_one_stored(db, security_id):
    undated: list[int] = []
    xml = _undated(_FORM4)
    out = ingest_form4(db, security_id, xml, _ACC, dropped=undated)
    assert _rows(db) == 1 and len(undated) == 1
    db.rollback()
    assert ingest_form4(db, security_id, xml, _ACC) == out == (1, 0)
    db.rollback()
    whole: list[int] = []
    assert ingest_form4(db, security_id, _FORM4, _ACC, dropped=whole) == (2, 0)
    assert whole == []


def test_a_form4a_trade_with_no_date_is_counted_and_reported(db, security_id):
    xml = _undated(_FORM4).replace(
        "<documentType>4</documentType>", "<documentType>4/A</documentType>"
    )
    cik = re.search(r"<issuerCik>(\d+)</issuerCik>", xml).group(1)  # type: ignore[union-attr]
    whole = ingest_form4a(
        db,
        security_id,
        xml.replace("<value></value>", "<value>2026-06-01</value>"),
        _ACC,
        member_cik=cik,
        filed_by_accession={},
        accepted_by_accession={},
        filed=date(2026, 6, 3),
        accepted=None,
    )
    db.rollback()
    assert (whole.rows, whole.undated) == (2, 0)

    class _Client:
        def get_text(self, url: str, cache_key: str) -> str:
            return xml

    subs = {
        "filings": {
            "recent": {
                "form": ["4/A"],
                "accessionNumber": [_ACC],
                "filingDate": ["2026-06-03"],
                "reportDate": ["2026-06-01"],
                "acceptanceDateTime": ["2026-06-03T18:00:00.000Z"],
                "primaryDocument": ["x.xml"],
            }
        }
    }
    tally = _tally()
    ingest_amendments(
        db,
        _Client(),  # type: ignore[arg-type]
        security_id,
        cik,
        "DEVCO",
        subs,
        tolerable=lambda e: False,
        skips=tally.reporter(security_id=security_id, ticker="DEVCO"),
    )
    with db.cursor() as cur:
        cur.execute("SELECT accession, jsonb_array_length(rows) AS n FROM insider_amendment")
        assert cur.fetchall() == [{"accession": _ACC, "n": 1}]
    (s,) = tally.rows()
    assert (s.kind, s.accession, s.form, s.filed) == (
        FORM4_ROWS_UNDATED,
        _ACC,
        "4/A",
        date(2026, 6, 3),
    )
    assert s.reason == "1 trade left out: no transaction date"


@pytest.mark.parametrize(
    ("words", "counted"),
    [
        ("Zebra words: this Form 4/A supersedes the prior Form 4/A.", True),
        ("Zebra words: this amendment replaces the amendment filed on Jan. 20, 2026.", True),
        ("Zebra words: this amendment replaces the amendment filed on January 20, 2026.", False),
        ("Zebra words: this Form 4/A corrects a typo.", False),
    ],
)
def test_a_form4a_that_supersedes_with_no_date_read_is_counted_once(
    db, security_id, words, counted
):
    xml = _FORM4.replace("</ownershipDocument>", f"<remarks>{words}</remarks></ownershipDocument>")
    cik = re.search(r"<issuerCik>(\d+)</issuerCik>", xml).group(1)  # type: ignore[union-attr]

    class _Client:
        def get_text(self, url: str, cache_key: str) -> str:
            return xml

    recent = {
        "form": ["4/A"],
        "accessionNumber": [_ACC],
        "filingDate": ["2026-06-03"],
        "reportDate": ["2026-06-01"],
        "acceptanceDateTime": ["2026-06-03T18:00:00.000Z"],
        "primaryDocument": ["x.xml"],
    }

    def walk() -> tuple[Skip, ...]:
        tally = _tally()
        ingest_amendments(
            db,
            _Client(),  # type: ignore[arg-type]
            security_id,
            cik,
            "DEVCO",
            {"filings": {"recent": recent}},
            tolerable=lambda e: False,
            skips=tally.reporter(security_id=security_id, ticker="DEVCO"),
        )
        with db.cursor() as cur:
            cur.execute("SELECT count(*) AS n FROM insider_amendment")
            assert cur.fetchone()["n"] == 1
        return tally.rows()

    said = [(s.kind, s.accession, s.form, s.filed, s.reason) for s in walk()]
    phrase = "it says it replaces an earlier amendment, and no date was read in that sentence"
    row = (FORM4A_SUPERSEDE_UNDATED, _ACC, "4/A", date(2026, 6, 3), phrase)
    assert said == ([row] if counted else [])
    assert walk() == ()  # stored: not read a second time


# --- 13D/G -------------------------------------------------------------------------------------------------------


def _worded_percent() -> str:
    out = re.sub(r"(<(?:\w+:)?percentOfClass>)[^<]*", r"\1see Item 5", _COVER)
    assert out != _COVER
    return out


def test_a_stake_that_is_not_a_number_is_collected_and_the_cover_reads_the_same():
    unread: list[str] = []
    xml = _worded_percent()
    assert parse_structured_cover(xml, unread=unread) == parse_structured_cover(xml)
    assert set(unread) == {"see Item 5"}
    whole: list[str] = []
    assert parse_structured_cover(_COVER, unread=whole)["pct_owned"] == 4.96 and whole == []


def test_an_unread_stake_is_reported_for_the_stored_filing(db, security_id):
    class _Client:
        def get_text(self, url: str, cache_key: str) -> str:
            return _worded_percent()

    filing = {
        "accession": _ACC,
        "form": "SCHEDULE 13D/A",
        "filed": "2026-02-17",
        "primary_doc": "xslSCHEDULE_13D_X02/primary_doc.xml",
    }
    tally = _tally()
    res = ingest_schedule13(
        db,
        security_id,
        "0001816590",
        [filing],
        _Client(),
        skips=tally.reporter(security_id=security_id, ticker="DEVCO"),
    )
    assert (res.appended, res.identity_skipped) == (1, 0)
    (s,) = tally.rows()
    assert (s.kind, s.accession, s.form) == (SCHEDULE13_STAKE_UNREAD, _ACC, "SCHEDULE 13D/A")
    # a fixed phrase: the filing's own words never reach the issue log
    assert s.reason == "the percent of class on the cover is not a number"


# --- splits ------------------------------------------------------------------------------------------------------


def test_a_split_filings_document_with_no_text_is_collected():
    docs = [
        FilingDocument(
            type="8-K",
            filename="a.htm",
            raw="On June 1, 2026 the Company effected a 1-for-10 reverse stock split.",
        ),
        FilingDocument(type="EX-99.1", filename="b.htm", raw="<html><body></body></html>"),
    ]
    for read in (extract_split, extract_split_screened):
        dropped: list[str] = []
        assert read(docs, filed=date(2026, 6, 2), dropped=dropped) == read(
            docs, filed=date(2026, 6, 2)
        )
        assert dropped == ["a document with no text"]
    none: list[str] = []
    extract_split(docs[:1], dropped=none)
    assert none == []


# --- ADS ratio ---------------------------------------------------------------------------------------------------

_CHANGE = "On May 16, 2024, we changed the ratio of our ADSs to ordinary shares."


@pytest.mark.parametrize(
    ("text", "dropped"),
    [
        (_CHANGE, [ads_ratio.CHANGE_UNREAD]),
        ("We may change the ratio of our ADSs to ordinary shares after May 16, 2024.", []),
        ("The ratio of our ADSs to ordinary shares may be changed.", []),
        (
            "On May 16, 2024, we changed the ratio of our ADSs to ordinary shares from one ADS representing one "
            "ordinary share to one ADS representing five ordinary shares.",
            [],
        ),
    ],
)
def test_only_a_dated_ratio_change_with_no_amount_is_collected(text, dropped):
    got: list[str] = []
    assert ads_ratio.read_changes(text, dropped=got) == ads_ratio.read_changes(text)
    assert got == dropped


def test_an_undated_program_ending_is_collected_only_when_no_sentence_dates_it():
    undated = "In 2026, the Company terminated its American Depositary Receipt program. "
    dated = "The American Depositary Receipt program was terminated on February 2, 2026."
    for text, dropped in ((undated, [ads_ratio.TERMINATION_UNDATED]), (undated + dated, [])):
        got: list[str] = []
        assert ads_ratio.read_terminations(text, dropped=got) == ads_ratio.read_terminations(text)
        assert got == dropped


def test_the_ads_reading_carries_what_it_left_out():
    dropped: list[str] = []
    at = date(2026, 6, 30)
    assert annual_shares.ads_reading_in(_CHANGE, at, dropped=dropped) == (
        annual_shares.ads_reading_in(_CHANGE, at)
    )
    assert dropped == [ads_ratio.CHANGE_UNREAD]


# --- a foreign filer's tagged 6-K --------------------------------------------------------------------------------


def _six_ks() -> dict:
    return {
        "filings": {
            "recent": {
                "form": ["6-K", "6-K", "6-K"],
                "isXBRL": [1, 1, 1],
                "filingDate": ["2026-09-14", "2026-08-01", "2025-01-02"],
                "reportDate": ["", "2026-06-30", ""],
                "accessionNumber": ["A-3", "A-2", "A-1"],
                "primaryDocument": ["c.htm", "b.htm", "a.htm"],
            }
        }
    }


def test_a_tagged_6k_with_no_period_is_collected_only_when_it_may_be_newer():
    after = date(2025, 12, 31)
    dropped: list[str] = []
    got = i6.newest_tagged_6k(_six_ks(), after=after, dropped=dropped)
    assert got == i6.newest_tagged_6k(_six_ks(), after=after)
    assert got is not None and got.accession == "A-2"
    assert dropped == ["A-3"]  # A-1 was filed before the count it would replace


# --- cash and burn -----------------------------------------------------------------------------------------------

# newest year first: a figure beside a dash is read under the older year, so the report year's is unread
_STATEMENTS = (
    "Consolidated Statements of Financial Position As of December 31 2025 2024 Current assets Cash and cash "
    "equivalents 4,000 3,000 Trade receivables 900 800 Total current assets 6,000 5,000 Total assets 9,000 8,000 "
    "Consolidated Statements of Cash Flows For the year ended December 31, 2025 2024 Net loss (2,500) (2,000) "
    "Net cash used in operating activities (2,000) (1,800) {split}"
    "Net cash used in investing activities (200) (100) "
)


def test_a_discontinued_cash_flow_line_that_cannot_be_read_is_collected():
    def run(split: str, dropped: list[str] | None = None):
        return extract_annual_runway(
            None,
            _STATEMENTS.format(split=split),
            annual_ref="https://sec.gov/x",
            annual_form="20-F",
            report_date=date(2025, 12, 31),
            today=date(2026, 12, 4),
            dropped=dropped,
        )

    line = "Net cash from operating activities of discontinued operations (300) — "
    dropped: list[str] = []
    assert run(line, dropped) == run(line)
    assert dropped == ["a discontinued operations cash flow whose figure could not be read"]
    whole: list[str] = []
    run("Net cash from operating activities of discontinued operations (400) (300) ", whole)
    assert whole == []


def test_a_cash_figure_tagged_with_two_values_is_collected_and_never_picked():
    end = "2026-09-30"
    held = {"units": {"USD": [{"end": end, "val": 7.0}]}}
    facts = {"us-gaap": {"Held": held}}
    found = {
        ("Cash", None): {1.0, 2.0},
        ("Flow", "2026-01-01"): {3.0, 4.0},
        ("Held", None): {5.0, 6.0},  # companyfacts has it: nothing is lost
        ("One", None): {8.0},
    }

    def run(dropped: list[str] | None):
        us: dict = {}
        return ex._add_rows(facts, us, {k: set(v) for k, v in found.items()}, end, "", dropped), us

    dropped: list[str] = []
    assert run(dropped) == run(None)
    assert run(None)[0] == [("One", None, 8.0)]
    assert dropped == [
        f"a balance at {end} tagged with more than one value",
        f"a cash flow figure at {end} tagged with more than one value",
    ]


# --- the live wrappers report by filing --------------------------------------------------------------------------


class _Annual:
    """A made-up foreign filer: a 20-F and one tagged 6-K with no period end."""

    tags = ""  # inline XBRL after the cover

    def get_json(self, url: str, cache_key: str, **_: object) -> dict:
        if cache_key.startswith("submissions/"):
            return {
                "filings": {
                    "recent": {
                        "form": ["6-K", "20-F"],
                        "isXBRL": [1, 1],
                        "filingDate": ["2026-09-14", "2026-03-31"],
                        "reportDate": ["", "2025-12-31"],
                        "accessionNumber": ["A-6K", "A-20F"],
                        "primaryDocument": ["b.htm", "a.htm"],
                    }
                }
            }
        return {"facts": {}}

    def get_text(self, url: str, cache_key: str, **_: object) -> str:
        cover = (
            "Indicate the number of outstanding shares of each of the issuer's classes of capital or common stock "
            "as of the close of the period covered by the annual report: 10,000,000 ordinary shares as of "
            f"December 31, 2025. {_CHANGE} "
        )
        cover += self.tags
        line = "Net cash from operating activities of discontinued operations (300) — "
        return cover + _STATEMENTS.format(split=line)


def test_an_annual_filers_parts_are_reported_under_their_own_filings():
    tally = _tally()
    rep = tally.reporter(security_id=None, ticker=None)
    today = date(2026, 12, 4)
    got = ex.extract_with_annual_fallback(_Annual(), 1, today=today, skips=rep)  # type: ignore[arg-type]
    assert got == ex.extract_with_annual_fallback(_Annual(), 1, today=today)  # type: ignore[arg-type]
    assert {f.fact_type for f in got.facts} >= {"shares_outstanding", "cash_burn"}
    assert {(s.kind, s.accession, s.form) for s in tally} == {
        (SHARE_COUNT_PART_UNREAD, "A-6K", "6-K"),
        (SHARE_COUNT_PART_UNREAD, "A-20F", "20-F"),
        (CASH_PART_UNREAD, "A-20F", "20-F"),
    }


_COVER_TAGS = """<html><ix:resources>
<xbrli:context id="cA"><xbrli:segment><xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">
us-gaap:CommonClassAMember</xbrldi:explicitMember></xbrli:segment><xbrli:instant>2026-10-31</xbrli:instant>
</xbrli:context><xbrli:context id="cU"><xbrli:instant>soon</xbrli:instant></xbrli:context>
</ix:resources>{facts}</html>"""


def _cover_doc(*contexts: str) -> str:
    return _COVER_TAGS.format(
        facts="".join(
            f'<ix:nonFraction name="dei:EntityCommonStockSharesOutstanding" contextRef="{c}">1,000'
            "</ix:nonFraction>"
            for c in contexts
        )
    )


@pytest.mark.parametrize(
    "contexts, said",
    [
        (("cA",), []),
        (("cA", "cB"), ["a tagged count whose context or end is not in the document"]),
        (("cA", "cU"), ["a tagged count with no readable date"]),
    ],
)
def test_a_cover_count_that_cannot_be_placed_is_collected_and_the_cover_reads_the_same(
    contexts, said
):
    raw = _cover_doc(*contexts)
    assert inline_xbrl.unread_cover_counts(raw) == said
    assert inline_xbrl.read_cover(raw) == inline_xbrl.read_cover(
        raw.replace('contextRef="cB"', 'contextRef="cX"')
    )
    collected: list[str] = []
    day = date(2026, 9, 30)
    got = ex._shares({}, "", "ref", day, raw=raw, filed=date(2026, 11, 9), dropped=collected)
    assert collected == said
    assert got == ex._shares({}, "", "ref", day, raw=raw, filed=date(2026, 11, 9))


class _Domestic(_Annual):
    """A 10-Q filer whose cover tags one class it can place and one it cannot."""

    def get_json(self, url: str, cache_key: str, **_: object) -> dict:
        if "submissions" not in cache_key:
            return {"facts": {}}
        recent = {
            "form": ["10-Q"],
            "accessionNumber": ["A-10Q"],
            "primaryDocument": ["q.htm"],
            "filingDate": ["2026-11-09"],
            "reportDate": ["2026-09-30"],
            "acceptanceDateTime": ["2026-11-09T21:05:00.000Z"],
        }
        return {"filings": {"recent": recent}}

    def get_text(self, url: str, cache_key: str, **_: object) -> str:
        return _cover_doc("cA", "cB")


def test_a_domestic_filers_unplaced_cover_count_is_reported_under_its_filing():
    tally = _tally()
    rep = tally.reporter(security_id=None, ticker=None)
    got = ex.extract_for_security(_Domestic(), 1, skips=rep)  # type: ignore[arg-type]
    assert got == ex.extract_for_security(_Domestic(), 1)  # type: ignore[arg-type]
    assert [(s.kind, s.accession, s.form) for s in tally] == [
        (SHARE_COUNT_PART_UNREAD, "A-10Q", "10-Q")
    ]


def test_an_annual_covers_unplaced_count_is_reported_with_its_other_parts():
    client = _Annual()
    client.tags = _cover_doc("cB")
    tally = _tally()
    rep = tally.reporter(security_id=None, ticker=None)
    ex.extract_with_annual_fallback(client, 1, today=date(2026, 12, 4), skips=rep)  # type: ignore[arg-type]
    (row,) = [s for s in tally if s.accession == "A-20F" and s.kind == SHARE_COUNT_PART_UNREAD]
    assert "a tagged count whose context or end is not in the document" in row.reason


def test_a_purity_exhibit_that_fails_is_collected_and_the_main_document_stands(monkeypatch):
    def fail(*_: object, **__: object):
        raise RuntimeError("SEC answered 503")

    monkeypatch.setattr(statement_sources, "resolve_statements", fail)

    class _NoSegments(_Annual):
        def get_text(self, url: str, cache_key: str, **_: object) -> str:
            return "Item 4. Information on the Company. We are a made-up company."

    def run(dropped: list[str] | None):
        return ex.extract_purity_for_security(
            _NoSegments(), 1, include_annual=True, dropped=dropped  # type: ignore[arg-type]
        )

    dropped: list[str] = []
    assert run(dropped) == run(None)
    assert dropped == ["RuntimeError"]


# --- fund holdings -----------------------------------------------------------------------------------------------


def test_a_holdings_entry_with_no_accession_or_trust_link_is_collected():
    atom = (_FX / "edgar" / "nport_cache" / "browse-nport" / "S000029441.atom").read_text("utf-8")

    class _Client:
        def __init__(self, text: str) -> None:
            self.text = text

        def get_text(self, url: str, cache_key: str, **_: object) -> str:
            return self.text

    def run(text: str, dropped: list[str] | None = None):
        refs = nport.listed_nports(_Client(text), "S000029441", dropped=dropped)  # type: ignore[arg-type]
        return refs[0] if refs else None

    none: list[str] = []
    whole = run(atom, none)
    assert whole is not None and none == []
    tag = f"<accession-number>{whole.accession}</accession-number>"
    assert tag in atom
    no_accession = atom.replace(tag, "<accession-number></accession-number>")
    dropped: list[str] = []
    ref = run(no_accession, dropped)
    assert ref == run(no_accession) and ref != whole
    assert dropped == [nport.NO_ACCESSION]
    no_link = re.sub(r"<filing-href>[^<]*</filing-href>", "<filing-href></filing-href>", atom)
    lost: list[str] = []
    assert run(no_link, lost) is None and whole.accession in lost
