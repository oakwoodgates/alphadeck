"""S13: when a share count became public (``ingest.shares.shares_publication``), from real filings in a cache on disk.

Two bases, each a filing that states EXACTLY the count on its date: A, a companyfacts cover row (F9, unchanged); B,
the cited filing's own inline cover (the cover figure, a tagged total or one class's count). The earlier wins. A
count no filing on file states (a derived figure, another date, another company's filing, an unlisted or uncached
filing) gets none and counts from when it is written: late, never early (invariant #1). Cache only, never a request.

Real instances (``tests/share_publication_cache.py``): CEG's Q3 10-Q tags 351,608,504 as of 2026-10-31 while its
companyfacts still ends at the Q2 row; ENHA's cover tags two classes; KNSA's a total beside four class parts.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from ingest.edgar.acceptance import filing_date_bound
from ingest.shares import (
    BASIS_CITED_TEXT,
    cited_filing,
    cited_publication,
    cited_text_publication,
    count_publication,
    publication_bases,
    shares_publication,
)
from tests import share_provenance_cache as pv
from tests import share_publication_cache as fx

CEG = fx.FILINGS["CEG"]
Q3_BOUND = filing_date_bound(date(2026, 11, 9))


def test_cited_filing_reads_only_an_archive_document_url():
    assert cited_filing(CEG.url) == (1868275, "0001868275-26-000119", "ceg-20260930.htm")
    assert (
        cited_filing("https://www.sec.gov/Archives/edgar/data/1868275/000186827526000119/") is None
    )
    assert cited_filing("0001868275-26-000119") is None
    assert cited_filing(None) is None


def test_the_cited_filings_own_cover_dates_a_count_companyfacts_lacks(tmp_path):
    cache = fx.build(tmp_path, "CEG")
    shares, as_of = fx.CEG_Q3
    from ingest.edgar.acceptance import cached_listings
    from ingest.shares import cover_rows

    # basis A alone misses: companyfacts has no row for the Q3 cover
    assert count_publication(
        cover_rows(fx.companyfacts("CEG")), cached_listings(cache, CEG.cik), shares, as_of, cache
    ) == (None, None)
    assert shares_publication(cache, CEG.cik, shares, as_of, cited=CEG.url) == (
        CEG.accession,
        Q3_BOUND,
    )


def test_a_count_or_date_the_cited_cover_does_not_state_dates_nothing(tmp_path):
    cache = fx.build(tmp_path, "CEG")
    shares, as_of = fx.CEG_Q3
    assert shares_publication(cache, CEG.cik, shares + 1, as_of, cited=CEG.url) == (None, None)
    assert shares_publication(cache, CEG.cik, shares, date(2026, 10, 30), cited=CEG.url) == (
        None,
        None,
    )


def test_a_stale_count_cited_under_a_newer_filing_counts_from_its_own_earlier_filing(tmp_path):
    """The Q2 count under the Q3 link (the extractor's ``stale-cover`` shape): the Q3 document never states it, so it
    never dates it; companyfacts names the Q2 filing that does."""
    cache = fx.build(tmp_path, "CEG")
    shares, as_of = fx.CEG_Q2
    assert cited_publication(cache, CEG.cik, CEG.url, shares, as_of) == (None, None)
    assert shares_publication(cache, CEG.cik, shares, as_of, cited=CEG.url) == (
        fx.CEG_Q2_ACCESSION,
        filing_date_bound(date(2026, 8, 6)),
    )


def test_another_companys_filing_never_dates_the_count(tmp_path):
    cache = fx.build(tmp_path, "CEG")
    shares, as_of = fx.CEG_Q3
    assert cited_publication(cache, 1109357, CEG.url, shares, as_of) == (None, None)


def test_an_uncached_or_unlisted_filing_dates_nothing(tmp_path):
    shares, as_of = fx.CEG_Q3
    no_doc = fx.build(tmp_path / "a", "CEG", with_document=False)
    assert shares_publication(no_doc, CEG.cik, shares, as_of, cited=CEG.url) == (None, None)
    unlisted = fx.build(tmp_path / "b", "CEG", listed=False)
    assert shares_publication(unlisted, CEG.cik, shares, as_of, cited=CEG.url) == (None, None)
    assert shares_publication(None, CEG.cik, shares, as_of, cited=CEG.url) == (None, None)


def test_one_class_or_the_tagged_total_is_stated_but_a_sum_of_some_classes_is_not(tmp_path):
    cache = fx.build(tmp_path, "ENHA", "KNSA")
    enha, knsa = fx.FILINGS["ENHA"], fx.FILINGS["KNSA"]
    # ENHA's Class A alone (the count the filing's words give: Class B has no economic rights)
    assert cited_publication(cache, enha.cik, enha.url, 13_807_527, date(2026, 11, 12)) == (
        enha.accession,
        filing_date_bound(date(2026, 11, 13)),
    )
    # KNSA's tagged total and one of its four class parts
    for count in (78_571_705, 48_836_965):
        assert cited_publication(cache, knsa.cik, knsa.url, count, date(2026, 10, 23)) == (
            knsa.accession,
            filing_date_bound(date(2026, 10, 27)),
        )
    # two of the four parts: a derived figure, never stated, so never dated by the filing
    assert cited_publication(
        cache, knsa.cik, knsa.url, 48_836_965 + 895_158, date(2026, 10, 23)
    ) == (None, None)


def test_a_cover_dated_after_its_listed_filing_date_dates_nothing(tmp_path):
    """``cover_after_filing``: a count is never public before its filing. The listing here carries a filing date
    before the cover's own date (a contract test of the refusal, not CEG's real date)."""
    import json

    cache = fx.build(tmp_path, "CEG")
    path = cache / "submissions" / f"CIK{CEG.cik:010d}.json"
    subs = json.loads(path.read_text(encoding="utf-8"))
    recent = subs["filings"]["recent"]
    recent["filingDate"][recent["accessionNumber"].index(CEG.accession)] = "2026-10-30"
    path.write_text(json.dumps(subs), encoding="utf-8")
    shares, as_of = fx.CEG_Q3
    assert cited_publication(cache, CEG.cik, CEG.url, shares, as_of) == (None, None)


# --- S40: the third basis, the cited annual filing's own printed cover (``cited_text_publication``) ---------------
#
# Real covers (``tests/share_provenance_cache.py``): BTQ, BMM and AEC's 40-Fs carry no inline XBRL, DRUG's cover context
# is undefined, TAC prints "At Dec. 31, 2025"; none has a companyfacts cover row for its count. Each prints the stored
# count beside its date, so the cited filing dates it at SEC's listed acceptance.


@pytest.mark.parametrize("ticker", ["BTQ", "BMM", "AEC", "DRUG", "TAC", "SLMT"])
def test_a_printed_and_dated_annual_cover_count_is_dated_at_its_listed_acceptance(tmp_path, ticker):
    c = pv.COVERS[ticker]
    cache = pv.build(tmp_path, ticker)
    assert cited_text_publication(cache, c.cik, c.url, c.shares, c.as_of) == (
        c.accession,
        c.accepted_at,
    )
    assert shares_publication(cache, c.cik, c.shares, c.as_of, cited=c.url) == (
        c.accession,
        c.accepted_at,
    )
    assert BASIS_CITED_TEXT in {
        b for _, _, b in publication_bases(cache, c.cik, c.shares, c.as_of, c.url)
    }


def test_the_listed_acceptance_is_the_rolled_evening_or_the_same_day():
    """BTQ was accepted at 21:49 ET the business day before its filing date (EDGAR's roll); AEC at 17:29 ET on it."""
    assert pv.COVERS["BTQ"].accepted_at == datetime(2026, 3, 31, 1, 49, 21, tzinfo=timezone.utc)
    assert pv.COVERS["AEC"].accepted_at == datetime(2026, 3, 31, 21, 29, 46, tzinfo=timezone.utc)


def test_another_count_or_another_date_on_a_printed_cover_dates_nothing(tmp_path):
    c = pv.COVERS["BMM"]
    cache = pv.build(tmp_path, "BMM")
    assert cited_text_publication(cache, c.cik, c.url, c.shares + 1, c.as_of) == (None, None)
    assert cited_text_publication(cache, c.cik, c.url, c.shares, date(2026, 3, 31)) == (None, None)


def test_an_undated_cover_count_dates_nothing(tmp_path):
    """LAES prints its counts with no date of their own: late, never early (the save time stands)."""
    c = pv.COVERS["LAES"]
    cache = pv.build(tmp_path, "LAES")
    from ingest.edgar import annual_shares as ann
    from ingest.edgar import cover_dates

    text = c.fixture.read_text(encoding="utf-8")
    m = ann._COVER_INSTRUCTION_RE.search(text) or ann._COVER_INSTRUCTION_ALT_RE.search(text)
    dating = cover_dates.date_cover(text[m.end() : m.end() + 900], date(2026, 3, 31))
    assert dating.readings == () and dating.undated  # the premise: printed, never dated
    for count in dating.undated:
        assert cited_text_publication(cache, c.cik, c.url, count.value, c.as_of) == (None, None)


def test_another_companys_or_an_unlisted_filing_dates_nothing(tmp_path):
    c = pv.COVERS["AEC"]
    cache = pv.build(tmp_path / "a", "AEC")
    assert cited_text_publication(cache, 1821866, c.url, c.shares, c.as_of) == (None, None)
    unlisted = pv.build(tmp_path / "b", "AEC", listed=False)
    assert cited_text_publication(unlisted, c.cik, c.url, c.shares, c.as_of) == (None, None)
    assert shares_publication(unlisted, c.cik, c.shares, c.as_of, cited=c.url) == (None, None)
    assert cited_text_publication(None, c.cik, c.url, c.shares, c.as_of) == (None, None)
