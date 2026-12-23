"""The steward queue's in-process market cap cache: cleared by events, never by a clock.

The cache holds cells for one ``(asof, generation)`` and drops them all when either moves. Each cell is kept with
its company's stamp in ``security_change``, read before the cell's inputs, and served only while that stamp is
unchanged: a cell can be recomputed needlessly, never served stale. Display only (invariant 4); it writes nothing
to the database.
"""

from __future__ import annotations

import threading
from collections.abc import Hashable, Iterable, Mapping
from datetime import date
from typing import Any
from uuid import UUID

import psycopg

# the stamp of a company with no row in the change log
NO_STAMP: tuple[int, int] = (0, 0)
Stamp = tuple[int, int]


def company_stamps(conn: psycopg.Connection, security_ids: Iterable[UUID]) -> dict[UUID, Stamp]:
    """``{security_id: (count, sum(seq))}`` over the change log, in one statement, run even for an empty set. A
    company with no row is absent: its stamp is ``NO_STAMP``. The sum, not ``max(seq)``, so a late commit of a
    lower seq still moves the stamp."""
    ids = list(dict.fromkeys(security_ids))
    with conn.cursor() as cur:
        cur.execute(
            "SELECT security_id, count(*) AS n, coalesce(sum(seq), 0)::numeric AS total "
            "FROM security_change WHERE security_id = ANY(%s) GROUP BY security_id",
            (ids,),
        )
        rows = cur.fetchall()
    out: dict[UUID, Stamp] = {}
    for r in rows:
        sid, n, total = (
            (r["security_id"], r["n"], r["total"]) if isinstance(r, dict) else (r[0], r[1], r[2])
        )
        out[sid] = (int(n), int(total))
    return out


def hard_generation(conn: psycopg.Connection) -> Hashable:
    """The newest cron run's identity and the newest data repair."""
    from pipeline.cache_generation import latest_repair, latest_run_identity

    return (latest_run_identity(), latest_repair(conn))


class CapCache:
    """Thread-safe; stored values are treated as read-only."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._scope: tuple[date, Hashable] | None = None
        self._cells: dict[UUID, tuple[Stamp, Any]] = {}

    def _sync(self, asof: date, generation: Hashable) -> None:
        """Any move of ``(asof, generation)`` drops every cell. The caller holds the lock."""
        if self._scope != (asof, generation):
            self._cells.clear()
            self._scope = (asof, generation)

    def take(
        self, asof: date, generation: Hashable, stamps: Mapping[UUID, Stamp], ids: Iterable[UUID]
    ) -> dict[UUID, Any]:
        """The stored cells of ``ids`` whose stamp matches ``stamps`` (``NO_STAMP`` when absent). A cell whose
        stamp moved is dropped."""
        out: dict[UUID, Any] = {}
        with self._lock:
            self._sync(asof, generation)
            for sid in ids:
                got = self._cells.get(sid)
                if got is None:
                    continue  # quiet: not cached; the caller computes what is missing
                if got[0] == stamps.get(sid, NO_STAMP):
                    out[sid] = got[1]
                else:
                    del self._cells[sid]
        return out

    def put(
        self, asof: date, generation: Hashable, cells: Mapping[UUID, tuple[Stamp, Any]]
    ) -> None:
        """Store cells computed under ``(asof, generation)``, each with the stamp read before its inputs. A
        request that crossed a scope move stores nothing."""
        with self._lock:
            if self._scope != (asof, generation):
                return
            self._cells.update(cells)

    def clear(self) -> None:
        with self._lock:
            self._cells.clear()
            self._scope = None

    def __len__(self) -> int:
        with self._lock:
            return len(self._cells)


# The process-wide instance.
CACHE = CapCache()

__all__ = ["CACHE", "NO_STAMP", "CapCache", "Stamp", "company_stamps", "hard_generation"]
