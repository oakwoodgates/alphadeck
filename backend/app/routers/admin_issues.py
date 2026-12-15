"""The steward's Issues tab (``GET /admin/issues``, docs/ADMIN.md "Issues"): what the platform noticed went wrong.

READ-ONLY: no button, no fix, no write (``test_admin_reads_write_NOTHING`` counts every table around it). Nothing
here is owed, so the tab carries no loud badge and adds nothing to the Overview's Owed card.

Two lists and the facts beside them:

- ``open``: what is true NOW, each derived on read and cleared by its own rule.
  (a) the cron sidecar's step status files (``pipeline/cron_steps.py``): a step whose last run failed
      (``open_failures``: a failed boot backup is superseded by a later good nightly one; a failed failure page is
      never open) and a step past its cadence (``stale``, the onboarding interval from ``Settings.onboard_every_s``).
      Only on a stack whose run history shows the cron (``admin.cron_present``, the backup alarm's gate): a copied
      stack carries another stack's step files, so without the cron they are listed as facts, never judged;
  (b) a company whose change stamp failed after the newest FINISHED pass ended (the nightly rebuilds every cache,
      which clears it), counted and dated from those buckets only;
  (c) ONE line for the Overview's Cron health card while its verdict is not healthy, it has alarms (the backup
      alarm among them) or its Nightly issues block holds anything: read through the status route's own builders
      (``admin.cron_health``, ``admin._nightly_reads``), never copied, linking to the card;
  (d) each enabled user whose newest Slack delivery to their own webhook failed (never the URL; only the user can
      replace it).
- ``recent``: the issue log's rows (``db.ops_issue.list_recent``) in the last ``days``, one per issue across its
  hourly buckets; an open change stamp's buckets are split off, so an earlier, cleared episode stays here; and a
  failure alert that was not delivered (seven days).
- ``facts``: quiet records, never issues: the newest backup on disk (the Backups card's own read), a step its kill
  switch turned off ("off as of"), a step that ended on a refusal, step files on a stack with no scheduler, and the
  reports this process's issue-log writer and ``/mcp`` refusal reporter lost since it started (a count since
  process start never clears, so it is never open).

PRIVACY: a user shows as their email, a company as its ticker and CIK, a model failure as its seam only (a model
report carries no user by design); never a card or thesis name, a thesis id, a term or typed text. The writer
already redacts and bounds each message; every text is bounded again here. Every part is read on its own (a
SAVEPOINT for each database read) and fails open into ``read_error``, so a fault never reads as "nothing wrong".
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TypeVar
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.deps import get_conn
from app.routers import admin as admin_status
from app.schemas_api import AdminNightlyIssuesOut
from db import ops_issue
from domain.market_time import market_now
from domain.settings import get_settings
from notify.escape import one_line
from pipeline import cron_run_log, cron_steps
from repositories import user_meta_repo

router = APIRouter(prefix="/admin", tags=["admin"])
_log = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_DAYS = 7
MAX_DAYS = 30
_SUBJECT_CHARS, _DETAIL_CHARS, _LABEL_CHARS = 120, 200, 120
# the order the areas are listed in (the migration's six; the frontend's headings follow it)
AREA_ORDER = ("values", "jobs", "notify", "access", "model", "discovery")
_MODEL_KINDS = frozenset(k for k, spec in ops_issue.KINDS.items() if spec.area == "model")
_BACKUP_LINK = ("runs-backups", "adm-backups")
_CRON_LINK = ("overview", "adm-cron")
_STAMP_KIND = "change_stamp_failed"
_STAMP_DETAIL = "its dashboards may be stale until the next nightly"
# the cron verdicts that are not quiet on the Overview (``running`` and ``never_ran`` are)
_LOUD_VERDICTS = frozenset({"unhealthy", "stale", "gappy"})
# a change stamp failure with no finished pass on record is open whatever its age (within the kept rows)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class AdminIssueLinkOut(BaseModel):
    """Where an item is handled or shown in full: an Admin tab's slug and, optionally, a card's anchor."""

    tab: str
    anchor: str | None = None


class AdminIssueOut(BaseModel):
    """One issue. ``subject`` is a company (ticker and CIK), a user's email, a step or a model seam, or null;
    ``detail`` one bounded line; ``since`` / ``last`` the first and last time it was seen; ``count`` how many times.
    Built from stored rows and files: no request limits here."""

    area: str
    kind: str
    label: str
    subject: str | None = None
    detail: str | None = None
    since: datetime | None = None
    last: datetime | None = None
    count: int = 1
    link: AdminIssueLinkOut | None = None


class AdminIssueFactOut(BaseModel):
    """A quiet record, never an issue: the newest backup, a step that is off or refused, step files on a stack with
    no scheduler, the issue-log reports this process lost."""

    kind: str
    label: str
    subject: str | None = None
    at: datetime | None = None
    detail: str | None = None


class AdminIssuesOut(BaseModel):
    """The Issues tab: ``open`` (true now), ``recent`` (the last ``days``, less what is open), ``facts`` (quiet),
    and ``read_error`` when some part could not be read (the rest is still returned)."""

    days: int
    open: list[AdminIssueOut] = Field(default_factory=list)
    recent: list[AdminIssueOut] = Field(default_factory=list)
    facts: list[AdminIssueFactOut] = Field(default_factory=list)
    read_error: bool = False


def _now() -> datetime:
    """The market wall clock, aware (``domain/market_time.market_now``): a seam so tests pin the clock."""
    return market_now()


def _stamp(at: datetime | None) -> str:
    """A UTC instant as "2026-12-13 03:30 UTC"; "an unknown time" when it did not parse."""
    if at is None:
        return "an unknown time"
    return at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _day(at: datetime | None) -> str:
    return "an unknown date" if at is None else at.astimezone(timezone.utc).strftime("%Y-%m-%d")


def _text(value: object, chars: int) -> str | None:
    return one_line(value, chars) if value not in (None, "") else None


def _short(uid: UUID | str) -> str:
    return str(uid)[:8]


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


# --- the display resolution (batched, each in a SAVEPOINT; fail-open) -------------------------------------------


def _emails(conn: psycopg.Connection, ids: list[UUID]) -> dict[UUID, str]:
    if not ids:
        return {}
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SELECT id, email FROM app_user WHERE id = ANY(%s)", (list(ids),))
        return {r["id"]: r["email"] for r in cur.fetchall()}


def _user_label(emails: dict[UUID, str], uid: UUID) -> str:
    email = emails.get(uid)
    return one_line(email, _SUBJECT_CHARS) if email else f"user {_short(uid)}"


def _company_label(tickers: dict, ciks: dict, sid: UUID) -> str:
    parts = [p for p in (tickers.get(sid), f"CIK {ciks[sid]}" if ciks.get(sid) else None) if p]
    return one_line(" · ".join(parts), _SUBJECT_CHARS) if parts else f"company {_short(sid)}"


# --- (a) the step status files -----------------------------------------------------------------------------------


def _step_link(step: str) -> AdminIssueLinkOut | None:
    if step in cron_steps.BACKUP_STEPS:
        return AdminIssueLinkOut(tab=_BACKUP_LINK[0], anchor=_BACKUP_LINK[1])
    return None


def _step_items(
    steps: list[cron_steps.StepStatus], now: datetime, onboard_every_s: int, *, scheduler: bool
) -> tuple[list[AdminIssueOut], list[AdminIssueOut], list[AdminIssueFactOut]]:
    """``(open, recent, facts)`` from the step status files. Without a scheduler on this stack (``scheduler``
    false) nothing is judged: the files are one fact."""
    facts: list[AdminIssueFactOut] = []
    for s in steps:
        if s.state == "off":
            facts.append(
                AdminIssueFactOut(
                    kind="step_off",
                    label="A scheduled job is off",
                    subject=_text(s.step, _SUBJECT_CHARS),
                    at=s.at,
                    detail=f"off as of {_day(s.at)}",
                )
            )
    for s in cron_steps.refused(steps):
        facts.append(
            AdminIssueFactOut(
                kind="step_refused",
                label="A scheduled job refused to run",
                subject=_text(s.step, _SUBJECT_CHARS),
                at=s.at,
                detail=f"refused (exit {s.rc}) at {_stamp(s.at)}",
            )
        )
    if not scheduler:
        if steps:
            facts.append(
                AdminIssueFactOut(
                    kind="no_scheduler",
                    label="No scheduler on this stack",
                    detail=(
                        f"{_plural(len(steps), 'step status file', 'step status files')} on disk, not judged: "
                        "no run here shows the cron sidecar (a copied stack, or the cron is off)"
                    ),
                )
            )
        return [], [], facts

    opened: list[AdminIssueOut] = []
    for s in cron_steps.open_failures(steps):
        opened.append(
            AdminIssueOut(
                area="jobs",
                kind="step_failed",
                label="A scheduled job failed",
                subject=_text(s.step, _SUBJECT_CHARS),
                detail=f"exit {s.rc} at {_stamp(s.at)}",
                since=s.at,
                last=s.at,
                link=_step_link(s.step),
            )
        )
    failed_names = {s.step for s in cron_steps.failing(steps)}
    for s in cron_steps.stale(steps, now, onboard_every_s=onboard_every_s):
        if (
            s.step in failed_names
        ):  # already open as a failure (or a superseded one): one line per step
            continue
        opened.append(
            AdminIssueOut(
                area="jobs",
                kind="step_stale",
                label="A scheduled job has not run",
                subject=_text(s.step, _SUBJECT_CHARS),
                detail=(
                    f"has not run since {_day(s.at)}"
                    if s.at is not None
                    else "its last run time could not be read"
                ),
                since=s.at,
                last=s.at,
                link=_step_link(s.step),
            )
        )
    recent: list[AdminIssueOut] = []
    alert = cron_steps.failed_alert(steps, now)
    if alert is not None:
        recent.append(
            AdminIssueOut(
                area="notify",
                kind="failure_page_failed",
                label="The last failure alert was not delivered",
                subject="failure_page",
                detail=f"the last failure alert was not delivered, {_day(alert.at)} (exit {alert.rc})",
                since=alert.at,
                last=alert.at,
            )
        )
    return opened, recent, facts


# --- (b) change stamps, (c) the Cron health card, the writer ---------------------------------------------------


def _parse(raw: object) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)


def newest_finished_end(payloads: list[dict]) -> datetime | None:
    """The ``finished_at`` of the newest FINISHED run artifact (``payloads`` newest first), or ``None``."""
    for doc in payloads:
        if isinstance(doc, dict) and cron_run_log.is_finished(doc):
            end = _parse(doc.get("finished_at"))
            if end is not None:
                return end
    return None


def nightly_count(block: AdminNightlyIssuesOut | None) -> int:
    """How many lines the Overview's Nightly issues block shows (its own fields, counted, never re-derived)."""
    if block is None:
        return 0
    return (
        len(block.passenger_failures)
        + (1 if block.thesis_fundamentals_errors else 0)
        + (1 if block.fundamentals_not_evaluated_since else 0)
        + len(block.refresh_failed)
        + len(block.newly_missing)
        + (1 if block.cron_at_fallback else 0)
        + (1 if block.non_session else 0)
        + (1 if block.late_steps_unfinished_asof else 0)
        + (1 if block.read_error else 0)
    )


def cron_line(
    health: admin_status.CronHealth | None, block: AdminNightlyIssuesOut | None
) -> AdminIssueOut | None:
    """ONE open line for the Overview's Cron health card: its verdict when not quiet, its alarm count, and its
    Nightly issues count; ``None`` when the card has nothing to say. Counts and a link, never the card's text.
    """
    parts: list[str] = []
    if health is not None:
        if health.cron.status in _LOUD_VERDICTS:
            parts.append(health.cron.status)
        n_alarms = len(health.cron.alarms or [])
        if n_alarms:
            parts.append(_plural(n_alarms, "alarm", "alarms"))
    n_nightly = nightly_count(block)
    if n_nightly:
        parts.append(f"Nightly issues: {_plural(n_nightly, 'item', 'items')}")
    if not parts:
        return None
    unread = (
        " (part of the Nightly issues block could not be read)"
        if block and block.read_error
        else ""
    )
    return AdminIssueOut(
        area="jobs",
        kind="cron_health",
        label=f"Cron health: {' · '.join(parts)}",
        detail=f"see the Overview's Cron health card{unread}",
        count=1,
        link=AdminIssueLinkOut(tab=_CRON_LINK[0], anchor=_CRON_LINK[1]),
    )


def _reporter_losses() -> tuple[int, int]:
    """The mounted ``/mcp`` refusal reporter's dropped refusals and failed lookups (``access_issues``), read
    fail-open: a fault reads as none lost here, and is logged."""
    try:
        from app import access_issues

        return access_issues.reporter_losses()
    except Exception:  # noqa: BLE001
        _log.exception("admin issues: the refusal reporter's counts could not be read")
        return (0, 0)


def _writer_fact() -> AdminIssueFactOut | None:
    """The reports this process lost since it started: the issue-log writer's (queue full, or not written) and the
    ``/mcp`` refusal reporter's (refusals dropped, lookups failed). A fact, not an issue: the counters only grow,
    and neither records an age."""
    sink = ops_issue.get_sink()
    n = 0
    if isinstance(sink, ops_issue.DatabaseSink):  # the test suite's MemorySink keeps no counters
        stats = sink.stats()
        n = int(stats.get("dropped", 0)) + int(stats.get("failed", 0))
    dropped, failed = _reporter_losses()
    if n <= 0 and dropped <= 0 and failed <= 0:
        return None
    started = admin_status._backend_started_at()
    parts = []
    if n > 0:
        parts.append(f"the issue log dropped {_plural(n, 'report', 'reports')}")
    if dropped > 0:
        parts.append(f"the /mcp refusal reporter dropped {_plural(dropped, 'refusal', 'refusals')}")
    if failed > 0:
        parts.append(f"{_plural(failed, 'refusal lookup', 'refusal lookups')} failed")
    return AdminIssueFactOut(
        kind="issue_log_dropped",
        label="Issue log reports lost",
        at=started,
        detail=one_line(
            f"{'; '.join(parts)} since this process started ({_stamp(started)})", _DETAIL_CHARS
        ),
    )


# --- the route ---------------------------------------------------------------------------------------------------


@router.get("/issues", response_model=AdminIssuesOut)
def get_admin_issues(
    days: int = Query(
        DEFAULT_DAYS, ge=1, le=MAX_DAYS, description="the recent list's span in days (1 to 30)"
    ),
    conn: psycopg.Connection = Depends(get_conn),
) -> AdminIssuesOut:
    """The Issues tab: what is wrong now (``open``), what the issue log saw in the last ``days`` less what is open
    (``recent``), and quiet ``facts`` (the newest backup, steps off or refused). READ-ONLY: it writes nothing.
    A user shows as their email and a company as its ticker and CIK; never a card or thesis name. A part that
    cannot be read sets ``read_error`` and the rest is returned."""
    failed_parts: list[str] = []

    def safe(what: str, fn: Callable[[], T], default: T) -> T:
        try:
            return fn()
        except Exception:  # noqa: BLE001 — one part of the tab, never the whole read
            _log.exception("admin issues: %s could not be read (fail-open)", what)
            failed_parts.append(what)
            return default

    now = _now()
    settings = get_settings()
    opened: list[AdminIssueOut] = []
    recent: list[AdminIssueOut] = []
    facts: list[AdminIssueFactOut] = []

    payloads = safe("run artifacts", lambda: cron_run_log.list_run_logs(limit=20), [])

    # (a) the step status files, judged only where this stack's run history shows the cron
    scheduler = safe("scheduler", lambda: admin_status.cron_present(payloads), False)
    steps = safe("step files", cron_steps.read_steps, [])
    s_open, s_recent, s_facts = safe(
        "step status",
        lambda: _step_items(steps, now, int(settings.onboard_every_s), scheduler=scheduler),
        ([], [], []),
    )
    opened += s_open
    recent += s_recent
    facts += s_facts

    # (c) the Cron health card, through the status route's own builders
    health = safe(
        "cron health",
        lambda: _in_savepoint(conn, lambda: admin_status.cron_health(conn, payloads, now=now)),
        None,
    )
    block = safe(
        "nightly issues",
        lambda: admin_status._nightly_reads(
            conn, payloads, now=now, timeout_s=float(settings.cron_run_timeout_s)
        )[0],
        None,
    )
    line = cron_line(health, block)
    if line is not None:
        opened.append(line)
    if block is not None and block.read_error:
        failed_parts.append("nightly issues (a part)")
    if health is not None and health.last_backup is not None:
        b = health.last_backup
        facts.append(
            AdminIssueFactOut(
                kind="backup_last",
                label="Newest backup",
                subject=_text(b.name, _SUBJECT_CHARS),
                at=b.created_at,
                detail=f"the newest dump on disk was written {_stamp(b.created_at)}",
            )
        )

    # (b) + RECENT: one read; an open change stamp's buckets (after the newest finished pass) come back apart
    end = safe("newest finished pass", lambda: newest_finished_end(payloads), None)
    rows = safe(
        "issue log",
        lambda: _in_savepoint(
            conn,
            lambda: ops_issue.list_recent(
                conn, days=days, split_kind=_STAMP_KIND, split_after=end or _EPOCH
            ),
        ),
        [],
    )
    stamps = [r for r in rows if r.after_split]
    rows = [r for r in rows if not r.after_split]

    # (d) users whose newest Slack delivery failed
    deliveries = safe(
        "Slack deliveries",
        lambda: _in_savepoint(conn, lambda: user_meta_repo.failed_deliveries(conn)),
        [],
    )

    # the display resolution, batched (a model report carries no user: none is looked up for one)
    sids = sorted({r.security_id for r in [*stamps, *rows] if r.security_id is not None}, key=str)
    uids = sorted(
        {r.user_id for r in rows if r.user_id is not None and r.kind not in _MODEL_KINDS}, key=str
    )
    tickers, ciks = safe("companies", lambda: admin_status._identities(conn, sids), ({}, {}))
    emails = safe("users", lambda: _emails(conn, uids), {})

    for r in stamps:
        opened.append(
            AdminIssueOut(
                area="values",
                kind=r.kind,
                label=one_line(r.label, _LABEL_CHARS),
                subject=(
                    _company_label(tickers, ciks, r.security_id)
                    if r.security_id is not None
                    else None
                ),
                detail=_STAMP_DETAIL,
                since=r.first_at,
                last=r.last_at,
                count=r.n,
            )
        )

    for d in deliveries:
        status = _text(d.detail, 40) or "failed"
        post = {
            "armed_call": "a card's push",
            "digest": "the nightly digest",
            "test": "a test post",
        }.get(d.kind or "", "a post")
        last_ok = f"; last delivered {_day(d.success_at)}" if d.success_at is not None else ""
        opened.append(
            AdminIssueOut(
                area="notify",
                kind="user_slack_failed",
                label="A user's Slack delivery failed",
                subject=one_line(d.email, _SUBJECT_CHARS),
                detail=one_line(
                    f"{status} on {post}{last_ok}; only the user can replace the webhook in Settings",
                    _DETAIL_CHARS,
                ),
                since=d.attempt_at,
                last=d.attempt_at,
                link=AdminIssueLinkOut(tab="users"),
            )
        )

    writer = safe("issue log writer", _writer_fact, None)
    if writer is not None:
        facts.append(writer)

    # RECENT: the issue log's rows, labeled from the registry
    for r in rows:
        link = None
        if r.kind in _MODEL_KINDS:
            subject = _text(r.subject, _SUBJECT_CHARS)  # the seam; never a user beside it
            link = AdminIssueLinkOut(tab="model-routing")
        elif r.security_id is not None:
            subject = _company_label(tickers, ciks, r.security_id)
        elif r.user_id is not None:
            subject = _user_label(emails, r.user_id)
        else:
            subject = _text(r.subject, _SUBJECT_CHARS)
        recent.append(
            AdminIssueOut(
                area=r.area,
                kind=r.kind,
                label=one_line(r.label, _LABEL_CHARS),
                subject=subject,
                detail=_text(r.last_message, _DETAIL_CHARS),
                since=r.first_at,
                last=r.last_at,
                count=r.n,
                link=link,
            )
        )

    def area_rank(i: AdminIssueOut) -> int:
        return AREA_ORDER.index(i.area) if i.area in AREA_ORDER else len(AREA_ORDER)

    epoch = datetime.min.replace(tzinfo=timezone.utc)
    opened.sort(key=lambda i: (i.last or epoch), reverse=True)
    opened.sort(key=area_rank)
    recent.sort(key=lambda i: (i.last or epoch), reverse=True)
    return AdminIssuesOut(
        days=days, open=opened, recent=recent, facts=facts, read_error=bool(failed_parts)
    )


def _in_savepoint(conn: psycopg.Connection, fn: Callable[[], T]) -> T:
    """``fn`` inside a SAVEPOINT, so a failed read leaves the request's transaction usable for the next part."""
    with conn.transaction():
        return fn()
