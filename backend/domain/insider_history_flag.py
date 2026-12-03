"""The INSIDER HISTORY data flag — the pure model and its words (migration 0226).

Some issuers have one SEC CIK and several economically different listed stocks (tracking stocks). The Form 4 leg
stores every Form 4 of a CIK under each ingested security of that CIK, so one tracker's insider history holds the
other trackers' trades until the date they split off. They are common stock, so the non-common title screen
(``domain/insider_instrument.py``) rightly keeps them. The steward records the security, a CUTOFF and a short
note (``repositories/insider_history_data_flag_repo.py``); every insider row dated before the cutoff is then in
doubt, and every reader of that history says so, grayed and labeled, never hidden (WB#2):

- the data flags (``pipeline/data_flags.py``, kind ``insider_history_mixed``): the insider cells whose window
  reaches a day before the cutoff, and the panel's flag list;
- the filings rows (``dashboards/filings.py``): a Form 4 row holding a trade dated before the cutoff carries
  ``TAG``;
- Ticker Lookup: the flag itself and each Form 4-sourced trigger whose event date is before the cutoff.

A FLAG, NEVER A SCREEN, AND NEVER A CALL INPUT (#3, #4): nothing in ``calls/`` or ``signals/`` imports this module
or its repository (``tests/domain/test_insider_history_flag.py``), and no stored fact changes. It describes OUR
store, not the market, so it reads on every view, past as-ofs included: the history it marks is what a replay and a
past Scoreboard view read. Rule zero: a flag beats a wrong value marked correct.

The rule, stated once: a row is in doubt iff its own date is strictly before the cutoff (``in_doubt``). Each
surface uses its row's own date: a transaction's trade date (``valid_from``) on an insider row, a trigger's event
date on a trigger.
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
