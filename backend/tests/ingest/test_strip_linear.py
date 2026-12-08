"""The filing stripper (``ingest/edgar/converts.py``: ``clean_filing_text``, ``visible_text``) is linear and gives
byte-identical output to the three plain ``re.sub`` calls it replaced (kept here as the reference).

The extractor quotes and offsets passages in this text, so a change of one byte would move extraction: the proof is
every recorded document under ``tests/fixtures`` (HTML, text, XML), generated inputs built from the characters that
matter (tags, case, unclosed openings), and the adversarial shapes that made the plain subs quadratic, which now
strip within a bound.
"""

from __future__ import annotations

import html as _html
import random
import re
import time
from pathlib import Path

import pytest

from ingest.edgar.converts import clean_filing_text, visible_text

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SUFFIXES = (".htm", ".html", ".txt", ".xml")
_IX = re.compile(r"(?is)<ix:header\b.*?</ix:header\s*>")


def reference_clean(html: str) -> str:
    """The stripper as it was: three plain subs."""
    t = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", _html.unescape(t)).strip()


def reference_visible(html: str) -> str:
    return reference_clean(_IX.sub(" ", html))


def _documents() -> list[Path]:
    return sorted(p for p in FIXTURES.rglob("*") if p.is_file() and p.suffix.lower() in SUFFIXES)


def test_there_are_recorded_documents_to_compare():
    assert len(_documents()) >= 100


def test_every_recorded_document_strips_byte_identically():
    differ = []
    for path in _documents():
        raw = path.read_text(encoding="utf-8", errors="replace")
        if visible_text(raw) != reference_visible(raw) or clean_filing_text(raw) != reference_clean(
            raw
        ):
            differ.append(str(path.relative_to(FIXTURES)))
    assert differ == []


_PIECES = [
    "<",
    ">",
    "<>",
    "a",
    " ",
    "\n",
    "&amp;",
    "<p>",
    "</p>",
    "<script",
    "<SCRIPT",
    "<Script x>",
    "</script>",
    "</SCRIPT>",
    "</scriptx>",
    "<style",
    "<STYLE>",
    "</style>",
    "</Style>",
    "<styles>",
    "<ix:header",
    "<IX:HEADER>",
    "<ix:headerx>",
    "</ix:header>",
    "</ix:header >",
    "</IX:Header\n>",
    "</ix:header",
    "<ſcript>",
    "</ſcript>",
    "x</script >",
]


@pytest.mark.parametrize("seed", range(40))
def test_generated_inputs_strip_byte_identically(seed):
    rng = random.Random(seed)
    for _ in range(250):
        doc = "".join(rng.choice(_PIECES) for _ in range(rng.randint(0, 40)))
        assert clean_filing_text(doc) == reference_clean(doc), doc
        assert visible_text(doc) == reference_visible(doc), doc


ADVERSARIAL = {
    "unclosed style": ("<style x " + "a" * 500) * 4000,
    "unclosed script": ("<script x " + "a" * 500) * 4000,
    "unclosed ix:header": ("<ix:header x " + "a" * 500) * 4000,
    "lt with no gt": ("<" + "a" * 500) * 4000,
}


@pytest.mark.parametrize("shape", sorted(ADVERSARIAL))
def test_an_adversarial_2mb_input_strips_within_two_seconds(shape):
    doc = ADVERSARIAL[shape]
    started = time.perf_counter()
    out = visible_text(doc)
    assert time.perf_counter() - started < 2.0, shape
    small = doc[:40_000]  # the reference is quadratic: compare on a slice it can finish
    assert visible_text(small) == reference_visible(small)
    assert out


def test_a_mixed_adversarial_input_keeps_the_closed_blocks_dropped():
    doc = "keep <style>x</style> <script>y</script> <ix:header>z</ix:header> " + "<style a" * 50_000
    started = time.perf_counter()
    out = visible_text(doc)
    assert time.perf_counter() - started < 2.0
    assert out.startswith("keep") and "x" not in out[:10] and "z" not in out[:10]
    assert visible_text(doc[:20_000]) == reference_visible(doc[:20_000])
