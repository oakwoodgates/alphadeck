"""The located cover passage quotes the printed page, never the hidden inline-XBRL header (steward W3, S12).

VPG's 10-Q (0001437749-26-034772), cut with its hidden header kept (``tests/fixtures/sec_extractor/steward_w3/``,
README there): its ``ix:hidden`` block lists "25,000,000 25,000,000 12,297,543 12,256,197 ... 1,022,887" before the
cover, and the passage reader took that dump as the cover because the counts appear there first.
"""

from __future__ import annotations

from pathlib import Path

from ingest.edgar import inline_xbrl as ix
from ingest.edgar.converts import clean_filing_text, visible_text
from ingest.edgar.extract import _inline_cover_passage

_FX = (
    Path(__file__).resolve().parent.parent / "fixtures" / "sec_extractor" / "steward_w3" / "covers"
)
_RAW = (_FX / "VPG-10q.htm").read_text(encoding="utf-8")
_SENTENCE = (
    "As of November 4, 2026, the registrant h ad 12,297,543 shar es of its common stock and 1,022,887 shares of its "
    "Class B convertible common stock outstanding."
)


def test_the_hidden_header_is_where_the_old_passage_landed():
    """The bug, pinned: over ``clean_filing_text`` (hidden facts included) the first place both counts appear is the
    hidden dump, which carries no date a steward can check."""
    cover = ix.read_cover(_RAW)
    assert cover is not None
    old = _inline_cover_passage(clean_filing_text(_RAW), "ref", cover)
    assert old is not None
    assert "12,297,543 12,256,197" in old.excerpt
    assert _SENTENCE not in old.excerpt


def test_visible_text_drops_the_hidden_header():
    text = visible_text(_RAW)
    assert "12,256,197" not in text  # printed only in the hidden header of this cut
    assert _SENTENCE in text
    assert len(text) < len(clean_filing_text(_RAW))


def test_the_passage_is_the_printed_cover_sentence():
    cover = ix.read_cover(_RAW)
    assert cover is not None
    passage = _inline_cover_passage(visible_text(_RAW), "ref", cover)
    assert passage is not None
    assert _SENTENCE in passage.excerpt
    assert passage.anchor == "12,297,543"
