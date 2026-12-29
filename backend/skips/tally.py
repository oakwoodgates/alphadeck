"""The tally a handler reports its skips to, and the one record of a skip.

A handler calls ``SkipReporter.skip`` (or ``SkipTally.add``) and writes nothing. Its caller returns
``SkipTally.rows()`` upward, and the edge (the nightly pass, a job, a CLI) decides what prints and what
is recorded. A row is a ``Skip`` (a filing), a ``MissingCompany`` (no company-list entry) or an
``UnreadInput`` (a data flag's input). One ``key`` is one row however many times it is reported. Pure.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from typing import Generic, Protocol, TypeVar
from uuid import UUID

from skips.kinds import kind_of

# the reason is kept for a reader, not to grep a traceback out of
MAX_REASON_CHARS = 200

_NAMES_A_CIK = re.compile(r"\bCIK \d")


def skip_key(kind: str, accession: str) -> str:
    """The cross-pass identity of one skipped filing: ``"<kind>:<accession>"``."""
    return f"{kind}:{accession}"


def row_name(accession: str, security_id: UUID | str | None) -> str:
    """What names one row within its kind: the filing's accession number, or the words that stand in for one
    (``close of ABC on <day>``) with the company's id, because two companies can share a ticker. An
    accession number has no space; words that give a CIK already name one company."""
    if security_id is None or " " not in accession or _NAMES_A_CIK.search(accession):
        return accession
    return f"{accession}:{security_id}"


def clip_reason(reason: object) -> str:
    s = " ".join(str(reason).split())
    return s if len(s) <= MAX_REASON_CHARS else s[: MAX_REASON_CHARS - 1] + "…"


def is_known(
    known: Collection[str] | None,
    kind: str,
    accession: str,
    security_id: UUID | str | None = None,
) -> bool:
    """Did this filing skip the same way on the previous finished pass? ``None`` = no baseline: nothing
    is known. The bare words count too: a stored record can hold a row without its company.
    """
    if known is None:
        return False
    return (
        skip_key(kind, row_name(accession, security_id)) in known
        or skip_key(kind, accession) in known
    )


@dataclass(frozen=True)
class Skip:
    """One skipped filing: its ``kind``, the filing, the company it was read for and why. ``form`` and
    ``filed`` are the filing's as listed; ``other_cik`` is the other company a correct skip belongs to
    (``None`` when not known or not that kind). ``security_id`` is ``None`` for a filing read off a
    market-wide list, where ``cik`` names the company instead."""

    kind: str
    accession: str
    security_id: UUID | None
    ticker: str | None
    reason: str
    form: str | None = None
    filed: date | None = None
    other_cik: str | None = None
    cik: str | None = None

    @property
    def name(self) -> str:
        return row_name(self.accession, self.security_id)

    @property
    def key(self) -> str:
        return skip_key(self.kind, self.name)

    @property
    def company(self) -> str:
        return self.ticker or (str(self.security_id) if self.security_id else f"CIK {self.cik}")

    def line(self) -> str:
        """The one log line the edge prints for a new skip."""
        when = f" ({self.filed.isoformat()})" if self.filed else ""
        form = self.form or "filing"
        return f"  skip [{self.kind}]: {self.company} {form} {self.accession}{when}: {self.reason}"


@dataclass(frozen=True)
class MissingCompany:
    """A company discovery found that has no entry in the shared company list, so it has no security id.
    ``found_by`` is the search that found it; ``form``, ``filed`` and ``accession`` are a filing it was
    found in, where the search states one. At least one of ``cik``, ``ticker`` and ``accession`` is set.
    """

    kind: str
    found_by: str
    cik: str | None = None
    ticker: str | None = None
    name: str | None = None
    form: str | None = None
    filed: date | None = None
    accession: str | None = None

    @property
    def company(self) -> str:
        """The company's identity across searches and runs: its CIK, else its ticker, else the filing."""
        if self.cik:
            return f"cik:{self.cik}"
        return f"ticker:{self.ticker}" if self.ticker else f"filing:{self.accession}"

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.found_by}:{self.company}"


@dataclass(frozen=True)
class UnreadInput:
    """An input a data flag needs that could not be read, so the flag was not judged. ``source`` names the
    file or record; ``reason`` is the plain sentence a user reads. No ``security_id`` = not one company's.
    ``on`` is the day the source was written, where its name says it."""

    kind: str
    source: str
    reason: str
    security_id: UUID | None = None
    on: date | None = None

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.security_id or '-'}:{self.source}"


class Reported(Protocol):
    """What a tally holds: a registered ``kind`` and the ``key`` that makes two reports one row."""

    @property
    def kind(self) -> str: ...

    @property
    def key(self) -> str: ...


R = TypeVar("R", bound=Reported)


def dedup_skips(skips: Iterable[Skip]) -> dict[str, Skip]:
    """``key -> skip``, first occurrence wins: one filing is ONE row even when two theses hold the name."""
    out: dict[str, Skip] = {}
    for s in skips:
        out.setdefault(s.key, s)
    return out


class SkipTally(Generic[R]):
    """An append-only collection of skips, deduped by key, in the order first reported. ``add`` refuses
    an unregistered kind."""

    def __init__(self) -> None:
        self._rows: dict[str, R] = {}

    def add(self, skip: R) -> None:
        kind_of(skip.kind)
        self._rows.setdefault(skip.key, skip)

    def extend(self, skips: Iterable[R]) -> None:
        for s in skips:
            self.add(s)

    def reporter(
        self, *, security_id: UUID | None, ticker: str | None, cik: str | None = None
    ) -> SkipReporter:
        """A handle bound to one company, for a handler that knows only the filing. ``cik`` names a
        company with no ``security_id``."""
        return SkipReporter(self, security_id, ticker, cik)

    def rows(self) -> tuple[R, ...]:
        return tuple(self._rows.values())

    def __len__(self) -> int:
        return len(self._rows)

    def __iter__(self) -> Iterator[R]:
        return iter(self.rows())


@dataclass(frozen=True)
class SkipReporter:
    """A ``SkipTally`` bound to one company; what a per-company handler is handed."""

    tally: SkipTally[Skip]
    security_id: UUID | None
    ticker: str | None
    cik: str | None = None

    @property
    def company(self) -> str:
        return self.ticker or (str(self.security_id) if self.security_id else f"CIK {self.cik}")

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
                filed=listed_date(filed),
                other_cik=other_cik,
                cik=self.cik,
            )
        )

    def parts(
        self,
        kind: str,
        accession: str,
        dropped: Iterable[str],
        *,
        form: str | None = None,
        filed: date | str | None = None,
    ) -> None:
        """Report one filing read without some of its parts, each named by a fixed phrase in ``dropped``;
        nothing when none was dropped."""
        said = [f"{n} x {what}" if n > 1 else what for what, n in Counter(dropped).items()]
        if said:
            self.skip(kind, accession, "; ".join(said), form=form, filed=filed)


def listed_date(value: date | str | None) -> date | None:
    """A listed filing date, or ``None`` when absent or malformed (the skip is still recorded)."""
    if value is None or isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None  # quiet: the skip is still recorded, without its filing date
