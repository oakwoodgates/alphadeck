"""EDGAR daily-index enumeration, read by the SPAC and fund radars and the corpus's ``--daily``.

One ``master.{YYYYMMDD}.idx`` per posted day lists every filing accepted that day. Not the
full-text search path, so the radars never move the discovery universe (invariant #9). Today's
index grows, so it is mutably cached; a finished day's is kept once a copy written after it closed
is on disk (``ingest/edgar/client.py``). A weekend or holiday has no index.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from domain.settings import get_settings
from ingest.edgar.client import EdgarClient
from skips.dates import filed_or_report
from skips.kinds import INDEX_DATE_UNREADABLE
from skips.tally import Skip, SkipTally


@dataclass(frozen=True)
class IndexFiling:
    """One row of a daily master index — a single filing (accession)."""

    cik: str  # normalized: no leading zeros
    company: str
    form: str
    filed: date
    filename: str  # e.g. "edgar/data/1849056/0001213900-26-041234.txt"

    @property
    def accession(self) -> str:
        """The dashed accession number, from the filename ("0001213900-26-041234")."""
        return accession_of(self.filename)


def accession_of(filename: str) -> str:
    return filename.rsplit("/", 1)[-1].removesuffix(".txt")


def daily_index_url(d: date) -> str:
    quarter = (d.month - 1) // 3 + 1
    return f"{get_settings().sec_daily_index_base}/{d.year}/QTR{quarter}/master.{d:%Y%m%d}.idx"


# Does this reader use a row, from its CIK (no leading zeros), company name and form?
Wanted = Callable[[str, str, str], bool]


def parse_master_idx(
    text: str, *, tally: SkipTally[Skip] | None = None, wanted: Wanted | None = None
) -> list[IndexFiling]:
    """Parse a master.idx into rows. No header-state tracking: every line is tried against the
    5-field pipe shape with a digit CIK, so a format quirk (missing dashes, extra preamble) can't
    desync it. A filing row whose date does not read is left out and reported to ``tally`` when it
    is ``wanted`` (``None`` = every row)."""
    rows: list[IndexFiling] = []
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) != 5:
            continue  # quiet: a header or separator line, not a filing
        cik, company, form, filed, filename = (p.strip() for p in parts)
        if not cik.isdigit() or not filename:
            continue  # quiet: the column headings, which carry no CIK
        cik = str(int(cik))
        reporter = None
        if tally is not None and (wanted is None or wanted(cik, company, form)):
            reporter = tally.reporter(security_id=None, ticker=None, cik=cik.zfill(10))
        filed_d = filed_or_report(
            filed,
            reporter,
            accession=accession_of(filename),
            form=form,
            kind=INDEX_DATE_UNREADABLE,
            source=f"{company or 'A company'}: SEC's daily index",
        )
        if filed_d is None:
            continue  # quiet: filed_or_report reported it, or this reader does not use the form
        rows.append(
            IndexFiling(cik=cik, company=company, form=form, filed=filed_d, filename=filename)
        )
    return rows


def fetch_daily_index(
    client: EdgarClient,
    d: date,
    *,
    tally: SkipTally[Skip] | None = None,
    wanted: Wanted | None = None,
) -> list[IndexFiling]:
    """Fetch + parse one day's master index. Raises on a fetch failure (EDGAR answers 403 — not
    404 — for a date with no index posted, i.e. weekends/holidays; the caller decides whether
    that is a skip or an error). ``tally`` and ``wanted``: ``parse_master_idx``."""
    text = client.get_text(daily_index_url(d), f"daily-index/master.{d:%Y%m%d}.idx")
    return parse_master_idx(text, tally=tally, wanted=wanted)
