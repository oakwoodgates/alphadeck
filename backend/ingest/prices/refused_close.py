"""What the price readers refused in a bar, and its rows on the skip tally.

Two kinds: a Yahoo close of zero or less (``eod_loader.parse_yahoo_chart``), whose session then reads as
blank, and an open, high or low that cannot be right (``bar_range``), blanked while the close stays. The
nightly's two price legs put each refusal on Admin's skip list. Onboarding, the member load
and a by-hand run of ``ingest_thesis``, ``ingest_benchmarks`` or ``fill_price_gaps`` only print it.
"""

from __future__ import annotations

from collections.abc import Container, Iterable
from datetime import date, datetime
from typing import NamedTuple

from ingest.prices.bar_range import CLOSE_OUTSIDE, INVERTED, NOT_A_PRICE
from ingest.prices.gap_fill import FillBar
from ingest.prices.settle import withhold_closed_days, withhold_unsettled
from skips.kinds import PRICE_CLOSE_REFUSED, PRICE_RANGE_REFUSED
from skips.tally import SkipReporter

YAHOO = "Yahoo"
MASSIVE = "Massive.com"

_RANGE_WORDS = {
    NOT_A_PRICE: "open, high or low was zero or less or not a number, so that figure is not used",
    INVERTED: "high was below its low, so its open, high and low are not used",
    CLOSE_OUTSIDE: (
        "close was outside the day's high and low, so its open, high and low are not used. The bar likely "
        "holds two price scales, usually a split not yet applied"
    ),
}


class RefusedRange(NamedTuple):
    """One session's bar with a blanked open, high or low: whose bar, and why (``bar_range``)."""

    d: date
    source: str
    why: str


def _storable(days: Iterable[date], now: datetime) -> list[date]:
    """The days a pass could store: settled, and with a session."""
    settled, _ = withhold_unsettled([{"d": d} for d in days], now=now)
    sessions, _ = withhold_closed_days(settled)
    return [r["d"] for r in sessions]


def refused_sessions(pulled: list[dict], *, now: datetime) -> tuple[date, ...]:
    """The settled sessions of ``pulled`` whose close was refused, oldest first. An unsettled bar or one dated
    a day with no session is left out: no pass would have stored it. A source with no refusals has none.
    """
    return tuple(_storable(getattr(pulled, "refused_closes", ()), now))


def refused_ranges(
    pulled: list[dict], fills: Iterable[FillBar], *, now: datetime, kept: Container[date] = ()
) -> tuple[RefusedRange, ...]:
    """The sessions whose bar had a field blanked, oldest first: Yahoo's own, but for a session that has a
    Massive.com bar (``fills``, tonight's; ``kept``, the protected ones), and Massive.com's among ``fills``.
    """
    fills = list(fills)
    filled = {f.d for f in fills}
    theirs = getattr(pulled, "refused_ranges", {})
    out = [
        RefusedRange(d, YAHOO, theirs[d])
        for d in _storable(sorted(theirs), now)
        if d not in filled and d not in kept
    ]
    out += [RefusedRange(f.d, MASSIVE, f.range_refused) for f in fills if f.range_refused]
    return tuple(sorted(out))


def report_refused(skips: SkipReporter, days: tuple[date, ...]) -> None:
    """One row per refused session. Its name holds the company and the session, so a close Yahoo keeps
    serving stays one known row and a new one reads as new."""
    for d in days:
        skips.skip(
            PRICE_CLOSE_REFUSED,
            f"close of {skips.company} on {d.isoformat()}",
            "Yahoo's close was zero or less, so it was not used",
        )


def report_ranges(skips: SkipReporter, rows: Iterable[RefusedRange]) -> None:
    """One row per session, named like ``report_refused``'s."""
    for r in rows:
        skips.skip(
            PRICE_RANGE_REFUSED,
            f"price range of {skips.company} on {r.d.isoformat()}",
            f"{r.source}'s {_RANGE_WORDS[r.why]}",
        )
