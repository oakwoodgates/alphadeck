"""A foreign filer's newer count from a tagged 6-K (``ingest.edgar.interim_6k``, steward W3: S22).

Real filings only (``tests/fixtures/sec_extractor/steward_w3/interim/``, README there): LAES's half-year 6-K
(0001213900-26-099476, filed 2026-09-14, period 2026-06-30), its EX-99.1 cut down and the document list of the
accession; the submissions rows of LAES, BOSC and PRZO. The reader is held to these: it picks the tagged 6-K without a
request, reads only the tagged statement counts at the period end, and fetches two documents.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from ingest.edgar import interim_6k as i6

_FX = (
    Path(__file__).resolve().parent.parent / "fixtures" / "sec_extractor" / "steward_w3" / "interim"
)
_LAES_6K = "0001213900-26-099476"
_EX99 = "ea030513901ex99-1.htm"
_WRAPPER = "ea0305139-6k_sealsq.htm"


def _subs(ticker: str) -> dict:
    return json.loads((_FX / f"subs-{ticker}.json").read_text(encoding="utf-8"))


def _laes_6k() -> i6.TaggedSixK:
    f = i6.newest_tagged_6k(_subs("LAES"), after=date(2025, 12, 31))
    assert f is not None
    return f


def _ex99() -> str:
    return (_FX / "LAES-6k-ex99-1.htm").read_text(encoding="utf-8")


# --- which 6-K -------------------------------------------------------------------------------------------------


def test_only_the_tagged_6k_is_a_candidate():
    """LAES filed 46 6-Ks from December 2025 on; one carries XBRL, the half-year statements. Press releases are never
    tagged, so they are never fetched."""
    subs = _subs("LAES")
    recent = subs["filings"]["recent"]
    since = [
        i
        for i, f in enumerate(recent["form"])
        if f == "6-K" and recent["filingDate"][i] >= "2025-12-01"
    ]
    assert len(since) == 46
    tagged = [f for f in i6.tagged_6ks(subs) if f.filed >= date(2025, 12, 1)]
    assert [f.accession for f in tagged] == [_LAES_6K]


@pytest.mark.parametrize(
    ("ticker", "after", "accession", "period"),
    [
        # LAES's 20-F cover is as of 2025-12-31
        ("LAES", date(2025, 12, 31), _LAES_6K, date(2026, 6, 30)),
        # BOSC's newest cover count is as of 2026-03-15, PRZO's 2026-03-25: each has a tagged half-year 6-K after it
        ("BOSC", date(2026, 3, 15), "0001213900-26-104997", date(2026, 6, 30)),
        ("PRZO", date(2026, 3, 25), "0001185185-26-003718", date(2026, 6, 30)),
    ],
)
def test_the_newest_tagged_6k_after_the_count_it_would_replace(ticker, after, accession, period):
    f = i6.newest_tagged_6k(_subs(ticker), after=after)
    assert f is not None
    assert (f.accession, f.report_date) == (accession, period)
    assert f.report_date <= f.filed


def test_no_6k_when_none_is_newer():
    assert i6.newest_tagged_6k(_subs("LAES"), after=date(2026, 6, 30)) is None


def test_the_documents_to_try_are_the_exhibit_then_the_6k():
    """The accession's SGML document list: EX-99.1 first, the 6-K wrapper after it; the XBRL schema files and the
    rendered R pages are never candidates."""
    header = (_FX / "LAES-6k-documents.txt").read_text(encoding="utf-8")
    assert i6.document_candidates(header, _WRAPPER) == [_EX99, _WRAPPER]


# --- what is read ----------------------------------------------------------------------------------------------


def test_laes_half_year_counts_at_the_period_end():
    """S22: the 20-F says 191,525,129 ordinary shares at 2025-12-31; the 6-K's statements tag 223,430,764 ordinary
    and 1,499,800 F shares outstanding at 2026-06-30 (issued equal). The comparative 2025-12-31 column, the
    equity-statement columns (another axis) and the hidden facts are not read. Weighing the F shares (five times an
    ordinary share's dividend) is the class rule's, at the wiring: 223,430,764 + 5 x 1,499,800 = 230,929,764, the
    steward's verified value."""
    f = _laes_6k()
    r = i6.read_interim(_ex99(), f, "https://example.invalid/ex99")
    assert r is not None
    assert r.period_end == date(2026, 6, 30)
    assert r.flags == (i6.INTERIM_6K,) and r.readable
    assert [(c.key, c.member, c.value) for c in r.outstanding] == [
        ("CommonStock", "us-gaap:CommonStockMember", 223_430_764),
        ("F", "laes:CommonClassFSharesMember", 1_499_800),
    ]
    assert [(c.key, c.value) for c in r.issued] == [("CommonStock", 223_430_764), ("F", 1_499_800)]


def test_every_count_carries_the_printed_line():
    r = i6.read_interim(_ex99(), _laes_6k(), "https://example.invalid/ex99")
    assert r is not None
    for c in r.outstanding:
        assert c.passage.kind == "statements"
        assert c.passage.anchor == c.shown
        assert "Total number of fully paid-in outstanding shares" in c.passage.excerpt
        assert c.shown in c.passage.excerpt


def test_a_document_with_no_tagged_count_reads_nothing():
    """The 6-K wrapper itself (the same accession's primary document) tags no share count."""
    header = (_FX / "LAES-6k-documents.txt").read_text(encoding="utf-8")
    assert "nonFraction" not in header
    assert i6.read_interim(header, _laes_6k(), "ref") is None


# --- what it costs ---------------------------------------------------------------------------------------------


class _Client:
    """Serves LAES's accession from the fixtures and records every request."""

    def __init__(self) -> None:
        self.keys: list[str] = []
        self.texts = {
            f"forms/{_LAES_6K}/{_LAES_6K}-index-headers.html": (
                _FX / "LAES-6k-documents.txt"
            ).read_text(encoding="utf-8"),
            f"forms/{_LAES_6K}/{_EX99}": _ex99(),
        }

    def get_text(self, url: str, cache_key: str) -> str:
        self.keys.append(cache_key)
        if cache_key not in self.texts:
            raise AssertionError(f"unexpected fetch: {cache_key}")
        return self.texts[cache_key]


def test_two_requests_read_the_6k():
    """The index headers and the exhibit: two documents, both under the accession's immutable ``forms/`` keys; the
    wrapper is never fetched once the exhibit reads."""
    client = _Client()
    reading, why = i6.fetch_interim(client, 1951222, _laes_6k())  # type: ignore[arg-type]
    assert why == "read" and reading is not None
    assert client.keys == [
        f"forms/{_LAES_6K}/{_LAES_6K}-index-headers.html",
        f"forms/{_LAES_6K}/{_EX99}",
    ]
    assert reading.source_ref.endswith(f"/1951222/{_LAES_6K.replace('-', '')}/{_EX99}")
