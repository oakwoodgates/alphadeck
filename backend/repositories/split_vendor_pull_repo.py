"""Which Massive.com pulls listed each split (migration 0236): the record the vendor-withdrawal test reads.

One row per (listed split, complete vendor FETCH that covered its first session): ``present`` = the split's Massive.com
row was in that pull. The nightly detector writes them (``pipeline.detect_splits``) only for a pull that finished
whole, and only from the pass whose as-of is the fetch day, so a failed or partial pull, or a catch-up pass reading
today's vendor state for a past date, is never read as an absence. Append-only; a second write for the same fetch day
is a no-op (the unique key). DATA scope. Value-free: what counts as withdrawn is ``withdrawn_on``'s rule.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from uuid import UUID

import psycopg


@dataclass(frozen=True)
class PullMark:
    """One listed split's reading in one complete pull."""

    security_id: UUID
    key_date: date
    polygon_id: str
    fetched_on: date
    pull_asof: date
    pull_since: date
    present: bool


def record(conn: psycopg.Connection, *, tenant_id: UUID, marks: Iterable[PullMark]) -> int:
    """Insert each mark once per (split, pull date); returns the rows inserted (a re-run inserts none)."""
    n = 0
    with conn.cursor() as cur:
        for m in marks:
            cur.execute(
                "INSERT INTO split_vendor_pull (tenant_id, security_id, key_date, polygon_id, fetched_on, "
                "pull_asof, pull_since, present) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT ON CONSTRAINT split_vendor_pull_once DO NOTHING",
                (
                    tenant_id,
                    m.security_id,
                    m.key_date,
                    m.polygon_id,
                    m.fetched_on,
                    m.pull_asof,
                    m.pull_since,
                    m.present,
                ),
            )
            n += cur.rowcount
    return n


def marks_for(
    conn: psycopg.Connection, *, tenant_id: UUID, security_ids: Sequence[UUID]
) -> dict[tuple[UUID, date], list[tuple[date, bool]]]:
    """Every mark of the companies' listed splits: ``(security, key date) -> [(fetch day, present)]``, newest fetch
    first. A read."""
    out: dict[tuple[UUID, date], list[tuple[date, bool]]] = defaultdict(list)
    if not security_ids:
        return out
    with conn.cursor() as cur:
        cur.execute(
            "SELECT security_id, key_date, fetched_on, present FROM split_vendor_pull "
            "WHERE tenant_id = %s AND security_id = ANY(%s) "
            "ORDER BY security_id, key_date, fetched_on DESC",
            (tenant_id, list(security_ids)),
        )
        for r in cur.fetchall():
            out[(r["security_id"], r["key_date"])].append((r["fetched_on"], r["present"]))
    return out


def withdrawn_on(marks: Sequence[tuple[date, bool]], n: int) -> date | None:
    """The fetch day on which the split's Massive.com row had been absent from ``n`` complete fetches IN A ROW, counting
    back from its newest mark; ``None`` while its newest ``n`` marks are not all absences (a pull that lists it again
    ends the run). ``marks`` newest first (``marks_for``). PURE."""
    run: list[date] = []
    for d, present in marks:
        if present:
            break
        run.append(d)
    if n <= 0 or len(run) < n:
        return None
    # the run, oldest first: it reached n on its n-th absence
    return sorted(run)[n - 1]
