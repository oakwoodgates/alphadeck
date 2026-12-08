"""Steward decisions per week (``GET /admin/queue-decisions``, docs/ADMIN.md "Contracts"): for each Admin
queue, how many decisions the steward made and how many were undone in each of the last twelve ISO weeks.

A count of the APPEND-ONLY decision rows the queues already write, nothing else: no new table, no write, and no
copy of what a queue owes now (that stays on the Owed card, read from each card's own query).

What is counted, per queue (``_SOURCES``). A row counts when a steward wrote it (never the system: the nightly's
own resolutions carry a ``system:`` author and are left out), in the week of its own stamp on the market clock:

- ``made``: a decision row that is not an undo, and an undo of a SYSTEM row (the steward overruling the system's
  resolution is a decision of the steward's);
- ``undone``: an undo row that names a steward's own decision, counted in the week of the UNDO, not of the decision
  it reverses. Each table allows at most one undo per decision and no undo of an undo.

A count is rows, so one click that appends two rows (undoing the system's pick of an amendment's original revokes
its link and its verdict) counts two.

A queue is counted only where its rows carry an honest decided-at and an undo marker. Two are not, and say why
(``countable: false`` with a ``reason``, no numbers): the split list, whose versions have no row naming the
version an action reverses, and onboarding, whose Retry updates the queue row in place.

Steward only (mounted with ``require_super_admin`` in ``app/main.py``). It reads the decision logs of the DATA
tenant and a user-keyed table, never "the caller's workspace" (no workspace dependency is used here).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import psycopg
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.deps import get_conn
from domain.market_time import market_today, market_tz
from repositories import value_flag_repo

router = APIRouter(prefix="/admin", tags=["admin"])

WEEKS = 12


class QueueWeekOut(BaseModel):
    """One ISO week of one queue: ``week_start`` its Monday, ``made`` the steward's decisions stamped in it and
    ``undone`` the undos of a steward's decision stamped in it."""

    week_start: date
    made: int = 0
    undone: int = 0


class QueueDecisionsRowOut(BaseModel):
    """One queue. ``countable`` false means its rows cannot give an honest count: ``reason`` says why and ``weeks``
    is empty. ``tables`` are the decision logs the counts rest on."""

    key: str
    label: str
    countable: bool
    reason: str | None = None
    tables: list[str] = Field(default_factory=list)
    weeks: list[QueueWeekOut] = Field(default_factory=list)


class QueueDecisionsOut(BaseModel):
    """Steward decisions per week: ``weeks`` the twelve Mondays counted, oldest first (the last is the week in
    progress); ``time_zone`` the market clock the weeks are cut on; one row per queue."""

    weeks: list[date]
    time_zone: str
    queues: list[QueueDecisionsRowOut]


@dataclass(frozen=True)
class _Source:
    """One decision log: its table, its stamp column, the predicate that says a steward wrote row ``d`` (and the
    same for the row ``t`` an undo names), and the predicate that says row ``d`` is an undo. ``target`` is the
    self-reference an undo carries. Every part is a literal of this module, never a request value.
    """

    table: str
    stamp: str
    steward: str
    undo: str
    target: str


# The steward's author vocabulary per table (verified against each migration and its one writer):
#   insider_amendment_decision  basis ``operator:*`` (the system writes ``system:*``)            0050
#   insider_txn_hold_decision   basis ``steward:*``                                               0083
#   price_symbol_change         basis ``operator:adopt|set|undo`` (the nightly writes its own)    0046
#   price_feed_ack              basis ``operator:*``                                              0046, 0056
#   security_cik_change         basis ``operator:adopt-cik|undo``                                 0049
#   security_predecessor        basis ``operator:link-predecessor|link-typed|undo``               0225
#   predecessor_link_ack        basis ``steward:no-predecessor|revoke`` (a steward's email in actor) 0234
#   split_jump_dismissal        author ``operator:*`` (a check constraint)                        0068
#   split_filing_dismissal      author ``operator:*`` (a check constraint)                        0218
#   platform_value_decision     ``decided_by`` a steward's email on every row                     0205
_NOT_SYSTEM = "{a}.basis NOT LIKE 'system:%%'"
_OPERATOR = "{a}.basis LIKE 'operator:%%'"
_ANY = "true"

_SOURCES: dict[str, tuple[_Source, ...]] = {
    "insider_amendments": (
        _Source(
            "insider_amendment_decision",
            "recorded_at",
            _NOT_SYSTEM,
            "d.action = 'revoke'",
            "revokes",
        ),
    ),
    "insider_holds": (
        _Source(
            "insider_txn_hold_decision",
            "recorded_at",
            _NOT_SYSTEM,
            "d.action = 'revoke'",
            "revokes",
        ),
    ),
    "price_feed": (
        _Source("price_symbol_change", "created_at", _OPERATOR, "d.action = 'undo'", "undoes"),
        _Source("price_feed_ack", "created_at", _OPERATOR, "d.action = 'revoke'", "revokes"),
        _Source("security_cik_change", "created_at", _OPERATOR, "d.action = 'undo'", "undoes"),
        _Source("security_predecessor", "created_at", _OPERATOR, "d.action = 'undo'", "undoes"),
        _Source("predecessor_link_ack", "created_at", _ANY, "d.action = 'revoke'", "revokes"),
    ),
    "split_dismissals": (
        _Source("split_jump_dismissal", "recorded_at", _ANY, "d.action = 'undo'", "undoes"),
        _Source("split_filing_dismissal", "recorded_at", _ANY, "d.action = 'undo'", "undoes"),
    ),
    "shared_facts": (
        _Source("platform_value_decision", "recorded_at", _ANY, "d.action = 'undo'", "revokes"),
    ),
}

# The flags table is not a decision log, but it gives an honest count all the same: a closed row can never be
# edited again (0202's closed-once trigger), so ``closed_at`` is when the steward closed it (``fixed`` or ``kept``;
# ``withdrawn`` is the user's own), and a reopen is a NEW row naming the closed one (``reopens``, 0210), stamped
# ``opened_at`` by the steward who reopened it (0211). Its one repository holds the read
# (``value_flag_repo.steward_weeks``, counts only): no other file may query that table. Each row's ``origin``
# (0228) picks its queue: a user's flag counts under "Flags from users", an audit finding under "Audit findings".
_FLAGS_KEYS = {"user": "value_flags", "audit": "audit_findings"}

# In display order. A queue with no reason is counted from ``_SOURCES`` (or, for ``_FLAGS_KEYS``, the repository).
_QUEUES: tuple[tuple[str, str, tuple[str, ...], str | None], ...] = (
    ("insider_amendments", "Insider amendments", ("insider_amendment_decision",), None),
    ("insider_holds", "Held insider rows", ("insider_txn_hold_decision",), None),
    (
        "price_feed",
        "Price feed repairs",
        (
            "price_symbol_change",
            "price_feed_ack",
            "security_cik_change",
            "security_predecessor",
            "predecessor_link_ack",
        ),
        None,
    ),
    (
        "split_list",
        "Splits: the list",
        ("security_split",),
        "Not counted: a split's revoke and restore are each both a decision and the inverse of one, and no "
        "version names the version it reverses.",
    ),
    (
        "split_dismissals",
        "Splits: dismissed jumps and filings",
        ("split_jump_dismissal", "split_filing_dismissal"),
        None,
    ),
    ("shared_facts", "Shared facts", ("platform_value_decision",), None),
    ("value_flags", "Flags from users", ("value_flag",), None),
    ("audit_findings", "Audit findings", ("value_flag",), None),
    (
        "onboarding",
        "Onboarding",
        ("security_onboarding",),
        "Not counted: a retry updates the queue row in place and leaves no decision row.",
    ),
)


def _source_sql(key: str, src: _Source) -> str:
    """One log's weekly counts. Fixed text: every piece comes from ``_SOURCES``."""
    steward_d = src.steward.format(a="d")
    steward_t = src.steward.format(a="t")
    week = f"date_trunc('week', d.{src.stamp} AT TIME ZONE %(tz)s)::date"
    undone = f"({src.undo} AND t.id IS NOT NULL AND {steward_t})"
    return (
        f"SELECT '{key}' AS key, {week} AS week_start, "  # noqa: S608 — literals of this module only
        f"count(*) FILTER (WHERE NOT {undone}) AS made, count(*) FILTER (WHERE {undone}) AS undone "
        f"FROM {src.table} d LEFT JOIN {src.table} t ON t.id = d.{src.target} "
        f"WHERE {steward_d} AND (d.{src.stamp} AT TIME ZONE %(tz)s) >= %(since)s GROUP BY 2"
    )


_SQL = " UNION ALL ".join(
    _source_sql(key, src) for key, sources in _SOURCES.items() for src in sources
)


def week_starts(today: date, n: int = WEEKS) -> list[date]:
    """The Mondays of the last ``n`` ISO weeks, oldest first; the last is the week ``today`` falls in."""
    monday = today - timedelta(days=today.weekday())
    return [monday - timedelta(weeks=i) for i in range(n - 1, -1, -1)]


@router.get("/queue-decisions", response_model=QueueDecisionsOut)
def queue_decisions(conn: psycopg.Connection = Depends(get_conn)) -> QueueDecisionsOut:
    """Steward decisions per week: for each Admin queue, the decisions a steward made and the ones undone in each
    of the last twelve ISO weeks (Monday to Sunday on the market clock; the last week is in progress), counted
    from the queues' append-only decision rows. An undo counts in the week it was made, not the week of the
    decision it reverses; the system's own resolutions are never counted. A queue whose rows cannot give an honest
    count answers `countable: false` with a one-line `reason` and no numbers. What a queue owes now is not here.
    Writes nothing."""
    weeks = week_starts(market_today())
    tz = market_tz().key
    try:
        with conn.cursor() as cur:
            cur.execute(_SQL, {"tz": tz, "since": weeks[0]})
            rows = [dict(r) for r in cur.fetchall()]
        rows += [
            {**r, "key": _FLAGS_KEYS[r["origin"]]}
            for r in value_flag_repo.steward_weeks(conn, tz, weeks[0])
        ]
    finally:
        conn.rollback()  # end the read transaction; nothing was written
    counted: dict[tuple[str, date], tuple[int, int]] = {}
    for r in rows:
        made, undone = counted.get((r["key"], r["week_start"]), (0, 0))
        counted[(r["key"], r["week_start"])] = (made + int(r["made"]), undone + int(r["undone"]))
    queues = []
    for key, label, tables, reason in _QUEUES:
        queues.append(
            QueueDecisionsRowOut(
                key=key,
                label=label,
                countable=reason is None,
                reason=reason,
                tables=list(tables),
                weeks=(
                    [
                        QueueWeekOut(
                            week_start=w,
                            made=counted.get((key, w), (0, 0))[0],
                            undone=counted.get((key, w), (0, 0))[1],
                        )
                        for w in weeks
                    ]
                    if reason is None
                    else []
                ),
            )
        )
    return QueueDecisionsOut(weeks=weeks, time_zone=tz, queues=queues)
