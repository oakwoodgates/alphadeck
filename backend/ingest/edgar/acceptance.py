"""The acceptance clock: which instant to store as a filing's SEC acceptance, on the right night
and never early.

SEC's listed ``acceptanceDateTime`` can disagree with its filing date. ``resolve_acceptance``
(Forms 4 and 4/A) trusts the listed time, else reads the filing's header, else stores the end of
the filing date in ET. ``resolve_public_acceptance`` (forms whose filing date rolls after 17:30
ET) trusts the listed or cached header time, else stores none.
``public_date`` turns an acceptance into a row's ``valid_from``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from domain.market_time import EDGAR_CLOSE, EDGAR_OPEN, edgar_night
from domain.settings import get_settings
from ingest import CacheMiss
from ingest.edgar.client import InvalidBody
from ingest.edgar.submissions import (
    _listing_map,
    parse_acceptance,
    submissions_page_names,
)

# EDGAR's own clock. Fixed, not ``Settings.market_tz``: SEC stamps acceptances and filing dates in Eastern time
# whatever zone this deployment's trading day is configured in.
EDGAR_TZ = ZoneInfo("America/New_York")
# EDGAR accepts filings 06:00-22:00 ET (both ends inclusive here: a listed 22:00:00 is trusted, 22:00:01 is not)
EDGAR_OPENS = EDGAR_OPEN
EDGAR_CLOSES = EDGAR_CLOSE

# Where a resolved acceptance came from.
SOURCE_LISTED = "listed"  # the submissions list's time, consistent with its filing date
SOURCE_HEADER = "header"  # the filing's own header (the listed time was rejected)
SOURCE_BOUND = "bound"  # the end of the filing date, ET (rejected, and the header was unreadable)
SOURCE_UNCHECKED = "unchecked"  # a listed time with no filing date to judge it by — kept as given
SOURCE_MISSING = "missing"  # no listed time and no filing date: nothing to store (NULL)
SOURCE_FILED = (
    "filed"  # no trusted time (listed or cached header): the filing date stands and NULL is stored
)

# Regulation S-T Rule 13(a)(2): submitted after 17:30 ET -> deemed filed the next business day
FILING_DATE_ROLL = time(17, 30)

_HEADER_FIELD = re.compile(r"ACCEPTANCE-DATETIME(?:>|&gt;)\s*(\d{14})")


@dataclass(frozen=True)
class Acceptance:
    """One filing's resolved acceptance: the instant to store (``at``), where it came from (``source``), and
    the listed time as SEC's list gave it (``listed``, for the report)."""

    at: datetime | None
    source: str
    listed: datetime | None = None

    @property
    def rejected(self) -> bool:
        """Was the listed time set aside (inconsistent with the filing date or EDGAR's hours)?"""
        return self.source in (SOURCE_HEADER, SOURCE_BOUND)


@dataclass
class AcceptanceTally:
    """How many listed times a pass set aside, by what replaced them — the quiet nightly line's counts
    (``pipeline.ingest_thesis.print_acceptance_line``)."""

    header: int = 0
    bound: int = 0

    def add(self, a: Acceptance) -> None:
        if a.source == SOURCE_HEADER:
            self.header += 1
        elif a.source == SOURCE_BOUND:
            self.bound += 1

    @property
    def rejected(self) -> int:
        return self.header + self.bound


def _as_instant(listed: str | datetime | None) -> datetime | None:
    if isinstance(listed, datetime):
        return listed if listed.tzinfo is not None else listed.replace(tzinfo=timezone.utc)
    return parse_acceptance(listed)


def parse_filing_date(filed: str | date | None) -> date | None:
    """EDGAR's ``filingDate`` (an ISO date string, or a date) as a date; ``None`` when absent or
    unreadable."""
    if isinstance(filed, datetime):
        return filed.date()
    if isinstance(filed, date):
        return filed
    try:
        return date.fromisoformat(str(filed or "").strip()[:10])
    except ValueError:
        return None  # quiet: no readable date; the nightly's filing index reports the row


def listed_is_trusted(listed: datetime | None, filed: date | None) -> bool:
    """THE TRUST TEST: the listed instant's ET date is the filing date, and its ET time is within EDGAR's hours
    (06:00-22:00 inclusive)."""
    if listed is None or filed is None:
        return False
    et = listed.astimezone(EDGAR_TZ)
    return et.date() == filed and EDGAR_OPENS <= et.time() <= EDGAR_CLOSES


def filing_date_bound(filed: date) -> datetime:
    """The END of the filing date in ET (23:59:59 ET), as UTC — the latest instant a filing of that date can
    have been accepted, so never early, and on that date's night."""
    return datetime.combine(filed, time(23, 59, 59), tzinfo=EDGAR_TZ).astimezone(timezone.utc)


def parse_header_acceptance(text: str) -> datetime | None:
    """SEC's ``ACCEPTANCE-DATETIME`` (``YYYYMMDDHHMMSS``, ET wall clock) from a filing header page — raw
    (``<ACCEPTANCE-DATETIME>``) or HTML-escaped (``&lt;ACCEPTANCE-DATETIME&gt;``, the ``<PRE>`` copy) — as
    a UTC instant; ``None`` when the field is absent or not a real time."""
    m = _HEADER_FIELD.search(text or "")
    if m is None:
        return None
    try:
        wall = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
    except ValueError:
        return None  # quiet: not a real time; the caller keeps the filing date, later and never earlier
    return wall.replace(tzinfo=EDGAR_TZ).astimezone(timezone.utc)


def header_url(cik: str | int, accession: str) -> str:
    """The filing's header page: ``<archives>/<cik>/<accession, no dashes>/<accession>-index-headers.html``."""
    return (
        f"{get_settings().sec_archives_base}/{int(cik)}/{accession.replace('-', '')}/"
        f"{accession}-index-headers.html"
    )


def header_cache_key(accession: str) -> str:
    """Under ``forms/<accession>/`` — the IMMUTABLE key class (``ingest.edgar.client._IMMUTABLE_PREFIXES``): a
    filing's header never changes, so it is fetched once and cached forever. The same key
    ``ingest.edgar.statement_sources`` reads the page under."""
    return f"forms/{accession}/{accession}-index-headers.html"


def _unreadable(e: Exception) -> bool:
    """Is ``e`` one header's fetch or parse failure rather than a systemic fault? A cache miss,
    SEC's 2xx error reply (``InvalidBody``), a garbled body, a missing file or an HTTP error count;
    anything else still raises."""
    if isinstance(e, (CacheMiss, InvalidBody, json.JSONDecodeError, UnicodeDecodeError, OSError)):
        return True
    try:
        import httpx  # lazy, mirroring the clients
    except ImportError:  # pragma: no cover — with httpx absent no httpx error can have been raised
        return False  # quiet: no httpx, so no httpx error; the caller raises it again
    return isinstance(e, httpx.HTTPError)


def read_header_acceptance(client: Any, cik: str | int | None, accession: str) -> datetime | None:
    """The filing's own ``ACCEPTANCE-DATETIME`` through ``client`` (cache-first; a live read draws from the
    global SEC budget), or ``None`` when it cannot be read (``_unreadable``) or no CIK is known."""
    if not cik or not accession:
        return None
    try:
        text = client.get_text(header_url(cik, accession), header_cache_key(accession))
    except Exception as e:
        if _unreadable(e):
            return None  # quiet: the end of the filing date stands in, and the nightly's tally counts it
        raise
    return parse_header_acceptance(text)


def resolve_acceptance(
    listed: str | datetime | None,
    filed: str | date | None,
    header: Callable[[], datetime | None] | None,
) -> Acceptance:
    """The listed time when trusted; else the filing's header (``header()``, called only then;
    ``None`` means no reader); else the end of the filing date in ET. No listed time stores none;
    no filing date keeps the listed time unchecked."""
    at = _as_instant(listed)
    if at is None:
        return Acceptance(None, SOURCE_MISSING, None)  # no listed time: NULL, as before (#9)
    day = parse_filing_date(filed)
    if day is None:
        return Acceptance(at, SOURCE_UNCHECKED, at)
    if listed_is_trusted(at, day):
        return Acceptance(at, SOURCE_LISTED, at)
    from_header = header() if header is not None else None
    if from_header is not None:
        return Acceptance(from_header, SOURCE_HEADER, at)
    return Acceptance(filing_date_bound(day), SOURCE_BOUND, at)


def resolve_filing_acceptance(
    client: Any,
    cik: str | int | None,
    filing: dict[str, Any],
    *,
    tally: AcceptanceTally | None = None,
) -> Acceptance:
    """``resolve_acceptance`` for one enumerated submissions row (``filings_of``'s shape: ``accession``,
    ``filed``, ``accepted``), reading the header through ``client`` when the listed time is set aside; counted
    on ``tally`` (the nightly line)."""
    accession = str(filing.get("accession") or "")
    out = resolve_acceptance(
        filing.get("accepted"),
        filing.get("filed"),
        lambda: read_header_acceptance(client, cik, accession),
    )
    if tally is not None:
        tally.add(out)
    return out


def trusted_listed(listed: str | datetime | None, filed: str | date | None) -> datetime | None:
    """The listed time when trusted, else ``None``; never a request."""
    at = _as_instant(listed)
    return at if listed_is_trusted(at, parse_filing_date(filed)) else None


def request_free_acceptance(
    listed: str | datetime | None, filed: str | date | None
) -> datetime | None:
    """The companyfacts gate's acceptance with no request: the earlier of the listed time and the
    end of the filing date in ET (whichever is known; ``None`` when neither is).

    The earlier, not the bound alone: a filing accepted after 17:30 ET carries the next business
    day's filing date, so its true acceptance is the evening before."""
    at = _as_instant(listed)
    day = parse_filing_date(filed)
    bound = filing_date_bound(day) if day is not None else None
    if at is None:
        return bound
    if bound is None:
        return at
    return min(at, bound)


# --- the public date of a filing whose filing date rolls (8-K, 13D/G, 10-Q, 10-K) -----------------


def _rolls_to(acc_day: date, filed: date) -> bool:
    """Is ``filed`` the SEC business day after ``acc_day``? Both weekdays, ``filed`` later, and at most ONE
    weekday strictly between them (a federal holiday — no holiday calendar exists for SEC business days, so one
    is allowed; two consecutive are not)."""
    gap = (filed - acc_day).days
    if gap < 1 or gap > 5 or acc_day.weekday() >= 5 or filed.weekday() >= 5:
        return False
    between = (acc_day + timedelta(days=d) for d in range(1, gap))
    return sum(1 for d in between if d.weekday() < 5) <= 1


def listed_is_trusted_rolled(listed: datetime | None, filed: date | None) -> bool:
    """``listed_is_trusted``, or the filing-date roll: the ET date is the business day before the
    filing date and the ET time is 17:30-22:00 inclusive, the evening an after-17:30 filing was
    disseminated."""
    if listed is None or filed is None:
        return False
    if listed_is_trusted(listed, filed):
        return True
    et = listed.astimezone(EDGAR_TZ)
    return FILING_DATE_ROLL <= et.time() <= EDGAR_CLOSES and _rolls_to(et.date(), filed)


def cached_header_acceptance(cache_dir: Path | None, accession: str) -> datetime | None:
    """The filing's own ``ACCEPTANCE-DATETIME`` from the EDGAR cache ON DISK (``header_cache_key``), never a
    request; ``None`` when not cached or unreadable."""
    if cache_dir is None or not accession:
        return None
    try:
        text = (Path(cache_dir) / header_cache_key(accession)).read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return None  # quiet: no header on file; the filing date stands
    return parse_header_acceptance(text)


def resolve_public_acceptance(
    listed: str | datetime | None,
    filed: str | date | None,
    header: Callable[[], datetime | None] | None = None,
) -> Acceptance:
    """The listed time when ``listed_is_trusted_rolled``; else ``header()`` (called only then)
    when it passes the same test; else no acceptance with ``SOURCE_FILED``, so the filing date
    stands (late, never early)."""
    at = _as_instant(listed)
    day = parse_filing_date(filed)
    if day is None:
        return Acceptance(None, SOURCE_MISSING, at)  # nothing to judge a time by: store none
    if listed_is_trusted_rolled(at, day):
        return Acceptance(at, SOURCE_LISTED, at)
    from_header = header() if header is not None else None
    if listed_is_trusted_rolled(from_header, day):
        return Acceptance(from_header, SOURCE_HEADER, at)
    return Acceptance(None, SOURCE_FILED, at)


def public_date(accepted: datetime | None, filed: date) -> date:
    """A filing row's ``valid_from``: the night of its trusted acceptance
    (``domain.market_time.edgar_night``), else its filing date."""
    if accepted is None:
        return filed
    return edgar_night(accepted)


def cached_listings(cache_dir: Path | None, cik: str | int | None) -> dict[str, tuple[str, str]]:
    """``{accession: (filingDate, acceptanceDateTime)}`` for one company from the EDGAR cache ON DISK — its
    submissions index and every older page that is cached — never a request (``submissions.listings_deep``'s
    map without the fetches). ``{}`` when nothing is cached. The ``recent`` window wins an overlap.
    """
    if cache_dir is None or not cik:
        return {}
    root = Path(cache_dir) / "submissions"
    try:
        subs = json.loads((root / f"CIK{int(cik):010d}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}  # quiet: the company's data flag names a missing or damaged filing list
    merged: dict[str, tuple[str, str]] = {}
    for name in submissions_page_names(subs):
        try:
            merged.update(_listing_map(json.loads((root / name).read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue  # quiet: a page not cached or damaged: its filings are dated by filing date, never early
    merged.update(_listing_map(subs.get("filings", {}).get("recent", {})))
    return merged


def resolve_listed_filing(
    listings: Mapping[str, tuple[str, str]],
    accession: str,
    filed: date,
    cache_dir: Path | None = None,
) -> Acceptance:
    """``resolve_public_acceptance`` for a STORED row by its accession, from a ``cached_listings`` map (+ the cached
    header). The listing must carry the row's own filing date — a row dated by another filing (a derived Q4 dated
    by the later of two filings) is never re-dated (``SOURCE_FILED``)."""
    listing = listings.get(accession)
    if listing is None or parse_filing_date(listing[0]) != filed:
        return Acceptance(None, SOURCE_FILED, None)
    return resolve_public_acceptance(
        listing[1], filed, lambda: cached_header_acceptance(cache_dir, accession)
    )


__all__ = [
    "EDGAR_TZ",
    "SOURCE_LISTED",
    "SOURCE_HEADER",
    "SOURCE_BOUND",
    "SOURCE_UNCHECKED",
    "SOURCE_MISSING",
    "SOURCE_FILED",
    "FILING_DATE_ROLL",
    "Acceptance",
    "AcceptanceTally",
    "cached_header_acceptance",
    "cached_listings",
    "filing_date_bound",
    "header_cache_key",
    "header_url",
    "listed_is_trusted",
    "listed_is_trusted_rolled",
    "parse_filing_date",
    "parse_header_acceptance",
    "public_date",
    "read_header_acceptance",
    "request_free_acceptance",
    "resolve_acceptance",
    "resolve_filing_acceptance",
    "resolve_listed_filing",
    "resolve_public_acceptance",
    "trusted_listed",
]
