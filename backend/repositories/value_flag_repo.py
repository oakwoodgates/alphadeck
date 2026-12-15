"""The ONE repository of flags on platform values (``value_flag``, migrations 0202, 0210, 0211 and 0228; V2 W5b,
W5c): a user's flag (``origin='user'``) or an audit finding (``origin='audit'``, raised by the share-count audit
under the steward who ran it).

A flag is private to the user who raised it and the steward. Every user-side read here filters by the user's id IN
SQL (``user_id = %s``), never after the fetch, and reads only ``origin = 'user'`` rows (an audit finding is never a
user's own flag); ``tests/app/test_value_flag_guard.py`` fails when another product
file queries the table, or when a user-side read here loses its filter. The steward-side reads (``company_open``,
``company_closed``, ``reopened_as``, ``open_counts``, ``open_audit_rows``, ``flag``) are for steward routes only: they name users
(``steward_weeks`` is steward-side too, and counts only). The
user-side reads select ``_COLS``, which never carries ``closed_by`` or ``reopened_by`` (who the steward is).

No commit here: the caller (``platform_values.flags``, then the route) owns the transaction. Rows are dicts. The
closed-once trigger (0202) refuses any update of a closed row, so every close below updates only an open one.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import UUID

import psycopg

from domain.scopes import DATA_TENANT_ID

# The stored columns a flag carries (``f`` = value_flag), plus the company's ticker and name from the master.
_COLS = (
    "f.id, f.user_id, f.security_id, f.value_type, f.value_ref, f.seen_fact_id, f.seen_candidate_id, "
    "f.seen_withheld, f.note, "
    "f.opened_at, f.closed_at, f.closed_by, f.outcome, f.outcome_note, f.fixed_decision_id, f.reopens, f.origin"
)
# Where each flag comes from (0228): a user's flag, or a finding of the share-count audit.
ORIGINS = ("user", "audit")
_WITH_COMPANY = (
    f"SELECT {_COLS}, s.ticker, s.name FROM value_flag f "
    "LEFT JOIN security_master s ON s.id = f.security_id AND s.tenant_id = %s "
)
# The caller's own list: open first (newest opened first), then closed (newest closed first); id breaks a tie.
_MINE_ORDER = "ORDER BY (f.closed_at IS NOT NULL), COALESCE(f.closed_at, f.opened_at) DESC, f.opened_at DESC, f.id DESC"


def _one(conn: psycopg.Connection, query: str, params: Any) -> dict | None:
    with conn.cursor() as cur:
        cur.execute(query, params)
        row = cur.fetchone()
    return None if row is None else dict(row)


def _all(conn: psycopg.Connection, query: str, params: Any) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(query, params)
        return [dict(r) for r in cur.fetchall()]


# --- the user's side (every read names user_id = %s) ---------------------------------------------------------------


def open_flag(
    conn: psycopg.Connection,
    user_id: UUID,
    security_id: UUID,
    value_type: str,
    *,
    origin: str = "user",
) -> dict | None:
    """The user's open flag on (company, value) of ``origin``, or None. Shares and cash carry ``value_ref`` ''.
    A user holds at most one (0241's ``ux_value_flag_one_open_user``). A steward may hold several open audit findings
    on one value, one per fact they saw (0241), so ``origin='audit'`` answers ANY one of them: the audit's own raise
    checks them all (``open_findings_of``)."""
    return _one(
        conn,
        f"SELECT {_COLS} FROM value_flag f WHERE f.user_id = %s AND f.security_id = %s AND f.value_type = %s "
        "AND f.value_ref = '' AND f.closed_at IS NULL AND f.origin = %s",
        (user_id, security_id, value_type, origin),
    )


def open_findings_of(
    conn: psycopg.Connection, user_id: UUID, security_id: UUID, value_type: str
) -> list[dict]:
    """Steward side: the open AUDIT FINDINGS this steward raised on (company, value), oldest first: one per fact
    they saw (0241's ``ux_value_flag_one_open_audit``). The audit's raise refuses when one is on the fact shown.
    """
    return _all(
        conn,
        f"SELECT {_COLS} FROM value_flag f WHERE f.user_id = %s AND f.security_id = %s AND f.value_type = %s "
        "AND f.value_ref = '' AND f.closed_at IS NULL AND f.origin = 'audit' ORDER BY f.opened_at, f.id",
        (user_id, security_id, value_type),
    )


def for_user(conn: psycopg.Connection, flag_id: UUID, user_id: UUID) -> dict | None:
    """One flag by id, ONLY when ``user_id`` raised it (else None: another user's flag reads as no flag)."""
    return _one(
        conn,
        _WITH_COMPANY + "WHERE f.id = %s AND f.user_id = %s AND f.origin = 'user'",
        (DATA_TENANT_ID, flag_id, user_id),
    )


def mine(conn: psycopg.Connection, user_id: UUID, *, limit: int, offset: int) -> list[dict]:
    """The user's own flags, open first then the newest closed, one page."""
    return _all(
        conn,
        _WITH_COMPANY
        + "WHERE f.user_id = %s AND f.origin = 'user' "
        + _MINE_ORDER
        + " LIMIT %s OFFSET %s",
        (DATA_TENANT_ID, user_id, limit, offset),
    )


def count_mine(conn: psycopg.Connection, user_id: UUID) -> int:
    """How many flags the user has, open and closed."""
    row = _one(
        conn,
        "SELECT count(*) AS n FROM value_flag WHERE user_id = %s AND origin = 'user'",
        (user_id,),
    )
    return 0 if row is None else int(row["n"])


def withdraw(conn: psycopg.Connection, flag_id: UUID, user_id: UUID) -> dict | None:
    """Close the user's OWN open flag as ``withdrawn`` (``closed_by`` the literal ``user``); None when no open flag
    of theirs has that id (a closed one, another user's, or none). A concurrent close waits on the row lock and then
    finds it closed."""
    return _one(
        conn,
        "UPDATE value_flag SET closed_at = now(), closed_by = 'user', outcome = 'withdrawn' "
        "WHERE id = %s AND user_id = %s AND origin = 'user' AND closed_at IS NULL RETURNING *",
        (flag_id, user_id),
    )


def insert(
    conn: psycopg.Connection,
    *,
    user_id: UUID,
    security_id: UUID,
    value_type: str,
    origin: str,
    note: str | None,
    seen_fact_id: UUID | None,
    seen_candidate_id: UUID | None,
    reopens: UUID | None = None,
    reopened_by: str | None = None,
    seen_withheld: bool = False,
) -> dict:
    """Append one OPEN flag of ``origin`` (``user`` or ``audit``; the column has no default, 0228). The partial
    unique index refuses a second open flag on the same (user, value) (``UniqueViolation``); 0210's trigger (0228)
    refuses a reopen that changes the identity or the origin; 0211's check refuses a reopener on a row that reopens
    nothing. ``seen_withheld`` (0233): the share count ``seen_fact_id`` names was withheld from users then.
    """
    if origin not in ORIGINS:
        raise ValueError(f"unknown flag origin {origin!r}")
    row = _one(
        conn,
        "INSERT INTO value_flag (user_id, security_id, value_type, origin, note, seen_fact_id, seen_candidate_id, "
        "reopens, reopened_by, seen_withheld) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *",
        (
            user_id,
            security_id,
            value_type,
            origin,
            note,
            seen_fact_id,
            seen_candidate_id,
            reopens,
            reopened_by,
            seen_withheld,
        ),
    )
    assert row is not None
    return row


# --- the steward's side (steward routes only) ----------------------------------------------------------------------


def flag(conn: psycopg.Connection, flag_id: UUID) -> dict | None:
    """One flag by id, any user's (steward routes only), unlocked, or None."""
    return _one(conn, "SELECT * FROM value_flag WHERE id = %s", (flag_id,))


def lock_row(conn: psycopg.Connection, flag_id: UUID) -> dict | None:
    """One flag by id, its row locked for the rest of the transaction (``FOR UPDATE``), or None."""
    return _one(conn, "SELECT * FROM value_flag WHERE id = %s FOR UPDATE", (flag_id,))


def close(
    conn: psycopg.Connection,
    flag_id: UUID,
    *,
    outcome: str,
    closed_by: str,
    outcome_note: str | None,
    fixed_decision_id: UUID | None,
) -> dict | None:
    """Close an OPEN flag as ``fixed`` or ``kept``; None when it is no longer open."""
    return _one(
        conn,
        "UPDATE value_flag SET closed_at = now(), closed_by = %s, outcome = %s, outcome_note = %s, "
        "fixed_decision_id = %s WHERE id = %s AND closed_at IS NULL RETURNING *",
        (closed_by, outcome, outcome_note, fixed_decision_id, flag_id),
    )


def is_reopened(conn: psycopg.Connection, flag_id: UUID) -> bool:
    row = _one(conn, "SELECT EXISTS (SELECT 1 FROM value_flag WHERE reopens = %s) AS r", (flag_id,))
    return bool(row and row["r"])


def any_open(
    conn: psycopg.Connection, user_id: UUID, security_id: UUID, value_type: str, value_ref: str
) -> bool:
    row = _one(
        conn,
        "SELECT EXISTS (SELECT 1 FROM value_flag WHERE user_id = %s AND security_id = %s AND value_type = %s "
        "AND value_ref = %s AND closed_at IS NULL) AS o",
        (user_id, security_id, value_type, value_ref),
    )
    return bool(row and row["o"])


_STEWARD_COLS = f"{_COLS}, f.reopened_by, u.email AS user_email"
_STEWARD_FROM = "FROM value_flag f LEFT JOIN app_user u ON u.id = f.user_id "


def company_open(conn: psycopg.Connection, security_id: UUID) -> list[dict]:
    """A company's open flags of every origin, oldest first, each with the raiser's email (decision B4 (a)); the
    caller splits them by ``origin``."""
    return _all(
        conn,
        f"SELECT {_STEWARD_COLS} {_STEWARD_FROM}"
        "WHERE f.security_id = %s AND f.closed_at IS NULL ORDER BY f.opened_at, f.id",
        (security_id,),
    )


def company_closed(
    conn: psycopg.Connection, security_id: UUID, *, origin: str, limit: int, offset: int
) -> list[dict]:
    """A company's closed flags of ``origin``, newest closed first, one page, each with the raiser's email."""
    return _all(
        conn,
        f"SELECT {_STEWARD_COLS} {_STEWARD_FROM}"
        "WHERE f.security_id = %s AND f.origin = %s AND f.closed_at IS NOT NULL "
        "ORDER BY f.closed_at DESC, f.id DESC LIMIT %s OFFSET %s",
        (security_id, origin, limit, offset),
    )


def company_closed_count(conn: psycopg.Connection, security_id: UUID, *, origin: str) -> int:
    row = _one(
        conn,
        "SELECT count(*) AS n FROM value_flag WHERE security_id = %s AND origin = %s AND closed_at IS NOT NULL",
        (security_id, origin),
    )
    return 0 if row is None else int(row["n"])


def reopened_as(conn: psycopg.Connection, flag_ids: Iterable[UUID]) -> dict[UUID, UUID]:
    """``{flag id: the id of the row that reopens it}`` for the given flags that were reopened; one statement."""
    rows = _all(
        conn,
        "SELECT reopens, id FROM value_flag WHERE reopens = ANY(%s)",
        (list(dict.fromkeys(flag_ids)),),
    )
    return {r["reopens"]: r["id"] for r in rows}


def first_opened_at(conn: psycopg.Connection, flag_ids: Iterable[UUID]) -> dict[UUID, Any]:
    """``{flag id: the opened_at of the ORIGINAL flag at the root of its reopens chain}`` (a flag that reopens
    nothing is its own root); one statement. A reopen is a new row, but it is the same report: the fix a ``fixed``
    close names is judged against when the user first raised it (``platform_values.flags``)."""
    ids = list(dict.fromkeys(flag_ids))
    if not ids:
        return {}
    rows = _all(
        conn,
        "WITH RECURSIVE chain AS ("
        "  SELECT id AS flag_id, reopens, opened_at FROM value_flag WHERE id = ANY(%s)"
        "  UNION ALL"
        "  SELECT c.flag_id, p.reopens, p.opened_at FROM chain c JOIN value_flag p ON p.id = c.reopens"
        ") SELECT flag_id, opened_at FROM chain WHERE reopens IS NULL",
        (ids,),
    )
    return {r["flag_id"]: r["opened_at"] for r in rows}


def open_counts(conn: psycopg.Connection, security_ids: Iterable[UUID] | None = None) -> list[dict]:
    """One row per company and ORIGIN with an open flag (``security_id``, ``origin``, ``n``, ``shares``,
    ``cash_burn``, ``oldest``, and the oldest per value: ``oldest_shares``, ``oldest_cash_burn``, and
    ``oldest_not_cash`` over every value but cash and burn (a share count, or any other value type), None when
    there is none), for every company (None) or the given ones; one statement."""
    where = "closed_at IS NULL"
    params: tuple = ()
    if security_ids is not None:
        where += " AND security_id = ANY(%s)"
        params = (list(dict.fromkeys(security_ids)),)
    return _all(
        conn,
        "SELECT security_id, origin, count(*) AS n, "
        "count(*) FILTER (WHERE value_type = 'shares_outstanding') AS shares, "
        "count(*) FILTER (WHERE value_type = 'cash_burn') AS cash_burn, "
        "min(opened_at) FILTER (WHERE value_type = 'shares_outstanding') AS oldest_shares, "
        "min(opened_at) FILTER (WHERE value_type = 'cash_burn') AS oldest_cash_burn, "
        "min(opened_at) FILTER (WHERE value_type <> 'cash_burn') AS oldest_not_cash, "
        f"min(opened_at) AS oldest FROM value_flag WHERE {where} GROUP BY security_id, origin",
        params,
    )


def open_audit_rows(
    conn: psycopg.Connection, security_ids: Iterable[UUID] | None = None
) -> list[dict]:
    """Steward side: every OPEN audit finding (``origin='audit'``), for every company (None) or the given ones, as
    ``id``, ``security_id``, ``value_type``, ``seen_fact_id`` and ``opened_at``, oldest first; one statement. Names
    no user and no note (``platform_values.flags.audit_findings_by_company`` splits them into the findings on the
    value shown today and those on a value since replaced)."""
    where = "closed_at IS NULL AND origin = 'audit'"
    params: tuple = ()
    if security_ids is not None:
        where += " AND security_id = ANY(%s)"
        params = (list(dict.fromkeys(security_ids)),)
    return _all(
        conn,
        "SELECT id, security_id, value_type, seen_fact_id, opened_at FROM value_flag "  # noqa: S608
        f"WHERE {where} ORDER BY opened_at, id",
        params,
    )


def kept_with_note_prefix(
    conn: psycopg.Connection, fact_ids: Iterable[UUID], note_prefix: str
) -> list[dict]:
    """Steward side (the verify audit, ``platform_values.audit``): the share-count AUDIT FINDINGS
    (``origin='audit'``; a user's flag never counts, whatever its note) closed ``kept`` whose ``seen_fact_id`` is one
    of ``fact_ids`` and whose note opens ``note_prefix``, never one reopened since (its
    reopening row speaks for it), newest closed first; one statement. Names no user."""
    ids = list(dict.fromkeys(fact_ids))
    if not ids:
        return []
    return _all(
        conn,
        "SELECT f.id, f.security_id, f.seen_fact_id, f.note, f.closed_at, f.closed_by, f.outcome_note "
        "FROM value_flag f WHERE f.seen_fact_id = ANY(%s) AND f.value_type = 'shares_outstanding' "
        "AND f.origin = 'audit' AND f.closed_at IS NOT NULL AND f.outcome = 'kept' AND starts_with(f.note, %s) "
        "AND NOT EXISTS (SELECT 1 FROM value_flag r WHERE r.reopens = f.id) "
        "ORDER BY f.closed_at DESC, f.id DESC",
        (ids, note_prefix),
    )


def steward_weeks(conn: psycopg.Connection, tz: str, since: Any) -> list[dict]:
    """Steward side (the Admin decisions-per-week card): one row per week and origin (``week_start``, its Monday on
    the ``tz`` clock, and ``origin``: a user's flag or an audit finding, two rows of the card) from ``since`` on,
    with ``made`` = flags the steward closed in it (``fixed`` or ``kept``;
    ``withdrawn`` is the user's own) and ``undone`` = flags reopened in it. A closed row can never be edited again
    (0202's closed-once trigger), so ``closed_at`` is when it was closed; a reopen is a NEW row naming the closed
    one (``reopens``), stamped ``opened_at``. Counts only: names no user and no company. One statement.
    """
    return _all(
        conn,
        "SELECT origin, week_start, sum(made)::int AS made, sum(undone)::int AS undone FROM ("
        "SELECT f.origin, date_trunc('week', f.closed_at AT TIME ZONE %(tz)s)::date AS week_start, 1 AS made, "
        "0 AS undone FROM value_flag f "
        "WHERE f.outcome IN ('fixed', 'kept') AND (f.closed_at AT TIME ZONE %(tz)s) >= %(since)s "
        "UNION ALL "
        "SELECT f.origin, date_trunc('week', f.opened_at AT TIME ZONE %(tz)s)::date, 0, 1 "
        "FROM value_flag f WHERE f.reopens IS NOT NULL AND (f.opened_at AT TIME ZONE %(tz)s) >= %(since)s"
        ") w GROUP BY origin, week_start",
        {"tz": tz, "since": since},
    )


__all__ = [
    "ORIGINS",
    "any_open",
    "close",
    "company_closed",
    "company_closed_count",
    "company_open",
    "count_mine",
    "first_opened_at",
    "flag",
    "for_user",
    "insert",
    "is_reopened",
    "kept_with_note_prefix",
    "lock_row",
    "mine",
    "open_audit_rows",
    "open_counts",
    "open_findings_of",
    "open_flag",
    "reopened_as",
    "steward_weeks",
    "withdraw",
]
