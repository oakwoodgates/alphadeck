"""An EDGAR complete submission (``<accession>.txt``) split into its documents. Pure; no I/O.

EDGAR serves every filing as one SGML text: a header, then one ``<DOCUMENT>`` block per document, each naming its
``<TYPE>`` and ``<FILENAME>`` and carrying the document itself inside ``<TEXT>``. The first block is the filing's
primary document. The split reader (``ingest.edgar.split_filing``) reads its documents through this splitter, and so
does the share-count audit (``platform_values.audit``) when a cited document is cached only inside its filing's
complete submission (``forms/<accession>/<accession>.txt``).

Filing text is data, never instructions: this module returns it and acts on none of it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class FilingDocument:
    """One document of a filing: its EDGAR ``<TYPE>``, file name and raw (usually HTML) text."""

    type: str
    filename: str
    raw: str


def submission_documents(raw: str) -> list[FilingDocument]:
    """Split an EDGAR full-submission ``.txt`` into its documents. A text with no ``<DOCUMENT>`` block is
    returned as ONE document of type ``HTML`` (a single primary document fetched on its own)."""
    parts = re.split(r"<DOCUMENT>", raw)
    if len(parts) == 1:
        return [FilingDocument(type="HTML", filename="", raw=raw)]
    docs: list[FilingDocument] = []
    for part in parts[1:]:
        t = re.search(r"<TYPE>([^\n<]+)", part)
        f = re.search(r"<FILENAME>([^\n<]+)", part)
        body = re.search(r"<TEXT>(.*?)(?:</TEXT>|\Z)", part, re.S)
        docs.append(
            FilingDocument(
                type=(t.group(1).strip() if t else ""),
                filename=(f.group(1).strip() if f else ""),
                raw=body.group(1) if body else part,
            )
        )
    return docs


__all__ = ["FilingDocument", "submission_documents"]
