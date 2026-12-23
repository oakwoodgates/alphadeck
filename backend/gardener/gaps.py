"""What one Gardener run did not check, in the plain sentences its readers show.

A run that skips something adds a gap to its ``GapSkips`` by kind; the CLI and the card's check both read
``sentences()`` and ``finished``. A sentence names companies by ticker and never carries error text. Pure.
"""

from __future__ import annotations

from dataclasses import dataclass

# the four checks, as the run's summary names their counts
LIFECYCLE = "lifecycle"
MENTION_DROPS = "mention_drops"
ENTRANTS = "entrants"
RADAR = "radar"

# how much a gap costs: the check cannot cover it; the check did not finish; something failed
LEFT_OUT = "left_out"
UNFINISHED = "unfinished"
FAILED = "failed"

MAX_NAMES = 10


@dataclass(frozen=True)
class GapKind:
    """One kind of gap: the ``part`` whose count it leaves short, its ``level`` and its sentence, where
    ``{names}`` is the companies it was added for."""

    part: str
    level: str
    text: str


KINDS: dict[str, GapKind] = {
    "profiles_unread": GapKind(
        ENTRANTS,
        FAILED,
        "The stored business profiles could not be read, so new entrants were not checked.",
    ),
    "funds_unread": GapKind(
        RADAR,
        FAILED,
        "The fund launches could not be read, so they were not checked against the card.",
    ),
    "spacs_unread": GapKind(
        RADAR, FAILED, "The SPAC matches could not be read, so they were not checked."
    ),
    "list_unread": GapKind(
        LIFECYCLE,
        FAILED,
        "{names}: SEC's filing list could not be read, so filings were not checked.",
    ),
    "annual_unread": GapKind(
        MENTION_DROPS,
        FAILED,
        "{names}: the stored annual reports could not be read, so dropped 10-K mentions were not checked.",
    ),
    "lifecycle_unsaved": GapKind(
        LIFECYCLE, FAILED, "{names}: a lifecycle event was found but could not be saved."
    ),
    "mention_drop_unsaved": GapKind(
        MENTION_DROPS, FAILED, "{names}: a dropped 10-K mention was found but could not be saved."
    ),
    "entrant_unsaved": GapKind(
        ENTRANTS, FAILED, "{names}: a new entrant was found but could not be saved to the Inbox."
    ),
    "radar_unsaved": GapKind(
        RADAR, FAILED, "{names}: a radar match was found but could not be saved to the Inbox."
    ),
    "list_not_stored": GapKind(
        LIFECYCLE,
        UNFINISHED,
        "{names}: SEC's filing list is not stored yet, so filings were not checked.",
    ),
    "filing_unread": GapKind(
        LIFECYCLE,
        UNFINISHED,
        "{names}: SEC's list gives a filing no readable date or no item codes, so an event in it may be missing.",
    ),
    "form25_unread": GapKind(
        LIFECYCLE,
        LEFT_OUT,
        "{names}: a delisting notice (Form 25) is not stored, so what it delisted was not checked.",
    ),
    "no_company": GapKind(
        LIFECYCLE,
        LEFT_OUT,
        "{names}: not matched to a company in the company list, so not checked.",
    ),
    "no_cik": GapKind(
        LIFECYCLE,
        LEFT_OUT,
        "{names}: no SEC company number (CIK) on file, so filings were not checked.",
    ),
    "no_terms": GapKind(
        ENTRANTS,
        LEFT_OUT,
        "No signal terms on the card, so new entrants and dropped 10-K mentions were not checked.",
    ),
}


class GapSkips:
    """One run's gaps. ``add`` refuses an unregistered kind; one company is named once per kind."""

    def __init__(self) -> None:
        self._names: dict[str, dict[str, None]] = {}

    def add(self, kind: str, name: str | None = None) -> None:
        if kind not in KINDS:
            raise ValueError(f"unknown gap kind {kind!r}")
        names = self._names.setdefault(kind, {})
        if name:
            names[name] = None

    @property
    def finished(self) -> bool:
        """Every check ran to its end: nothing failed and no stored input was missing."""
        return all(KINDS[k].level == LEFT_OUT for k in self._names)

    @property
    def unfinished_parts(self) -> tuple[str, ...]:
        """The checks whose count is short, so a zero there does not mean none."""
        return self._parts(UNFINISHED, FAILED)

    @property
    def failed_parts(self) -> tuple[str, ...]:
        """The checks in which a read or a write failed."""
        return self._parts(FAILED)

    def _parts(self, *levels: str) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                s.part for k, s in KINDS.items() if k in self._names and s.level in levels
            )
        )

    def sentences(self) -> list[str]:
        """One sentence per kind, the failures first."""
        out = []
        for kind, spec in KINDS.items():
            names = list(self._names.get(kind, ()))
            if kind not in self._names:
                continue  # quiet: this run had no gap of this kind
            listed = ", ".join(names[:MAX_NAMES])
            if len(names) > MAX_NAMES:
                listed += f" and {len(names) - MAX_NAMES} more"
            out.append(spec.text.format(names=listed))
        return out
