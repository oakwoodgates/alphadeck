"""The "fundamentals not current" reading: SEC's own companyfacts is behind a filed report.

A quiet data flag that clears when SEC catches up. ``judge`` (pure) flags a
company when its latest 10-Q / 10-K is at least ``MIN_AGE_DAYS`` old, our cached companyfacts was
written at least ``ACCEPTANCE_GRACE_S`` after its acceptance, and no carried report or amendment
covers its period or a later one. Reads only cached files; one it needs and cannot read goes on the
caller's ``unread`` list. Display-only.
"""

from __future__ import annotations

import json
import mmap
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ingest.edgar.acceptance import request_free_acceptance
from ingest.edgar.companyfacts_gate import ACCEPTANCE_GRACE_S

# The EDGAR cache the nightly writes (``ingest.edgar.client._DEFAULT_CACHE``) — a local copy so this read path
# names the directory without building a client; pinned equal by test.
DEFAULT_EDGAR_CACHE = Path(__file__).resolve().parents[2] / "data" / "edgar_cache"

# The suffix the client writes beside a cache key SEC answered with a 404 (``ingest.edgar.client._NOT_FOUND_SUFFIX``);
# a local copy for the same reason, pinned equal by test.
NOT_FOUND_SUFFIX = ".404"

# What an ``unread`` entry says of its file.
MISSING = "missing"
DAMAGED = "damaged"
UNDATED = "undated"  # a report, maybe the latest, has no readable date or accession number

# "The latest report": an original quarterly or annual report. Amendments only ever count as CARRYING a period.
PERIODIC = ("10-Q", "10-K")
AMENDMENTS = ("10-Q/A", "10-K/A")

# A report filed less than a week ago is too new to judge: SEC's data takes hours to days to carry one.
MIN_AGE_DAYS = 7


@dataclass(frozen=True)
class PeriodicFiling:
    """One 10-Q / 10-K (or amendment) as the submissions index lists it."""

    form: str
    accession: str
    filed: date
    period: date
    accepted: datetime | None
    primary_doc: str | None = None


@dataclass(frozen=True)
class FundamentalsLag:
    """A filed report SEC's data does not carry yet. ``last_period`` = the newest period SEC's data carries
    among the listed reports (``None`` when it carries none of them)."""

    cik: str
    form: str
    accession: str
    filed: date
    period: date
    last_period: date | None
    primary_doc: str | None = None

    @property
    def filing_url(self) -> str:
        folder = self.accession.replace("-", "")
        base = f"https://www.sec.gov/Archives/edgar/data/{int(self.cik)}/{folder}"
        return f"{base}/{self.primary_doc}" if self.primary_doc else f"{base}/"

    @property
    def companyfacts_url(self) -> str:
        return f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(self.cik):010d}.json"


def _day(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:  # quiet: periodic_filings puts the undated report on unread
        return None


def periodic_filings(
    submissions: Mapping[str, Any] | None, unread: list[date | None] | None = None
) -> list[PeriodicFiling]:
    """Every 10-Q / 10-K and amendment in the index's ``recent`` window (the newest >= 1,000 filings or a
    year — always holding a company's latest quarterly or annual report), with a readable filing date and
    period and an accession number. One without all three adds its filing date (``None`` = that does not read
    either) to ``unread``. Pure."""
    recent = ((submissions or {}).get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []

    def col(name: str, i: int) -> Any:
        values = recent.get(name) or []
        return values[i] if i < len(values) else None

    out: list[PeriodicFiling] = []
    for i, form in enumerate(forms):
        if form not in PERIODIC and form not in AMENDMENTS:
            continue  # quiet: not a 10-Q, a 10-K or an amendment of one
        filed, period, accession = (
            _day(col("filingDate", i)),
            _day(col("reportDate", i)),
            col("accessionNumber", i),
        )
        if filed is None or period is None:
            if unread is not None:
                unread.append(filed)
            continue
        if not accession:
            if unread is not None:
                unread.append(filed)
            continue
        out.append(
            PeriodicFiling(
                form=form,
                accession=str(accession),
                filed=filed,
                period=period,
                accepted=request_free_acceptance(
                    col("acceptanceDateTime", i), col("filingDate", i)
                ),
                primary_doc=col("primaryDocument", i) or None,
            )
        )
    return out


def _latest_due(filings: Sequence[PeriodicFiling], asof: date) -> PeriodicFiling | None:
    """The latest original report, when it is old enough to judge."""
    originals = [f for f in filings if f.form in PERIODIC and f.filed <= asof]
    if not originals:
        return None
    latest = max(originals, key=lambda f: (f.filed, f.period))
    return None if latest.filed > asof - timedelta(days=MIN_AGE_DAYS) else latest


def judge(
    cik: str,
    filings: Sequence[PeriodicFiling],
    carried: Callable[[str], bool],
    *,
    asof: date,
    fetched_at: datetime,
) -> FundamentalsLag | None:
    """The rule (module docstring), PURE: ``filings`` = ``periodic_filings`` of the cached index; ``carried``
    answers "does SEC's companyfacts hold a row from this accession?"; ``fetched_at`` = when our cached
    companyfacts was written. ``None`` = nothing to flag (current, too new to judge, or our copy is the one
    that may be behind)."""
    latest = _latest_due(filings, asof)
    if latest is None:
        return None
    # ``periodic_filings`` always dates a row (its filing-date bound when the listed time is unreadable)
    if latest.accepted is None or fetched_at < latest.accepted + timedelta(
        seconds=ACCEPTANCE_GRACE_S
    ):
        return None
    listed = [f for f in filings if f.filed <= asof]
    # the period's own reports first (the common answer is "carried" — one lookup), then the newest older one
    if any(carried(f.accession) for f in listed if f.period >= latest.period):
        return None
    older = sorted(
        (f for f in listed if f.period < latest.period), key=lambda f: f.period, reverse=True
    )
    return FundamentalsLag(
        cik=cik,
        form=latest.form,
        accession=latest.accession,
        filed=latest.filed,
        period=latest.period,
        last_period=next((f.period for f in older if carried(f.accession)), None),
        primary_doc=latest.primary_doc,
    )


# --- the disk read (memoized per file version) ------------------------------------------------------------

_LOCK = threading.Lock()
# path -> ((mtime_ns, size), parsed filings, does a report that may be the latest have no readable date?)
_SUBS_MEMO: dict[str, tuple[tuple[int, int], list[PeriodicFiling], bool]] = {}
# path -> ((mtime_ns, size), {accession: carried?})
_FACTS_MEMO: dict[str, tuple[tuple[int, int], dict[str, bool]]] = {}


def _sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:  # quiet: read_lag lists the missing file as unread
        return None
    return st.st_mtime_ns, st.st_size


def _hides_latest(filings: Sequence[PeriodicFiling], unread: Sequence[date | None]) -> bool:
    """Could a report left out of the reading be the latest one? An old report often lists no period, so one
    filed before the newest readable original says nothing."""
    newest = max((f.filed for f in filings if f.form in PERIODIC), default=None)
    return any(filed is None or newest is None or filed >= newest for filed in unread)


def _cached_filings(path: Path) -> tuple[list[PeriodicFiling], bool] | None:
    """The company's periodic filings from its cached index, and ``_hides_latest``; ``None`` = the file is
    missing or damaged."""
    sig = _sig(path)
    if sig is None:
        return None
    key = str(path)
    with _LOCK:
        hit = _SUBS_MEMO.get(key)
    if hit is not None and hit[0] == sig:
        return hit[1], hit[2]
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # quiet: read_lag lists the damaged file as unread
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("filings"), dict):
        return None
    unread: list[date | None] = []
    filings = periodic_filings(doc, unread)
    hides = _hides_latest(filings, unread)
    with _LOCK:
        _SUBS_MEMO[key] = (sig, filings, hides)
    return filings, hides


def _carried(path: Path, sig: tuple[int, int]) -> Callable[[str], bool]:
    """ "Does this companyfacts document hold a row from ``accession``?", answered from the file's
    mapped bytes and memoized per file version. An unreadable file, or one that is not a whole JSON
    object, raises ``_Unreadable``, so ``read_lag`` flags only on a real scan.
    """
    key = str(path)

    def ask(accession: str) -> bool:
        with _LOCK:
            hit = _FACTS_MEMO.get(key)
            if hit is not None and hit[0] == sig and accession in hit[1]:
                return hit[1][accession]
        needle = b'"' + accession.encode("ascii", "ignore") + b'"'
        try:
            with path.open("rb") as fh:
                with mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:  # empty: ValueError
                    if not mm[:64].lstrip().startswith(b"{") or not mm[-64:].rstrip().endswith(
                        b"}"
                    ):
                        raise ValueError("not a whole JSON object")
                    found = mm.find(needle) >= 0
        except (OSError, ValueError):
            raise _Unreadable from None
        with _LOCK:
            hit = _FACTS_MEMO.get(key)
            answers = dict(hit[1]) if hit is not None and hit[0] == sig else {}
            answers[accession] = found
            _FACTS_MEMO[key] = (sig, answers)
        return found

    return ask


class _Unreadable(Exception):
    """The cached companyfacts could not be read mid-judgment (damaged, or removed under us)."""


def read_lag(
    cik: str | int,
    *,
    asof: date,
    cache_dir: Path | None = None,
    unread: list[tuple[str, str]] | None = None,
) -> FundamentalsLag | None:
    """One company's reading from the EDGAR cache on disk, never a network request. ``None`` = nothing to
    flag, or a file it needed could not be read: that one adds ``(cache key, MISSING | DAMAGED)`` to
    ``unread``. ``UNDATED``: a listed report was left out. A company with no
    companyfacts, or no report old enough to judge, needs none.
    """
    root = cache_dir or DEFAULT_EDGAR_CACHE
    cik10 = f"{int(cik):010d}"
    name = f"CIK{cik10}.json"
    facts_path = root / "companyfacts" / name
    sig = _sig(facts_path)
    if sig is None and no_companyfacts(facts_path):
        return None
    subs_path = root / "submissions" / name
    read = _cached_filings(subs_path)
    if read is None:
        if unread is not None:
            unread.append((f"submissions/{name}", DAMAGED if subs_path.exists() else MISSING))
        return None
    filings, hides_latest = read
    if hides_latest and unread is not None:
        unread.append((f"submissions/{name}", UNDATED))
    if _latest_due(filings, asof) is None:
        return None
    if sig is None:
        if unread is not None:
            unread.append((f"companyfacts/{name}", MISSING))
        return None
    fetched_at = datetime.fromtimestamp(sig[0] / 1e9, tz=timezone.utc)
    try:
        return judge(cik10, filings, _carried(facts_path, sig), asof=asof, fetched_at=fetched_at)
    except _Unreadable:
        if unread is not None:
            unread.append((f"companyfacts/{name}", DAMAGED))
        return None


def no_companyfacts(facts_path: Path) -> bool:
    """Did SEC answer this companyfacts key with a 404 (the client's marker beside it)?"""
    return facts_path.with_name(facts_path.name + NOT_FOUND_SUFFIX).exists()


__all__ = [
    "AMENDMENTS",
    "DAMAGED",
    "DEFAULT_EDGAR_CACHE",
    "FundamentalsLag",
    "MIN_AGE_DAYS",
    "MISSING",
    "NOT_FOUND_SUFFIX",
    "PERIODIC",
    "UNDATED",
    "PeriodicFiling",
    "judge",
    "no_companyfacts",
    "periodic_filings",
    "read_lag",
]
