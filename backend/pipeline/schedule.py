"""Pure schedule math: when was the daily cron last expected to have run?

A night is scheduled when its date is a market session (``domain.trading_days.is_scheduled_day``:
Mon-Fri minus NYSE full-day closures), so a weekend or holiday never makes the record stale. Callers
inject ``now`` in market time; no clock or TZ math lives here. ``expected_runs_behind`` reads the
record edge; ``missed_asofs`` finds holes inside the window. The ``is-session`` CLI answers the cron
sidecar by exit code.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Collection, Sequence
from datetime import date, timedelta

# Defined in ``domain/trading_days.py`` because ``calls`` must never import ``pipeline``;
# re-exported here for ``from pipeline.schedule import ...`` callers.
from domain.trading_days import (
    is_scheduled_day,
    last_expected_asof,
    parse_run_at,
    why_not_a_session,
)

__all__ = [
    "expected_runs_behind",
    "is_scheduled_day",
    "last_expected_asof",
    "main",
    "missed_asofs",
    "parse_run_at",
    "scheduled_window",
]


def expected_runs_behind(edge: date | None, expected: date) -> int | None:
    """Count of scheduled days in ``(edge, expected]`` the record edge has missed; ``0`` = current.

    ``None`` when ``edge is None``: a record that never began is the quiet fresh-install state."""
    if edge is None:
        return None
    behind = 0
    d = expected
    while d > edge:
        if is_scheduled_day(d):
            behind += 1
        d -= timedelta(days=1)
    return behind


def scheduled_window(expected: date, window: int) -> list[date]:
    """The last ``window`` SCHEDULED days ending at ``expected`` (inclusive when it is itself a scheduled
    day), ascending — the days a hole-aware freshness read scans. ``window <= 0`` → ``[]``."""
    out: list[date] = []
    d = expected
    while len(out) < window:
        if is_scheduled_day(d):
            out.append(d)
        d -= timedelta(days=1)
    out.reverse()
    return out


def missed_asofs(
    recorded: Collection[date], *, expected: date, first: date | None, window: int
) -> list[date]:
    """Scheduled days in the last ``window`` ending at ``expected`` with no as-of in ``recorded``.

    Only days ``>= first`` (the earliest recorded as-of) count; ``first is None`` returns ``[]``.
    Ascending. Unlike ``expected_runs_behind``, this sees a night skipped below the edge."""
    if first is None:
        return []
    return [d for d in scheduled_window(expected, window) if d >= first and d not in recorded]


# --- the shell's question: ``python -m pipeline.schedule is-session YYYY-MM-DD`` -------------------------
# The cron sidecar cannot import the closure list, so it asks here. The exit code is the answer:
# 0 = a session, 1 = not. Any other exit (2 for a malformed date) is not an answer.

SESSION = 0
NOT_A_SESSION = 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m pipeline.schedule",
        description="The session calendar the cron sidecar fires on (Mon-Fri minus NYSE full-day closures).",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser(
        "is-session",
        help="exit 0 when the date is a market session, 1 when it is not (a weekend or a market holiday)",
    )
    p.add_argument("day", type=date.fromisoformat, help="YYYY-MM-DD")
    args = parser.parse_args(argv)
    why = why_not_a_session(args.day)
    if why is None:
        print(f"{args.day}: a market session")
        return SESSION
    print(f"{args.day}: not a session ({why})")
    return NOT_A_SESSION


if __name__ == "__main__":
    sys.exit(main())
