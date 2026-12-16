"""Per-filing skips the filing legs tolerate, as records instead of only print lines.

A skipped filing is never stored, so it is retried every pass. The kinds: ``form4_unparseable`` (a
Form 4 that fails to fetch or parse), ``schedule13_outbound`` (a 13D-family filing about another
subject), ``schedule13_identity`` (the filer-identity fetch failed; the row is stored with NULL
identity) and ``form4_other_issuer`` (an ownership filing whose issuer is another company). A key
is ``<kind>:<accession>``. Which skips are known is decided by ``pipeline.daily``. Pure.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from uuid import UUID

FORM4_UNPARSEABLE = "form4_unparseable"
SCHEDULE13_OUTBOUND = "schedule13_outbound"
SCHEDULE13_IDENTITY = "schedule13_identity"
FORM4_OTHER_ISSUER = "form4_other_issuer"
SKIP_KINDS: tuple[str, ...] = (
    FORM4_UNPARSEABLE,
    SCHEDULE13_OUTBOUND,
    SCHEDULE13_IDENTITY,
    FORM4_OTHER_ISSUER,
)

# the reason is kept for a reader (the artifact), not to grep a traceback out of
MAX_REASON_CHARS = 200


def skip_key(kind: str, accession: str) -> str:
    """The cross-pass identity of one skipped filing: ``"<kind>:<accession>"``."""
    return f"{kind}:{accession}"


def clip_reason(reason: object) -> str:
    s = " ".join(str(reason).split())
    return s if len(s) <= MAX_REASON_CHARS else s[: MAX_REASON_CHARS - 1] + "…"


def is_known(known: Collection[str] | None, kind: str, accession: str) -> bool:
    """Did this filing skip the same way on the previous finished pass? ``None`` = no baseline (the first
    pass, a standalone CLI run, the on-promote kick): nothing is known, so everything still prints.
    """
    return known is not None and skip_key(kind, accession) in known


@dataclass(frozen=True)
class IngestSkip:
    """One filing a leg skipped this pass: which path (``kind``), which filing, for which name, and why."""

    kind: str
    accession: str
    security_id: UUID
    ticker: str | None
    reason: str

    @property
    def key(self) -> str:
        return skip_key(self.kind, self.accession)


def dedup_skips(skips: Iterable[IngestSkip]) -> dict[str, IngestSkip]:
    """``key -> skip``, first occurrence wins — one filing is ONE row even when two theses hold the name."""
    out: dict[str, IngestSkip] = {}
    for s in skips:
        out.setdefault(s.key, s)
    return out
