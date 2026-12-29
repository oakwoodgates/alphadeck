"""The per-user daily allowance on user-triggered fetches (docs/AUTH.md).

A route that starts a live fetch carries ``Depends(charge("<action>"))``: one unit per admitted
request against the caller's allowance for the current market day, else **429** with a fixed message
naming the reset. The limit is ``Settings.allowance_<action>_per_day``; ``0`` means no limit. A
steward and the system principal are exempt. The count is one upsert, so racing requests cannot pass
the limit. ``user_action_count`` has no tenant scope.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Literal
from uuid import UUID

import psycopg
from fastapi import Depends, HTTPException

from app.auth import CurrentUser, require_user
from app.deps import get_conn
from domain import market_time
from domain.settings import get_settings

Action = Literal["extract", "price_pull", "holdings", "chain_draft", "term_run", "flag"]

# What one unit of each action is called in the 429 message (plural).
LABELS: dict[str, str] = {
    "extract": "extracts",
    "price_pull": "new names loaded at once",
    "holdings": "holdings reads",
    "chain_draft": "chain drafts",
    "term_run": "term or tier runs",
    # A user's flag on a platform value. Not a fetch: it bounds the steward's Slack messages. The
    # route charges it inside its own transaction (``take``).
    "flag": "flags",
}

# The fixed start of every 429 this module answers (the frontend shows the whole message as it is).
LIMIT_PREFIX = "Daily allowance reached:"


def limit_for(action: Action) -> int:
    """The per-day limit for ``action`` (``Settings.allowance_<action>_per_day``); 0 = no limit."""
    return max(0, int(getattr(get_settings(), f"allowance_{action}_per_day")))


def market_day() -> date:
    """The day a count belongs to: today's calendar date in market time."""
    return market_time.market_today()


def exempt(user: CurrentUser) -> bool:
    """A steward is unbounded; the system principal is the server's own read-only caller (no user row)."""
    return user.is_super_admin or user.principal == "system"


def over_message(action: Action) -> str:
    """The fixed 429 message: the limit, the action, and when it resets."""
    return (
        f"{LIMIT_PREFIX} {limit_for(action):,} {LABELS[action]} a day. "
        f"It resets at midnight {market_time.market_tz().key} time."
    )


def take(
    conn: psycopg.Connection,
    user_id: UUID,
    action: Action,
    n: int = 1,
    *,
    day: date | None = None,
) -> bool:
    """Take ``n`` units of ``action`` for ``day`` (default: today's market day) inside the caller's
    transaction; False, taking nothing, when fewer than ``n`` are left. A limit of 0 returns True.
    Does not commit: the caller commits the unit with the write it pays for. One upsert, so
    concurrent callers cannot pass the limit.
    """
    limit = limit_for(action)
    if limit == 0 or n <= 0:
        return True
    if n > limit:
        return False
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO user_action_count (user_id, action, market_day, count) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (user_id, action, market_day) DO UPDATE "
            "SET count = user_action_count.count + EXCLUDED.count, updated_at = now() "
            "WHERE user_action_count.count + EXCLUDED.count <= %s "
            "RETURNING count",
            (user_id, action, day or market_day(), n, limit),
        )
        return cur.fetchone() is not None


def consume(
    conn: psycopg.Connection,
    user_id: UUID,
    action: Action,
    n: int = 1,
    *,
    day: date | None = None,
) -> bool:
    """``take``, then COMMIT: the unit is spent at once, before the fetch it admits (a fetch that then fails still
    spent its unit)."""
    taken = take(conn, user_id, action, n, day=day)
    conn.commit()
    return taken


def give_back(
    conn: psycopg.Connection, user_id: UUID, action: Action, n: int, *, day: date
) -> None:
    """Return ``n`` units ``consume`` took for ``day``, for a load that never started, and COMMIT. The count never
    goes below zero; with no limit nothing was taken, so nothing comes back."""
    if limit_for(action) == 0 or n <= 0:
        return
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE user_action_count SET count = greatest(count - %s, 0), updated_at = now() "
            "WHERE user_id = %s AND action = %s AND market_day = %s",
            (n, user_id, action, day),
        )
    conn.commit()


def used(
    conn: psycopg.Connection, user_id: UUID, action: Action, *, day: date | None = None
) -> int:
    """How many units of ``action`` ``user_id`` has taken on ``day`` (default: today's market day)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count FROM user_action_count WHERE user_id = %s AND action = %s AND market_day = %s",
            (user_id, action, day or market_day()),
        )
        row = cur.fetchone()
    return 0 if row is None else int(row["count"])


def charge(action: Action) -> Callable[..., None]:
    """The route dependency for one fetch path: count one unit for a plain user, else 429 with the fixed
    message. Exempt callers pass untouched. The returned callable carries ``allowance_action`` so a test can list
    which route spends which allowance."""

    def _charge(
        user: CurrentUser = Depends(require_user),
        conn: psycopg.Connection = Depends(get_conn),
    ) -> None:
        if exempt(user):
            return
        if not consume(conn, user.id, action):
            raise HTTPException(status_code=429, detail=over_message(action))

    _charge.allowance_action = action  # type: ignore[attr-defined]
    _charge.__name__ = f"charge_{action}"
    return _charge


__all__ = [
    "LABELS",
    "LIMIT_PREFIX",
    "Action",
    "charge",
    "consume",
    "exempt",
    "give_back",
    "limit_for",
    "market_day",
    "over_message",
    "take",
    "used",
]
