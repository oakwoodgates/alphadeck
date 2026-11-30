"""An EDGAR cache on disk built from REAL filings, for S13's share-count publication tests (``ingest.shares``).

Each company's cited 10-Q is the cut-down primary document in ``tests/fixtures/sec_extractor/inline/`` (README there:
nothing in a kept part is edited) and its companyfacts the real ``<TICKER>-cf.json``. The submissions index lists
each filing by its real accession and filing date (from the fixture README and the companyfacts rows) with NO
acceptance time: SEC's listed time is not in the fixtures, so the acceptance resolves to the end of the filing date
in ET (``ingest.edgar.acceptance.filing_date_bound``), exactly what the reader stores when it has no trusted time.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path

FX = Path(__file__).resolve().parent / "fixtures" / "sec_extractor" / "inline"


@dataclass(frozen=True)
class Filing:
    ticker: str
    cik: int
    accession: str
    document: str
    filed: str
    period: str

    @property
    def url(self) -> str:
        return (
            f"https://www.sec.gov/Archives/edgar/data/{self.cik}/{self.accession.replace('-', '')}/"
            f"{self.document}"
        )


# (cik, accession, primary document, filed, period of report): the fixture README's table
FILINGS: dict[str, Filing] = {
    f.ticker: f
    for f in (
        Filing(
            "CEG", 1868275, "0001868275-26-000119", "ceg-20260930.htm", "2026-11-09", "2026-09-30"
        ),
        Filing(
            "ENHA", 1956439, "0001628280-26-073927", "enha-20260930.htm", "2026-11-13", "2026-09-30"
        ),
        Filing(
            "KNSA",
            1730430,
            "0001104659-26-119186",
            "knsa-20260930x10q.htm",
            "2026-10-27",
            "2026-09-30",
        ),
    )
}

# CEG's cover, read from the fixtures: the Q3 10-Q tags 351,608,504 as of 2026-10-31; companyfacts still ends at
# the Q2 cover row, 354,307,379 as of 2026-07-31 (accession 0001868275-26-000104, filed 2026-08-06)
CEG_Q3 = (351_608_504.0, date(2026, 10, 31))
CEG_Q2 = (354_307_379.0, date(2026, 7, 31))
CEG_Q2_ACCESSION = "0001868275-26-000104"


def raw(ticker: str) -> str:
    return (FX / f"{ticker}-10q.htm").read_text(encoding="utf-8")


def companyfacts(ticker: str) -> dict:
    return json.loads((FX / f"{ticker}-cf.json").read_text(encoding="utf-8"))


def _listed(ticker: str) -> dict[str, str]:
    """``{accession: filing date}``: the cited 10-Q and every filing its companyfacts cover rows name."""
    f = FILINGS[ticker]
    out = {f.accession: f.filed}
    cf = FX / f"{ticker}-cf.json"
    if cf.exists():
        from ingest.shares import cover_rows

        for r in cover_rows(companyfacts(ticker)):
            out.setdefault(r["accn"], r["filed"])
    return out


def build(
    root: Path,
    *tickers: str,
    with_companyfacts: bool = True,
    with_document: bool = True,
    listed: bool = True,
) -> Path:
    """Write each company's files under ``root`` (the cache layout ``EdgarClient`` uses) and return ``root``."""
    for t in tickers:
        f = FILINGS[t]
        if with_companyfacts and (FX / f"{t}-cf.json").exists():
            (root / "companyfacts").mkdir(parents=True, exist_ok=True)
            shutil.copyfile(FX / f"{t}-cf.json", root / "companyfacts" / f"CIK{f.cik:010d}.json")
        if listed:
            rows = _listed(t)
            (root / "submissions").mkdir(parents=True, exist_ok=True)
            (root / "submissions" / f"CIK{f.cik:010d}.json").write_text(
                json.dumps(
                    {
                        "filings": {
                            "recent": {
                                "accessionNumber": list(rows),
                                "filingDate": list(rows.values()),
                                "acceptanceDateTime": [""] * len(rows),
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
        if with_document:
            doc = root / "forms" / f.accession / f.document
            doc.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(FX / f"{t}-10q.htm", doc)
    return root
