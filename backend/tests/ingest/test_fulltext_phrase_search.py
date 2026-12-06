"""``ingest.edgar.fulltext.search_company_phrase`` — one exact phrase in ONE company's filings (the vendor filing
search's request), with a fake of the client seam and through the real ``EdgarClient`` offline. No network, no DB.
"""

from __future__ import annotations

import json

import pytest

from ingest import CacheMiss
from ingest.edgar.client import EdgarClient, InvalidBody
from ingest.edgar.fulltext import (
    EftsErrorBody,
    PhraseHit,
    padded_cik,
    phrase_cache_key,
    search_company_phrase,
)
from tests.vendor_filing_fixtures import ERROR_BODY, ZERO_HITS, FakeEdgar, body, hit

TEXT = "45,278,499"
A, B, C = "0000012345-26-000123", "0000012345-26-000099", "0001104659-26-000007"


def test_the_request_is_the_exact_phrase_restricted_to_the_padded_cik_under_its_own_cache_key():
    client = FakeEdgar({TEXT: body(hit(A, "ex99-1.htm", "6-K", "2026-09-16"))})
    got = search_company_phrase(client, TEXT, "12345")
    assert client.asked == [
        (
            TEXT,
            "0000012345",
            "https://efts.sec.gov/LATEST/search-index?q=%2245,278,499%22&ciks=0000012345",
            "efts_phrase/0000012345_45_278_499.json",
        )
    ]
    assert got.total == 1
    assert got.hits == (PhraseHit(A, "ex99-1.htm", "6-K", "2026-09-16"),)
    assert not phrase_cache_key("0000012345", TEXT).startswith(
        "efts/"
    )  # never discovery's namespace


def test_the_newest_five_are_kept_and_the_total_is_the_services_own():
    days = ["2026-01-05", "2026-09-16", "2025-03-01", "2026-09-16", "2024-12-31", "2026-06-30"]
    hits = [hit(f"0000012345-26-{n:06d}", f"d{n}.htm", "6-K", d) for n, d in enumerate(days, 1)]
    hits.append(hit("0000012345-26-000050", "nodate.htm", "424B5", None))
    got = search_company_phrase(FakeEdgar({TEXT: body(*hits, total=212)}), TEXT, "0000012345")
    assert got.total == 212
    assert [(h.filed, h.accession[-6:]) for h in got.hits] == [
        ("2026-09-16", "000004"),  # the filing day descending, then the accession
        ("2026-09-16", "000002"),
        ("2026-06-30", "000006"),
        ("2026-01-05", "000001"),
        ("2025-03-01", "000003"),
    ]


def test_a_hit_is_read_from_its_id_and_source_and_the_same_document_is_listed_once():
    raw = [
        hit(A, "ex99-1.htm", "6-K", "2026-09-16"),
        hit(A, "ex99-1.htm", "6-K", "2026-09-16"),  # the same document twice
        hit(A, "main.htm", None, "2026-09-16", file_type="EX-99.2"),  # no form: the document's type
        {"_id": f"{B}:../../etc/passwd", "_source": {"form": "20-F", "file_date": "2026-03-01"}},
        {"_id": "nothing-usable", "_source": {}},  # no accession: cannot be linked, dropped
        "not a hit",
    ]
    got = search_company_phrase(FakeEdgar({TEXT: body(*raw, total=6)}), TEXT, "0000012345")
    assert set(got.hits) == {
        PhraseHit(A, "ex99-1.htm", "6-K", "2026-09-16"),
        PhraseHit(A, "main.htm", "EX-99.2", "2026-09-16"),
        PhraseHit(
            B, None, "20-F", "2026-03-01"
        ),  # the accession from the id; an odd file name is not kept
    }


def test_a_valid_page_with_no_hit_is_no_hit():
    got = search_company_phrase(FakeEdgar(), TEXT, "0000012345")
    assert (got.total, got.hits) == (0, ())


@pytest.mark.parametrize(
    "bad",
    [
        ERROR_BODY,  # a 2xx error reply
        {"hits": {"hits": []}},  # no total
        {"message": "Forbidden"},
        body(total=3),  # reports hits and lists none
        body(hit(C, "a.htm", "8-K", "2026-01-01"), total=0),  # lists a hit and reports none
        body({"_id": "junk", "_source": {}}, total=1),  # nothing that can be linked
    ],
)
def test_a_reply_that_is_not_a_usable_results_page_is_a_failure_never_no_hit(bad):
    with pytest.raises(EftsErrorBody):
        search_company_phrase(FakeEdgar({TEXT: bad}), TEXT, "0000012345")


@pytest.mark.parametrize("cik", [None, "", "abc", "0", "12345678901"])
def test_a_cik_that_is_not_a_number_is_refused_before_any_request(cik):
    client = FakeEdgar()
    assert padded_cik(cik) is None
    with pytest.raises(ValueError):
        search_company_phrase(client, TEXT, cik)
    assert client.asked == []


def test_padded_cik():
    assert padded_cik("12345") == padded_cik(" 0000012345 ") == "0000012345"


def test_through_the_real_client_offline_a_cached_page_answers_and_a_poisoned_one_fails(tmp_path):
    """The client's own cache and body check: a cached page is served, a missing one is a ``CacheMiss`` (no
    request), and a cached error reply is rejected, never read as "no hit"."""
    client = EdgarClient(cache_dir=tmp_path, allow_live=False)
    with pytest.raises(CacheMiss):
        search_company_phrase(client, TEXT, "0000012345")
    path = tmp_path / phrase_cache_key("0000012345", TEXT)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(body(hit(A, "ex99-1.htm", "6-K", "2026-09-16"))), encoding="utf-8")
    assert search_company_phrase(client, TEXT, "0000012345").total == 1
    path.write_text(json.dumps(ERROR_BODY), encoding="utf-8")
    with pytest.raises(InvalidBody):
        search_company_phrase(client, TEXT, "0000012345")
    path.write_text(json.dumps(ZERO_HITS), encoding="utf-8")
    assert search_company_phrase(client, TEXT, "0000012345").total == 0
