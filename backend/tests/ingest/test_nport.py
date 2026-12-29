from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from ingest.edgar.nport import (
    fetch_nport,
    latest_nport_accession,
    latest_nport_holdings,
    nport_doc_url,
    parse_nport_holdings,
)
from skips.tally import Skip, SkipTally

# REAL SEC captures (2026-07-26), laid out as an EdgarClient cache dir so the same files serve the
# unit tests here AND the end-to-end endpoint test: the browse-edgar ATOM for LIT's series
# (S000029441 — 10 entries, 2024-12-30 → 2026-06-29, incl. a same-day NPORT-P + NPORT-P/A pair) and
# the primary docs for LIT's /A and ARKK's newest N-PORT.
_CACHE = Path(__file__).resolve().parent.parent / "fixtures" / "edgar" / "nport_cache"
_LIT_ATOM = (_CACHE / "browse-nport" / "S000029441.atom").read_text(encoding="utf-8")
_LIT_DOC = (_CACHE / "forms" / "0002048251-26-005686" / "primary_doc.xml").read_text(
    encoding="utf-8"
)
_ARKK_DOC = (_CACHE / "forms" / "0000940400-26-025084" / "primary_doc.xml").read_text(
    encoding="utf-8"
)


class _FakeClient:
    """Records (url, cache_key) and serves the fixture ATOM — the ``test_submissions`` fake-client
    idiom (no network, no cache dir)."""

    def __init__(self, text: str = _LIT_ATOM) -> None:
        self.text = text
        self.calls: list[tuple[str, str]] = []

    def get_text(self, url: str, cache_key: str) -> str:
        self.calls.append((url, cache_key))
        return self.text


# --- the series locator ------------------------------------------------------------------------------


def test_locator_picks_the_same_day_amendment_over_its_original():
    """The REAL LIT shape: NPORT-P 0002048251-26-005515 and NPORT-P/A …-005686 both filed 2026-06-29,
    both covering period 2026-04-30 (verified live) — the /A is the CORRECTION, so it wins the tie.
    """
    ref = latest_nport_accession(_FakeClient(), "S000029441")  # type: ignore[arg-type]
    assert ref is not None
    assert ref.accession == "0002048251-26-005686"
    assert ref.is_amendment is True
    assert ref.filed == date(2026, 6, 29)
    assert ref.trust_cik == "0001432353"  # parsed from the entry href — the TRUST, never the agent
    assert ref.index_url.endswith("0002048251-26-005686-index.htm")


def test_locator_asof_keeps_only_filings_knowable_then():
    """#1 no-lookahead: ``asof`` admits only ``filed <= asof`` (the filing EXISTED at the simulated
    time — the ATOM carries no report period; filed ≤ asof implies the period predates asof too)."""
    ref = latest_nport_accession(_FakeClient(), "S000029441", asof=date(2026, 1, 15))  # type: ignore[arg-type]
    assert ref is not None
    assert ref.accession == "0002048251-25-003776"
    assert ref.filed == date(2025, 12, 29)
    # asof ON the filing date is knowable (<=, not <)
    on_day = latest_nport_accession(_FakeClient(), "S000029441", asof=date(2025, 12, 29))  # type: ignore[arg-type]
    assert on_day is not None and on_day.accession == "0002048251-25-003776"


def test_locator_asof_before_any_filing_is_none():
    assert (
        latest_nport_accession(_FakeClient(), "S000029441", asof=date(2020, 1, 1))  # type: ignore[arg-type]
        is None
    )


def test_locator_cache_key_is_mutable_class_not_forms():
    """The series→filings ATOM is MUTABLE (a new quarter appends) — its key must NOT ride the
    immutable ``forms/`` prefix, so the 12h default-refresh TTL applies (the #196 freshness model).
    """
    client = _FakeClient()
    latest_nport_accession(client, "S000029441")  # type: ignore[arg-type]
    [(url, key)] = client.calls
    assert key == "browse-nport/S000029441.atom"
    assert not key.startswith("forms/")
    assert "CIK=S000029441" in url and "type=NPORT-P" in url and "output=atom" in url


def test_locator_tolerates_an_empty_or_alien_atom():
    empty = '<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>'
    assert latest_nport_accession(_FakeClient(empty), "S000029441") is None  # type: ignore[arg-type]


# --- the doc fetch -----------------------------------------------------------------------------------


def test_fetch_nport_uses_trust_cik_url_and_immutable_forms_key():
    client = _FakeClient(_LIT_DOC)
    fetch_nport(client, "0001432353", "0002048251-26-005686")  # type: ignore[arg-type]
    [(url, key)] = client.calls
    assert url == (
        "https://www.sec.gov/Archives/edgar/data/1432353/000204825126005686/primary_doc.xml"
    )
    assert key == "forms/0002048251-26-005686/primary_doc.xml"  # cache-forever class


def test_nport_doc_url_strips_padding_and_dashes():
    assert nport_doc_url("0001432353", "0002048251-26-005686") == (
        "https://www.sec.gov/Archives/edgar/data/1432353/000204825126005686/primary_doc.xml"
    )


# --- the parser (pure, real docs) --------------------------------------------------------------------


def test_parse_lit_reads_series_vintage_and_45_holdings():
    r = parse_nport_holdings(_LIT_DOC)
    assert r.series_id == "S000029441"
    assert r.series_name == "Global X Lithium and Battery Tech ETF"
    assert r.report_date == date(2026, 4, 30)  # the vintage LABEL (~quarter-end, ~60d lagged)
    assert len(r.holdings) == 45


def test_parse_lit_holding_fields_and_na_normalization():
    r = parse_nport_holdings(_LIT_DOC)
    tsla = next(h for h in r.holdings if h.name == "TESLA, INC.")
    assert tsla.cusip == "88160R101"
    assert tsla.isin == "US88160R1014"
    assert tsla.ticker is None  # Global X puts NO ticker identifier on equity holdings (measured)
    assert tsla.val_usd == pytest.approx(48873445.95)
    assert tsla.pct_val == pytest.approx(2.29, abs=0.01)
    # the SEC's explicit "N/A" is normalized to None — never matched as a real identifier
    repo = next(h for h in r.holdings if h.ticker == "BNYREPOS")
    assert repo.cusip is None and repo.isin is None
    # the measured Global X shape: the ONLY ticker identifier in the whole doc is the repo line —
    # zero equity tickers, so LIT's overlap is honestly unresolved-dominant until 2b
    assert [h.ticker for h in r.holdings if h.ticker] == ["BNYREPOS"]


def test_parse_arkk_carries_tickers_on_most_holdings():
    """The OTHER measured filer shape (ARK): tickers on 44/46 holdings — the ticker-keyed overlap has
    real coverage on such funds today; the LIT shape waits on 2b's CUSIP→ticker."""
    r = parse_nport_holdings(_ARKK_DOC)
    assert r.series_id == "S000042977"
    assert r.report_date == date(2026, 4, 30)
    assert len(r.holdings) == 46
    assert sum(1 for h in r.holdings if h.ticker) == 44
    ktos = next(h for h in r.holdings if h.ticker == "KTOS")
    assert ktos.cusip == "50077B207"


def test_parse_reads_fund_internals_aum_and_composition():
    """The ETF-sleeve internals (#6): net assets (AUM) + the gross-assets/liabilities composition it
    nets down from — measured off the SAME parsed doc, no extra fetch. Real values, two filers."""
    lit = parse_nport_holdings(_LIT_DOC)
    assert lit.net_assets == pytest.approx(2134236727.85)  # AUM ~ $2.13B
    assert lit.total_assets == pytest.approx(2141779737.60)
    assert lit.total_liabs == pytest.approx(7543009.75)
    # net = gross − liabilities — the composition is internally consistent (an ETF is barely levered)
    assert lit.net_assets == pytest.approx(lit.total_assets - lit.total_liabs)
    arkk = parse_nport_holdings(_ARKK_DOC)
    assert arkk.net_assets == pytest.approx(6482466914.09)  # AUM ~ $6.48B
    assert arkk.total_assets == pytest.approx(6521307106.71)
    assert arkk.total_liabs == pytest.approx(38840192.62)


def test_parse_missing_fund_internals_are_none_never_a_crash():
    """A doc with no fundInfo financials yields None internals — the defensive contract, same as a
    missing holding number (a filer omitting them must never crash the parse)."""
    bare = (
        '<?xml version="1.0"?><edgarSubmission xmlns="http://www.sec.gov/edgar/nport">'
        "<formData><genInfo><seriesId>S000000001</seriesId></genInfo></formData></edgarSubmission>"
    )
    r = parse_nport_holdings(bare)
    assert r.net_assets is None and r.total_assets is None and r.total_liabs is None


def test_parse_zero_holdings_doc_is_empty_not_a_crash():
    bare = (
        '<?xml version="1.0"?><edgarSubmission xmlns="http://www.sec.gov/edgar/nport">'
        "<formData><genInfo><seriesId>S000000001</seriesId><repPdDate>2026-01-31</repPdDate>"
        "</genInfo></formData></edgarSubmission>"
    )
    r = parse_nport_holdings(bare)
    assert r.series_id == "S000000001"
    assert r.holdings == []


def test_parse_sparse_holding_and_malformed_numbers_are_none_never_a_crash():
    xml = (
        '<?xml version="1.0"?><edgarSubmission xmlns="http://www.sec.gov/edgar/nport"><formData>'
        "<invstsOrSecs>"
        "<invstOrSec><name>SPARSE CO</name></invstOrSec>"
        "<invstOrSec><name>ODD CO</name><cusip>N/A</cusip><valUSD>not-a-number</valUSD>"
        "<pctVal></pctVal></invstOrSec>"
        "</invstsOrSecs></formData></edgarSubmission>"
    )
    r = parse_nport_holdings(xml)
    assert (
        len(r.holdings) == 2
    )  # both SHOWN (#9) — sparse fields are None, the walk never drops a row
    sparse, odd = r.holdings
    assert sparse.name == "SPARSE CO" and sparse.cusip is None and sparse.pct_val is None
    assert odd.cusip is None and odd.val_usd is None and odd.pct_val is None


def test_a_filing_with_no_readable_date_is_no_candidate_and_is_reported():
    """The newest entries' dates are blanked in the recorded feed: an older filing is still served."""
    whole = latest_nport_accession(_FakeClient(), "S000029441")  # type: ignore[arg-type]
    assert whole is not None
    day = whole.filed.isoformat()
    tally: SkipTally[Skip] = SkipTally()
    ref = latest_nport_accession(
        _FakeClient(_LIT_ATOM.replace(f"<filing-date>{day}<", "<filing-date>soon<")),  # type: ignore[arg-type]
        "S000029441",
        skips=tally.reporter(security_id=None, ticker="LIT"),
    )
    assert ref is not None and ref.filed < whole.filed
    assert whole.accession in {s.accession for s in tally}


# --- the holdings in force: newest report period first -------------------------------------------------------


class _Filings:
    """A made-up series: ``(accession, form, filed, period)`` rows, newest listed first. A ``None`` period is
    left out of the document; ``"broken"`` serves a document that is not XML. ``read`` lists what was fetched.
    """

    def __init__(self, *rows: tuple[str, str, str, str | None], series: str = "S1") -> None:
        self.rows = {r[0]: r for r in rows}
        self.series = series
        self.read: list[str] = []

    def get_text(self, url: str, cache_key: str) -> str:
        if cache_key.startswith("browse-nport/"):
            entries = "".join(
                f"<entry><content><accession-number>{acc}</accession-number>"
                f"<filing-date>{filed}</filing-date><filing-type>{form}</filing-type>"
                f"<filing-href>https://www.sec.gov/Archives/edgar/data/5000/{acc}/i.htm</filing-href>"
                "</content></entry>"
                for acc, form, filed, _ in self.rows.values()
            )
            return f'<feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>'
        accession = cache_key.split("/")[1]
        self.read.append(accession)
        period = self.rows[accession][3]
        if period == "broken":
            return "<not xml"
        stated = f"<repPdDate>{period}</repPdDate>" if period else ""
        return (
            '<edgarSubmission xmlns="http://www.sec.gov/edgar/nport"><formData><genInfo>'
            f"<seriesId>{self.series}</seriesId>{stated}</genInfo></formData></edgarSubmission>"
        )


Q1 = ("q1", "NPORT-P", "2026-05-28", "2026-03-31")
Q2 = ("q2", "NPORT-P", "2026-08-28", "2026-06-30")


def _pick(client: _Filings, **kw):
    passed: list[str] = []
    found = latest_nport_holdings(client, "S1", passed_over=passed, **kw)  # type: ignore[arg-type]
    return (found[0].accession if found else None), passed


@pytest.mark.parametrize("filed", ["2026-09-15", "2026-08-28"])
def test_a_late_amendment_to_an_older_quarter_never_replaces_newer_holdings(filed):
    assert _pick(_Filings(("late", "NPORT-P/A", filed, "2026-03-31"), Q2, Q1)) == ("q2", [])


def test_the_newest_filing_of_the_newest_period_wins():
    fix = ("fix", "NPORT-P/A", "2026-09-15", "2026-06-30")
    assert _pick(_Filings(fix, Q2, Q1)) == ("fix", [])
    same_day = ("fix", "NPORT-P/A", "2026-08-28", "2026-06-30")
    assert _pick(_Filings(Q2, same_day, Q1)) == ("fix", [])


def test_the_read_stops_where_no_filing_can_report_a_newer_period():
    """A filing cannot report a period that had not ended when it was filed, so one filed on or before the best
    period's end is never fetched."""
    plain = _Filings(Q2, Q1)
    assert _pick(plain)[0] == "q2" and plain.read == ["q2"]
    late = _Filings(("late", "NPORT-P/A", "2026-09-15", "2026-03-31"), Q2, Q1)
    assert _pick(late)[0] == "q2" and late.read == ["late", "q2"]
    on_the_day = _Filings(Q2, ("edge", "NPORT-P", "2026-06-30", "2026-03-31"))
    assert _pick(on_the_day)[0] == "q2" and on_the_day.read == ["q2"]
    day_after = _Filings(Q2, ("edge", "NPORT-P", "2026-07-01", "2026-03-31"))
    assert _pick(day_after)[0] == "q2" and day_after.read == ["q2", "edge"]


def test_asof_hides_a_filing_not_yet_public():
    client = _Filings(Q2, Q1)
    assert _pick(client, asof=date(2026, 8, 27)) == ("q1", []) and client.read == ["q1"]


def test_with_no_readable_period_the_newest_filed_is_used_and_said():
    none = _Filings((*Q2[:3], None), (*Q1[:3], None))
    said = "states no usable report period"
    assert _pick(none) == ("q2", [f"N-PORT q2 {said}", f"N-PORT q1 {said}"])


def test_a_period_after_its_own_filing_is_no_period():
    """A misprinted future period would beat every real one and stop the read."""
    odd = _Filings((*Q2[:3], "2062-06-30"), Q1)
    assert _pick(odd) == ("q1", ["N-PORT q2 states no usable report period"])


def test_an_unusable_document_is_passed_over_and_named():
    assert _pick(_Filings((*Q2[:3], "broken"), Q1)) == ("q1", ["N-PORT q2 could not be read"])
    other = _Filings(Q1, series="S2")
    assert _pick(other) == (None, ["N-PORT q1 is for another fund series"])
    assert _pick(_Filings()) == (None, [])


def test_a_source_that_is_down_is_not_asked_for_every_filing():
    down = _Filings(*((f"f{i}", "NPORT-P", f"2026-0{9 - i}-01", "broken") for i in range(6)))
    accession, passed = _pick(down)
    assert accession is None and down.read == ["f0", "f1", "f2"] and len(passed) == 3
