"""What day it is in market time: ``market_today``, the current night and a night's boundaries.

``date.today()`` reads the ambient zone, so the trading day would move with the deployment
(invariant 13); everything here reads ``Settings.market_tz``. ``market_today()`` is only the
calendar date in that zone, with no weekend or holiday skip (``domain/trading_days`` holds the
session calendar). A night runs to EDGAR's next open, 06:00 on the next weekday. ``recorded_at`` is
UTC transaction time and does not go through here.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Literal, NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from domain.settings import get_settings
from domain.trading_days import last_expected_asof, next_scheduled_day, parse_run_at

# EDGAR accepts filings 06:00-22:00 ET. The open ends a night (``next_edgar_open``); the close is the
# latest a filing dated that day can have been accepted, so a filing with no known acceptance counts
# from it (never early).
EDGAR_OPEN = time(6, 0)
EDGAR_CLOSE = time(22, 0)


def market_tz() -> ZoneInfo:
    """The configured trading-day zone (``ALPHADECK_MARKET_TZ``; default ``America/New_York``).

    Raises rather than falling back to UTC: a wrong zone shifts answers silently. A missing tz
    database is the likely cause, hence the ``tzdata`` dependency (Windows ships no system
    zoneinfo).
    """
    name = get_settings().market_tz
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:  # includes "no tz database on this system"
        raise RuntimeError(
            f"ALPHADECK_MARKET_TZ={name!r} could not be resolved ({exc}). Check the zone name, and "
            "that the `tzdata` dependency is installed (Windows ships no system tz database — "
            "`pip install -e .` from backend/ brings it in)."
        ) from exc


def market_now(tz: ZoneInfo | None = None) -> datetime:
    """Now, as a **timezone-AWARE** datetime in market time. The wall-clock sibling of ``market_today``.

    Aware on purpose: a naive datetime is exactly the ambient-timezone bug this module exists to kill.
    Callers doing wall-time comparisons should note that ``.time()`` drops the tzinfo (returning a naive
    ``time``), which is what keeps a comparison against a naive ``RUN_AT`` working — see
    ``pipeline/schedule.last_expected_asof``.
    """
    return datetime.now(tz or market_tz())


def market_today(tz: ZoneInfo | None = None) -> date:
    """**Today's calendar date in market time** — the drop-in for ``date.today()`` everywhere the answer
    means a trading day (a liveness ``asof``, a no-lookahead clamp, a bitemporal ``valid_from``, "as of
    when am I judging this filing").

    NOT a trading-calendar read: no weekend skip, no holidays — see the module docstring.
    """
    return market_now(tz).date()


def market_date_of(at: datetime, tz: ZoneInfo | None = None) -> date:
    """The market-time calendar date of an aware instant: the SAME rule ``market_today`` applies to "now"
    (``market_today() == market_date_of(now)``), for stored instants such as a ``recorded_at``. A naive instant
    has no market date and is refused."""
    if at.tzinfo is None:
        raise ValueError("market_date_of needs an aware instant")
    return at.astimezone(tz or market_tz()).date()


def cron_run_at() -> time:
    """The nightly pass's wall time in market time (``Settings.cron_run_at``, env ``ALPHADECK_CRON_AT`` — the
    one host var the cron sidecar and the backend both read). A malformed value raises ``ValueError``: a
    deploy error, loud, never a silently wrong night (``parse_run_at``'s discipline)."""
    return parse_run_at(get_settings().cron_run_at)


class MarketClock(NamedTuple):
    """One clock read's three days (``market_clock``): ``today`` = ``market_today()``; ``night`` = the current
    night; ``action_day`` = the first scheduled day after it. Always ``night <= today <= action_day``.
    """

    today: date
    night: date
    action_day: date


def action_day(night: date) -> date:
    """The day the operator acts on ``night``'s call: the first scheduled day after it (Monday for a
    Friday night; a market holiday is not a session, ``domain/trading_days``). The call path's
    liveness test takes the same step: a trigger is live on ``night`` only while this day is inside
    its window.
    """
    return next_scheduled_day(night)


def market_clock(now: datetime | None = None) -> MarketClock:
    """Today, the current night and the action day from ONE clock read, so they never straddle
    ``RUN_AT`` or midnight. ``now`` is for tests: an aware instant is read in market time, a naive
    one as a market wall time (never ``astimezone`` on a naive value, which reads the ambient zone);
    the default is ``market_now()``.
    """
    if now is None:
        now = market_now()
    elif now.tzinfo is not None:
        now = now.astimezone(market_tz())
    night = last_expected_asof(now, cron_run_at())
    return MarketClock(today=now.date(), night=night, action_day=action_day(night))


def current_night(now: datetime | None = None) -> date:
    """The current night (``market_clock(now).night``): the app's default as-of and the serve path's live
    boundary. Tuesday 17:00 -> Monday; Tuesday 22:30 -> Tuesday; Saturday -> Friday."""
    return market_clock(now).night


def next_edgar_open(asof: date, tz: tzinfo | None = None) -> datetime:
    """06:00 market time on the first WEEKDAY after ``asof``: EDGAR's next open, where night
    ``asof`` ends.

    The one definition of a night's end, for the history read (``known_at_for_asof``) and the
    on-time window (``pipeline/night_coverage``). Weekdays with holidays included, not the NYSE
    session calendar: EDGAR keeps SEC business days and is open on Good Friday. ``tz`` defaults to
    ``market_tz()``.
    """
    d = asof + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return datetime.combine(d, EDGAR_OPEN, tzinfo=tz or market_tz())


def edgar_night(at: datetime, tz: tzinfo | None = None) -> date:
    """The night whose history read first holds ``at``: the latest WEEKDAY ``d`` with ``d`` 06:00
    market time ``<= at``, the inverse of ``next_edgar_open``. A time between midnight and 06:00
    belongs to the weekday before it, a weekend time to the Friday. ``at`` must be aware.
    """
    if at.tzinfo is None:
        raise ValueError("edgar_night needs an aware instant")
    local = at.astimezone(tz or market_tz())
    d = local.date()
    if local.time() < EDGAR_OPEN:
        d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def view_day(known_at: datetime) -> date:
    """The market day a read bounded at ``known_at`` is a view of: ``edgar_night(known_at)``. It is
    the day whose splits are in force for the read and the day a date-clocked row must be public by.
    A night's cap runs past midnight (Friday's to Monday 05:59), so ``known_at``'s own date could
    apply a later split.
    """
    return edgar_night(known_at)


def day_clock_public_by(public: datetime, known_at: datetime) -> bool:
    """Is a DATE-clocked row public by a read bounded at ``known_at``: is its date on or before
    ``view_day(known_at)``?

    For a date-clocked read with no valid-time gate (the split list). It also holds for a row stored
    at 00:00 rather than 06:00, which the night's cap would otherwise reach a night early.
    """
    return public.astimezone(market_tz()).date() <= view_day(known_at)


def known_at_for_asof(asof: date, now: datetime | None = None) -> datetime:
    """The transaction-axis cap for a past-asof read: ``min(now, end of night asof)``, in UTC.

    The night ends one microsecond before ``next_edgar_open(asof)``. Without the cap a past read
    sees today's knowledge of that date (invariant 1). Ending in market time keeps the cap at or
    after every on-time nightly run for that asof. ``now`` defaults to the UTC instant.
    """
    now = now or datetime.now(timezone.utc)
    night_end = next_edgar_open(asof) - timedelta(microseconds=1)
    return min(now, night_end.astimezone(timezone.utc))


def _live_boundary(today: date | None, night: date | None) -> date:
    """The first as-of a serve read treats as LIVE: the injected ``night``, else an injected
    ``today``, else the current night from one clock read.
    """
    if night is not None:
        return night
    if today is not None:
        return today
    return current_night()


def serve_known_at(
    asof: date, today: date | None = None, *, night: date | None = None
) -> datetime | None:
    """The ``known_at`` a serve-path recompute threads into its ``PointInTimeData`` for ``asof``:
    ``None`` for a live view (on or after the current night), else ``known_at_for_asof(asof)``.

    ``None``, not ``now``, so ``decisions_repo`` bounds the decisions log with the database clock
    rather than the host's. ``today`` and ``night`` are test seams (``_live_boundary``).
    """
    if asof >= _live_boundary(today, night):
        return None
    return known_at_for_asof(asof)


def serve_view(
    asof: date, today: date | None = None, *, night: date | None = None
) -> tuple[datetime | None, Literal["record", "public"]]:
    """``(known_at, clock)`` for a history-capable read at ``asof``, both halves from one decision.

    Live (on or after the current night): ``(None, "record")``.
    Past: ``(known_at_for_asof(asof), "public")``, a history view on the public clock: each fact
    counts from when it became public (``db.public_clock``) through the end of that night, not from
    when our database ingested it.
    """
    known_at = serve_known_at(asof, today, night=night)
    return known_at, ("record" if known_at is None else "public")


def countdown_origin(asof: date, clock: MarketClock | None = None) -> date:
    """The day a countdown to a future date counts from: ``clock.action_day`` on a live view
    (``asof`` on or after the current night), else ``asof``.

    The operator acts on the action day, so a date equal to it reads "today". The age of a past
    event still counts from the night. ``clock`` is the request's one ``market_clock()`` read, or
    ``None``.
    """
    c = clock or market_clock()
    return c.action_day if asof >= c.night else asof


def serve_decisions_asof(asof: date, clock: MarketClock | None = None) -> date:
    """The ``decision_date`` bound a serve-path call reads the decisions log at: the action day for
    a live view of a night before today, else ``asof``.

    The operator logs a fill on the action day, so a live view of last night's call sees it before
    the next pass. Market facts still follow the night. ``clock`` is as in ``countdown_origin``.
    """
    c = clock or market_clock()
    if c.night <= asof < c.today:
        return c.action_day
    return asof
