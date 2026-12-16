"""The SPAC deal-state machine: a pure, read-time derive over a CIK's event history, never stored,
so the rules can change with no backfill.

``searching``: events, none a deal marker. ``announced``: 8-K item 1.01, or a 425, S-4, DEFM14A or
PREM14A; it over-announces rather than misses. ``terminated``: 8-K item 1.02 while announced; a
later marker re-announces. ``completed``: 8-K item 2.01, terminal. An unclassified 8-K adds nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

ANNOUNCE_FORMS = frozenset({"425", "S-4", "S-4/A", "F-4", "F-4/A", "DEFM14A", "PREM14A"})


@dataclass(frozen=True)
class StateEvent:
    """The minimal event shape the state walk reads (a projection of fact_spac_event)."""

    filed: date
    form: str
    items: tuple[str, ...] | None = None  # None = unknown (contributes nothing to state)
    accession: str = ""  # tie-breaker for same-day ordering (deterministic walks)


def deal_state(events: list[StateEvent]) -> str:
    """Fold a CIK's event history (any order) into its current deal state."""
    state = "searching"
    for ev in sorted(events, key=lambda e: (e.filed, e.accession)):
        items = set(ev.items or ())
        if ev.form.startswith("8-K"):
            if "2.01" in items:
                state = "completed"
            elif "1.01" in items and state != "completed":
                state = "announced"
            elif "1.02" in items and state == "announced":
                state = "terminated"
        elif ev.form in ANNOUNCE_FORMS and state != "completed":
            state = "announced"
    return state
