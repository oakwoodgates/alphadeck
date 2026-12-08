"""A cache-shaped EDGAR folder on a temp dir, built from recorded SEC fixtures: ``<root>/forms/<accession>/<doc>``,
the layout ``EdgarClient`` writes a fetched filing document under. Shared by the filing reader's tests (the module,
the steward route and the MCP tool).

- ``ANNUAL``: a recorded 20-F share section (``sec_extractor/annual/steward-w2``), whose text prints the share count
  ``COUNT_PRINTED`` four times, plus a recorded Form 25 XML and a non-text file (listed, never read).
- ``SECRET``: a file beside the cache, outside ``forms/``: a traversal must never reach it.
"""

from __future__ import annotations

import shutil
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures"
ANNUAL_SOURCE = FIXTURES / "sec_extractor" / "annual" / "steward-w2" / "ASND-20f-shares.htm"
FORM25_SOURCE = (
    FIXTURES / "edgar" / "form25_cache" / "forms" / "0000876661-26-000623" / "primary_doc.xml"
)

ANNUAL = "0000000001-26-000001"  # a synthetic accession holding the recorded documents
ANNUAL_DOC = "annual-20f.htm"
FORM25_DOC = "primary_doc.xml"
IMAGE_DOC = "logo.jpg"
NOT_CACHED = "0000000009-26-000009"
COUNT_PRINTED = (
    "61,977,408"  # the share count the recorded 20-F prints: cover, ownership, note, table
)
COUNT_DIGITS = "61977408"
COUNT_TIMES = 4
SECRET = "secret.txt"
SECRET_TEXT = "outside the cache's forms folder"


def build(root: Path) -> Path:
    """The cache under ``root``; returns the cache dir (``root/edgar_cache``)."""
    cache = root / "edgar_cache"
    folder = cache / "forms" / ANNUAL
    folder.mkdir(parents=True)
    shutil.copyfile(ANNUAL_SOURCE, folder / ANNUAL_DOC)
    shutil.copyfile(FORM25_SOURCE, folder / FORM25_DOC)
    (folder / IMAGE_DOC).write_bytes(b"\xff\xd8\xff\xe0 not text")
    (cache / SECRET).write_text(SECRET_TEXT, encoding="utf-8")
    (root / SECRET).write_text(SECRET_TEXT, encoding="utf-8")
    return cache
