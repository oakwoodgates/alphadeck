"""The nightly window: 22:15 to 23:30 market time, while the nightly pass writes the record.

The same rule the ``alphadeck-agent`` skill states for its readers ("no prod read 22:15 to 23:30 ET"). Pure: the
time is a parameter. A hosted reply inside the window hours carries ``nightly_window`` (a note, never a refusal):
true when a pass is running, scheduled or owed (or cannot be told), false with a reason on a night with none.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from domain.trading_days import is_scheduled_day

WINDOW_START = time(22, 15)
WINDOW_END = time(23, 30)


def in_nightly_window(now: datetime, market_tz: str = "America/New_York") -> bool:
    """True when ``now`` (timezone-aware) falls in [22:15, 23:30) in ``market_tz``."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local = now.astimezone(ZoneInfo(market_tz)).time()
    return WINDOW_START <= local < WINDOW_END


# --- is a pass actually scheduled or running? (W0/M12) ----------------------------------------------------------
#
# The hour window is a blunt rule: a Sunday, or a holiday, at 22:30 has no pass, so a note there told a reader to
# stay away for nothing. ``nightly_state`` refines it from facts the caller probes (the call-of-record lock, the
# cron run log), and errs LOUD: any doubt reads ``nightly_window: true``. Inside the hours only; outside them
# the reply carries no note, as before.

# the scheduled pass's lead and tail around RUN_AT (the window's own 22:15 start is RUN_AT 22:30 minus 15 min)
SCHEDULED_LEAD = timedelta(minutes=15)
SCHEDULED_TAIL = timedelta(minutes=60)

REASON_UNKNOWN = "unknown: the pass could not be probed"
REASON_RUNNING = "pass running"
REASON_SCHEDULED = "pass scheduled"
REASON_CATCH_UP = "catch-up owed"
REASON_NONE = "no pass scheduled or running"


@dataclass(frozen=True)
class NightlyState:
    """What a hosted reply says about the nightly pass. ``note`` is whether the reply carries the field at all
    (inside the window hours); ``nightly_window`` is the bool it carries; ``reason`` says why, in words.
    """

    note: bool
    nightly_window: bool = False
    reason: str | None = None


NO_NOTE = NightlyState(note=False)


@dataclass(frozen=True)
class NightlyProbes:
    """The two blocking, read-only probes ``app.main`` passes in (``pipeline.nightly_probe``): is the
    call-of-record lock held, and is a catch-up owed at an aware ``now``. Either may raise (read as unknown).
    """

    lock_held: Callable[[], bool]
    catch_up_owed: Callable[[datetime], bool]


def nightly_state(
    now: datetime,
    *,
    market_tz: str,
    run_at: time,
    lock_held: bool | None,
    catch_up_owed: bool | None,
) -> NightlyState:
    """PURE. ``lock_held`` / ``catch_up_owed`` are the probes' answers, ``None`` when a probe failed. Order:

    1. outside the window hours: no note;
    2. a probe failed: ``true`` ("unknown");
    3. the call-of-record lock is held: ``true`` ("pass running");
    4. a session day inside RUN_AT - 15 min to RUN_AT + 60 min: ``true`` ("pass scheduled");
    5. a catch-up is owed (the last expected night has no finished live pass): ``true`` ("catch-up owed");
    6. otherwise ``false`` with the reason.
    """
    if not in_nightly_window(now, market_tz):
        return NO_NOTE
    if lock_held is None or catch_up_owed is None:
        return NightlyState(True, True, REASON_UNKNOWN)
    if lock_held:
        return NightlyState(True, True, REASON_RUNNING)
    local = now.astimezone(ZoneInfo(market_tz))
    if is_scheduled_day(local.date()):
        run = datetime.combine(local.date(), run_at, tzinfo=local.tzinfo)
        if run - SCHEDULED_LEAD <= local < run + SCHEDULED_TAIL:
            return NightlyState(True, True, REASON_SCHEDULED)
    if catch_up_owed:
        return NightlyState(True, True, REASON_CATCH_UP)
    return NightlyState(True, False, REASON_NONE)
