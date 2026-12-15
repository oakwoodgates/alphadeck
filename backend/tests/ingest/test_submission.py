"""The complete-submission splitter (``ingest.edgar.submission``), moved out of the split reader unchanged.

Pinned from a hand-written two-document submission: the documents in order with their type, file name and
``<TEXT>`` body; a text with no ``<DOCUMENT>`` block is one untyped ``HTML`` document; and the split reader
re-exports the very same objects, so its callers and its tests are untouched.
"""

from __future__ import annotations

from ingest.edgar import split_filing
from ingest.edgar import submission as sub

RAW = (
    "<SEC-DOCUMENT>0000000901-26-000001.txt : 20260301\n<SEC-HEADER>header</SEC-HEADER>\n"
    "<DOCUMENT>\n<TYPE>8-K\n<SEQUENCE>1\n<FILENAME>form8k.htm\n<TEXT>\n<html>the form</html>\n</TEXT>\n</DOCUMENT>\n"
    "<DOCUMENT>\n<TYPE>EX-99.1\n<SEQUENCE>2\n<FILENAME>ex99.htm\n<TEXT>\n<html>the release</html>\n</TEXT>\n"
    "</DOCUMENT>\n</SEC-DOCUMENT>\n"
)


def test_a_two_document_submission_splits_in_order():
    docs = sub.submission_documents(RAW)
    assert [(d.type, d.filename) for d in docs] == [("8-K", "form8k.htm"), ("EX-99.1", "ex99.htm")]
    assert (
        docs[0].raw == "\n<html>the form</html>\n" and docs[1].raw == "\n<html>the release</html>\n"
    )


def test_a_text_with_no_document_block_is_one_html_document():
    assert sub.submission_documents("<html>alone</html>") == [
        sub.FilingDocument(type="HTML", filename="", raw="<html>alone</html>")
    ]


def test_the_split_reader_re_exports_the_same_objects():
    assert split_filing.submission_documents is sub.submission_documents
    assert split_filing.FilingDocument is sub.FilingDocument
