"""The per-name ingest errors of a pass, as durable rows: one per (name, leg).

Legs fail for different reasons and are repaired differently, so each leg is its own row. The
cross-pass key is ``security_id:leg``: never the ticker (it can change, and a ticker-less name must
still page) and never the error text (a message with a URL or retry count would read as new every
night).

Pure: no DB, no network, no clock. ``pipeline.daily`` diffs against
``cron_run_log.previous_name_errors``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:  # keep the layering one-way (no runtime import of the ingest unit)
    from pipeline.ingest_thesis import NameResult

# An error string is stored for the operator to READ, not to grep a stack trace out of: an httpx error can
# carry a long URL + a response body. Long enough for the reason, short enough for a nightly artifact.
MAX_ERROR_CHARS = 300

# The leg a NameResult's error belongs to when the result predates (or bypassed) the structured per-leg
# capture — a hand-built NameResult(error="…") in a test, or any future path that sets only `error`.
UNKNOWN_LEG = "ingest"
# The filing index is a passenger: its failure is recorded apart (``filing_index_errors``), never as a name error.
FILING_INDEX_LEG = "filing_index"

# The plain name of each leg, for every screen or message a person reads.
_LEG_LABELS = {
    "form4": "insider filings",
    "form8k": "8-K filings",
    "schedule13": "13D/G filings",
    "price": "prices",
    "fund_shares": "fund shares",
    "master": "not in the company list",
    FILING_INDEX_LEG: "filing index",
    UNKNOWN_LEG: "fetch not recorded",
}


def leg_label(leg: str) -> str:
    """``leg`` in plain words; an unknown leg reads as its own key."""
    return _LEG_LABELS.get(leg, leg)


@dataclass(frozen=True)
class NameIngestError:
    """One name's failure on one ingest leg tonight. ``leg`` is the leg that raised (``form4`` /
    ``form8k`` / ``schedule13`` / ``price`` / ``fund_shares``, or ``master`` for an id missing from the
    tenant master); ``error`` the captured message, truncated to ``MAX_ERROR_CHARS``."""

    security_id: UUID
    ticker: str | None
    leg: str
    error: str

    @property
    def key(self) -> str:
        """The cross-pass identity (see the module docstring): ``"<security_id>:<leg>"``."""
        return f"{self.security_id}:{self.leg}"

    @property
    def label(self) -> str:
        """The page/report label: the ticker (or the id when ticker-less) and the leg.
        Never a thesis name: this label rides the health PAGE."""
        return f"{self.ticker or self.security_id} ({self.leg})"


def _clip(s: str) -> str:
    s = " ".join(
        str(s).split()
    )  # one line — a multi-line message must not break the printed report
    return s if len(s) <= MAX_ERROR_CHARS else s[: MAX_ERROR_CHARS - 1] + "…"


def name_errors_of(names: Iterable[NameResult]) -> list[NameIngestError]:
    """Every (name, leg) failure in ``names``, in the order the ingest reported them. A name with the
    structured ``leg_errors`` yields one row per failed leg; a name with only ``error`` set (no leg
    detail) yields ONE row under ``UNKNOWN_LEG`` — reported, never dropped."""
    out: list[NameIngestError] = []
    for n in names:
        legs = tuple(getattr(n, "leg_errors", ()) or ())
        if legs:
            out.extend(
                NameIngestError(n.security_id, n.ticker, str(leg), _clip(msg)) for leg, msg in legs
            )
        elif n.error:
            out.append(NameIngestError(n.security_id, n.ticker, UNKNOWN_LEG, _clip(n.error)))
    return out


def dedup_name_errors(rows: Iterable[NameIngestError]) -> dict[str, NameIngestError]:
    """``key -> row``, first occurrence wins — one dead leg is ONE row even when two theses hold the name
    (the same per-security dedup the stale-tape inventory does)."""
    out: dict[str, NameIngestError] = {}
    for r in rows:
        out.setdefault(r.key, r)
    return out
