"""The insider history data flag: the pure model and its words.

One SEC CIK can have several listed stocks, so one security's insider history can hold another's
trades. The steward records the security, a cutoff and a note; every insider row dated strictly
before the cutoff is then in doubt (``in_doubt``), shown grayed and labeled, never hidden (WB#2). A
flag, never a screen and never a call input (#3, #4): nothing in ``calls/`` or ``signals/`` imports
this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from uuid import UUID

# The data flag's kind (a wire string: the screens key nothing on it but the label; never reformat).
KIND = "insider_history_mixed"
LABEL = "insider history mixes other securities"

# The tag a filings row carries (``dashboards.filings.FilingRow.tags``): the page's existing tag chip.
TAG = "may include another security's trade"

# The steward's note: required, short, plain text (the migration's check holds the same bound).
NOTE_MAX = 500


@dataclass(frozen=True)
class InsiderHistoryFlag:
    """One STANDING flag on one security: rows dated before ``cutoff`` may hold other securities' trades.
    ``flag_id`` = the set row's id (the Undo names it); ``note`` = the steward's words, plain text.
    """

    flag_id: UUID
    security_id: UUID
    cutoff: date
    note: str


def in_doubt(d: date | None, flag: InsiderHistoryFlag | None) -> bool:
    """Is a row dated ``d`` in doubt under ``flag``? Strictly before the cutoff; an undated row or no flag: no."""
    return flag is not None and d is not None and d < flag.cutoff


def reason(flag: InsiderHistoryFlag) -> str:
    """The flag's reason, in the user's words. It names no person (the steward is a role, never an email)."""
    return (
        f"Insider rows dated before {flag.cutoff.isoformat()} may include trades in other securities of the "
        f"same issuer (one SEC filer, several listed stocks). Steward's note: {flag.note}"
    )


def clears(flag: InsiderHistoryFlag) -> str:
    """What ends the flag, and what it never touches."""
    return (
        f"The steward's Undo on Admin clears it. Rows dated on or after {flag.cutoff.isoformat()} are not in "
        "doubt."
    )
