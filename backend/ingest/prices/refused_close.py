"""Yahoo closes of zero or less: which sessions they cost, and their rows on the skip tally.

The reader refuses such a close (``eod_loader.parse_yahoo_chart``), so the session reads as blank everywhere
after it. Every leg that stores Yahoo's bars reports the refusals through here.
"""

from __future__ import annotations

from datetime import date, datetime

from ingest.prices.settle import withhold_closed_days, withhold_unsettled
from skips.kinds import PRICE_CLOSE_REFUSED
from skips.tally import SkipReporter


def refused_sessions(pulled: list[dict], *, now: datetime) -> tuple[date, ...]:
    """The settled sessions of ``pulled`` whose close was refused, oldest first. An unsettled bar or one dated
    a day with no session is left out: no pass would have stored it. A source with no refusals has none.
    """
    rows = [{"d": d} for d in getattr(pulled, "refused_closes", ())]
    settled, _ = withhold_unsettled(rows, now=now)
    sessions, _ = withhold_closed_days(settled)
    return tuple(r["d"] for r in sessions)


def report_refused(skips: SkipReporter, days: tuple[date, ...]) -> None:
    """One row per refused session. Its name holds the company and the session, so a close Yahoo keeps
    serving stays one known row and a new one reads as new."""
    for d in days:
        skips.skip(
            PRICE_CLOSE_REFUSED,
            f"close of {skips.company} on {d.isoformat()}",
            "Yahoo's close was zero or less, so it was not used",
        )
