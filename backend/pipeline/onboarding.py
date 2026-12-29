"""The staged cold-ingest job: load new companies' history outside the nightly window.

A promote queues its cold names (``plan_promote``; a small one takes the fast lane). ``run_batch``
runs each queued name's legs under its company lock, checkpointing ``legs_done`` after each, so a
crash resumes at the next leg; the history legs decide ``done``. The job refuses inside the nightly
window and yields when it enters it, when a pass holds the call-of-record lock, or when its budget
is spent.
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from itertools import islice
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

from db import ops_issue
from db.session import connect, name_session, set_statement_timeout
from db.write_lock import CompanyLockBusy, acquire_company_lock
from domain.market_time import market_now, market_tz
from domain.scopes import DATA_TENANT_ID, WORKSPACE_ANY
from domain.security import Security
from domain.settings import get_settings
from ingest.edgar.client import RECURRING_CACHE_TTL_S, EdgarClient
from ingest.funds.ingest_security import ingest_fund_shares_for_security
from ingest.prices.ingest_security import ingest_bars_for_security
from ingest.prices.source import PriceSource, YahooPriceSource
from pipeline import ingest_thesis as IT
from pipeline import pass_timings, run_files
from pipeline.ingest_fundamentals import ingest_fundamentals_for_securities
from pipeline.pass_timings import timed
from pipeline.run_files import UnreadFile
from pipeline.run_lock import (
    LOCK_NAMESPACE,
    UNKNOWN_HOLDER,
    call_of_record_holder,
    held_words,
)
from pipeline.schedule import parse_run_at
from securities import master
from skips.tally import Skip, SkipTally

_log = logging.getLogger("alphadeck.onboarding")

PASS_KIND = "onboard"

# The legs, in run order. HISTORY legs decide "warm" (the per-filing walks a cold name pays for); TAIL legs cost
# the same cold or warm and run for completeness only (the nightly runs them every night anyway).
HISTORY_LEGS: tuple[str, ...] = ("form4", "form8k", "schedule13")
TAIL_LEGS: tuple[str, ...] = ("filing_index", "price", "fund_shares", "fundamentals")
LEGS: tuple[str, ...] = HISTORY_LEGS + TAIL_LEGS

STATUS_QUEUED = "queued"
STATUS_IN_PROGRESS = "in_progress"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
# not warm yet: the nightly gives these the windowed treatment
PENDING_STATUSES: tuple[str, ...] = (STATUS_QUEUED, STATUS_IN_PROGRESS, STATUS_FAILED)

# The onboarding job's own advisory lock — the run-lock namespace ("ADK"): id 1 is the call-of-record lock, id 2
# the fact-writer gate, id 3 this. Held for a batch on the job's working connection (session-level, so a killed
# job loses it with its session). It only keeps two batches from running at once; it is never waited for.
ONBOARD_LOCK_ID = 3

# Runtime artifacts beside the nightly's (the repo's gitignored data/ == the container's /data); tests redirect.
_DEFAULT_RUNS_DIR = Path(__file__).resolve().parents[2] / "data" / "onboard_runs"
JOB = "Onboarding job"  # its name in the issue log

_STATUS_RUNNING = "running"
_STATUS_FINISHED = "finished"
_STATUS_CRASHED = "crashed"


# --- the state table ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class OnboardingRow:
    """One ``security_onboarding`` row (plus the master's ticker / name, for display)."""

    tenant_id: UUID
    security_id: UUID
    status: str
    legs_done: tuple[str, ...]
    attempts: int
    last_error: str | None
    source: str
    thesis_id: UUID | None
    enqueued_at: datetime
    last_attempt_at: datetime | None
    finished_at: datetime | None
    ticker: str | None = None
    name: str | None = None
    in_live_basket: bool = True
    # the nightly's retry (``pipeline/onboard_retry.py``): the nights used, and the newest one's as-of
    nightly_retries: int = 0
    last_retry_asof: date | None = None

    @property
    def history_done(self) -> bool:
        return all(leg in self.legs_done for leg in HISTORY_LEGS)


_ROW_SQL = """SELECT so.tenant_id, so.security_id, so.status, so.legs_done, so.attempts, so.last_error,
                     so.source, so.thesis_id, so.enqueued_at, so.last_attempt_at, so.finished_at,
                     so.nightly_retries, so.last_retry_asof, sm.ticker, sm.name,
                     EXISTS (SELECT 1 FROM basket_member bm JOIN thesis t ON t.id = bm.thesis_id
                              WHERE bm.security_id = so.security_id
                                AND t.archived_at IS NULL) AS in_live_basket
                FROM security_onboarding so
                LEFT JOIN security_master sm ON sm.id = so.security_id"""


def _row(r: Mapping[str, Any]) -> OnboardingRow:
    return OnboardingRow(
        tenant_id=r["tenant_id"],
        security_id=r["security_id"],
        status=r["status"],
        legs_done=tuple(r["legs_done"] or ()),
        attempts=int(r["attempts"] or 0),
        last_error=r["last_error"],
        source=r["source"],
        thesis_id=r["thesis_id"],
        enqueued_at=r["enqueued_at"],
        last_attempt_at=r["last_attempt_at"],
        finished_at=r["finished_at"],
        ticker=r.get("ticker"),
        name=r.get("name"),
        in_live_basket=bool(r.get("in_live_basket", True)),
        nightly_retries=r["nightly_retries"],
        last_retry_asof=r["last_retry_asof"],
    )


def enqueue(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    tenant_id: UUID,
    source: str,
    thesis_id: UUID | None = None,
) -> set[UUID]:
    """Queue ``security_ids`` for onboarding; returns the ids NEWLY queued. IDEMPOTENT: one row per (tenant,
    security) — an id that already has a row (queued, in progress, done or failed) is left exactly as it is.
    The caller commits."""
    ids = sorted({s for s in security_ids if s is not None}, key=str)
    if not ids:
        return set()
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO security_onboarding (tenant_id, security_id, status, source, thesis_id)
               SELECT %s, s, 'queued', %s, %s FROM unnest(%s::uuid[]) AS s
               ON CONFLICT (tenant_id, security_id) DO NOTHING
               RETURNING security_id""",
            (tenant_id, source, thesis_id, ids),
        )
        return {r["security_id"] for r in cur.fetchall()}


def cold_ids(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    tenant_id: UUID,
    thesis_id: UUID | None,
) -> set[UUID]:
    """The ids among ``security_ids`` whose history is not loaded: a pending row is cold, a ``done``
    row is warm, and with no row a name is warm only when another live thesis's basket (any
    workspace's) holds it. ``thesis_id``, the promoting thesis, is excluded from "another". The
    queue is DATA (``tenant_id`` is the data tenant). Read-only.
    """
    ids = list({s for s in security_ids if s is not None})
    if not ids:
        return set()
    with conn.cursor() as cur:
        cur.execute(
            """SELECT s AS security_id,
                      (SELECT so.status FROM security_onboarding so
                        WHERE so.tenant_id = %(t)s AND so.security_id = s) AS status,
                      EXISTS (SELECT 1 FROM basket_member bm JOIN thesis th ON th.id = bm.thesis_id
                               WHERE bm.security_id = s
                                 AND th.archived_at IS NULL
                                 AND (%(thesis)s::uuid IS NULL OR th.id <> %(thesis)s::uuid)) AS elsewhere
                 FROM unnest(%(ids)s::uuid[]) AS s""",
            {"t": tenant_id, "thesis": thesis_id, "ids": ids},
        )
        rows = cur.fetchall()
    out: set[UUID] = set()
    for r in rows:
        status = r["status"]
        if status in PENDING_STATUSES or (status is None and not r["elsewhere"]):
            out.add(r["security_id"])
    return out


def enqueue_cold(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    tenant_id: UUID,
    source: str,
    thesis_id: UUID | None = None,
) -> set[UUID]:
    """``cold_ids`` + ``enqueue``: queue the cold ones and return EVERY cold id (the newly queued and the ones
    already pending) — the set the promote's lane decision counts. The caller commits."""
    cold = cold_ids(conn, security_ids, tenant_id=tenant_id, thesis_id=thesis_id)
    enqueue(conn, cold, tenant_id=tenant_id, source=source, thesis_id=thesis_id)
    return cold


def pending_status(conn: psycopg.Connection) -> dict[tuple[UUID, UUID], str]:
    """``(tenant_id, security_id) -> status`` for every row that is NOT warm (queued / in progress / failed) —
    the nightly reads this ONCE per pass. Read-only."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT tenant_id, security_id, status FROM security_onboarding WHERE status = ANY(%s)",
            (list(PENDING_STATUSES),),
        )
        return {(r["tenant_id"], r["security_id"]): r["status"] for r in cur.fetchall()}


def rows(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID | None = None,
    security_ids: Collection[UUID] | None = None,
) -> list[OnboardingRow]:
    """Every row (optionally one tenant's, optionally only ``security_ids``), oldest enqueue first. Read-only."""
    where, params = [], []
    if tenant_id is not None:
        where.append("so.tenant_id = %s")
        params.append(tenant_id)
    if security_ids is not None:
        where.append("so.security_id = ANY(%s::uuid[])")
        params.append(list(security_ids))
    sql = _ROW_SQL + (" WHERE " + " AND ".join(where) if where else "")
    sql += " ORDER BY so.enqueued_at, so.security_id"
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return [_row(r) for r in cur.fetchall()]


def waiting_by_workspace(conn: psycopg.Connection) -> dict[UUID, int]:
    """``{workspace id: n}``: distinct companies on a workspace's live cards still queued or in
    progress (failed names are not counted); a workspace with none is absent. Counts only: nothing
    of a card comes back. Read-only.
    """
    with conn.cursor() as cur:
        cur.execute(
            """SELECT t.tenant_id, count(DISTINCT bm.security_id) AS n
                 FROM thesis t
                 JOIN basket_member bm ON bm.thesis_id = t.id
                 JOIN security_onboarding so ON so.security_id = bm.security_id AND so.tenant_id = %s
                WHERE t.archived_at IS NULL AND so.status = ANY(%s)
                GROUP BY t.tenant_id""",
            (DATA_TENANT_ID, [STATUS_QUEUED, STATUS_IN_PROGRESS]),
        )
        return {r["tenant_id"]: int(r["n"]) for r in cur.fetchall()}


def is_parked(row: OnboardingRow) -> bool:
    """PARKED = still waiting (queued or in progress) and held by no live basket. The one rule behind the
    readout's ``parked`` count and its waiting list, and each API / MCP row's ``parked``. A failed name is loud
    on its own and a done one is finished: neither is parked."""
    return row.status in (STATUS_QUEUED, STATUS_IN_PROGRESS) and not row.in_live_basket


def work_list(conn: psycopg.Connection) -> list[OnboardingRow]:
    """The job's work list: the queued / in-progress rows whose security a LIVE basket holds — a resumed
    ``in_progress`` row first, then the oldest enqueue. A row no live basket holds is PARKED (left queued, never
    loaded for nothing — the cost thread); re-adding the name resumes it. Read-only."""
    return [
        r
        for r in sorted(
            (
                r
                for r in rows(conn)
                if r.status in (STATUS_QUEUED, STATUS_IN_PROGRESS) and r.in_live_basket
            ),
            key=lambda r: (r.status != STATUS_IN_PROGRESS, r.enqueued_at, str(r.security_id)),
        )
    ]


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def mark_started(conn: psycopg.Connection, row: OnboardingRow) -> None:
    """The name is being worked on: ``in_progress`` + ``last_attempt_at`` (the daily cap counts it). Commits."""
    conn.execute(
        """UPDATE security_onboarding
              SET status = 'in_progress', last_attempt_at = now(), updated_at = now()
            WHERE tenant_id = %s AND security_id = %s""",
        (row.tenant_id, row.security_id),
    )
    conn.commit()


def mark_leg_done(conn: psycopg.Connection, row: OnboardingRow, leg: str) -> None:
    """THE CHECKPOINT: ``leg`` completed (its writes already committed). Idempotent (never listed twice).
    Commits."""
    conn.execute(
        """UPDATE security_onboarding
              SET legs_done = CASE WHEN %s = ANY(legs_done) THEN legs_done
                                   ELSE array_append(legs_done, %s) END,
                  updated_at = now()
            WHERE tenant_id = %s AND security_id = %s""",
        (leg, leg, row.tenant_id, row.security_id),
    )
    conn.commit()


def finish(
    conn: psycopg.Connection,
    row: OnboardingRow,
    *,
    history_failed: Mapping[str, str],
    tail_failed: Mapping[str, str],
    max_attempts: int,
) -> str:
    """Close one name's run (every leg was attempted): ``done`` when no history leg failed (a tail-leg failure
    rides ``last_error`` as a note — the nightly's own monitors cover those feeds); else one more attempt
    counted and the name back to ``queued``, or ``failed`` once ``max_attempts`` runs failed it. Returns the
    new status. Commits."""
    if not history_failed:
        note = (
            "done; tail leg(s) failed (the nightly re-runs them): "
            + "; ".join(f"{leg}: {err}" for leg, err in tail_failed.items())
            if tail_failed
            else None
        )
        conn.execute(
            """UPDATE security_onboarding
                  SET status = 'done', finished_at = now(), last_error = %s, updated_at = now()
                WHERE tenant_id = %s AND security_id = %s""",
            (_clip(note), row.tenant_id, row.security_id),
        )
        conn.commit()
        return STATUS_DONE
    attempts = row.attempts + 1
    status = STATUS_FAILED if attempts >= max(1, max_attempts) else STATUS_QUEUED
    err = "; ".join(f"{leg}: {e}" for leg, e in {**history_failed, **tail_failed}.items())
    conn.execute(
        """UPDATE security_onboarding
              SET status = %s, attempts = %s, last_error = %s,
                  finished_at = CASE WHEN %s = 'failed' THEN now() ELSE finished_at END,
                  updated_at = now()
            WHERE tenant_id = %s AND security_id = %s""",
        (status, attempts, _clip(err), status, row.tenant_id, row.security_id),
    )
    conn.commit()
    return status


def retry(conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID) -> bool:
    """The operator's Retry: a ``failed`` name back to ``queued`` with its attempts and nightly retries reset
    (its checkpoint kept: the legs it completed are not re-run). Returns whether a row changed. The caller
    commits."""
    with conn.cursor() as cur:
        cur.execute(
            """UPDATE security_onboarding
                  SET status = 'queued', attempts = 0, nightly_retries = 0, finished_at = NULL,
                      updated_at = now()
                WHERE tenant_id = %s AND security_id = %s AND status = 'failed'""",
            (tenant_id, security_id),
        )
        return cur.rowcount > 0


def attempted_since(conn: psycopg.Connection, since: datetime) -> int:
    """How many names a runner started working on at/after ``since`` — the daily cap's count. Read-only."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM security_onboarding WHERE last_attempt_at >= %s", (since,)
        )
        return int(cur.fetchone()["n"])


def _clip(text: str | None, n: int = 2000) -> str | None:
    if text is None:
        return None
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def mark_from_results(
    conn: psycopg.Connection,
    results: Iterable[Any],
    *,
    tenant_id: UUID,
    security_ids: Collection[UUID],
) -> dict[UUID, str]:
    """The fast lane's bookkeeping: after ``ingest_thesis`` walked a promote's new names in full,
    mark each pending row among ``security_ids`` from its results. Legs that did not fail are
    checkpointed; a name with no history-leg failure is finished. A lock-busy name or a failed
    history leg stays pending for the staged job. Returns ``security_id -> status`` of touched rows.
    Commits."""
    wanted = set(security_ids)
    by_id: dict[UUID, list[Any]] = {}
    for r in results:
        if r.security_id in wanted:
            by_id.setdefault(r.security_id, []).append(r)
    if not by_id:
        return {}
    current = {
        row.security_id: row
        for row in rows(
            conn, tenant_id=DATA_TENANT_ID, security_ids=list(by_id)
        )  # the queue is DATA
        if row.status != STATUS_DONE
    }
    out: dict[UUID, str] = {}
    for sid, row in current.items():
        results_for = by_id[sid]
        if any(getattr(r, "lock_busy", None) for r in results_for):
            continue  # quiet: its row stays pending; the staged job loads it
        failed = {leg for r in results_for for leg, _ in getattr(r, "leg_errors", ())}
        if "master" in failed:
            continue  # quiet: its row stays pending; the staged job tries it and records why
        # the filing index (0070) is a PASSENGER in `ingest_thesis`: its failure rides `filing_index_error`,
        # never `leg_errors` — so it is checkpointed only when no result for the name carries one
        fi_errors = [err for r in results_for if (err := getattr(r, "filing_index_error", None))]
        if fi_errors:
            failed.add("filing_index")
        # the fast lane is `ingest_thesis`: Form 4 (+4/A), 8-K, 13D/G, the filing index, price, fund shares —
        # no fundamentals
        ok = [
            leg
            for leg in ("form4", "form8k", "schedule13", "filing_index", "price", "fund_shares")
            if leg not in failed
        ]
        for leg in ok:
            mark_leg_done(conn, row, leg)
        if all(leg in ok for leg in HISTORY_LEGS):
            tail = {
                leg: err
                for r in results_for
                for leg, err in getattr(r, "leg_errors", ())
                if leg in TAIL_LEGS
            }
            if fi_errors:
                tail["filing_index"] = fi_errors[0]
            out[sid] = finish(conn, row, history_failed={}, tail_failed=tail, max_attempts=1)
        else:
            out[sid] = row.status
    return out


@dataclass(frozen=True)
class PromotePlan:
    """How a promote's new names get their history: ``cold`` = the ones that need onboarding;
    ``fast`` = ingest them at once in the background, else they wait for the staged job and
    ``reason`` says why."""

    cold: frozenset[UUID]
    fast: bool
    reason: str | None = None


def plan_promote(
    conn: psycopg.Connection,
    new_ids: Iterable[UUID],
    *,
    tenant_id: UUID,
    thesis_id: UUID,
    now: datetime | None = None,
) -> PromotePlan:
    """The promote's lane decision: queue the cold new names under ``DATA_TENANT_ID``, then take the
    fast lane when there are at most ``Settings.onboard_fast_lane_max`` of them and the promote is
    outside the nightly window (no cold name at all is the fast lane too). The caller commits.
    """
    s = get_settings()
    cold = enqueue_cold(
        conn, new_ids, tenant_id=DATA_TENANT_ID, source="promote", thesis_id=thesis_id
    )
    if not cold:
        return PromotePlan(frozenset(), True)
    w = window_bounds(
        now or market_now(),
        run_at=parse_run_at(s.cron_run_at),
        before_min=s.onboard_window_before_min,
        after_min=s.onboard_window_after_min,
    )
    if w is not None:
        return PromotePlan(
            frozenset(cold),
            False,
            f"saved inside the nightly window ({_window_label(*w)}) — their history loads after the pass",
        )
    if len(cold) > max(0, s.onboard_fast_lane_max):
        return PromotePlan(
            frozenset(cold),
            False,
            f"{len(cold)} new names is more than the {s.onboard_fast_lane_max} the fast lane loads at once — "
            "their history loads in batches outside the nightly window",
        )
    return PromotePlan(frozenset(cold), True)


# --- the window and the yield -------------------------------------------------------------------------------


def window_bounds(
    now: datetime, *, run_at: time, before_min: int, after_min: int
) -> tuple[datetime, datetime] | None:
    """The nightly window that ``now`` (AWARE, market time) falls in, as ``(start, end)``, or ``None`` when it
    is outside every window. A window is centered on RUN_AT of a calendar day (every day — a weekend just has an
    idle window), so a 23:00 RUN_AT whose window crosses midnight is found from either side. PURE.
    """
    before = timedelta(minutes=max(0, before_min))
    after = timedelta(minutes=max(0, after_min))
    if not before and not after:
        return None
    for day in (now.date() - timedelta(days=1), now.date(), now.date() + timedelta(days=1)):
        anchor = datetime.combine(day, run_at, tzinfo=now.tzinfo)
        start, end = anchor - before, anchor + after
        if start <= now < end:
            return start, end
    return None


def in_nightly_window(now: datetime, *, run_at: time, before_min: int, after_min: int) -> bool:
    """Is ``now`` (AWARE, market time) inside the nightly window? PURE (see ``window_bounds``)."""
    return window_bounds(now, run_at=run_at, before_min=before_min, after_min=after_min) is not None


def _window_label(start: datetime, end: datetime) -> str:
    return f"{start:%H:%M}-{end:%H:%M} {start.tzname() or ''}".strip()


def pass_holder(conn: psycopg.Connection, *, job: str | None) -> str | None:
    """``run_lock.call_of_record_holder`` on a working connection: the holder, ``None`` = nobody, or
    ``UNKNOWN_HOLDER``. READ-ONLY: it reads ``pg_locks`` and NEVER takes the lock (a momentary take could make
    the nightly's own acquire fail and exit 75). Ends the read's transaction on an idle connection.
    """
    was_idle = not conn.autocommit and conn.info.transaction_status == TransactionStatus.IDLE
    try:
        return call_of_record_holder(conn, job=job)
    finally:
        if was_idle and not conn.closed:
            conn.rollback()


def _pass_stop(conn: psycopg.Connection) -> tuple[str, str] | None:
    """``(stopped, detail)`` when the job must yield: ``pass_running``, or ``pass_unknown`` when the lock could
    not be read. ``None`` when it may go on."""
    holder = pass_holder(conn, job=JOB)
    if holder is None:
        return None
    return ("pass_unknown" if holder == UNKNOWN_HOLDER else "pass_running"), held_words(holder)


def try_job_lock(conn: psycopg.Connection) -> bool:
    """Take the onboarding job's lock if it is free (never waits). Ends the transaction."""
    got = conn.execute(
        "SELECT pg_try_advisory_lock(%s, %s) AS got", (LOCK_NAMESPACE, ONBOARD_LOCK_ID)
    ).fetchone()["got"]
    conn.commit()  # the session lock outlives the transaction
    return bool(got)


def release_job_lock(conn: psycopg.Connection) -> None:
    """Release ``try_job_lock``'s lock. Never raises."""
    try:
        if conn.closed:
            return
        if conn.info.transaction_status == TransactionStatus.INERROR:
            conn.rollback()
        conn.execute("SELECT pg_advisory_unlock(%s, %s)", (LOCK_NAMESPACE, ONBOARD_LOCK_ID))
        conn.commit()
    except Exception:  # noqa: BLE001  # quiet: the lock ends with the session anyway
        _log.warning("onboarding: explicit job-lock unlock failed (it ends with the session)")


# --- one name -----------------------------------------------------------------------------------------------


@dataclass
class NameOutcome:
    """What one run did for one name. ``outcome``: ``done`` (warm now), ``requeued`` (a history leg failed,
    retried next run), ``failed`` (attempts exhausted), ``yielded`` (stopped between legs — resumes next run),
    ``busy`` (another writer held the company — skipped this run), ``missing`` (not in the tenant master).
    """

    security_id: UUID
    ticker: str | None
    outcome: str
    legs_run: list[str] = field(default_factory=list)
    legs_failed: dict[str, str] = field(default_factory=dict)
    seconds: float = 0.0
    appended: dict[str, int] = field(default_factory=dict)
    stop_reason: str | None = None

    def to_json(self) -> dict:
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "outcome": self.outcome,
            "legs_run": list(self.legs_run),
            "legs_failed": dict(self.legs_failed),
            "seconds": round(self.seconds, 2),
            "appended": dict(self.appended),
            "stop_reason": self.stop_reason,
        }


def _end_transaction(conn: psycopg.Connection) -> None:
    if conn.info.transaction_status == TransactionStatus.INERROR:
        conn.rollback()
    elif not conn.autocommit:
        conn.commit()


def _run_leg(
    conn: psycopg.Connection,
    leg: str,
    sec: Security,
    *,
    tenant_id: UUID,
    client: EdgarClient,
    source: PriceSource,
) -> int:
    """Run ONE leg in FULL (no window) for ``sec`` — the SAME leg functions the nightly and the Workbench run
    (``pipeline.ingest_thesis``, ``ingest_bars_for_security``, ``ingest_fund_shares_for_security``,
    ``ingest_fundamentals_for_securities``), so the incremental / append-if-changed / no-lookahead rules cannot
    fork. Returns the rows it appended; raises on a leg failure (the caller rolls back and records it). The
    caller commits."""
    # a filing not stored is never marked seen, so the nightly retries it and records the skip there; one stored
    # without a part of it is not read again, so its kinds go to the issue log here
    tally: SkipTally[Skip] = SkipTally()
    skips = tally.reporter(security_id=sec.id, ticker=sec.ticker)
    if leg == "form4":
        appended, _, _ = IT._form4_leg(conn, client, sec, tenant_id=tenant_id, skips=skips)
        ops_issue.report_filings(tally)
        return appended
    if leg == "form8k":
        appended, reversioned = IT._form8k_leg(conn, client, sec, tenant_id=tenant_id)
        return appended + reversioned
    if leg == "schedule13":
        appended, reversioned, _, _ = IT._schedule13_leg(
            conn, client, sec, tenant_id=tenant_id, skips=skips
        )
        ops_issue.report_filings(tally)
        return appended + reversioned
    if leg == "filing_index":
        # the display-only index (0070): a raise here is a TAIL-leg failure (recorded, never blocks `done`)
        return IT._filing_index_leg(conn, client, sec, tenant_id=tenant_id).appended
    if leg == "price":
        bars = timed("price")(ingest_bars_for_security)(
            conn,
            sec,
            tenant_id=tenant_id,
            allow_live=client.allow_live,
            force_refresh=True,
            source=source,
        )
        # a first history's split scale is judged once, so no later pass repeats it; a refused close is
        # reported again by the nightly while Yahoo serves it
        for s in IT.price_skips(bars, sec):
            print(s.line())
        return bars.appended + bars.reversioned
    if leg == "fund_shares":
        shares = timed("fund_shares")(ingest_fund_shares_for_security)(
            conn, sec, tenant_id=tenant_id, allow_live=client.allow_live, force_refresh=True
        )
        return shares.appended + shares.reversioned
    if leg == "fundamentals":
        out = timed("fundamentals")(ingest_fundamentals_for_securities)(
            conn, [sec], client=client, tenant_id=tenant_id
        )
        res = out[0] if out else None
        if res is not None and res.error and not res.known_absent:
            raise RuntimeError(res.error)
        return res.appended if res is not None else 0
    raise ValueError(f"unknown onboarding leg {leg!r}")


def _is_waiting(row: OnboardingRow) -> bool:
    return row.status in (STATUS_QUEUED, STATUS_IN_PROGRESS)


def onboard_one(
    conn: psycopg.Connection,
    row: OnboardingRow,
    *,
    client: EdgarClient,
    source: PriceSource,
    should_stop: Callable[[], str | None],
    max_attempts: int,
    clock: Callable[[], float] = monotonic,
    takes: Callable[[OnboardingRow], bool] = _is_waiting,
    start: Callable[[psycopg.Connection, OnboardingRow], None] = mark_started,
) -> NameOutcome:
    """Onboard one name: under its company lock (tried once; a held company is skipped), re-read its
    row, run the legs not yet checkpointed, committing each leg and then its checkpoint, and check
    ``should_stop`` before every leg (a stop leaves the name as ``start`` marked it); then ``finish``.
    ``takes`` judges the re-read row: a row it refuses is ``skipped``, untouched.
    """
    t0 = clock()
    _end_transaction(conn)  # never take or wait for a lock "idle in transaction"
    try:
        lock = acquire_company_lock(conn, row.security_id, wait_s=0)
    except CompanyLockBusy as busy:  # quiet: the outcome says busy; its row stays queued
        return NameOutcome(
            row.security_id, row.ticker, "busy", stop_reason=str(busy), seconds=clock() - t0
        )
    with lock:  # released after every leg's commit — the commits happen under the lock
        fresh = rows(conn, tenant_id=row.tenant_id, security_ids=[row.security_id])
        conn.rollback()
        if not fresh or not takes(fresh[0]):
            now_status = fresh[0].status if fresh else "gone"
            return NameOutcome(
                row.security_id,
                row.ticker,
                "skipped",
                stop_reason=f"its row is now {now_status}",
                seconds=clock() - t0,
            )
        row = fresh[0]
        sec = master.get(conn, row.security_id, tenant_id=row.tenant_id)
        conn.rollback()
        if sec is None:
            start(conn, row)  # counts the try, so a caller's bound holds here too
            status = finish(
                conn,
                row,
                history_failed={"master": "not in the tenant master"},
                tail_failed={},
                max_attempts=max_attempts,
            )
            return NameOutcome(
                row.security_id,
                row.ticker,
                "failed" if status == STATUS_FAILED else "missing",
                legs_failed={"master": "not in the tenant master"},
                seconds=clock() - t0,
            )
        out = NameOutcome(sec.id, sec.ticker, "done")
        start(conn, row)
        done = set(row.legs_done)
        failed: dict[str, str] = {}
        for leg in LEGS:
            if leg in done:
                continue  # quiet: this leg's history is already loaded
            reason = should_stop()
            if reason is not None:
                out.outcome, out.stop_reason = "yielded", reason
                break
            try:
                out.appended[leg] = _run_leg(
                    conn, leg, sec, tenant_id=row.tenant_id, client=client, source=source
                )
                conn.commit()
            # fail-visible: capture, roll back this leg, keep going (the next leg still runs)
            except Exception as e:  # noqa: BLE001
                conn.rollback()
                failed[leg] = _clip(str(e) or type(e).__name__, 400) or type(e).__name__
                out.legs_run.append(leg)
                continue
            except BaseException:
                conn.rollback()  # the half-done leg, before the lock's release stamps and unlocks
                raise
            out.legs_run.append(leg)
            mark_leg_done(conn, row, leg)
        out.legs_failed = failed
        if out.outcome != "yielded":
            status = finish(
                conn,
                row,
                history_failed={k: v for k, v in failed.items() if k in HISTORY_LEGS},
                tail_failed={k: v for k, v in failed.items() if k in TAIL_LEGS},
                max_attempts=max_attempts,
            )
            out.outcome = {STATUS_DONE: "done", STATUS_FAILED: "failed"}.get(status, "requeued")
    out.seconds = clock() - t0
    return out


# --- the batch ----------------------------------------------------------------------------------------------


@dataclass
class BatchOutcome:
    """One run of the job. ``refused`` = it did not start (``stopped`` says why: ``window`` / ``pass_running``
    / ``pass_unknown`` / ``already_running`` / ``nothing_queued`` / ``daily_cap``); otherwise ``stopped`` is why
    the batch ended (``done`` = the work list ran out, ``window``, ``pass_running``, ``pass_unknown``,
    ``budget_names``, ``budget_time``, ``daily_cap``)."""

    started_at: datetime
    run_kind: str
    refused: bool = False
    stopped: str = "done"
    detail: str | None = None
    names: list[NameOutcome] = field(default_factory=list)
    queued_at_start: int = 0
    finished_at: datetime | None = None
    log_path: Path | None = None
    timings: dict | None = None
    # the split-history fill this run made for joining companies (``pipeline/split_history.py``), or None
    split_history: dict | None = None
    split_history_line: str | None = None
    # the new-company extraction step that ran AFTER the batch (V2 W3e, ``_extraction_step``), or None (it did not
    # get that far: a refusal before the queue). Its own record, never part of the batch's artifact or counts.
    platform_extraction: dict | None = None
    platform_extraction_line: str | None = None

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for n in self.names:
            out[n.outcome] = out.get(n.outcome, 0) + 1
        return out

    def payload(self, status: str) -> dict:
        return {
            "pass_kind": PASS_KIND,
            "run_kind": self.run_kind,
            "status": status,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "duration_s": (
                round((self.finished_at - self.started_at).total_seconds(), 3)
                if self.finished_at
                else None
            ),
            "stopped": self.stopped,
            "detail": self.detail,
            "queued_at_start": self.queued_at_start,
            "counts": self.counts(),
            "names": [n.to_json() for n in self.names],
            "timings": self.timings,
            "split_history": self.split_history,
        }


def _edgar_client() -> EdgarClient:
    """The job's one EDGAR client, on the recurring dial: a scheduled job never serves a stale
    index, and its requests take the recurring lane of the global SEC budget.
    """
    return EdgarClient(allow_live=True, cache_ttl_s=RECURRING_CACHE_TTL_S)


# ``run_batch(split_source=...)`` left at this: the configured Massive.com split reference (``None`` with no key)
_DEFAULT_SPLIT_SOURCE: Any = object()


def _split_history_step(
    conn: psycopg.Connection,
    outcome: BatchOutcome,
    *,
    client: EdgarClient,
    source: Any,
    should_stop: Callable[[], str | None],
) -> None:
    """THE SPLIT-HISTORY FILL for joining companies (``pipeline/split_history.fill``), FAIL-OPEN: its outcome
    rides the batch (``outcome.split_history`` + one printed line); a fault is captured there, rolled back and
    logged — it never costs the batch its names."""
    from ingest.polygon_splits import default_split_source
    from pipeline import (
        split_history,  # lazy: the split modules are not on the job's import path otherwise
    )
    from pipeline.detect_splits import _memo_dir

    try:
        polygon = default_split_source() if source is _DEFAULT_SPLIT_SOURCE else source
        res = split_history.fill(
            conn,
            edgar=client,
            polygon=polygon,
            apply=True,
            allow_live=True,  # the reference pull (the day's cache first); the EDGAR client has its own dial
            should_stop=should_stop,
            memo_dir=_memo_dir(client),
        )
        outcome.split_history = res.to_json()
        outcome.split_history_line = res.summary()
    except Exception as e:  # noqa: BLE001  # quiet: outcome.split_history has the error
        if not conn.closed:
            conn.rollback()  # a company's half-done transaction; the companies already committed stay
        msg = _clip(f"{type(e).__name__}: {e}", 400)
        outcome.split_history = {"status": "error", "detail": msg}
        outcome.split_history_line = f"split history: FAILED — {msg} (the batch continues)"
        _log.exception("onboarding: the split-history fill failed (fail-open)")


# the step's line names what it is beside the batch's own line (the Admin line's head is "Shared facts")
_STEP_HEAD = "Shared facts, new companies"


def _extraction_step(
    conn: psycopg.Connection,
    outcome: BatchOutcome,
    *,
    client: EdgarClient,
    connect_fn: Callable[[], psycopg.Connection],
    should_stop: Callable[[], str | None],
    budget_left: Callable[[], float | None],
    now: Callable[[], datetime],
    clock: Callable[[], float],
) -> None:
    """Extract the platform values of never-extracted companies on a live card, after the batch has
    released every company lock (``docs/PLATFORM_EXTRACTION.md``, "The onboarding job's step").

    Stops on ``should_stop``, gets what is left of the batch's budget, and takes only ``never``
    items. Fail-open: its outcome rides ``outcome.platform_extraction``; it never changes the
    batch's names, counts, stop reason or the queue.
    """
    try:
        from pipeline import extraction_run_log
        from platform_values import extraction as px

        stop = should_stop()
        if stop is not None:
            outcome.platform_extraction = {"status": "skipped", "detail": stop}
            outcome.platform_extraction_line = f"{_STEP_HEAD}: not run ({stop})"
            return
        left = budget_left()
        if left is not None and left <= 0:
            outcome.platform_extraction = {"status": "skipped", "detail": "no time left"}
            outcome.platform_extraction_line = (
                f"{_STEP_HEAD}: not run (the batch's time budget is spent)"
            )
            return
        wl = px.work_list(conn, now=now())  # include_never=None: the B4 rule
        conn.rollback()
        never = [i for i in wl.items if i.reason == "never"]
        others = len(wl.items) - len(never)  # a new filing or a retry: the nightly's

        def step_connect() -> psycopg.Connection:
            c = connect_fn()
            name_session(c, "alphadeck-writer:onboard-extract")
            set_statement_timeout(c, get_settings().cron_statement_timeout_s)
            return c

        unread: list[str] = []

        def yields() -> bool:
            why = should_stop()
            if why is not None and why.endswith(UNKNOWN_HOLDER):
                unread.append(UNKNOWN_HOLDER)
            return why is not None

        run = px.run_extraction(
            step_connect,
            never,
            client=client,
            run_kind="onboarding",
            should_stop=yields,
            budget_s=left,
            clock=clock,
        )
        payload = run.to_json()
        payload["withheld_never"] = wl.withheld_never
        payload["left_for_nightly"] = others
        payload["admin_line"] = " · stopped: ".join(
            [_extraction_line(run, wl.withheld_never), *unread]
        )
        outcome.platform_extraction = payload
        outcome.platform_extraction_line = payload["admin_line"]
        if run.attempted or run.status == "error":
            extraction_run_log.write_extraction_run(payload)
    except Exception as e:  # noqa: BLE001  # quiet: the extraction block has the error
        if not conn.closed:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001  # quiet: the step's own error is recorded just below
                pass
        msg = _clip(f"{type(e).__name__}: {e}", 400)
        outcome.platform_extraction = {"status": "error", "detail": msg}
        outcome.platform_extraction_line = f"{_STEP_HEAD}: FAILED ({msg}); the batch is unaffected"
        _log.exception("onboarding: the new-company extraction step failed (fail-open)")


def _extraction_line(run: Any, withheld_never: int) -> str:
    """The step's one line: the run's Admin line under the step's own head, or a quiet idle line,
    plus the never-extracted companies held back until a backfill extracts a company."""
    held = (
        f" · {withheld_never} held back until a backfill extracts a company (decision B4)"
        if withheld_never
        else ""
    )
    if run.status == "ran" and run.due_total == 0:
        return f"{_STEP_HEAD}: none to extract{held}"
    line = run.admin_line()
    if line.startswith("Shared facts"):
        line = _STEP_HEAD + line[len("Shared facts") :]
    return line + held


def run_split_history_now(conn: psycopg.Connection, *, allow_live: bool = True) -> Any:
    """``python -m pipeline.split_history --apply``: ONE fill now, under the onboarding job's own lock (a batch
    never runs beside it) and the job's rules — refused inside the nightly window or while a pass holds the
    call-of-record lock. Returns the ``split_history.FillOutcome`` (status ``refused`` with the reason when it
    did not run)."""
    from ingest.polygon_splits import default_split_source
    from pipeline import split_history
    from pipeline.detect_splits import _memo_dir

    s = get_settings()
    run_at = parse_run_at(s.cron_run_at)

    def window_now() -> tuple[datetime, datetime] | None:
        return window_bounds(
            market_now(),
            run_at=run_at,
            before_min=s.onboard_window_before_min,
            after_min=s.onboard_window_after_min,
        )

    def refused(why: str) -> Any:
        out = split_history.FillOutcome(status="refused", detail=why)
        return out

    w = window_now()
    if w is not None:
        return refused(f"inside the nightly window ({_window_label(*w)})")
    if not try_job_lock(conn):
        return refused("an onboarding batch is running (it fills split history itself)")
    try:
        holder = pass_holder(conn, job=JOB)
        if holder is not None:
            return refused(held_words(holder))
        client = EdgarClient(allow_live=allow_live, cache_ttl_s=RECURRING_CACHE_TTL_S)

        def should_stop() -> str | None:
            ww = window_now()
            if ww is not None:
                return f"window: entered the nightly window ({_window_label(*ww)})"
            h = pass_holder(conn, job=JOB)
            if h is None:
                return None
            return f"pass_unknown: {h}" if h == UNKNOWN_HOLDER else f"pass_running: {h}"

        return split_history.fill(
            conn,
            edgar=client,
            polygon=default_split_source(),
            apply=True,
            allow_live=allow_live,
            should_stop=should_stop,
            memo_dir=_memo_dir(client),
        )
    finally:
        release_job_lock(conn)


def _artifact(outcome: BatchOutcome, status: str, runs_dir: Path) -> Path | None:
    """Write (or finalize) this run's artifact. ``None`` = it could not be written (``run_files.save``); the queue
    table is the durable state."""
    return run_files.save(
        runs_dir,
        lambda: f"{outcome.started_at.strftime('%Y%m%dT%H%M%SZ')}.json",
        lambda: outcome.payload(status),
        job=JOB,
    )


@dataclass(frozen=True)
class _Scope:
    """A per-name timing scope (``pass_timings.per_thesis`` reads ``id`` / ``name``)."""

    id: UUID
    name: str
    row: OnboardingRow


def run_batch(
    *,
    run_kind: str = "manual",
    max_names: int | None = None,
    budget_s: float | None = None,
    daily_max: int | None = None,
    now: Callable[[], datetime] = market_now,
    clock: Callable[[], float] = monotonic,
    connect_fn: Callable[[], psycopg.Connection] = connect,
    edgar_client: EdgarClient | None = None,
    price_source: PriceSource | None = None,
    runs_dir: Path | None = None,
    split_source: Any = _DEFAULT_SPLIT_SOURCE,
) -> BatchOutcome:
    """One run of the staged cold-ingest job. Never raises for a name; a crash escaping the batch
    marks its artifact ``crashed`` and re-raises. ``now`` is the aware market clock.

    Before the queue it fills the split history of companies on a live basket without one
    (``split_source``, ``None`` = off); after the queue, ``_extraction_step``. A refusal skips both.
    """
    s = get_settings()
    t_start = clock()
    max_names = s.onboard_batch_max_names if max_names is None else max_names
    budget_s = s.onboard_batch_budget_s if budget_s is None else budget_s
    daily_max = s.onboard_daily_max_names if daily_max is None else daily_max
    run_at = parse_run_at(s.cron_run_at)
    outcome = BatchOutcome(started_at=_now_utc(), run_kind=run_kind)
    runs_dir = runs_dir or _DEFAULT_RUNS_DIR

    def window_now() -> tuple[datetime, datetime] | None:
        return window_bounds(
            now(),
            run_at=run_at,
            before_min=s.onboard_window_before_min,
            after_min=s.onboard_window_after_min,
        )

    def refuse(stopped: str, detail: str) -> BatchOutcome:
        outcome.refused, outcome.stopped, outcome.detail = True, stopped, detail
        outcome.finished_at = _now_utc()
        return outcome

    w = window_now()
    if w is not None:  # the cheapest check, before any connection
        return refuse(
            "window",
            f"inside the nightly window ({_window_label(*w)}) — onboarding yields to the 22:30 pass",
        )
    conn = connect_fn()
    try:
        name_session(conn, "alphadeck-writer:onboard")  # how a waiting writer names this one (W1)
        set_statement_timeout(conn, s.cron_statement_timeout_s)
        if not try_job_lock(conn):
            return refuse("already_running", "another onboarding batch is running")
        try:
            held = _pass_stop(conn)
            if held is not None:
                return refuse(*held)
            client = edgar_client or _edgar_client()

            def fill_should_stop() -> str | None:
                w = window_now()
                if w is not None:
                    return f"window: entered the nightly window ({_window_label(*w)})"
                held = _pass_stop(conn)
                return None if held is None else ": ".join(held)

            _split_history_step(
                conn, outcome, client=client, source=split_source, should_stop=fill_should_stop
            )
            result = _queue_batch(
                conn,
                outcome,
                now=now,
                window_now=window_now,
                clock=clock,
                client=client,
                price_source=price_source,
                runs_dir=runs_dir,
                max_names=max_names,
                budget_s=budget_s,
                daily_max=daily_max,
                max_attempts=s.onboard_max_attempts,
            )

            def budget_left() -> float | None:
                return None if budget_s <= 0 else budget_s - (clock() - t_start)

            # AFTER the batch: its names are finished and every company lock released (V2 W3e)
            _extraction_step(
                conn,
                result,
                client=client,
                connect_fn=connect_fn,
                should_stop=fill_should_stop,
                budget_left=budget_left,
                now=now,
                clock=clock,
            )
            return result
        finally:
            release_job_lock(conn)
    finally:
        conn.close()


def _queue_batch(
    conn: psycopg.Connection,
    outcome: BatchOutcome,
    *,
    now: Callable[[], datetime],
    window_now: Callable[[], tuple[datetime, datetime] | None],
    clock: Callable[[], float],
    client: EdgarClient,
    price_source: PriceSource | None,
    runs_dir: Path,
    max_names: int,
    budget_s: float,
    daily_max: int,
    max_attempts: int,
) -> BatchOutcome:
    """The queue's batch: read the work list, honor the daily cap, run the names (``_run_work``)."""

    def refuse(stopped: str, detail: str) -> BatchOutcome:
        outcome.refused, outcome.stopped, outcome.detail = True, stopped, detail
        outcome.finished_at = _now_utc()
        return outcome

    work = work_list(conn)
    conn.rollback()
    outcome.queued_at_start = len(work)
    if not work:
        return refuse("nothing_queued", "no name is waiting to be onboarded")
    midnight = datetime.combine(now().date(), time(0, 0), tzinfo=now().tzinfo)
    done_today = attempted_since(conn, midnight) if daily_max > 0 else 0
    conn.rollback()
    if daily_max > 0 and done_today >= daily_max:
        return refuse(
            "daily_cap",
            f"{done_today} name(s) already attempted today (cap {daily_max}/day)",
        )
    return _run_work(
        conn,
        work,
        outcome,
        max_names=max_names,
        budget_s=budget_s,
        room_today=(daily_max - done_today) if daily_max > 0 else None,
        window_now=window_now,
        clock=clock,
        client=client,
        source=price_source or YahooPriceSource(),
        runs_dir=runs_dir,
        max_attempts=max_attempts,
    )


def _run_work(
    conn: psycopg.Connection,
    work: list[OnboardingRow],
    outcome: BatchOutcome,
    *,
    max_names: int,
    budget_s: float,
    room_today: int | None,
    window_now: Callable[[], tuple[datetime, datetime] | None],
    clock: Callable[[], float],
    client: EdgarClient,
    source: PriceSource,
    runs_dir: Path,
    max_attempts: int,
) -> BatchOutcome:
    t0 = clock()
    timer = pass_timings.start()
    token = pass_timings.activate(timer)
    _artifact(outcome, _STATUS_RUNNING, runs_dir)

    def should_stop() -> str | None:
        w = window_now()
        if w is not None:
            return f"window: entered the nightly window ({_window_label(*w)})"
        if budget_s > 0 and clock() - t0 >= budget_s:
            return f"budget_time: the run's {budget_s:.0f}s budget is spent"
        held = _pass_stop(conn)
        return None if held is None else ": ".join(held)

    def checks(attempted: int) -> tuple[str, str] | None:
        if max_names > 0 and attempted >= max_names:
            return "budget_names", f"{max_names} name(s) this run"
        if room_today is not None and attempted >= room_today:
            return "daily_cap", "the daily cap is reached"
        reason = should_stop()
        if reason is not None:
            return reason.split(":", 1)[0], reason
        return None

    scopes = pass_timings.per_thesis(
        _Scope(r.security_id, r.ticker or str(r.security_id), r) for r in work
    )
    try:
        attempted = 0
        for row in work:
            stop = checks(attempted)
            if stop is not None:  # checked BEFORE the name's timing scope opens (no empty scope)
                outcome.stopped, outcome.detail = stop
                break
            scope = next(scopes)
            assert scope.row is row
            one = onboard_one(
                conn,
                scope.row,
                client=client,
                source=source,
                should_stop=should_stop,
                max_attempts=max_attempts,
                clock=clock,
            )
            outcome.names.append(one)
            if one.outcome not in ("busy", "skipped"):
                attempted += 1
            if one.outcome == "yielded" and one.stop_reason:
                outcome.stopped = one.stop_reason.split(":", 1)[0]
                outcome.detail = one.stop_reason
                break
        scopes.close()  # close the last name's timing scope before the snapshot
        outcome.finished_at = _now_utc()
        outcome.timings = pass_timings.snapshot(timer)
        outcome.log_path = _artifact(outcome, _STATUS_FINISHED, runs_dir)
        return outcome
    except BaseException:
        scopes.close()
        outcome.finished_at = _now_utc()
        outcome.timings = pass_timings.snapshot(timer)
        _artifact(outcome, _STATUS_CRASHED, runs_dir)
        raise
    finally:
        pass_timings.deactivate(token)


# --- the readout (Admin, the Workbench note, the CLI) --------------------------------------------------------


def list_runs(
    *, runs_dir: Path | None = None, limit: int = 5, unread: list[UnreadFile] | None = None
) -> list[dict]:
    """The newest ``limit`` run artifacts, newest first. ``unread`` collects the files among them that could not
    be read. Read-only."""
    return list(islice(run_files.newest_first(runs_dir or _DEFAULT_RUNS_DIR, unread), limit))


@dataclass
class Readout:
    """The queue as the operator reads it: ``counts`` per status (``parked`` = pending rows no live basket holds), the
    PENDING rows (failed first), the latest done ones, the latest run, the window, and whether the queue STALLED.
    ``newer_unreadable``: run files newer than ``last_run`` that could not be read; ``unsaved_at``: when a newer run
    could not write its own.
    """

    counts: dict[str, int]
    pending: list[OnboardingRow]
    recent_done: list[OnboardingRow]
    last_run: dict | None
    window: str
    stalled: str | None
    paused: str | None = None  # quiet: the daily cap is reached, loading resumes after midnight
    newer_unreadable: int = 0
    unsaved_at: datetime | None = None


def readout(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID | None = None,
    security_ids: Collection[UUID] | None = None,
    thesis_id: UUID | None = None,
    runs_dir: Path | None = None,
    now: datetime | None = None,
    done_limit: int = 20,
) -> Readout:
    """The queue readout. ``security_ids`` scopes it to those names; ``thesis_id`` keeps only the
    rows still pending or enqueued by that thesis. A ``tenant_id`` scopes it to the DATA tenant's
    shared queue; ``None`` = every row. Read-only.
    """
    s = get_settings()
    queue_tenant = DATA_TENANT_ID if tenant_id is not None else None
    all_rows = rows(conn, tenant_id=queue_tenant, security_ids=security_ids)
    if thesis_id is not None:
        all_rows = [r for r in all_rows if r.status in PENDING_STATUSES or r.thesis_id == thesis_id]
    counts = {k: 0 for k in (*PENDING_STATUSES, STATUS_DONE, "parked")}
    for r in all_rows:
        counts[r.status] = counts.get(r.status, 0) + 1
        if is_parked(r):
            counts["parked"] += 1
    order = {STATUS_FAILED: 0, STATUS_IN_PROGRESS: 1, STATUS_QUEUED: 2}
    pending = sorted(
        (r for r in all_rows if r.status in PENDING_STATUSES),
        key=lambda r: (order[r.status], r.enqueued_at, str(r.security_id)),
    )
    recent_done = sorted(
        (r for r in all_rows if r.status == STATUS_DONE),
        key=lambda r: r.finished_at or r.enqueued_at,
        reverse=True,
    )[:done_limit]
    unread: list[UnreadFile] = []
    runs = list_runs(runs_dir=runs_dir, limit=10, unread=unread)
    last_run = runs[0] if runs else None
    run_at = parse_run_at(s.cron_run_at)
    tz = market_tz()
    now = now or _now_utc()
    anchor = datetime.combine(now.astimezone(tz).date(), run_at, tzinfo=tz)
    start = anchor - timedelta(minutes=max(0, s.onboard_window_before_min))
    end = anchor + timedelta(minutes=max(0, s.onboard_window_after_min))
    window = _window_label(start, end) if start != end else "off"
    stalled = None
    paused = None
    waiting = [
        r for r in pending if r.status in (STATUS_QUEUED, STATUS_IN_PROGRESS) and not is_parked(r)
    ]
    if waiting and s.onboard_daily_max_names > 0:
        midnight = datetime.combine(now.astimezone(tz).date(), time(0, 0), tzinfo=tz)
        today = attempted_since(conn, midnight)
        if today >= s.onboard_daily_max_names:
            # the job is ALIVE and idle on purpose (its refusals write no artifact): quiet, never "stalled"
            paused = (
                f"today's cap of {s.onboard_daily_max_names} names is reached — loading resumes after "
                f"midnight ({tz.key})"
            )
    if waiting and paused is None and s.onboard_stalled_after_h > 0:
        limit = timedelta(hours=s.onboard_stalled_after_h)
        oldest = min(r.enqueued_at for r in waiting)
        finished = [
            datetime.fromisoformat(d["finished_at"])
            for d in runs
            if d.get("status") == _STATUS_FINISHED and d.get("finished_at")
        ]
        last_finished = max(finished) if finished else None
        if now - oldest > limit and (last_finished is None or now - last_finished > limit):
            since = (
                f"since {last_finished.astimezone(tz):%Y-%m-%d %H:%M %Z}"
                if last_finished
                else "ever"
            )
            stalled = (
                f"{len(waiting)} name(s) waiting and no onboarding run has finished {since} — check the "
                "cron sidecar's onboard loop (`docker logs alphadeck-cron-1 | grep onboard-cron`)"
            )
            if unread:
                stalled += (
                    f"; {len(unread)} run file(s) could not be read, so one may have finished"
                )
    return Readout(
        counts,
        pending,
        recent_done,
        last_run,
        window,
        stalled,
        paused,
        newer_unreadable=sum(1 for f in unread if f.newer == 0),
        unsaved_at=run_files.unsaved_at(conn, JOB, shown=last_run),
    )


def describe_counts(counts: Mapping[str, int]) -> str:
    parts = [
        f"{counts.get(k, 0)} {k.replace('_', ' ')}" for k in (STATUS_QUEUED, STATUS_IN_PROGRESS)
    ]
    parts += [f"{counts.get(STATUS_DONE, 0)} done", f"{counts.get(STATUS_FAILED, 0)} failed"]
    if counts.get("parked"):
        parts.append(f"{counts['parked']} parked (in no live basket)")
    return " · ".join(parts)


# --- the CLI ------------------------------------------------------------------------------------------------


def _print_outcome(o: BatchOutcome) -> None:
    if o.split_history_line and (o.split_history or {}).get("status") != "idle":
        print(o.split_history_line)
    _print_batch(o)
    if o.platform_extraction_line:
        print(o.platform_extraction_line)  # the new-company extraction step (V2 W3e): one line


def _print_batch(o: BatchOutcome) -> None:
    if o.refused:
        print(f"onboarding: not started — {o.detail}")
        return
    c = o.counts()
    parts = ", ".join(f"{n} {k}" for k, n in sorted(c.items())) or "nothing"
    dur = (o.finished_at - o.started_at).total_seconds() if o.finished_at else 0.0
    print(
        f"onboarding: {len(o.names)} name(s) in {dur:.0f}s ({parts}) of {o.queued_at_start} waiting; "
        f"stopped: {o.detail or o.stopped}"
    )
    for n in o.names:
        if n.outcome in ("failed", "requeued", "missing"):
            errs = "; ".join(f"{k}: {v}" for k, v in n.legs_failed.items())
            print(f"  {n.ticker or n.security_id}: {n.outcome.upper()} — {errs}")
        elif n.legs_failed:
            errs = "; ".join(f"{k}: {v}" for k, v in n.legs_failed.items())
            print(f"  {n.ticker or n.security_id}: {n.outcome} (tail leg failed: {errs})")


def _print_status(conn: psycopg.Connection) -> None:
    from pipeline.onboard_retry import retry_note  # lazy: it imports this module

    r = readout(conn)
    print(f"onboarding queue: {describe_counts(r.counts)} · nightly window {r.window}")
    if r.stalled:
        print(f"STALLED — {r.stalled}")
    if r.newer_unreadable:
        print(f"{r.newer_unreadable} run file(s) newer than the last run read could not be read")
    for row in r.pending[:50]:
        legs = ",".join(row.legs_done) or "-"
        err = f" — {row.last_error}" if row.last_error else ""
        note = retry_note(row)
        err += f" ({note})" if note else ""
        park = " (parked: in no live basket)" if not row.in_live_basket else ""
        print(
            f"  {row.ticker or row.security_id}: {row.status} · legs {legs} · attempts {row.attempts}{park}{err}"
        )
    if len(r.pending) > 50:
        print(f"  … and {len(r.pending) - 50} more")
    print(_extraction_status_line())


def _extraction_status_line() -> str:
    """``--status``'s one line for the new-company extraction step: the newest onboarding extraction run's line
    (``data/extraction_runs/``, read-only), and whether a newer one could not be read."""
    from pipeline.extraction_run_log import latest_extraction_run

    unread: list[UnreadFile] = []
    doc = latest_extraction_run(run_kind="onboarding", unread=unread)
    gap = f" · {len(unread)} newer run file(s) could not be read" if unread else ""
    if not doc:
        return f"{_STEP_HEAD}: no {'readable ' if unread else ''}extraction run yet{gap}"
    line = doc.get("admin_line") or _STEP_HEAD + ": (no line)"
    return f"{line} · ran {doc.get('started_at')}{gap}"


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="X1 — the staged cold-ingest job: load queued names' history outside the nightly window."
    )
    p.add_argument("--run-kind", choices=("cron", "manual"), default="manual")
    p.add_argument(
        "--max-names", type=int, default=None, help="names this run (default: the setting)"
    )
    p.add_argument(
        "--budget-s", type=float, default=None, help="wall-time budget (default: the setting)"
    )
    p.add_argument("--status", action="store_true", help="print the queue and exit (read-only)")
    p.add_argument(
        "--enqueue-thesis", default=None, help="queue a thesis's COLD members (by thesis id)"
    )
    p.add_argument("--retry-failed", action="store_true", help="re-queue every failed name")
    args = p.parse_args(argv)

    if args.status or args.enqueue_thesis or args.retry_failed:
        conn = connect()
        try:
            if args.enqueue_thesis:
                from repositories import thesis_repo

                thesis = thesis_repo.get(conn, UUID(args.enqueue_thesis), workspace=WORKSPACE_ANY)
                if thesis is None:
                    p.error(f"thesis {args.enqueue_thesis} not found")
                ids = {m.security_id for m in thesis.basket if m.security_id}
                cold = enqueue_cold(  # the queue is DATA (domain.scopes)
                    conn, ids, tenant_id=DATA_TENANT_ID, source="cli", thesis_id=thesis.id
                )
                conn.commit()
                print(f"onboarding: {len(cold)} of {len(ids)} member(s) are cold and queued")
            if args.retry_failed:
                n = 0
                for row in rows(conn):
                    if row.status == STATUS_FAILED and retry(
                        conn, row.security_id, tenant_id=row.tenant_id
                    ):
                        n += 1
                conn.commit()
                print(f"onboarding: {n} failed name(s) re-queued")
            if args.status:
                _print_status(conn)
        finally:
            conn.close()
        return
    outcome = run_batch(run_kind=args.run_kind, max_names=args.max_names, budget_s=args.budget_s)
    _print_outcome(outcome)
    timings = pass_timings.summary_line(outcome.timings)
    if timings:
        print(timings)


if __name__ == "__main__":
    main()
