"""The one session calendar: Monday to Friday minus the NYSE's full-day closures.

It lives in ``domain/`` because the call assembler, the signals, the cron gate and the replay all
read it, and ``pipeline`` may not be imported by ``calls`` (``tests/calls/test_layering.py``).
Outside ``COVERAGE_START..COVERAGE_END`` a date falls back to plain Monday to Friday;
``tests/domain/test_trading_days.py`` fails well before the coverage ends. A half-day close is a
session. Not EDGAR's calendar: ``market_time.next_edgar_open`` counts plain weekdays, holidays
included. Pure: no clock, settings or I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from types import MappingProxyType

# The NYSE's full-day closures, checked against the NYSE's published calendars. Weekend holidays are
# listed by the weekday the exchange observed; a Saturday New Year's Day is not observed on the
# Friday before (NYSE Rule 7.2). Extend the range; never rewrite a past date (a past call row was
# judged against it).
_CLOSURES: dict[date, str] = {
    # 2020
    date(2020, 1, 1): "New Year's Day",
    date(2020, 1, 20): "Martin Luther King, Jr. Day",
    date(2020, 2, 17): "Washington's Birthday",
    date(2020, 4, 10): "Good Friday",
    date(2020, 5, 25): "Memorial Day",
    date(2020, 7, 3): "Independence Day (observed)",
    date(2020, 9, 7): "Labor Day",
    date(2020, 11, 26): "Thanksgiving Day",
    date(2020, 12, 25): "Christmas Day",
    # 2021
    date(2021, 1, 1): "New Year's Day",
    date(2021, 1, 18): "Martin Luther King, Jr. Day",
    date(2021, 2, 15): "Washington's Birthday",
    date(2021, 4, 2): "Good Friday",
    date(2021, 5, 31): "Memorial Day",
    date(2021, 7, 5): "Independence Day (observed)",
    date(2021, 9, 6): "Labor Day",
    date(2021, 11, 25): "Thanksgiving Day",
    date(2021, 12, 24): "Christmas Day (observed)",
    # 2022 (New Year's Day fell on a Saturday: not observed)
    date(2022, 1, 17): "Martin Luther King, Jr. Day",
    date(2022, 2, 21): "Washington's Birthday",
    date(2022, 4, 15): "Good Friday",
    date(2022, 5, 30): "Memorial Day",
    date(2022, 6, 20): "Juneteenth National Independence Day (observed)",
    date(2022, 7, 4): "Independence Day",
    date(2022, 9, 5): "Labor Day",
    date(2022, 11, 24): "Thanksgiving Day",
    date(2022, 12, 26): "Christmas Day (observed)",
    # 2023
    date(2023, 1, 2): "New Year's Day (observed)",
    date(2023, 1, 16): "Martin Luther King, Jr. Day",
    date(2023, 2, 20): "Washington's Birthday",
    date(2023, 4, 7): "Good Friday",
    date(2023, 5, 29): "Memorial Day",
    date(2023, 6, 19): "Juneteenth National Independence Day",
    date(2023, 7, 4): "Independence Day",
    date(2023, 9, 4): "Labor Day",
    date(2023, 11, 23): "Thanksgiving Day",
    date(2023, 12, 25): "Christmas Day",
    # 2024
    date(2024, 1, 1): "New Year's Day",
    date(2024, 1, 15): "Martin Luther King, Jr. Day",
    date(2024, 2, 19): "Washington's Birthday",
    date(2024, 3, 29): "Good Friday",
    date(2024, 5, 27): "Memorial Day",
    date(2024, 6, 19): "Juneteenth National Independence Day",
    date(2024, 7, 4): "Independence Day",
    date(2024, 9, 2): "Labor Day",
    date(2024, 11, 28): "Thanksgiving Day",
    date(2024, 12, 25): "Christmas Day",
    # 2025
    date(2025, 1, 1): "New Year's Day",
    date(2025, 1, 9): "National Day of Mourning for President Jimmy Carter (special closure)",
    date(2025, 1, 20): "Martin Luther King, Jr. Day",
    date(2025, 2, 17): "Washington's Birthday",
    date(2025, 4, 18): "Good Friday",
    date(2025, 5, 26): "Memorial Day",
    date(2025, 6, 19): "Juneteenth National Independence Day",
    date(2025, 7, 4): "Independence Day",
    date(2025, 9, 1): "Labor Day",
    date(2025, 11, 27): "Thanksgiving Day",
    date(2025, 12, 25): "Christmas Day",
    # 2026
    date(2026, 1, 1): "New Year's Day",
    date(2026, 1, 19): "Martin Luther King, Jr. Day",
    date(2026, 2, 16): "Washington's Birthday",
    date(2026, 4, 3): "Good Friday",
    date(2026, 5, 25): "Memorial Day",
    date(2026, 6, 19): "Juneteenth National Independence Day",
    date(2026, 7, 3): "Independence Day (observed)",
    date(2026, 9, 7): "Labor Day",
    date(2026, 11, 26): "Thanksgiving Day",
    date(2026, 12, 25): "Christmas Day",
    # 2027
    date(2027, 1, 1): "New Year's Day",
    date(2027, 1, 18): "Martin Luther King, Jr. Day",
    date(2027, 2, 15): "Washington's Birthday",
    date(2027, 3, 26): "Good Friday",
    date(2027, 5, 31): "Memorial Day",
    date(2027, 6, 18): "Juneteenth National Independence Day (observed)",
    date(2027, 7, 5): "Independence Day (observed)",
    date(2027, 9, 6): "Labor Day",
    date(2027, 11, 25): "Thanksgiving Day",
    date(2027, 12, 24): "Christmas Day (observed)",
    # 2028 (New Year's Day falls on a Saturday: not observed)
    date(2028, 1, 17): "Martin Luther King, Jr. Day",
    date(2028, 2, 21): "Washington's Birthday",
    date(2028, 4, 14): "Good Friday",
    date(2028, 5, 29): "Memorial Day",
    date(2028, 6, 19): "Juneteenth National Independence Day",
    date(2028, 7, 4): "Independence Day",
    date(2028, 9, 4): "Labor Day",
    date(2028, 11, 23): "Thanksgiving Day",
    date(2028, 12, 25): "Christmas Day",
}

#: date -> the closure's name, read-only. Every date is a weekday inside the covered range.
NYSE_CLOSURES: Mapping[date, str] = MappingProxyType(_CLOSURES)

#: The first and last day the closure list speaks for (inclusive). Outside it, Mon-Fri is the fallback.
COVERAGE_START = date(2020, 1, 1)
COVERAGE_END = date(2028, 12, 31)


def closure_name(d: date) -> str | None:
    """The NYSE full-day closure on ``d`` (its name), or ``None`` — a weekend is not a closure here."""
    return _CLOSURES.get(d)


def is_scheduled_day(d: date) -> bool:
    """Is ``d`` a market session? Mon-Fri and not an NYSE full-day closure (a half-day close IS a session).
    The cron's gate (the shell asks it through ``python -m pipeline.schedule is-session``) and the session
    count behind ``entry_window_closing``. Outside ``COVERAGE_START..COVERAGE_END`` it is plain Mon-Fri.
    """
    return d.weekday() < 5 and d not in _CLOSURES


def why_not_a_session(d: date) -> str | None:
    """``None`` for a session, else the plain reason: ``"a weekend"`` or ``"a market holiday (<name>)"``."""
    if d.weekday() >= 5:
        return "a weekend"
    name = _CLOSURES.get(d)
    return None if name is None else f"a market holiday ({name})"


def next_scheduled_day(d: date) -> date:
    """The first session strictly AFTER ``d``."""
    n = d + timedelta(days=1)
    while not is_scheduled_day(n):
        n += timedelta(days=1)
    return n


def nth_scheduled_day_after(d: date, n: int) -> date:
    """The ``n``-th session strictly after ``d`` (``n >= 1``; ``d`` need not be a session).

    The end of a window counted in sessions (``signals.common.window_end``): weekends and closures
    are not counted. Raises ``ValueError`` for ``n < 1``."""
    if n < 1:
        raise ValueError(f"a session count must be at least 1 (got {n})")
    s = d
    for _ in range(n):
        s = next_scheduled_day(s)
    return s


def parse_run_at(raw: str) -> time:
    """``"HH:MM"`` -> ``time`` (the sidecar's RUN_AT format, e.g. ``"22:30"``). Raises ``ValueError`` on
    garbage — a malformed ``ALPHADECK_CRON_AT`` is a deploy error that must be LOUD, never a silently
    wrong schedule read."""
    return time.fromisoformat(raw.strip())


def last_expected_asof(now: datetime, run_at: time) -> date:
    """The most recent as-of whose scheduled run should have ALREADY fired by ``now``: today, once
    ``run_at`` has passed on a session; else the most recent prior session. Total — always a date.
    """
    d = now.date()
    if is_scheduled_day(d) and now.time() >= run_at:
        return d
    d -= timedelta(days=1)
    while not is_scheduled_day(d):
        d -= timedelta(days=1)
    return d


def is_first_session_of_week(d: date) -> bool:
    """Is ``d`` a session with no earlier session in its Monday-to-Sunday week? Monday normally; Tuesday
    after a Monday holiday (a weekly job keyed to "Monday's pass" would otherwise skip that week).
    """
    if not is_scheduled_day(d):
        return False
    monday = d - timedelta(days=d.weekday())
    return not any(is_scheduled_day(monday + timedelta(days=i)) for i in range(d.weekday()))
