"""The steward queue's per-company market cap cache (``platform_values.market_cap.live_caps``): in-process, cleared
by events, never by a clock.

``live_caps`` computes a company's cap cell from its price bars (630 days), its share facts, its split list and the
steward's withhold. Those inputs change only through writers that stamp the company in the per-company change log
(``db.change_stamp``): the company write lock's release (every fact ingest, the machine and steward writers of the
share count, its ADS ratio and its basis, and the steward's withholds) and the split list's one writer
(``repositories.split_repo.append_version``). So a cell is kept with the company's STAMP as it stood before the cell
was computed, and served again only while that stamp is unchanged.

The rules it keeps:

- **One scope.** The cache holds cells for ONE ``(asof, generation)``: the market day the caps are computed for, and
  the hard generation (``pipeline.cache_generation``: the newest cron run's identity and the newest data repair).
  When either moves (a new day, a nightly pass starting or finishing, a repair's apply or revoke) every cell is
  dropped. Memory is bounded by the companies asked for in one scope.
- **A company's stamp.** ``(count(*), sum(seq))`` of the company's rows in ``security_change``, read for the
  companies asked for in ONE statement. Every committed stamp raises the sum, so it moves on every committed
  change, even when two transactions commit out of sequence order (never ``max(seq)`` alone, which a late commit
  of a lower seq would leave unmoved); a prune lowers it, which also reads as a move. A cell whose stored stamp
  differs from the company's now is dropped and recomputed.
- **Read before compute.** The generation and the stamps are read BEFORE the inputs, so a change that commits
  after that read moves the stamp the next request reads: a cell can be recomputed needlessly, never served stale.
- **Correctness from the database.** The app runs one worker, and the cron runs in its own container: nothing is
  signaled in process. Every invalidation comes from the stamps and the generation, read on every request.

Display only (invariant 4): the cells are the queue's approximate caps, never a call input. It reads
``security_change``, ``data_repair`` and the run artifacts; it writes nothing to the database.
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
    """``{security_id: (count, sum(seq))}`` over the change log, for the companies given, in ONE statement (run
    even for an empty set, so a caller's statement count never varies). A company with no row is absent: its stamp
    is ``NO_STAMP``."""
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
    """The hard generation (``pipeline.cache_generation``): the newest cron run's identity (a file read) and the
    newest data repair (one statement)."""
    from pipeline.cache_generation import latest_repair, latest_run_identity

    return (latest_run_identity(), latest_repair(conn))


class CapCache:
    """See the module docstring. Thread-safe; values are treated as read-only (``CapCell`` is frozen)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._scope: tuple[date, Hashable] | None = None
        self._cells: dict[UUID, tuple[Stamp, Any]] = {}

    def _sync(self, asof: date, generation: Hashable) -> None:
        """Bring the cache to ``(asof, generation)``: any move drops every cell (caller holds the lock)."""
        if self._scope != (asof, generation):
            self._cells.clear()
            self._scope = (asof, generation)

    def take(
        self, asof: date, generation: Hashable, stamps: Mapping[UUID, Stamp], ids: Iterable[UUID]
    ) -> dict[UUID, Any]:
        """The stored cells of ``ids`` whose stamp is the company's ``stamps`` now (``NO_STAMP`` when absent). A
        cell whose stamp moved is dropped. A move of ``asof`` or ``generation`` first drops every cell.
        """
        out: dict[UUID, Any] = {}
        with self._lock:
            self._sync(asof, generation)
            for sid in ids:
                got = self._cells.get(sid)
                if got is None:
                    continue
                if got[0] == stamps.get(sid, NO_STAMP):
                    out[sid] = got[1]
                else:
                    del self._cells[sid]
        return out

    def put(
        self, asof: date, generation: Hashable, cells: Mapping[UUID, tuple[Stamp, Any]]
    ) -> None:
        """Store cells computed under ``(asof, generation)``, each with the stamp read BEFORE its inputs. Stored
        only while the cache is still in that scope (a request that crossed a move stores nothing).
        """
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


# The process-wide instance ``live_caps`` uses.
CACHE = CapCache()

__all__ = ["CACHE", "NO_STAMP", "CapCache", "Stamp", "company_stamps", "hard_generation"]
