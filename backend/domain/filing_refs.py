"""Which SEC filing a stored ``source_ref`` names: the accession in its EDGAR archive path. Pure.

One filing has several URL forms (dashes or not, leading zeros or not, a document or the index, the
inline viewer, http or https). Two references name the same filing when their accessions agree
(``filing_on_file``). A reference with no archive path names no accession and matches only itself,
exactly as written.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# an EDGAR archive path: /edgar/data/<cik>/<accession, dashed or not>/
_ARCHIVE_ACCESSION = re.compile(r"/edgar/data/\d+/(\d{10})-?(\d{2})-?(\d{6})/")


def filing_accession(source_ref: str | None) -> str | None:
    """The accession (``0001234567-25-000123``) an EDGAR archive URL names, else None."""
    m = _ARCHIVE_ACCESSION.search(source_ref or "")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def filing_on_file(source_ref: str | None, stored_refs: Iterable[str | None]) -> bool:
    """Does any of ``stored_refs`` name the filing ``source_ref`` names: the same reference as written, or the same
    accession in any URL form?"""
    refs = list(stored_refs)
    if source_ref in refs:
        return True
    acc = filing_accession(source_ref)
    return acc is not None and any(filing_accession(r) == acc for r in refs)


__all__ = ["filing_accession", "filing_on_file"]
