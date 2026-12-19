"""The tally a handler reports its skips to, and the one record of a skip.

A handler calls ``SkipReporter.skip`` (or ``SkipTally.add``) and writes nothing: no print, no row, no
log line. Its caller returns ``SkipTally.rows()`` upward, and the edge (the nightly pass, a CLI) decides
what prints and what is recorded. A key is ``<kind>:<accession>``; one filing is one row however many
times it is reported. Pure.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from skips.kinds import kind_of

# the reason is kept for a reader, not to grep a traceback out of
MAX_REASON_CHARS = 200


def skip_key(kind: str, accession: str) -> str:
    """The cross-pass identity of one skipped filing: ``"<kind>:<accession>"``."""
    return f"{kind}:{accession}"


def clip_reason(reason: object) -> str:
    s = " ".join(str(reason).split())
    return s if len(s) <= MAX_REASON_CHARS else s[: MAX_REASON_CHARS - 1] + "…"


def is_known(known: Collection[str] | None, kind: str, accession: str) -> bool:
    """Did this filing skip the same way on the previous finished pass? ``None`` = no baseline: nothing
    is known."""
    return known is not None and skip_key(kind, accession) in known


@dataclass(frozen=True)
class Skip:
    """One skipped filing: its ``kind``, the filing, the company it was read for and why. ``form`` and
    ``filed`` are the filing's as listed; ``other_cik`` is the other company a correct skip belongs to
    (``None`` when not known or not that kind)."""

    kind: str
    accession: str
    security_id: UUID
    ticker: str | None
    reason: str
    form: str | None = None
    filed: date | None = None
    other_cik: str | None = None

    @property
    def key(self) -> str:
        return skip_key(self.kind, self.accession)

    def line(self) -> str:
        """The one log line the edge prints for a new skip."""
        when = f" ({self.filed.isoformat()})" if self.filed else ""
        form = self.form or "filing"
        return f"  skip [{self.kind}]: {self.ticker or self.security_id} {form} {self.accession}{when}: {self.reason}"


def dedup_skips(skips: Iterable[Skip]) -> dict[str, Skip]:
    """``key -> skip``, first occurrence wins: one filing is ONE row even when two theses hold the name."""
    out: dict[str, Skip] = {}
    for s in skips:
        out.setdefault(s.key, s)
    return out


class SkipTally:
    """An append-only collection of skips, deduped by key, in the order first reported. ``add`` refuses
    an unregistered kind."""

    def __init__(self) -> None:
        self._rows: dict[str, Skip] = {}

    def add(self, skip: Skip) -> None:
        kind_of(skip.kind)
        self._rows.setdefault(skip.key, skip)

    def extend(self, skips: Iterable[Skip]) -> None:
        for s in skips:
            self.add(s)

    def reporter(self, *, security_id: UUID, ticker: str | None) -> SkipReporter:
        """A handle bound to one company, for a handler that knows only the filing."""
        return SkipReporter(self, security_id, ticker)

    def rows(self) -> tuple[Skip, ...]:
        return tuple(self._rows.values())

    def __len__(self) -> int:
        return len(self._rows)

    def __iter__(self) -> Iterator[Skip]:
        return iter(self.rows())


@dataclass(frozen=True)
class SkipReporter:
    """A ``SkipTally`` bound to one company; what a per-company handler is handed."""

    tally: SkipTally
    security_id: UUID
    ticker: str | None

    def skip(
        self,
        kind: str,
        accession: str,
        reason: object,
        *,
        form: str | None = None,
        filed: date | str | None = None,
        other_cik: str | None = None,
    ) -> None:
        self.tally.add(
            Skip(
                kind,
                accession,
                self.security_id,
                self.ticker,
                clip_reason(reason),
                form=form,
                filed=_date(filed),
                other_cik=other_cik,
            )
        )


def _date(value: date | str | None) -> date | None:
    """A listed filing date, or ``None`` when absent or malformed (the skip is still recorded)."""
    if value is None or isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
