"""The nightly's bounded retry of a company's first data load that failed or never finished.

Runs late in the cron's live pass, after the calls. It covers companies a live card
holds: a ``failed`` row, or one still waiting ``STUCK_AFTER_H`` after it was queued. Each night's try
is counted before it starts, so a killed run counts too; after ``MAX_NIGHTS`` the row is ``failed``
until a steward's Retry. Never raises: a fault is a ``status: error`` block.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from functools import partial
from typing import Any

import psycopg

from db.session import name_session
from domain.settings import get_settings
from ingest.edgar.client import RECURRING_CACHE_TTL_S, EdgarClient
from ingest.prices.source import PriceSource, YahooPriceSource
from pipeline import onboarding as ob

BLOCK_KEY = "onboarding_retry"
LEG = "onboarding_retry"

# Nights one name is tried. The staged job's own attempts can all fall inside one short SEC outage; three more
# nights outlast it, and a load that fails on all of them needs a person.
MAX_NIGHTS = 3
# Names tried in one night. A failed row keeps its checkpoint, so most need one leg; the budget caps the rest.
MAX_NAMES_PER_NIGHT = 5
# The step's wall time: about two whole first loads.
BUDGET_S = 900.0
# No name starts with less than this left, so a night is not counted against a name that had no chance.
MIN_START_S = 300.0
# A name still waiting this long after it was queued counts as stuck: the staged job had a whole day at it.
STUCK_AFTER_H = 24.0

STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUS_NO_LIVE = "skipped: no-live"
STATUS_NOT_CRON = "skipped: not the nightly"
STOP_NO_TIME = "the pass's time bound is near"
STOP_BUDGET = "the step's time budget is spent"
STOP_BUSY = "an onboarding batch is running"


class TimeUp(BaseException):
    """The step's time ran out inside a leg. A ``BaseException`` because the legs absorb an ``Exception`` on
    one filing and would go on to finish a load with filings missing."""


class _BoundedClient(EdgarClient):
    """The recurring client (the recurring lane of the shared SEC budget) that starts no request past the
    step's deadline. Documents already fetched stay cached, so the next night goes further."""

    def __init__(self, time_left: Callable[[], float]) -> None:
        super().__init__(allow_live=True, cache_ttl_s=RECURRING_CACHE_TTL_S)
        self._time_left = time_left

    def _acquire(self) -> None:
        if self._time_left() <= 0:
            raise TimeUp
        super()._acquire()


def is_due(row: ob.OnboardingRow, *, asof: date, now: datetime) -> bool:
    """Should the night of ``asof`` try ``row``? PURE. A parked name (no live card holds it) never is."""
    if not row.in_live_basket or row.nightly_retries >= MAX_NIGHTS:
        return False
    if row.last_retry_asof is not None and row.last_retry_asof >= asof:
        return False
    if row.status == ob.STATUS_FAILED:
        return True
    waiting = row.status in (ob.STATUS_QUEUED, ob.STATUS_IN_PROGRESS)
    return waiting and now - row.enqueued_at > timedelta(hours=STUCK_AFTER_H)


def due(conn: psycopg.Connection, *, asof: date, now: datetime) -> list[ob.OnboardingRow]:
    """The names to try, least-tried first, then the oldest. Read-only."""
    found = [r for r in ob.rows(conn) if is_due(r, asof=asof, now=now)]
    return sorted(found, key=lambda r: (r.nightly_retries, r.enqueued_at, str(r.security_id)))


def retry_note(row: ob.OnboardingRow) -> str | None:
    """What the nightly will do about a failed or already retried row, in the words Admin and the CLI
    show; ``None`` for any other row. PURE."""
    if row.status == ob.STATUS_DONE or (row.status != ob.STATUS_FAILED and not row.nightly_retries):
        return None
    if row.nightly_retries >= MAX_NIGHTS:
        return f"the nightly tried it on {MAX_NIGHTS} nights and has stopped; Retry starts it again"
    if not row.in_live_basket:
        return "not tried again: no live basket holds it"
    return f"the nightly tries it again ({row.nightly_retries} of {MAX_NIGHTS} nights used)"


def _claim(conn: psycopg.Connection, row: ob.OnboardingRow, *, asof: date) -> None:
    """Count tonight's try before any work. The last night's try is ``failed`` from the start, so a
    killed run cannot leave the row to be tried without end. Commits."""
    n = row.nightly_retries + 1
    conn.execute(
        """UPDATE security_onboarding
              SET nightly_retries = %s, last_retry_asof = %s, last_attempt_at = now(), updated_at = now(),
                  status = CASE WHEN %s THEN 'failed' ELSE status END,
                  last_error = %s
            WHERE tenant_id = %s AND security_id = %s""",
        (
            n,
            asof,
            n >= MAX_NIGHTS,
            f"nightly retry {n} of {MAX_NIGHTS} ({asof}) started and did not finish",
            row.tenant_id,
            row.security_id,
        ),
    )
    conn.commit()


def _note_out_of_time(conn: psycopg.Connection, row: ob.OnboardingRow, *, asof: date) -> None:
    """Say on the row that tonight's try ran out of time; its checkpoint is kept. Commits."""
    conn.execute(
        """UPDATE security_onboarding SET last_error = %s, updated_at = now()
            WHERE tenant_id = %s AND security_id = %s""",
        (
            f"nightly retry {row.nightly_retries + 1} of {MAX_NIGHTS} ({asof}) ran out of time; "
            "the legs already loaded are kept",
            row.tenant_id,
            row.security_id,
        ),
    )
    conn.commit()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _line(b: dict[str, Any]) -> str:
    if b["status"] == STATUS_ERROR:
        return f"onboarding retry: the step failed ({b.get('error')}); nothing else changes"
    if b["status"] != STATUS_OK:
        return f"onboarding retry: {b['status']}"
    if not b["due"]:
        return "onboarding retry: none due"
    line = (
        f"onboarding retry: {b['loaded']} loaded, {b['failed']} failed again, {b['unfinished']} not finished, "
        f"{b['left']} left for the next night (of {b['due']} due); {b['exhausted']} not tried any more"
    )
    return f"{line}; stopped: {b['stopped']}" if b["stopped"] else line


def run(
    *,
    live: bool,
    run_kind: str,
    asof: date,
    connect: Callable[[], psycopg.Connection],
    pass_started_at: datetime,
    client: EdgarClient | None = None,
    price_source: PriceSource | None = None,
    now: Callable[[], datetime] = _now,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Run the step and return its block: the counts, one entry per name tried, ``stopped`` and
    ``admin_line``. Only the cron's live pass tries anything."""
    block: dict[str, Any] = {
        "status": STATUS_OK,
        "max_nights": MAX_NIGHTS,
        "max_names": MAX_NAMES_PER_NIGHT,
        "due": 0,
        "loaded": 0,
        "failed": 0,
        "unfinished": 0,
        "exhausted": 0,
        "left": 0,
        "stopped": None,
        "errors": [],
        "names": [],
    }
    if not live or run_kind != "cron":
        block["status"] = STATUS_NOT_CRON if live else STATUS_NO_LIVE
        block["admin_line"] = _line(block)
        return block
    try:
        conn = connect()
        try:
            _run(
                conn,
                block,
                asof=asof,
                pass_started_at=pass_started_at,
                client=client,
                price_source=price_source,
                now=now,
                clock=clock,
            )
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001 # quiet: the error block is recorded as a failed leg
        block["status"] = STATUS_ERROR
        block["error"] = f"{type(e).__name__}: {e}"
    block["admin_line"] = _line(block)
    return block


def _run(
    conn: psycopg.Connection,
    block: dict[str, Any],
    *,
    asof: date,
    pass_started_at: datetime,
    client: EdgarClient | None,
    price_source: PriceSource | None,
    now: Callable[[], datetime],
    clock: Callable[[], float],
) -> None:
    from pipeline.vendor_share_evidence import RESERVE_S

    name_session(conn, "alphadeck-writer:onboard-retry")
    started = now()
    work = due(conn, asof=asof, now=started)
    conn.rollback()
    block["due"] = len(work)
    if not work:
        return
    pass_left = get_settings().cron_run_timeout_s - (started - pass_started_at).total_seconds()
    room = min(BUDGET_S, pass_left - RESERVE_S)
    t0 = clock()

    def time_left() -> float:
        return room - (clock() - t0)

    if not ob.try_job_lock(conn):
        block["stopped"], block["left"] = STOP_BUSY, len(work)
        return
    try:
        client = client or _BoundedClient(time_left)
        source = price_source or YahooPriceSource()
        for i, row in enumerate(work):
            if i >= MAX_NAMES_PER_NIGHT:
                block["left"] = len(work) - i
                break
            if time_left() < MIN_START_S:
                block["stopped"] = STOP_NO_TIME if room < BUDGET_S else STOP_BUDGET
                block["left"] = len(work) - i
                break
            _try_one(
                conn,
                row,
                block,
                asof=asof,
                now=started,
                client=client,
                source=source,
                time_left=time_left,
            )
    finally:
        ob.release_job_lock(conn)


def _try_one(
    conn: psycopg.Connection,
    row: ob.OnboardingRow,
    block: dict[str, Any],
    *,
    asof: date,
    now: datetime,
    client: EdgarClient,
    source: PriceSource,
    time_left: Callable[[], float],
) -> None:
    """Try one name and add its outcome to ``block``. A name another writer holds is not counted."""
    last_night = row.nightly_retries + 1 >= MAX_NIGHTS
    closes = last_night or row.status == ob.STATUS_FAILED
    try:
        one = ob.onboard_one(
            conn,
            row,
            client=client,
            source=source,
            should_stop=lambda: None if time_left() > 0 else STOP_BUDGET,
            # a failure closes the name again, unless the staged job still has attempts of its own
            max_attempts=1 if closes else get_settings().onboard_max_attempts,
            takes=partial(is_due, asof=asof, now=now),
            start=partial(_claim, asof=asof),
        )
        outcome, legs_failed = one.outcome, one.legs_failed
    except TimeUp:  # quiet: counted below as unfinished
        conn.rollback()
        outcome, legs_failed = "yielded", {}
    label = row.ticker or str(row.security_id)
    entry: dict[str, Any] = {"security_id": str(row.security_id), "ticker": row.ticker}
    if outcome in ("busy", "skipped"):
        block["left"] += 1
        block["names"].append({**entry, "outcome": outcome})
        return
    if outcome == "done":
        block["loaded"] += 1
    elif outcome == "yielded":
        _note_out_of_time(conn, row, asof=asof)
        block["unfinished"] += 1
        block["errors"].append(f"{label}: ran out of time")
    else:
        block["failed"] += 1
        why = "; ".join(f"{leg}: {err}" for leg, err in legs_failed.items())
        block["errors"].append(f"{label}: {why}")
    if last_night and outcome != "done":
        block["exhausted"] += 1
    block["names"].append({**entry, "outcome": outcome, "night": row.nightly_retries + 1})


__all__ = ["BLOCK_KEY", "LEG", "MAX_NIGHTS", "TimeUp", "due", "is_due", "retry_note", "run"]
