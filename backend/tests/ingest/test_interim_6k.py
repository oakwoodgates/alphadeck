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

from domain.extraction import Tier
from ingest import CacheMiss
from ingest.edgar import interim_6k as i6
from ingest.edgar.annual_shares import extract_annual_shares, with_interim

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


# --- the candidate, end to end ---------------------------------------------------------------------------------

_LAES_20F = (
    Path(__file__).resolve().parent.parent
    / "fixtures"
    / "sec_extractor"
    / "annual"
    / "steward-2026-11-30"
    / "LAES-20f.txt"
)
_LAES_20F_URL = (
    "https://www.sec.gov/Archives/edgar/data/1951222/000110465926037706/laes-20251231x20f.htm"
)
_TODAY = date(2026, 11, 30)


def _laes_annual():
    text = _LAES_20F.read_text(encoding="utf-8")
    [fact] = extract_annual_shares(
        None,
        text,
        annual_ref=_LAES_20F_URL,
        annual_form="20-F",
        report_date=date(2025, 12, 31),
        today=_TODAY,
        filed=date(2026, 3, 31),
    )
    return fact, text


def test_laes_6k_count_replaces_the_year_end_count_as_a_candidate():
    """S22, end to end on the real filings: the 20-F cover (W1's LAES fixture) weighs 191,525,129 ordinary and
    1,499,800 F shares to 199,024,129 at 2025-12-31; the half-year 6-K's tagged counts at 2026-06-30, weighed by the
    same words (each F share five times an ordinary share's dividend), give 223,430,764 + 5 x 1,499,800 = 230,929,764,
    the steward's verified value. FLAG, source ``interim-6k``, dated by the statements' period end; the 20-F reading
    is named in the note, and two documents were fetched."""
    annual, text = _laes_annual()
    assert annual.value == 199_024_129 and annual.event_date == date(2025, 12, 31)
    client = _Client()
    [fact] = with_interim(client, 1951222, _subs("LAES"), [annual], text, today=_TODAY)  # type: ignore[arg-type]
    assert fact.value == 230_929_764
    assert fact.event_date == date(2026, 6, 30)
    assert fact.tier is Tier.FLAG
    assert fact.source == i6.INTERIM_SOURCE
    assert fact.source_ref.endswith(f"/1951222/{_LAES_6K.replace('-', '')}/{_EX99}")
    assert fact.flags == [i6.INTERIM_6K, "class-weighted"]
    assert "199,024,129 as of 2025-12-31" in fact.note
    assert any(
        "Total number of fully paid-in outstanding shares" in p.excerpt
        for p in fact.located_passages
    )
    assert len(client.keys) == 2


def test_no_newer_tagged_6k_leaves_the_candidate_and_makes_no_request():
    """A candidate already dated at or after the newest tagged 6-K's period end is unchanged."""
    annual, text = _laes_annual()
    later = annual.model_copy(update={"event_date": date(2026, 6, 30)})
    client = _Client()
    out = with_interim(client, 1951222, _subs("LAES"), [later], text, today=_TODAY)  # type: ignore[arg-type]
    assert out == [later]
    assert client.keys == []


def test_a_6k_that_cannot_be_read_flags_the_year_end_candidate():
    """The same 6-K when no fetched document tags a count (the document list served in place of the exhibit): the
    20-F candidate stays, flagged ``interim-unread`` with the reason; never silently current."""
    annual, text = _laes_annual()
    client = _Client()
    listing = (_FX / "LAES-6k-documents.txt").read_text(encoding="utf-8")
    client.texts[f"forms/{_LAES_6K}/{_EX99}"] = listing
    client.texts[f"forms/{_LAES_6K}/{_WRAPPER}"] = listing
    [fact] = with_interim(client, 1951222, _subs("LAES"), [annual], text, today=_TODAY)  # type: ignore[arg-type]
    assert fact.value == annual.value and fact.event_date == annual.event_date
    assert fact.flags == [*annual.flags, i6.INTERIM_UNREAD]
    assert "could not be read: no-share-count" in fact.note


# --- a 6-K that fails to read never fails the company ------------------------------------------------------------


class _Failing(_Client):
    """Raises ``exc`` on every fetch of the 6-K's accession (its cache missing, or SEC failing)."""

    def __init__(self, exc: Exception) -> None:
        super().__init__()
        self.exc = exc

    def get_text(self, url: str, cache_key: str) -> str:
        self.keys.append(cache_key)
        raise self.exc


@pytest.mark.parametrize(
    ("exc", "why"),
    [
        (
            CacheMiss("forms/0001213900-26-099476/0001213900-26-099476-index-headers.html"),
            "not cached",
        ),
        (
            RuntimeError("SEC answered 503 for https://www.sec.gov/secret-url"),
            "read failed (RuntimeError)",
        ),
    ],
    ids=["cache-miss", "raising-client"],
)
def test_a_6k_that_fails_to_fetch_keeps_the_20f_candidate(exc, why):
    """A cache-only snapshot (the 6-K not cached) or a failed SEC fetch: the 20-F candidate stands, unchanged but
    for ``interim-unread`` and the reason in its note, which names the failure's kind and never its text.
    """
    annual, text = _laes_annual()
    client = _Failing(exc)
    [fact] = with_interim(client, 1951222, _subs("LAES"), [annual], text, today=_TODAY)  # type: ignore[arg-type]
    assert (fact.value, fact.event_date, fact.source) == (
        annual.value,
        annual.event_date,
        annual.source,
    )
    assert fact.flags == [*annual.flags, i6.INTERIM_UNREAD]
    assert f"could not be read: {why}" in fact.note
    assert "secret-url" not in fact.note
    assert client.keys == [f"forms/{_LAES_6K}/{_LAES_6K}-index-headers.html"]


def test_the_20fs_own_cache_miss_still_fails_the_company():
    """Only the 20-F's own read fails the company, as before: its primary document not cached raises."""
    from ingest.edgar.annual_shares import annual_shares_for_security

    class _No20F:
        def get_json(self, url: str, cache_key: str) -> dict:
            if cache_key.startswith("submissions/"):
                return _subs("LAES")
            raise AssertionError(f"unexpected get_json: {cache_key}")

        def get_text(self, url: str, cache_key: str) -> str:
            raise CacheMiss(cache_key)

    with pytest.raises(CacheMiss):
        annual_shares_for_security(_No20F(), 1951222, today=_TODAY)  # type: ignore[arg-type]


def test_tagged_6ks_ignores_string_zero_is_xbrl():
    subs = {
        "filings": {
            "recent": {
                "form": ["6-K"],
                "isXBRL": ["0"],
                "filingDate": ["2026-09-14"],
                "reportDate": ["2026-06-30"],
                "accessionNumber": ["0001213900-26-099476"],
                "primaryDocument": ["doc.htm"],
            }
        }
    }
    assert i6.tagged_6ks(subs) == []


def test_annual_facts_for_security_forwards_has_f6_to_with_interim(monkeypatch):
    """Regression: ``annual_facts_for_security`` must forward ``has_f6_filing`` into ``with_interim`` so an F-6-only
    ADR with a newer tagged 6-K withholds the cap (``unread``) rather than pricing 1:1."""
    from ingest.edgar import annual_runway as ar
    from ingest.edgar import statement_sources as ss

    seen: dict[str, object] = {}
    subs = {
        "filings": {
            "recent": {
                "form": ["20-F", "F-6"],
                "filingDate": ["2026-04-01", "2024-01-01"],
                "reportDate": ["2025-12-31", "2024-01-01"],
                "accessionNumber": ["0001213900-26-000001", "0001213900-24-000002"],
                "primaryDocument": ["f20.htm", "f6.htm"],
            }
        }
    }
    monkeypatch.setattr(ar, "fetch_submissions", lambda client, cik: subs)
    monkeypatch.setattr(
        ar,
        "_latest_annual_filing",
        lambda client, cik, subs=None: (
            "https://sec.example/f20.htm",
            "<html/>",
            "text",
            date(2025, 12, 31),
            "20-F",
        ),
    )
    monkeypatch.setattr(ar, "_companyfacts_or_none", lambda client, cik: None)
    monkeypatch.setattr(ss, "resolve_statements", lambda *a, **kw: None)
    monkeypatch.setattr(ar, "extract_annual_shares", lambda *a, **kw: [])
    monkeypatch.setattr(ar, "extract_annual_runway", lambda *a, **kw: ([], None))

    def fake_with_interim(*args, **kwargs):
        seen.update(kwargs)
        return []

    monkeypatch.setattr(ar, "with_interim", fake_with_interim)
    ar.annual_facts_for_security(object(), 1, today=_TODAY)  # type: ignore[arg-type]
    assert seen.get("has_f6_filing") is True


# --- 0229: the ratio's read day, and the ratio the 6-K's own text states ---------------------------------------------
#
# Real 6-K documents: fixtures/sec_extractor/annual/steward-2026-12-05/ (README there). LAES carries no ADS; to test the
# comparison its 20-F candidate is given a known ratio by ``model_copy`` (a direct input), and the 6-K's own reading is
# the real TRIB or HSAI document's (``annual_shares.ads_reading_in``).

_FX_0229 = (
    Path(__file__).resolve().parent.parent
    / "fixtures"
    / "sec_extractor"
    / "annual"
    / "steward-2026-12-05"
)


def _own(name: str, at: date):
    from ingest.edgar.annual_shares import ads_reading_in
    from ingest.edgar.converts import visible_text

    return ads_reading_in(visible_text((_FX_0229 / name).read_text(encoding="utf-8")), at)


def _with_ratio(annual, ratio: int):
    return annual.model_copy(
        update={
            "ads_ratio": ratio,
            "ads_shares_per_ads": float(ratio),
            "ads_ratio_status": "known",
            "ads_ratio_read_on": date(2026, 3, 31),
        }
    )


def _laes_reading():
    r = i6.read_interim(_ex99(), _laes_6k(), "https://example.invalid/ex99")
    assert r is not None
    return r


def test_trib_6k_states_its_own_ratio():
    """TRIB's 6-K 0001554855-26-001851: "each ADS represents 600 ordinary shares"."""
    own = _own("TRIB-6k-0001554855-26-001851-main.htm", date(2026, 8, 13))
    assert own.status == "known" and own.ratio == 600


def test_a_6k_ratio_that_differs_from_the_20fs_makes_the_row_unread():
    """The 20-F's 20 per ADS against the 6-K's own 600: never silently one or the other. The row is UNREAD, flagged
    ``ads-ratio-stale``, with no ratio and no read day (the cap is withheld until the steward sets it).
    """
    annual, text = _laes_annual()
    own = _own("TRIB-6k-0001554855-26-001851-main.htm", date(2026, 8, 13))
    fact = i6.interim_fact(
        _with_ratio(annual, 20), _laes_reading(), annual_text=text, today=_TODAY, ads_own=own
    )
    assert fact.ads_ratio_status == "unread"
    assert fact.ads_ratio is None and fact.ads_shares_per_ads is None
    assert fact.ads_ratio_read_on is None
    assert i6.ADS_RATIO_STALE in fact.flags
    assert "600:1, not the 20-F's reading" in fact.note


def test_a_6k_ratio_the_reader_cannot_settle_makes_the_row_unread():
    """TRIB's announcement 6-K (0001554855-26-001607) states the change from 20 to 600 in a sentence the reader cannot
    date: unread, ``ads-ratio-stale``."""
    annual, text = _laes_annual()
    own = _own("TRIB-6k-0001554855-26-001607-ex99-1.htm", date(2026, 7, 22))
    assert own.status == "unread"
    fact = i6.interim_fact(
        _with_ratio(annual, 20), _laes_reading(), annual_text=text, today=_TODAY, ads_own=own
    )
    assert fact.ads_ratio_status == "unread" and i6.ADS_RATIO_STALE in fact.flags


def test_the_same_ratio_on_the_6k_is_read_on_the_6ks_filing_day():
    """A 20-F reading of 600 and the 6-K's own 600: the ratio stands, read on the 6-K's filing day."""
    annual, text = _laes_annual()
    reading = _laes_reading()
    own = _own("TRIB-6k-0001554855-26-001851-main.htm", date(2026, 8, 13))
    fact = i6.interim_fact(
        _with_ratio(annual, 600), reading, annual_text=text, today=_TODAY, ads_own=own
    )
    assert fact.ads_ratio_status == "known" and fact.ads_shares_per_ads == 600
    assert fact.ads_ratio_read_on == reading.filing.filed
    assert i6.ADS_RATIO_STALE not in fact.flags


def test_no_ratio_on_the_6k_keeps_the_20fs_reading_and_its_day():
    """LAES's own 6-K states no ADS ratio: the 20-F's ratio rides, read on the 20-F's day, so a ratio change listed
    after that day and on or before the 6-K's date withholds the cap (``domain.ads``)."""
    annual, text = _laes_annual()
    reading = _laes_reading()
    from ingest.edgar.annual_shares import ads_reading_in

    own = ads_reading_in(reading.text, reading.period_end)
    assert own.status is None
    fact = i6.interim_fact(
        _with_ratio(annual, 20), reading, annual_text=text, today=_TODAY, ads_own=own
    )
    assert fact.ads_ratio_status == "known" and fact.ads_shares_per_ads == 20
    assert fact.ads_ratio_read_on == date(2026, 3, 31)
    assert i6.ADS_RATIO_STALE not in fact.flags


@pytest.mark.xfail(
    strict=True,
    reason="the existing ADS ratio readers do not read HSAI's wording ('each ADS now represents eight (8) Class B "
    "ordinary shares'); a known gap reported with 0229, not built here",
)
def test_hsai_6k_states_its_new_ratio():
    own = _own("HSAI-6k-0001104659-26-082432.htm", date(2026, 7, 10))
    assert own.status == "known" and own.ratio == 8
