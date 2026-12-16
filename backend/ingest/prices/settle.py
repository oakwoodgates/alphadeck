"""The settle guard: no in-progress session bar is ever stored as a close.

A bar dated ``d`` is settled iff ``now >= d`` at ``Settings.price_settle_time`` in market time. A
withheld bar is written by the next settled pass. A bar dated a day with no session (weekend or
NYSE closure) is never a close and never written (``withhold_closed_days``). ``now`` must be
timezone-aware; a naive datetime is refused.
"""

from __future__ import annotations

from datetime import date, datetime, time

from domain.market_time import market_tz
from domain.settings import get_settings
from domain.trading_days import is_scheduled_day


def settle_instant(d: date, *, settle_at: time | None = None) -> datetime:
    """The aware instant at which a bar dated ``d`` becomes a close: ``d`` at the settle time, market tz."""
    at = settle_at or get_settings().price_settle_time
    return datetime.combine(d, at, tzinfo=market_tz())


def is_settled(d: date, *, now: datetime, settle_at: time | None = None) -> bool:
    """Has the session dated ``d`` closed and settled by ``now`` (aware)?"""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError(
            "the settle guard needs a timezone-AWARE `now` (a naive datetime would read the ambient zone)"
        )
    return now >= settle_instant(d, settle_at=settle_at)


def withhold_unsettled(
    rows: list[dict], *, now: datetime, settle_at: time | None = None
) -> tuple[list[dict], int]:
    """Split fresh vendor bars into ``(settled bars, count withheld)``, preserving order. The withheld
    bars are dropped from EVERY write path that follows — the incremental tail AND the restatement
    compare — so an in-progress value can neither be appended nor re-version a stored bar."""
    settled = [r for r in rows if is_settled(r["d"], now=now, settle_at=settle_at)]
    return settled, len(rows) - len(settled)


def withhold_closed_days(rows: list[dict]) -> tuple[list[dict], int]:
    """Split fresh vendor bars into ``(bars dated a session, count dated a day with no session)``,
    preserving order (``is_scheduled_day``). Unlike an unsettled bar, a dropped one is never written
    by a later pass. Pure.
    """
    kept = [r for r in rows if is_scheduled_day(r["d"])]
    return kept, len(rows) - len(kept)
