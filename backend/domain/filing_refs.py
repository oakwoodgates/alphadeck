"""WHICH SEC FILING a stored ``source_ref`` names: the accession in its EDGAR archive path. Pure; no I/O.

A value cites its filing as a URL, and one filing has several URL forms: the accession folder with or without dashes,
the CIK with or without leading zeros, a document or the filing index, the inline viewer (``/ix?doc=/Archives/...``),
``http`` or ``https``. Two references name the SAME filing when their accessions agree (``filing_on_file``), whatever
the form. The machine writer's "already on file" test reads it (``domain.platform_values.machine_action``), and so
does the steward writer's "read from the cited filing" test (``platform_values.steward``). A reference with no
archive path (free text, another host's page) names no accession and matches only itself, exactly as written.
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
