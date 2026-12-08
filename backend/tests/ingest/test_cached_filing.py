"""The cached filing reader (``ingest/edgar/cached_filing.py``) over a cache-shaped temp folder built from recorded SEC
fixtures: the document list, the tag-stripped text (the extractor's own stripper), number and phrase search, the
window, "not cached" as an answer, and the path guard against traversal. DB-free; no request is ever made.
"""

from __future__ import annotations

import os

import pytest

from ingest.edgar import cached_filing as cf
from ingest.edgar.converts import visible_text
from tests import filing_cache_fixtures as fc


@pytest.fixture
def cache(tmp_path):
    return fc.build(tmp_path)


def test_the_documents_of_a_cached_accession_are_listed_by_name_with_size_and_text(cache):
    docs = cf.documents(cache, fc.ANNUAL)
    assert [d.name for d in docs] == [fc.ANNUAL_DOC, fc.IMAGE_DOC, fc.FORM25_DOC]
    sizes = {d.name: d.size_bytes for d in docs}
    assert sizes[fc.ANNUAL_DOC] == fc.ANNUAL_SOURCE.stat().st_size
    assert {d.name: d.text for d in docs} == {
        fc.ANNUAL_DOC: True,
        fc.IMAGE_DOC: False,
        fc.FORM25_DOC: True,
    }


def test_an_accession_or_a_document_the_cache_lacks_is_none_not_an_error(cache):
    assert cf.documents(cache, fc.NOT_CACHED) is None
    assert cf.read(cache, fc.NOT_CACHED, fc.ANNUAL_DOC) is None
    assert cf.read(cache, fc.ANNUAL, "absent.htm") is None


def test_the_text_is_the_extractors_visible_text_and_a_non_text_file_reads_as_none(cache):
    doc = cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC)
    raw = fc.ANNUAL_SOURCE.read_text(encoding="utf-8", errors="replace")
    assert doc.text == visible_text(raw) and "<" not in doc.text[:2000]
    image = cf.read(cache, fc.ANNUAL, fc.IMAGE_DOC)
    assert image.text is None and image.size_bytes > 0
    xml = cf.read(cache, fc.ANNUAL, fc.FORM25_DOC)
    assert "notificationOfRemoval" not in xml.text and "0000892553" in xml.text


@pytest.mark.parametrize("term", [fc.COUNT_DIGITS, fc.COUNT_PRINTED, "61 977 408"])
def test_a_number_matches_with_or_without_thousands_separators(cache, term):
    text = cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC).text
    total, matches = cf.find(text, term)
    assert total == fc.COUNT_TIMES
    assert all(m.matched == fc.COUNT_PRINTED for m in matches)
    for m in matches:
        assert text[m.at : m.at + len(m.matched)] == m.matched
        assert m.passage == text[m.start : m.end] and m.start <= m.at < m.end


def test_a_number_never_matches_inside_a_longer_number():
    text = "a 1,234,567 b 91,234,567 c 1,234,5670 d 1,234,567.5 e 1234567 f 1 234 567."
    total, matches = cf.find(text, "1234567")
    assert [m.matched for m in matches] == ["1,234,567", "1234567", "1 234 567"]
    assert total == 3
    assert cf.find("12,345.50 and 12,345.5", "12345.5")[0] == 1  # the decimals as written


def test_a_phrase_matches_case_insensitively_across_whitespace(cache):
    text = cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC).text
    total, _ = cf.find(text, "SHARE   capital")
    assert total >= 2
    assert cf.find(text, "no such phrase anywhere")[0] == 0


def test_find_pages_with_offset_and_limit(cache):
    text = cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC).text
    total, everything = cf.find(text, fc.COUNT_DIGITS, limit=50)
    _, first = cf.find(text, fc.COUNT_DIGITS, offset=0, limit=2)
    _, rest = cf.find(text, fc.COUNT_DIGITS, offset=2, limit=10)
    assert total == fc.COUNT_TIMES and [m.at for m in first + rest] == [m.at for m in everything]


def test_the_window_is_bounded_by_the_document():
    text = "x" * 10_000
    assert cf.window(text, 0)[:2] == (0, cf.WINDOW_AFTER)
    start, end, part = cf.window(text, 5_000)
    assert (start, end) == (5_000 - cf.WINDOW_BEFORE, 5_000 + cf.WINDOW_AFTER) and len(
        part
    ) == 4_000
    assert cf.window(text, 99_999)[:2] == (10_000 - cf.WINDOW_BEFORE, 10_000)


@pytest.mark.parametrize("term", ["", "   ", "x" * (cf.TERM_MAX + 1)])
def test_a_blank_or_overlong_term_is_refused(term):
    with pytest.raises(cf.InvalidName):
        cf.term_pattern(term)


@pytest.mark.parametrize(
    "accession",
    [
        "..",
        "../edgar_cache",
        "0000000001-26-000001/..",
        "..\\0000000001-26-000001",
        "0000000001-26-00001",  # one digit short
        "/etc/passwd",
        "C:\\Windows",
        "",
    ],
)
def test_an_accession_that_is_not_a_plain_key_is_refused(cache, accession):
    with pytest.raises(cf.InvalidName):
        cf.documents(cache, accession)
    with pytest.raises(cf.InvalidName):
        cf.read(cache, accession, fc.ANNUAL_DOC)


@pytest.mark.parametrize(
    "document",
    [
        "..",
        "../" + fc.SECRET,
        "../../" + fc.SECRET,
        "..\\" + fc.SECRET,
        "..%2F" + fc.SECRET,
        "sub/" + fc.ANNUAL_DOC,
        "/" + fc.SECRET,
        "C:" + fc.SECRET,
        ".hidden",
        "a..b.htm",
        "",
    ],
)
def test_a_document_name_that_is_not_a_plain_file_name_is_refused(cache, document):
    with pytest.raises(cf.InvalidName):
        cf.read(cache, fc.ANNUAL, document)


def test_a_link_out_of_the_folder_is_never_followed(cache):
    folder = cache / "forms" / fc.ANNUAL
    try:
        os.symlink(cache / fc.SECRET, folder / "escape.txt")
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create a symlink (Windows without the privilege)")
    with pytest.raises(cf.InvalidName):
        cf.read(cache, fc.ANNUAL, "escape.txt")
    assert "escape.txt" not in [d.name for d in cf.documents(cache, fc.ANNUAL)]
