"""An EDGAR cache on disk built from REAL annual covers, for S40's third publication basis (``ingest.shares``,
``cited_text_publication``): the cited 20-F or 40-F's own printed cover.

Each company's cited document is a cut of its real filing (``tests/fixtures/sec_extractor/share_provenance/``, README
there; LAES's from ``steward_w3/covers``): the cleaned cover text, or SLMT's raw inline document cut down. The
submissions index lists each filing by its real accession, filing date and acceptance time, copied from the company's
cached submissions JSON (2026-12-05).
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

FX = Path(__file__).resolve().parent / "fixtures" / "sec_extractor" / "share_provenance"
W3 = Path(__file__).resolve().parent / "fixtures" / "sec_extractor" / "steward_w3" / "covers"


@dataclass(frozen=True)
class Cover:
    ticker: str
    cik: int
    accession: str
    document: str
    filed: str
    accepted: str  # EDGAR's listed ``acceptanceDateTime``
    fixture: Path
    shares: float | None  # the count the cover prints beside its date (None: an undated cover)
    as_of: date

    @property
    def url(self) -> str:
        return (
            f"https://www.sec.gov/Archives/edgar/data/{self.cik}/{self.accession.replace('-', '')}/"
            f"{self.document}"
        )

    @property
    def accepted_at(self) -> datetime:
        return datetime.fromisoformat(self.accepted.replace("Z", "+00:00")).astimezone(timezone.utc)


COVERS: dict[str, Cover] = {
    c.ticker: c
    for c in (
        Cover(
            "BTQ",
            1821866,
            "0001062993-26-001710",
            "form40f.htm",
            "2026-03-31",
            "2026-03-31T01:49:21.000Z",
            FX / "BTQ-40f-cover.txt",
            140_400_930.0,
            date(2025, 12, 31),
        ),
        Cover(
            "BMM",
            1732379,
            "0001554855-26-000717",
            "bmm40F-20251231.htm",
            "2026-04-24",
            "2026-04-23T21:32:47.000Z",
            FX / "BMM-40f-cover.txt",
            80_867_521.0,
            date(2025, 12, 31),
        ),
        Cover(
            "AEC",
            1519469,
            "0001493152-26-014375",
            "form40-f.htm",
            "2026-03-31",
            "2026-03-31T21:29:46.000Z",
            FX / "AEC-40f-cover.txt",
            15_942_823.0,
            date(2025, 12, 31),
        ),
        Cover(
            "DRUG",
            1827401,
            "0001437749-25-038729",
            "drug20250930_40f.htm",
            "2025-12-23",
            "2025-12-23T22:26:37.000Z",
            FX / "DRUG-40f-cover.txt",
            7_635_789.0,
            date(2025, 9, 30),
        ),
        Cover(
            "SLMT",
            1939965,
            "0001213900-26-057974",
            "ea0290046-20f_brerahold.htm",
            "2026-05-15",
            "2026-05-15T21:26:27.000Z",
            FX / "SLMT-20f.htm",
            81_994_765.0,
            date(2025, 12, 31),
        ),
        Cover(
            "TAC",
            1144800,
            "0001144800-26-000015",
            "tac-20251231_d2.htm",
            "2026-02-27",
            "2026-02-27T12:04:14.000Z",
            FX / "TAC-40f-cover.txt",
            296_717_495.0,
            date(2025, 12, 31),
        ),
        # an undated cover (steward W3: no date beside the counts), listed with no acceptance time
        Cover(
            "LAES",
            1951222,
            "0001104659-26-037706",
            "laes-20251231x20f.htm",
            "2026-03-31",
            "",
            W3 / "LAES-20f-cover.txt",
            None,
            date(2025, 12, 31),
        ),
    )
}


def build(root: Path, *tickers: str, listed: bool = True) -> Path:
    """Write each company's cited document and submissions index under ``root`` (the cache layout ``EdgarClient``
    uses) and return ``root``. ``listed=False`` leaves the filing out of the index (an unlisted accession).
    """
    for t in tickers:
        c = COVERS[t]
        doc = root / "forms" / c.accession / c.document
        doc.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(c.fixture, doc)
        rows = {c.accession: (c.filed, c.accepted)} if listed else {}
        (root / "submissions").mkdir(parents=True, exist_ok=True)
        (root / "submissions" / f"CIK{c.cik:010d}.json").write_text(
            json.dumps(
                {
                    "filings": {
                        "recent": {
                            "accessionNumber": list(rows),
                            "filingDate": [f for f, _ in rows.values()],
                            "acceptanceDateTime": [a for _, a in rows.values()],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
    return root
