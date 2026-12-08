"""The cached filing reader (``ingest/edgar/cached_filing.py``) over a cache-shaped temp folder built from recorded SEC
fixtures: the document list, the stripped text (the extractor's stripper for markup, a plain text as written), the
number matcher (thousands grouping only at group boundaries, each match's grouping), phrase search with its minimum,
the count cap, the window, the size cap, the memo, the read slots, "not cached" as an answer, and the path guard
against traversal. DB-free; no request is ever made.
"""

from __future__ import annotations

import os
import threading

import pytest

from ingest.edgar import cached_filing as cf
from ingest.edgar.converts import visible_text
from tests import filing_cache_fixtures as fc


@pytest.fixture
def cache(tmp_path):
    cf.memo_clear()
    yield fc.build(tmp_path)
    cf.memo_clear()


def _texts(text: str, term: str) -> list[str]:
    return [m.matched for m in cf.find(text, term, limit=50).matches]


def test_the_documents_of_a_cached_accession_are_listed_by_name_with_size_and_text(cache):
    docs = cf.documents(cache, fc.ANNUAL)
    assert [d.name for d in docs] == [fc.ANNUAL_DOC, fc.IMAGE_DOC, fc.FORM25_DOC]
    assert {d.name: d.size_bytes for d in docs}[fc.ANNUAL_DOC] == fc.ANNUAL_SOURCE.stat().st_size
    assert {d.name: d.text for d in docs} == {
        fc.ANNUAL_DOC: True,
        fc.IMAGE_DOC: False,
        fc.FORM25_DOC: True,
    }


def test_an_accession_or_a_document_the_cache_lacks_is_none_not_an_error(cache):
    assert cf.documents(cache, fc.NOT_CACHED) is None
    assert cf.read(cache, fc.NOT_CACHED, fc.ANNUAL_DOC) is None
    assert cf.read(cache, fc.ANNUAL, "absent.htm") is None


def test_markup_is_the_extractors_visible_text_and_a_non_text_file_reads_as_none(cache):
    doc = cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC)
    raw = fc.ANNUAL_SOURCE.read_text(encoding="utf-8", errors="replace")
    assert doc.text == visible_text(raw) and "<" not in doc.text[:2000]
    image = cf.read(cache, fc.ANNUAL, fc.IMAGE_DOC)
    assert image.text is None and image.size_bytes > 0 and not image.too_large
    xml = cf.read(cache, fc.ANNUAL, fc.FORM25_DOC)
    assert "notificationOfRemoval" not in xml.text and "0000892553" in xml.text


def test_a_plain_txt_keeps_its_angle_brackets_and_a_wrapped_one_is_stripped():
    prose = "Revenue grew <10% and costs were > 5%.\n\n  Shares   outstanding: 1,234,567."
    assert cf.strip(prose, "notes.txt") == (
        "Revenue grew <10% and costs were > 5%. Shares outstanding: 1,234,567."
    )
    sgml = (
        "<SEC-DOCUMENT>0001.txt\n<DOCUMENT>\n<TYPE>10-K\n<TEXT><html><p>1,234,567 shares</p></html>"
    )
    assert "<" not in cf.strip(sgml, "0001.txt") and "1,234,567 shares" in cf.strip(
        sgml, "0001.txt"
    )
    assert cf.strip(prose, "page.htm") == visible_text(prose)


@pytest.mark.parametrize("term", [fc.COUNT_DIGITS, fc.COUNT_PRINTED, "61 977 408"])
def test_the_recorded_count_is_found_however_the_term_is_written(cache, term):
    text = cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC).text
    found = cf.find(text, term)
    assert found.total == fc.COUNT_TIMES and not found.capped
    for m in found.matches:
        assert m.matched == fc.COUNT_PRINTED and m.grouping == "exact"
        assert text[m.at : m.at + len(m.matched)] == m.matched
        assert m.passage == text[m.start : m.end] and m.start <= m.at < m.end


@pytest.mark.parametrize(
    "text,grouping",
    [
        ("held 61977408 shares", "exact"),
        ("held 61,977,408 shares", "exact"),
        ("held 61,977,408.00 shares", "exact"),
        ("held 61.977.408 shares", "period"),
        ("held 61.977.408,00 shares", "period"),
        ("held 61 977 408 shares", "spaced"),
        ("held 61,977, 408 shares", "spaced"),  # 61,977,<span>408</span> strips to this
        ("held 61, 977, 408 shares", "spaced"),
        ("held 61. 977. 408 shares", "spaced"),
    ],
)
def test_a_number_matches_each_real_printed_form_with_its_grouping(text, grouping):
    for term in ("61977408", "61,977,408", "61 977 408"):
        found = cf.find(text, term).matches
        assert len(found) == 1, (text, term)
        assert found[0].grouping == grouping and found[0].matched in text


def test_the_tagged_last_group_is_found_through_the_stripper():
    text = visible_text("<p>61,977,<span>408</span> shares</p>")
    assert [(m.matched, m.grouping) for m in cf.find(text, "61977408").matches] == [
        ("61,977, 408", "spaced")
    ]


@pytest.mark.parametrize(
    "text",
    [
        "61,977 408",  # two cells: a comma group then a bare space
        "61,977 | 408",
        "6,19,77,408",  # separators off the thousands boundaries
        "619,77,408",
        "61,977.408",  # two kinds of separator
        "61 977,408",
        "161,977,408",  # inside a longer number, each side
        "61,977,4081",
        "61,977,408,123",
        "61.977.408.123",
        "1,61,977,408",
        "9.61977408",
        "61977408123",
    ],
)
def test_a_number_never_matches_across_cells_off_grouping_or_inside_a_longer_number(text):
    assert _texts(text, "61977408") == [], text


def test_small_numbers_follow_the_same_grouping_rules():
    assert _texts("1 2 3 4 and 12 34", "1234") == []
    assert _texts("1,234 and 1234 and 1 234 and 1.234", "1234") == [
        "1,234",
        "1234",
        "1 234",
        "1.234",
    ]
    assert _texts("a 1,234,567 b 91,234,567 c 1,234,5670 d 1,234,567.5 e", "1234567") == [
        "1,234,567",
        "1,234,567.5",
    ]


def test_a_decimal_in_the_term_must_be_printed():
    assert _texts("12,345.50 and 12,345.5 and 12,345", "12345.5") == ["12,345.5"]


def test_a_phrase_matches_case_insensitively_across_whitespace(cache):
    text = cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC).text
    assert cf.find(text, "SHARE   capital").total >= 2
    assert cf.find(text, "no such phrase anywhere").total == 0
    assert all(m.grouping is None for m in cf.find(text, "share capital").matches)


@pytest.mark.parametrize("term", ["", "  ", "ab", " a ", "123", "1,23", "x" * (cf.TERM_MAX + 1)])
def test_a_short_blank_or_overlong_term_is_refused(term):
    with pytest.raises(cf.InvalidName):
        cf.term_pattern(term)


def test_unicode_digits_are_a_word_never_a_number():
    arabic = "\u0666\u0661\u0669\u0667\u0667\u0664\u0660\u0668"  # 61977408 in Arabic-Indic digits
    assert cf.find("held 61,977,408 shares", arabic).total == 0
    assert cf.find(f"held {arabic} shares", arabic).total == 1


def test_find_pages_with_offset_and_limit(cache):
    text = cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC).text
    everything = cf.find(text, fc.COUNT_DIGITS, limit=50).matches
    first = cf.find(text, fc.COUNT_DIGITS, offset=0, limit=2)
    rest = cf.find(text, fc.COUNT_DIGITS, offset=2, limit=10)
    assert first.total == rest.total == fc.COUNT_TIMES
    assert [m.at for m in first.matches + rest.matches] == [m.at for m in everything]


def test_the_count_stops_at_the_cap_and_only_the_page_is_built():
    text = "the " * 50_000
    found = cf.find(text, "the", offset=990, limit=20)
    assert found.total == cf.COUNT_CAP and found.capped
    assert [m.at for m in found.matches] == [4 * i for i in range(990, 1010)]
    exact = cf.find("the " * cf.COUNT_CAP, "the")
    assert exact.total == cf.COUNT_CAP and not exact.capped


def test_the_window_is_bounded_and_past_the_end_is_empty():
    text = "x" * 10_000
    assert cf.window(text, 0)[:2] == (0, cf.WINDOW_AFTER)
    start, end, part = cf.window(text, 5_000)
    assert (start, end) == (5_000 - cf.WINDOW_BEFORE, 5_000 + cf.WINDOW_AFTER) and len(
        part
    ) == 4_000
    assert cf.window(text, 9_999)[:2] == (10_000 - 1 - cf.WINDOW_BEFORE, 10_000)
    assert cf.window(text, 10_000) == (10_000, 10_000, "")
    assert cf.window(text, 99_999) == (10_000, 10_000, "")


def test_a_document_over_the_size_cap_is_not_read(cache, monkeypatch):
    monkeypatch.setattr(cf, "MAX_DOCUMENT_BYTES", 1_000)
    doc = cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC)
    assert doc.too_large and doc.text is None and doc.size_bytes > 1_000


def test_a_stripped_text_is_kept_in_the_memo_until_the_file_changes(cache, monkeypatch):
    calls = []
    real = cf.strip
    monkeypatch.setattr(cf, "strip", lambda raw, name: calls.append(name) or real(raw, name))
    first = cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC).text
    assert cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC).text == first and calls == [fc.ANNUAL_DOC]
    path = cache / "forms" / fc.ANNUAL / fc.ANNUAL_DOC
    path.write_text(path.read_text(encoding="utf-8") + "<p>appended</p>", encoding="utf-8")
    assert cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC).text.endswith("appended")
    assert calls == [fc.ANNUAL_DOC, fc.ANNUAL_DOC]


def test_the_memo_is_bounded_by_characters(monkeypatch):
    monkeypatch.setattr(cf, "MEMO_MAX_CHARS", 10)
    cf.memo_clear()
    for i in range(5):
        cf._memo_put(("k", i, 0), "abcd")
    assert cf._MEMO_CHARS[0] <= 10 and list(cf._MEMO) == [("k", 3, 0), ("k", 4, 0)]
    cf._memo_put(("big", 0, 0), "x" * 11)  # larger than the whole memo: never kept
    assert ("big", 0, 0) not in cf._MEMO
    cf.memo_clear()


def test_a_read_with_every_slot_taken_says_busy_and_does_not_hang(cache, monkeypatch):
    monkeypatch.setattr(cf, "SLOT_WAIT_S", 0.05)
    held = [cf._SLOTS.acquire(timeout=1) for _ in range(cf.READ_SLOTS)]
    try:
        assert all(held)
        with pytest.raises(cf.Busy):
            cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC)
    finally:
        for _ in held:
            cf._SLOTS.release()
    assert cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC).text  # a free slot reads


def test_two_reads_at_once_share_the_slots(cache):
    out: list[int] = []

    def go():
        out.append(len(cf.read(cache, fc.ANNUAL, fc.ANNUAL_DOC).text))

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(out)) == 1 and len(out) == 4


@pytest.mark.parametrize(
    "accession",
    [
        "..",
        "../edgar_cache",
        "0000000001-26-000001/..",
        "..\\0000000001-26-000001",
        "0000000001-26-00001",  # one digit short
        "0000000001-26-000001\n",  # a trailing newline
        "\u0660\u0660\u0660\u0660\u0660\u0660\u0660\u0660\u0660\u0661-26-000001",  # Arabic-Indic digits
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
        fc.ANNUAL_DOC + "\n",  # a trailing newline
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
