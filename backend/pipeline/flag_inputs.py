"""The nightly check of the data flags' inputs: which could not be read, and which are new since the last check.

``scan`` runs the flag reader's own reads (``pipeline.data_flags``) over the active cards' companies and
collects what they report; ``run`` turns that into one block for the pass's finished artifact (``BLOCK_KEY``),
the only thing written. ``latest`` is Admin's read. A fault is the block's ``error``, never a raise.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import psycopg

from domain.scopes import DATA_TENANT_ID
from pipeline import data_flags
from pipeline.cron_run_log import is_finished, list_run_logs
from skips.kinds import FLAG_INPUTS, KINDS, SkipKind, kinds_showing
from skips.tally import SkipTally, UnreadInput, clip_reason

BLOCK_KEY = "flag_inputs"
COLUMNS = ("key", "security_id", "source", "reason", "new")

_COMPANIES = """
    SELECT DISTINCT bm.security_id
      FROM basket_member bm JOIN thesis t ON t.id = bm.thesis_id
     WHERE t.archived_at IS NULL AND bm.security_id IS NOT NULL
"""


def scan(conn: psycopg.Connection, *, asof: date) -> tuple[UnreadInput, ...]:
    """Every flag input that could not be read for a company on an active card, in any workspace. SELECTs and
    disk reads only, never a request."""
    tally: SkipTally[UnreadInput] = SkipTally()
    reads = data_flags.artifact_reads()
    tally.extend(reads.unread)
    with conn.cursor() as cur:
        cur.execute(_COMPANIES)
        ids = [r["security_id"] for r in cur.fetchall()]
    data_flags.fundamentals_lags(conn, tenant_id=DATA_TENANT_ID, ids=ids, asof=asof, tally=tally)
    data_flags.predecessor_bases(conn, ids, tally=tally)
    data_flags.fundamentals_missing(
        conn,
        ids,
        newly_missing=reads.newly_missing,
        missing_unproven=reads.missing_unproven,
        tenant_id=DATA_TENANT_ID,
        tally=tally,
    )
    return tally.rows()


def build_block(rows: Iterable[UnreadInput], previous: Mapping[str, Any] | None) -> dict:
    """The artifact block: per kind, its rows and which are new since ``previous`` (no previous check makes
    every row new)."""
    known = {r["key"] for r in _rows(previous)} if previous is not None else set()
    out: dict[str, list[list]] = {k.key: [] for k in kinds_showing(FLAG_INPUTS)}
    for u in sorted(rows, key=lambda u: u.key):
        sid = str(u.security_id) if u.security_id else None
        out[u.kind].append([u.key, sid, u.source, clip_reason(u.reason), u.key not in known])
    return {"evaluated": True, "error": None, "columns": list(COLUMNS), "rows": out}


def run(
    *,
    live: bool,
    connect: Callable[[], psycopg.Connection],
    asof: date,
    started_at: datetime,
) -> dict:
    """The step: the block for the pass that started at ``started_at``. A ``--no-live`` pass checks nothing."""
    if not live:
        return {"evaluated": False, "error": None}
    try:
        previous = latest(
            d for d in list_run_logs(limit=20) if d.get("started_at") != started_at.isoformat()
        )
        conn = connect()
        try:
            rows = scan(conn, asof=asof)
        finally:
            conn.close()
        return build_block(rows, previous.block if previous else None)
    except Exception as e:  # noqa: BLE001 — a monitor never fails the pass
        failed = {"evaluated": False}
        failed["error"] = clip_reason(f"{type(e).__name__}: {e}")
        return failed


def report_line(block: Mapping[str, Any]) -> str:
    """The pass's one printed line."""
    if block.get("error"):
        return f"WARNING: data flag inputs not checked: {block['error']}"
    if not block.get("evaluated"):
        return "data flag inputs: not checked (no live pull)"
    rows = _rows(block)
    if not rows:
        return "data flag inputs: all read"
    new = sum(1 for r in rows if r["new"])
    return f"data flag inputs: {len(rows)} could not be read, {new} new (Admin, Skipped filings)"


def _rows(block: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """The block's rows as dicts keyed by ``COLUMNS``, plus ``kind``."""
    rows = (block or {}).get("rows")
    return [
        {**dict(zip(COLUMNS, r, strict=True)), "kind": kind}
        for kind, listed in (rows.items() if isinstance(rows, Mapping) else ())
        if kind in KINDS and isinstance(listed, list)
        for r in listed
        if isinstance(r, list) and len(r) == len(COLUMNS)
    ]


@dataclass(frozen=True)
class FlagInputCheck:
    """The newest finished check: the pass it ran on and its rows. ``error`` = a newer pass's check failed, so
    these rows are older than the last run."""

    asof: str | None
    block: Mapping[str, Any] | None
    error: str | None = None

    def rows(self, kind: str) -> list[dict[str, Any]]:
        return [r for r in _rows(self.block) if r["kind"] == kind]

    def lines(self) -> list[tuple[SkipKind, int, int]]:
        """``(kind, total, new)`` for each kind with a row, in registry order."""
        got = ((k, self.rows(k.key)) for k in kinds_showing(FLAG_INPUTS))
        return [(k, len(rows), sum(1 for r in rows if r["new"])) for k, rows in got if rows]


def latest(payloads: Iterable[Mapping[str, Any]]) -> FlagInputCheck | None:
    """The newest check among ``payloads`` (artifacts, newest first); ``None`` = no pass has run one."""
    error: str | None = None
    for doc in payloads:
        block = doc.get(BLOCK_KEY)
        if not is_finished(dict(doc)) or not isinstance(block, Mapping):
            continue  # quiet: this pass ran no check
        if block.get("evaluated"):
            return FlagInputCheck(str(doc.get("asof") or "") or None, block, error)
        error = error or block.get("error")
    return FlagInputCheck(None, None, error) if error else None
