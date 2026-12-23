"""The freeze page's ratio floor: how many of the companies a pass ingested got fresh SEC data.

A company is a CIK. Eligible: the CIKs whose EDGAR legs ran this pass. Fresh: the eligible ones with
a completed EDGAR fetch in any thesis of the pass. Starved when ``fresh < floor * eligible``. The
floor rides the run artifact, so a past pass keeps the floor it was judged under.

Pure: no DB, no network, no clock.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # keep the layering one-way (no runtime import of the pass or the ingest unit)
    from pipeline.daily import ThesisRunResult
    from pipeline.ingest_thesis import NameResult

# The operator's floor; `Settings.freeze_completed_floor` defaults to it (a test pins the two).
DEFAULT_FREEZE_COMPLETED_FLOOR = 0.5


def cik_key(cik: str | int | None) -> str | None:
    """The company key: the CIK zero-padded to ten digits (the ``submissions/CIK<10>.json`` form), or None for
    no CIK. A non-numeric value (never expected — the master stores digits) keys on its stripped text rather
    than raising: a coverage count must never cost a name its result."""
    if cik is None:
        return None
    s = str(cik).strip()
    if not s:
        return None
    return f"{int(s):010d}" if s.isdigit() else s


def clamp_floor(floor: float) -> float:
    """The floor as judged: a value outside ``[0, 1]`` is clamped (0 disables the floor; 1 pages unless every
    eligible company got fresh data). Lenient on purpose — a typo in an env var must not stop the cron.
    """
    return min(1.0, max(0.0, float(floor)))


def company_sets(names: Iterable[NameResult]) -> tuple[frozenset[str], frozenset[str]]:
    """``(eligible, fresh)`` CIK sets over one thesis's ingest results: eligible = a CIK and its EDGAR legs
    ran (``edgar_cik``); fresh = the eligible ones with >= 1 completed EDGAR fetch while they ran. A CIK seen on
    two rows (one company, two segments) is fresh if either row's legs completed a fetch."""
    eligible: set[str] = set()
    fresh: set[str] = set()
    for n in names:
        key = cik_key(getattr(n, "edgar_cik", None))
        if key is None:
            continue  # quiet: no CIK, or its SEC legs did not run, so it is not in the ratio
        eligible.add(key)
        if getattr(n, "edgar_completed", 0) > 0:
            fresh.add(key)
    return frozenset(eligible), frozenset(fresh)


def pass_fresh(results: Iterable[ThesisRunResult]) -> frozenset[str]:
    """Every CIK that got fresh SEC data anywhere in the pass (the union over its processed theses)."""
    out: set[str] = set()
    for r in results:
        if not r.skipped and r.edgar_ciks_fresh is not None:
            out |= r.edgar_ciks_fresh
    return frozenset(out)


@dataclass(frozen=True)
class EdgarCoverage:
    """One pass's per-company EDGAR freshness and the floor it was judged under (see the module docstring)."""

    fresh: int  # eligible companies with >= 1 completed EDGAR fetch this pass
    eligible: int  # distinct EDGAR-eligible companies the pass's processed theses ingested
    floor: float  # the floor the pass was judged under (`Settings.freeze_completed_floor`, clamped)

    @property
    def ratio(self) -> float | None:
        return self.fresh / self.eligible if self.eligible else None

    @property
    def starved(self) -> bool:
        """Strictly FEWER than ``floor`` of the eligible companies got fresh SEC data (exactly at it is not)."""
        return self.eligible > 0 and self.fresh < self.floor * self.eligible

    def payload(self) -> dict:
        """The run-level artifact keys (``cron_run_log.build_run_payload``)."""
        return {
            "edgar_companies": self.eligible,
            "edgar_companies_fresh": self.fresh,
            "freeze_completed_floor": self.floor,
        }

    @classmethod
    def from_payload(cls, doc: dict) -> EdgarCoverage | None:
        """The coverage a run artifact recorded, or None when it carries none (written before the floor, or a
        malformed value) — then the pass is re-judged by the rule it was paged under, never by this one.
        """
        eligible = doc.get("edgar_companies")
        fresh = doc.get("edgar_companies_fresh")
        floor = doc.get("freeze_completed_floor")
        if not (_is_count(eligible) and _is_count(fresh)):
            return None
        if not isinstance(floor, (int, float)) or isinstance(floor, bool):
            return None
        return cls(fresh=fresh, eligible=eligible, floor=clamp_floor(floor))


def _is_count(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def coverage_of(results: Iterable[ThesisRunResult], *, floor: float) -> EdgarCoverage | None:
    """The pass's coverage over the theses it PROCESSED (a ``--catch-up``'s M2-skipped theses are left out),
    or None when it processed none or any processed result was not measured (``edgar_ciks`` None).
    """
    processed = [r for r in results if not r.skipped]
    if not processed:
        return None
    eligible: set[str] = set()
    for r in processed:
        if r.edgar_ciks is None or r.edgar_ciks_fresh is None:
            return None
        eligible |= r.edgar_ciks
    fresh = pass_fresh(processed) & eligible
    return EdgarCoverage(fresh=len(fresh), eligible=len(eligible), floor=clamp_floor(floor))
