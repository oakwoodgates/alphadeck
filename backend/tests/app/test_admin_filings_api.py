"""The steward's filing reader (``GET /admin/filings/...``, ``app/routers/admin_filings.py``) over a cache-shaped temp
folder built from recorded SEC fixtures, and the company page's split list (``GET /admin/platform-values/{id}``).

- The document list; "not cached" answered 200 with ``cached: false`` and nothing fetched (any SEC request fails the
  test); the passages around a number found with or without thousands separators, paged by ``offset``/``limit``; the
  window around ``at``; ``find`` with ``at`` refused; a non-text document listed only.
- The path guard through the URL: a traversal never reads outside the cache's ``forms`` folder.
- Scope: a plain user is refused (403) and a steward reads, with REAL sign-ins (the queue proof's ``world``).
- The company page carries the company's split list.
"""

# ruff: noqa: F811 — ``world`` is the queue proof's fixture, imported and taken by name
from __future__ import annotations

from datetime import date

import pytest

from app.main import app
from app.routers.admin_filings import get_edgar_cache_dir
from domain.scopes import DATA_TENANT_ID
from ingest.edgar import cached_filing
from ingest.edgar import client as edgar_client
from tests import filing_cache_fixtures as fc
from tests.app.test_admin_platform_values_queue_api import (  # noqa: F401 — ``world`` is a fixture
    _company,
    world,
)

BASE = "/admin/filings"


@pytest.fixture
def cache(tmp_path, monkeypatch):
    root = fc.build(tmp_path)

    def no_request(
        *args, **kwargs
    ):  # the reader reads the cache only: any SEC request fails the test
        raise AssertionError("the filing reader made an SEC request")

    monkeypatch.setattr(edgar_client, "polite_get", no_request)
    cached_filing.memo_clear()
    app.dependency_overrides[get_edgar_cache_dir] = lambda: root
    yield root
    app.dependency_overrides.pop(get_edgar_cache_dir, None)


def test_the_accessions_cached_documents_are_listed(client, cache):
    r = client.get(f"{BASE}/{fc.ANNUAL}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cached"] is True and body["note"] is None
    assert [(d["name"], d["text"]) for d in body["documents"]] == [
        (fc.ANNUAL_DOC, True),
        (fc.IMAGE_DOC, False),
        (fc.FORM25_DOC, True),
    ]
    assert body["documents"][0]["size_bytes"] == fc.ANNUAL_SOURCE.stat().st_size


def test_what_the_cache_lacks_answers_not_cached_and_fetches_nothing(client, cache):
    listed = client.get(f"{BASE}/{fc.NOT_CACHED}")
    assert listed.status_code == 200
    assert listed.json()["cached"] is False and listed.json()["documents"] == []
    assert "nothing was fetched" in listed.json()["note"]
    for path in (f"{BASE}/{fc.NOT_CACHED}/{fc.ANNUAL_DOC}", f"{BASE}/{fc.ANNUAL}/absent.htm"):
        r = client.get(path, params={"find": fc.COUNT_DIGITS})
        assert r.status_code == 200, r.text
        assert r.json()["cached"] is False and r.json()["matches"] == []
        assert "nothing was fetched" in r.json()["note"]


@pytest.mark.parametrize("term", [fc.COUNT_DIGITS, fc.COUNT_PRINTED])
def test_a_number_is_found_with_or_without_separators_and_paged(client, cache, term):
    url = f"{BASE}/{fc.ANNUAL}/{fc.ANNUAL_DOC}"
    whole = client.get(url, params={"find": term}).json()
    assert whole["cached"] and whole["text"] and whole["find"] == term
    assert whole["matches_total"] == fc.COUNT_TIMES and len(whole["matches"]) == fc.COUNT_TIMES
    assert all(m["matched"] == fc.COUNT_PRINTED for m in whole["matches"])
    assert all(m["grouping"] == "exact" for m in whole["matches"]) and not whole["matches_capped"]
    assert all(m["start"] <= m["at"] < m["end"] for m in whole["matches"])
    page = client.get(url, params={"find": term, "offset": 1, "limit": 2}).json()
    assert page["offset"] == 1 and page["matches_total"] == fc.COUNT_TIMES
    assert [m["at"] for m in page["matches"]] == [m["at"] for m in whole["matches"][1:3]]
    # the window opened at a match shows the same place
    at = whole["matches"][0]["at"]
    window = client.get(url, params={"at": at}).json()["window"]
    assert window["start"] <= at and fc.COUNT_PRINTED in window["text"]
    assert window["text"][at - window["start"] :].startswith(fc.COUNT_PRINTED)


def test_the_window_defaults_to_the_start_and_find_with_at_is_refused(client, cache):
    url = f"{BASE}/{fc.ANNUAL}/{fc.ANNUAL_DOC}"
    body = client.get(url).json()
    assert body["window"]["start"] == 0 and body["window"]["end"] == len(body["window"]["text"])
    assert body["chars_total"] > body["window"]["end"]
    r = client.get(url, params={"find": "shares", "at": 10})
    assert r.status_code == 422
    for short in ("   ", "ab", "123", "1,23"):  # the route's 3 characters, then the module's rules
        assert client.get(url, params={"find": short}).status_code == 422, short
    end = client.get(url, params={"at": body["chars_total"] - 10}).json()["window"]
    assert end["at_end"] is True and end["end"] == body["chars_total"]
    past = client.get(url, params={"at": body["chars_total"] + 5}).json()["window"]
    assert past == {
        "start": body["chars_total"],
        "end": body["chars_total"],
        "text": "",
        "at_end": True,
    }
    assert body["window"]["at_end"] is False


def test_a_document_over_the_size_cap_answers_too_large(client, cache, monkeypatch):
    monkeypatch.setattr(cached_filing, "MAX_DOCUMENT_BYTES", 1_000)
    body = client.get(f"{BASE}/{fc.ANNUAL}/{fc.ANNUAL_DOC}", params={"find": "shares"}).json()
    assert body["too_large"] is True and body["text"] is False and body["matches"] == []
    assert (
        "Too large to read here" in body["note"] and f"{body['size_bytes']:,} bytes" in body["note"]
    )


def test_a_read_with_every_slot_taken_answers_503_busy(client, cache, monkeypatch):
    monkeypatch.setattr(cached_filing, "SLOT_WAIT_S", 0.05)
    held = [cached_filing._SLOTS.acquire(timeout=1) for _ in range(cached_filing.READ_SLOTS)]
    try:
        r = client.get(f"{BASE}/{fc.ANNUAL}/{fc.ANNUAL_DOC}")
        assert r.status_code == 503 and r.headers["Retry-After"] == "5"
        assert "busy" in r.json()["detail"]
    finally:
        for _ in held:
            cached_filing._SLOTS.release()


def test_a_common_term_is_counted_to_the_cap(client, cache):
    folder = cache / "forms" / fc.ANNUAL
    (folder / "many.txt").write_text("the " * 5_000, encoding="utf-8")
    body = client.get(f"{BASE}/{fc.ANNUAL}/many.txt", params={"find": "the", "limit": 3}).json()
    assert body["matches_total"] == cached_filing.COUNT_CAP and body["matches_capped"] is True
    assert len(body["matches"]) == 3 and body["matches"][0]["grouping"] is None
    over = client.get(f"{BASE}/{fc.ANNUAL}/many.txt", params={"find": "the", "offset": 1_001})
    assert over.status_code == 422


def test_a_non_text_document_is_listed_only(client, cache):
    body = client.get(f"{BASE}/{fc.ANNUAL}/{fc.IMAGE_DOC}").json()
    assert body["cached"] is True and body["text"] is False and body["window"] is None
    assert body["size_bytes"] > 0 and "listed only" in body["note"]


@pytest.mark.parametrize(
    "path",
    [
        f"{BASE}/{fc.ANNUAL}/..%2F..%2F{fc.SECRET}",
        f"{BASE}/{fc.ANNUAL}/..%2f{fc.SECRET}",
        f"{BASE}/{fc.ANNUAL}/%2e%2e",
        f"{BASE}/{fc.ANNUAL}/..%5C{fc.SECRET}",
        f"{BASE}/{fc.ANNUAL}/a..b",
        f"{BASE}/..%2F{fc.SECRET}",
        f"{BASE}/%2e%2e/{fc.SECRET}",
        f"{BASE}/{fc.ANNUAL}%2F..%2F..%2F{fc.SECRET}",
    ],
)
def test_a_traversal_never_reads_outside_the_forms_folder(client, cache, path):
    r = client.get(path)
    assert r.status_code in (404, 422), (path, r.status_code, r.text)
    assert fc.SECRET_TEXT not in r.text


def test_a_plain_user_is_refused_and_the_steward_reads(world, cache):
    for who in ("a", "b"):
        r = world[who].get(f"{BASE}/{fc.ANNUAL}")
        assert r.status_code == 403, r.text
        r = world[who].get(f"{BASE}/{fc.ANNUAL}/{fc.ANNUAL_DOC}", params={"find": "shares"})
        assert r.status_code == 403, r.text
    ok = world["s"].get(f"{BASE}/{fc.ANNUAL}/{fc.ANNUAL_DOC}", params={"find": fc.COUNT_DIGITS})
    assert ok.status_code == 200, ok.text
    assert ok.json()["matches_total"] == fc.COUNT_TIMES


def test_the_company_page_carries_its_split_list(client, db):
    from domain.splits import STATUS_CONFIRMED, STATUS_REJECTED
    from repositories import split_repo

    sid = _company(db, "TKSP")
    for key, frm, to, status, via in (
        (date(2025, 3, 3), 1, 10, STATUS_REJECTED, None),
        (date(2026, 5, 18), 2, 1, STATUS_CONFIRMED, "operator"),
    ):
        split_repo.append_version(
            db,
            tenant_id=DATA_TENANT_ID,
            security_id=sid,
            key_date=key,
            values={
                "status": status,
                "confirmed_via": via,
                "effective_date": key,
                "value_source": "sec",
                "ratio_from": frm,
                "ratio_to": to,
                "valid_from": key,
                "sec_accession": "0000000007-26-000001",
                "sec_document": "split-8k.htm",
            },
            action=split_repo.ACTION_DETECT,
            author=split_repo.AUTHOR_DETECT,
        )
    db.commit()
    r = client.get(f"/admin/platform-values/{sid}")
    assert r.status_code == 200, r.text
    assert r.json()["splits"] == [
        {
            "key_date": "2025-03-03",
            "effective_date": "2025-03-03",
            "ratio_from": 1.0,
            "ratio_to": 10.0,
            "label": "10-for-1 forward split",
            "status": "rejected",
            "sec_accession": "0000000007-26-000001",
            "sec_document": "split-8k.htm",
        },
        {
            "key_date": "2026-05-18",
            "effective_date": "2026-05-18",
            "ratio_from": 2.0,
            "ratio_to": 1.0,
            "label": "1-for-2 reverse split",
            "status": "confirmed",
            "sec_accession": "0000000007-26-000001",
            "sec_document": "split-8k.htm",
        },
    ]
    other = _company(db, "TKNO")
    assert client.get(f"/admin/platform-values/{other}").json()["splits"] == []
