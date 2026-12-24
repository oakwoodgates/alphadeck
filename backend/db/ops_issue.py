"""The steward's issue log (``ops_issue``): "the platform noticed something went wrong".

Every issue the platform notices shows on an Admin page. A caller that catches a failure it will
not raise calls ``report``: one row per kind, dedupe key and hour, its ``n`` raised by every repeat.
``message`` and ``subject`` are a class name, a fixed phrase or a filing's accession, never ``str(exc)``,
filing text or user text.
``report`` never raises and only enqueues. With no ``DATABASE_URL`` nothing is written."""

from __future__ import annotations

import argparse
import atexit
import logging
import os
import queue
import re
import threading
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from skips import kinds as skip_kinds
from skips.tally import Skip

_log = logging.getLogger("alphadeck.ops_issue")

AREAS = ("values", "jobs", "notify", "access", "model", "discovery")  # the migration's CHECK

# The LLM seams (``llm/seams.py`` ``SEAMS``), copied here because this module imports nothing from ``llm/``; a test
# pins the two equal.
MODEL_SEAMS = frozenset({"flag", "decompose", "research", "keyword", "purity"})
# The discovery runs (``workbench/discovery_issues.py`` ``RUNS``), copied for the same reason; a test pins them equal.
DISCOVERY_RUNS = frozenset({"Build Studio discovery"})
# The messages an unsent one is named by (``notify.MESSAGES``), copied for the same reason; a test pins them equal.
MESSAGES = frozenset(
    {
        "Armed push",
        "Nightly digest",
        "Health page",
        "Crash page",
        "SPAC announcement",
        "Scoreboard edition line",
        "Repeated step failure line",
        "Every workspace's Slack messages",
    }
)


@dataclass(frozen=True)
class IssueKind:
    """One registered issue kind: its Admin ``area``, whether it comes from a user's workspace, a short
    steward-facing ``label``, and for a workspace-sourced kind the only ``subjects`` it may carry.
    """

    area: str
    workspace_sourced: bool
    label: str
    subjects: frozenset[str] = frozenset()


# The registry: the one list of kinds (the table has no CHECK on kind, so a new kind needs no migration).
KINDS: dict[str, IssueKind] = {
    "model_call_failed": IssueKind("model", True, "A model call failed", MODEL_SEAMS),
    "model_call_truncated": IssueKind("model", True, "A model reply was cut short", MODEL_SEAMS),
    "model_answer_unreadable": IssueKind(
        "model", True, "A model's answer could not be read", MODEL_SEAMS
    ),
    # by seam (``app/llm_routing.py``): counted each time a client is built, whether or not a call follows
    "model_choice_not_used": IssueKind(
        "model",
        True,
        "The model choice could not be read or used, so the default stood in",
        MODEL_SEAMS,
    ),
    # a message due on Slack that did not go, or went without part of itself, by ``MESSAGES`` and a reason: the
    # operator's channel, then a workspace's own webhooks
    "operator_slack_failed": IssueKind(
        "notify", False, "An operator Slack message was not sent, or not in full"
    ),
    "message_not_sent": IssueKind(
        "notify", True, "A workspace's Slack message was not sent, or not in full", MESSAGES
    ),
    "scheduled_job_failed": IssueKind("jobs", False, "A scheduled job failed"),
    # a part of a nightly run's record that could not be written: the part, and why
    "run_record_not_saved": IssueKind(
        "jobs", False, "Part of a nightly run's record was not saved"
    ),
    # by job (``pipeline/run_files.py``): Admin then shows the run before it
    "run_file_not_saved": IssueKind("jobs", False, "A job could not save its run record"),
    # by job (``pipeline/run_lock.py``): the job refused or stopped rather than guess that no pass was running
    "pass_lock_unread": IssueKind(
        "jobs", False, "A job held back because it could not tell whether a pass was running"
    ),
    "change_stamp_failed": IssueKind("values", False, "A company's change stamp failed"),
    # sign-in and access (``app/access_issues.py``): events, never standing conditions; never typed text, never
    # an address, a token or a URL. A subject is a fixed phrase; the user is the account the attempt named.
    "signin_paused": IssueKind("access", False, "Sign-in paused after repeated failures"),
    "password_change_paused": IssueKind(
        "access", False, "Password changes paused after repeated wrong passwords"
    ),
    "app_signin_limit": IssueKind("access", False, "An app sign-in limit was reached"),
    "mcp_token_refused": IssueKind(
        "access", False, "A token was refused at the agent tools endpoint"
    ),
    "app_token_failed": IssueKind("access", False, "An app's token request failed"),
    "app_consent_failed": IssueKind(
        "access", False, "An app sign-in request could not be answered"
    ),
    "password_reset": IssueKind("access", False, "A password was reset"),
    "account_disabled": IssueKind("access", False, "An account was disabled"),
    "account_enabled": IssueKind("access", False, "An account was enabled"),
    # discovery (``workbench/discovery_issues.py``): one event per degraded run, by the user's id and the gaps'
    # counts; workspace-sourced, so its subject is only the run kind and it never keeps a company
    "discovery_degraded": IssueKind(
        "discovery", True, "A discovery run finished with gaps", DISCOVERY_RUNS
    ),
    "discovery_failed": IssueKind(
        "discovery", True, "A discovery run failed on too many search pages", DISCOVERY_RUNS
    ),
}

# the skip kinds that report to this log (``skips.kinds``: ``shows`` holds ``ops_issue``), derived from that
# registry so the two cannot drift; a test pins it
SKIP_KINDS: dict[str, IssueKind] = {
    k.key: IssueKind(skip_kinds.OPS_AREA, False, k.label)
    for k in skip_kinds.kinds_showing(skip_kinds.OPS_ISSUE)
}
KINDS.update(SKIP_KINDS)

MESSAGE_MAX = 200
SUBJECT_MAX = 80
DEDUPE_KEY_MAX = 300
QUEUE_MAX = 1000
CONNECT_TIMEOUT_S = 2
STATEMENT_TIMEOUT_MS = 2000
LOCK_TIMEOUT_MS = 500
ATTEMPTS = 3  # per queued report, on a connection error; any other error drops it at once
BACKOFF_START_S = 0.5
BACKOFF_MAX_S = 30.0
WARN_EVERY_S = 60.0
ATEXIT_FLUSH_S = 2.0
DEFAULT_KEEP_DAYS = 30

_UPSERT_SQL = """
INSERT INTO ops_issue (kind, area, dedupe_key, bucket, user_id, security_id, subject, last_message)
VALUES (%s, %s, %s, date_trunc('hour', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC', %s, %s, %s, %s)
ON CONFLICT (kind, dedupe_key, bucket) DO UPDATE
   SET n = ops_issue.n + 1, last_at = now(), last_message = EXCLUDED.last_message
"""


class _RateLimit:
    """True at most once per ``every_s`` seconds (thread-safe): one warning a minute, not one per report."""

    def __init__(self, every_s: float = WARN_EVERY_S) -> None:
        self.every_s = every_s
        self._lock = threading.Lock()
        self._last = float("-inf")

    def ready(self) -> bool:
        now = time.monotonic()
        with self._lock:
            if now - self._last >= self.every_s:
                self._last = now
                return True
            return False


_NO_URL_WARNING = _RateLimit()
_STRIPPED_ONCE = _RateLimit(
    float("inf")
)  # the debug line for a stripped security_id: once per process


@dataclass(frozen=True)
class Report:
    """One validated, bounded report, ready to write."""

    kind: str
    area: str
    dedupe_key: str
    user_id: UUID | None
    security_id: UUID | None
    subject: str | None
    message: str


class Sink(Protocol):
    def submit(self, rep: Report) -> None: ...

    def submit_now(self, rep: Report) -> None: ...

    def flush(self, timeout_s: float) -> bool: ...


_URL = re.compile(r"https?://\S+", re.I)
_SLACK_HOOK = re.compile(r"hooks\.slack\.com\S*", re.I)  # a webhook written without a scheme
_ARGON2 = re.compile(r"\$argon2\S*")  # a password hash's PHC string
_SECRETISH = re.compile(r"[A-Za-z0-9_-]{24,}")  # hex or base64-url: a token, a key, a hash
# a long run that is one of these is a name, not a secret, and is kept
_KEEP = (
    # plain CamelCase, an exception class name: letters only, every capital followed by a lowercase letter (a
    # url-safe token that starts with a capital is NOT one: digits and adjacent capitals are redacted)
    re.compile(r"(?:[A-Z][a-z]+)+"),
    re.compile(r"[a-z]+(?:_[a-z0-9]+)+"),  # lowercase snake_case: an identifier
    re.compile(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    ),  # a UUID
)


def _redact_run(m: re.Match[str]) -> str:
    run = m.group(0)
    return run if any(k.fullmatch(run) for k in _KEEP) else "<redacted>"


def _one_line(value: object, limit: int) -> str:
    """One line, URLs and long token-like runs redacted, then cut to ``limit``."""
    text = re.sub(r"\s+", " ", str(value)).strip()
    text = _URL.sub("<url>", text)
    text = _SLACK_HOOK.sub("<url>", text)
    text = _ARGON2.sub("<redacted>", text)
    text = _SECRETISH.sub(_redact_run, text)
    return text[:limit]


def _uuid(value: object) -> UUID | None:
    if value is None:
        return None
    return value if isinstance(value, UUID) else UUID(str(value))


def _build(
    kind: str,
    *,
    user_id: object,
    security_id: object,
    subject: object,
    message: object,
    dedupe_key: object,
) -> Report | None:
    """Validate and bound one report; ``None`` (logged) only for an unknown kind."""
    spec = KINDS.get(kind)
    if spec is None:
        _log.warning("ops issue dropped: unknown kind %r", _one_line(kind, 60))
        return None
    uid, sid = _uuid(user_id), _uuid(security_id)
    if spec.workspace_sourced and sid is not None:
        if _STRIPPED_ONCE.ready():
            _log.debug("ops issue: %s comes from a workspace; its security_id was stripped", kind)
        sid = None
    subj: str | None = None
    if subject is not None and "@" not in str(subject):  # never an email, never typed text
        subj = _one_line(subject, SUBJECT_MAX) or None
    if spec.workspace_sourced and subj not in spec.subjects:
        subj = None
    msg = _one_line(message, MESSAGE_MAX) if message is not None else ""
    key = None
    if dedupe_key is not None and "@" not in str(dedupe_key):
        key = _one_line(dedupe_key, DEDUPE_KEY_MAX) or None
    if key is None:
        key = f"{kind}|{subj or ''}|{uid or ''}|{sid or ''}"
    return Report(kind, spec.area, key, uid, sid, subj, msg)


def _params(rep: Report, *, drop_ids: bool = False) -> tuple:
    return (
        rep.kind,
        rep.area,
        rep.dedupe_key,
        None if drop_ids else rep.user_id,
        None if drop_ids else rep.security_id,
        rep.subject,
        rep.message,
    )


def _has_database_url() -> bool:
    """False when ``DATABASE_URL`` is unset: ``db.session`` would fall back to PROD, so nothing is written."""
    if "DATABASE_URL" in os.environ:
        return True
    if _NO_URL_WARNING.ready():
        _log.warning("ops issue not recorded: DATABASE_URL is not set (refusing the prod default)")
    return False


def _connect() -> psycopg.Connection:
    """A short connection of the issue log's own: 2 s to connect, 2 s per statement, 500 ms per lock wait."""
    from db.session import database_url

    return psycopg.connect(
        database_url(),
        row_factory=dict_row,
        connect_timeout=CONNECT_TIMEOUT_S,
        application_name="alphadeck-ops-issue",
        options=f"-c statement_timeout={STATEMENT_TIMEOUT_MS} -c lock_timeout={LOCK_TIMEOUT_MS}",
    )


def _write(conn: psycopg.Connection, rep: Report) -> None:
    """The one upsert, committed, on the issue log's own connection. An id the database does not know (a
    foreign-key violation) is retried once with both ids NULL, so the report is kept."""
    try:
        with conn.cursor() as cur:
            cur.execute(_UPSERT_SQL, _params(rep))
        conn.commit()
    except psycopg.errors.ForeignKeyViolation:
        conn.rollback()  # quiet: written again without the unknown ids, so the report is kept
        with conn.cursor() as cur:
            cur.execute(_UPSERT_SQL, _params(rep, drop_ids=True))
        conn.commit()


class DatabaseSink:
    """The production sink: a bounded queue drained by ONE lazily started daemon thread on its own connection
    (reconnecting with backoff, never busy-looping). ``autostart=False`` leaves the thread unstarted until
    ``start`` (tests)."""

    def __init__(self, *, maxsize: int = QUEUE_MAX, autostart: bool = True) -> None:
        self.maxsize = maxsize
        self.autostart = autostart
        self._reset()

    def _reset(self) -> None:
        """Fresh state: an empty queue, zeroed counters, no thread (construction, and a forked child)."""
        self.written = 0
        self.queued = 0
        self.dropped = 0  # the queue was full
        self.failed = 0  # a queued report could not be written
        self._q: queue.Queue[Report | None] = queue.Queue(maxsize=self.maxsize)
        self._lock = threading.Lock()
        self._done = threading.Condition()  # guards the counters and _pending
        self._pending = 0
        self._thread: threading.Thread | None = None
        self._full_warning = _RateLimit()

    # --- the caller's side -----------------------------------------------------------------------------------

    def submit(self, rep: Report) -> None:
        if not _has_database_url():
            return
        with self._done:
            self._pending += 1
        try:
            self._q.put_nowait(rep)
        except queue.Full:
            with self._done:
                self._pending -= 1
                self.dropped += 1
                dropped = self.dropped
                self._done.notify_all()
            if self._full_warning.ready():
                _log.warning("ops issue queue full: %d report(s) dropped so far", dropped)
            return
        with self._done:
            self.queued += 1
        if self.autostart:
            self.start()

    def submit_now(self, rep: Report) -> None:
        if not _has_database_url():
            return
        conn = _connect()
        try:
            _write(conn, rep)
            with self._done:
                self.written += 1
        finally:
            conn.close()

    def start(self) -> None:
        """Start the drain thread once (idempotent)."""
        t = self._thread
        if t is not None and t.is_alive():
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._drain, name="ops-issue-writer", daemon=True
            )
            self._thread.start()
        _register_atexit()

    def flush(self, timeout_s: float) -> bool:
        """Wait up to ``timeout_s`` for every queued report to be written or given up; True when drained."""
        if self._pending and self.autostart:
            self.start()
        deadline = time.monotonic() + max(0.0, timeout_s)
        with self._done:
            while self._pending:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._done.wait(left)
        return True

    def stop(self, timeout_s: float = ATEXIT_FLUSH_S) -> None:
        """Flush, then end the drain thread and close its connection (tests; never needed in production, where
        the thread is a daemon). Never raises."""
        try:
            self.flush(timeout_s)
            t = self._thread
            if t is not None and t.is_alive():
                self._q.put(None, timeout=max(0.1, timeout_s))
                t.join(timeout_s)
        except Exception:  # noqa: BLE001
            pass  # quiet: the tests' shutdown; a report not written stays in the pending count

    def stats(self) -> dict[str, int]:
        with self._done:
            return {
                "written": self.written,
                "queued": self.queued,
                "dropped": self.dropped,
                "failed": self.failed,
                "pending": self._pending,
            }

    # --- the drain thread ------------------------------------------------------------------------------------

    def _drain(self) -> None:
        conn: psycopg.Connection | None = None
        backoff = BACKOFF_START_S
        while True:
            rep = self._q.get()  # blocks: no busy loop
            if rep is None:  # ``stop``'s sentinel
                _close(conn)
                return
            ok = False
            try:
                for attempt in range(ATTEMPTS):
                    if not _has_database_url():  # never fall back to db.session's prod default
                        conn = _close(conn)
                        break
                    try:
                        if conn is None or conn.closed:
                            conn = _connect()
                        _write(conn, rep)
                        ok = True
                        backoff = BACKOFF_START_S
                        break
                    except psycopg.OperationalError:
                        _log.warning(
                            "ops issue writer: connection failed (attempt %d)", attempt + 1
                        )  # quiet: tried again; a report given up is counted as failed below
                        conn = _close(conn)
                        time.sleep(backoff)
                        backoff = min(backoff * 2, BACKOFF_MAX_S)
                    except Exception as exc:  # noqa: BLE001 — any other error: drop this report
                        _log.warning(
                            "ops issue writer: write failed (%s)", type(exc).__name__
                        )  # quiet: counted as failed below
                        try:
                            conn.rollback()  # type: ignore[union-attr]
                        except Exception:  # noqa: BLE001
                            conn = _close(conn)  # quiet: the next report reconnects
                        break
            except BaseException:  # noqa: BLE001 — the writer thread never dies
                conn = _close(conn)  # quiet: counted as failed below, which Admin Issues shows
            finally:
                with self._done:
                    if ok:
                        self.written += 1
                    else:
                        self.failed += 1
                    self._pending -= 1
                    self._done.notify_all()


def _close(conn: psycopg.Connection | None) -> None:
    if conn is not None:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass  # quiet: the connection is being thrown away
    return None


@dataclass
class MemorySink:
    """An in-memory sink: records every report, writes nothing (the test suite's default sink)."""

    reports: list[Report] = field(default_factory=list)

    def submit(self, rep: Report) -> None:
        self.reports.append(rep)

    def submit_now(self, rep: Report) -> None:
        self.reports.append(rep)

    def flush(self, timeout_s: float) -> bool:
        return True


_sink: Sink = DatabaseSink()


def get_sink() -> Sink:
    return _sink


def set_sink(sink: Sink) -> Sink:
    """Swap the module's sink; returns the previous one (tests)."""
    global _sink
    previous, _sink = _sink, sink
    return previous


_atexit_lock = threading.Lock()
_atexit_registered = False


def _atexit_flush() -> None:
    flush(ATEXIT_FLUSH_S)


def _register_atexit() -> None:
    """Register the bounded exit flush ONCE per process (not on every thread start)."""
    global _atexit_registered
    with _atexit_lock:
        if not _atexit_registered:
            atexit.register(_atexit_flush)
            _atexit_registered = True


def _after_fork_in_child() -> None:
    """A forked child inherits the parent's queue and counters but not its thread: give it fresh, empty state
    and new locks (a lock held by another parent thread at the fork would stay held forever)."""
    global _NO_URL_WARNING, _STRIPPED_ONCE, _atexit_lock, _lost, _lost_lock
    _lost, _lost_lock = 0, threading.Lock()
    _NO_URL_WARNING = _RateLimit()
    _STRIPPED_ONCE = _RateLimit(
        float("inf")
    )  # its lock could be held by a parent thread at the fork
    _atexit_lock = (
        threading.Lock()
    )  # the atexit hook itself is inherited, so the flag stays as it was
    reset = getattr(_sink, "_reset", None)
    if callable(reset):
        reset()


if hasattr(os, "register_at_fork"):  # POSIX only; Windows has no fork
    os.register_at_fork(after_in_child=_after_fork_in_child)


# reports that never reached the sink, since this process started (``lost_reports``)
_lost = 0
_lost_lock = threading.Lock()


def lost_reports() -> int:
    """How many reports this process lost before the sink had them (an unknown kind, a bad argument, a sink that
    raised); the sink's own losses are in its ``stats``. Admin's Issues tab shows the backend's sum.
    """
    with _lost_lock:
        return _lost


def report(
    kind: str,
    *,
    user_id: UUID | str | None = None,
    security_id: UUID | str | None = None,
    subject: str | None = None,
    message: str = "",
    dedupe_key: str | None = None,
    **_ignored: object,
) -> None:
    """Count one issue: validate, bound and ENQUEUE it (see the module). NEVER raises: an unknown keyword (a stale
    ``conn=``) is ignored rather than raising a TypeError outside the guard. A report lost here is counted in
    ``lost_reports``."""
    global _lost
    try:
        rep = _build(
            kind,
            user_id=user_id,
            security_id=security_id,
            subject=subject,
            message=message,
            dedupe_key=dedupe_key,
        )
        if rep is not None:
            _sink.submit(rep)
        else:
            with _lost_lock:
                _lost += 1
    except Exception:  # noqa: BLE001 — an issue report never costs its caller
        with _lost_lock:
            _lost += 1
        try:
            _log.warning("ops issue report failed (fail-open)", exc_info=True)
        except Exception:  # noqa: BLE001
            pass  # quiet: the log line itself failed, so nothing is left to write to


def report_skips(skips: Iterable[Skip]) -> None:
    """The edge's writer for the skip kinds that report here: ONE event per kind per call, its message the
    count. Never a filing, a company or a reason; a kind not routed here is ignored. Never raises; a list that
    cannot be counted is one lost report (``lost_reports``).
    """
    global _lost
    try:
        counts = Counter(s.kind for s in skips if s.kind in SKIP_KINDS)
    except Exception:  # noqa: BLE001 — an issue report never costs its caller
        with _lost_lock:
            _lost += 1
        _log.warning("ops issue skip report failed (fail-open)", exc_info=True)
        return
    for kind, n in sorted(counts.items()):
        report(kind, message=f"{n} skipped", dedupe_key=kind)


def report_filings(skips: Iterable[Skip]) -> None:
    """The writer for a job with no list of its own (``report_skips``: one with a list): ONE event per filing and
    kind, naming the company, the filing and what was left out. Only for platform data, never a filing read for
    one user, and never with an exception's text. A kind not routed here is ignored; never raises.
    """
    for s in skips:
        if s.kind in SKIP_KINDS:
            report(
                s.kind,
                security_id=s.security_id,
                message=f"{s.form or 'filing'} {s.accession}: {s.reason}",
                dedupe_key=f"{s.key}|{s.security_id}",
            )


def report_now(
    kind: str,
    *,
    user_id: UUID | str | None = None,
    security_id: UUID | str | None = None,
    subject: str | None = None,
    message: str = "",
    dedupe_key: str | None = None,
    **_ignored: object,
) -> None:
    """Count one issue synchronously on a short connection of its own (one-shot CLIs). NEVER raises; an unknown
    keyword is ignored. A report lost here is counted in ``lost_reports``, which ends with the process: from a CLI
    only the warning on its terminal shows it."""
    global _lost
    try:
        rep = _build(
            kind,
            user_id=user_id,
            security_id=security_id,
            subject=subject,
            message=message,
            dedupe_key=dedupe_key,
        )
        if rep is not None:
            _sink.submit_now(rep)
        else:
            with _lost_lock:
                _lost += 1
    except Exception:  # noqa: BLE001
        with _lost_lock:
            _lost += 1
        try:
            _log.warning("ops issue report failed (fail-open)", exc_info=True)
        except Exception:  # noqa: BLE001
            pass  # quiet: the log line itself failed, so nothing is left to write to


def operator_slack_failed(message: str, reason: str) -> None:
    """The operator channel's failure hook (``notify.FailureHook``): count one unsent message, each message and
    reason its own issue. Neither may hold a label. Never raises."""
    _message_failed("operator_slack_failed", message, reason)


def message_not_sent(message: str, reason: str) -> None:
    """The failure hook of a workspace's own webhooks: as ``operator_slack_failed``, and it never says whose."""
    _message_failed("message_not_sent", message, reason)


def run_record_not_saved(part: str, why: str) -> None:
    """Count a part of a nightly run's record that could not be written: ``part`` its key on the record,
    ``why`` a fixed phrase or a class name. Never raises."""
    report("run_record_not_saved", subject=part, message=why)


def _message_failed(kind: str, message: str, reason: str) -> None:
    report(kind, subject=message, message=reason, dedupe_key=f"{kind}|{message}|{reason}")


def flush(timeout_s: float = ATEXIT_FLUSH_S) -> bool:
    """Drain the queue for at most ``timeout_s``; True when nothing is left. Never raises."""
    try:
        return bool(_sink.flush(timeout_s))
    except Exception:  # noqa: BLE001
        return False  # quiet: False tells the caller that reports may still be waiting


# --- the reads and the prune (the Admin package and the nightly) ---------------------------------------------


@dataclass(frozen=True)
class IssueSummary:
    """One issue across its hourly buckets: ``n`` is the total."""

    kind: str
    area: str
    label: str
    dedupe_key: str
    first_at: datetime
    last_at: datetime
    n: int
    last_message: str
    user_id: UUID | None
    security_id: UUID | None
    subject: str | None
    # True for the buckets of ``split_kind`` whose ``last_at`` is after ``split_after`` (``list_recent``)
    after_split: bool = False


_LIST_SQL = """
SELECT kind, dedupe_key,
       COALESCE(kind = %(sk)s AND last_at > %(sa)s, false) AS after_split,
       min(first_at) AS first_at,
       max(last_at) AS last_at,
       sum(n)::bigint AS n,
       (array_agg(last_message ORDER BY last_at DESC))[1] AS last_message,
       (array_agg(area ORDER BY last_at DESC))[1] AS area,
       (array_agg(user_id ORDER BY last_at DESC))[1] AS user_id,
       (array_agg(security_id ORDER BY last_at DESC))[1] AS security_id,
       (array_agg(subject ORDER BY last_at DESC))[1] AS subject
  FROM ops_issue
 WHERE last_at >= now() - make_interval(days => %(span)s)
    OR (kind = %(sk)s AND last_at > %(sa)s)
 GROUP BY kind, dedupe_key, 3
 ORDER BY max(last_at) DESC, kind, dedupe_key, 3
 LIMIT %(limit)s
"""


def list_recent(
    conn: psycopg.Connection,
    *,
    days: int = 7,
    max_days: int = 30,
    limit: int = 500,
    split_kind: str | None = None,
    split_after: datetime | None = None,
) -> list[IssueSummary]:
    """The issues seen in the last ``days`` (clamped to 1..``max_days``), one per (kind, dedupe_key)
    across its hourly buckets, newest first; read-only. With ``split_kind`` and ``split_after``,
    that kind's buckets last seen after ``split_after`` form their own summary (``after_split``
    true)."""
    span = max(1, min(int(days), int(max_days)))
    params = {
        "span": span,
        "limit": max(1, int(limit)),
        "sk": split_kind if split_after is not None else None,
        "sa": split_after,
    }
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(_LIST_SQL, params)
        rows = cur.fetchall()
    out: list[IssueSummary] = []
    for r in rows:
        spec = KINDS.get(r["kind"])
        out.append(
            IssueSummary(
                kind=r["kind"],
                area=r["area"],
                label=spec.label if spec else r["kind"],
                dedupe_key=r["dedupe_key"],
                first_at=r["first_at"],
                last_at=r["last_at"],
                n=int(r["n"]),
                last_message=r["last_message"],
                user_id=r["user_id"],
                security_id=r["security_id"],
                subject=r["subject"],
                after_split=bool(r["after_split"]),
            )
        )
    return out


def last_seen(conn: psycopg.Connection, kind: str, dedupe_key: str) -> datetime | None:
    """When this one issue was last reported, within the kept rows; ``None`` = never."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT max(last_at) AS at FROM ops_issue WHERE kind = %s AND dedupe_key = %s",
            (kind, dedupe_key),
        )
        return cur.fetchone()["at"]


def prune(conn: psycopg.Connection, *, keep_days: int = DEFAULT_KEEP_DAYS) -> int:
    """Delete the rows whose ``last_at`` is more than ``keep_days`` old, in the caller's transaction (it commits);
    returns how many."""
    if keep_days < 0:
        raise ValueError("keep_days cannot be negative")
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM ops_issue WHERE last_at < now() - make_interval(days => %s)",
            (int(keep_days),),
        )
        return cur.rowcount


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="The steward's issue log (ops_issue): list or prune.")
    sub = p.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list", help="print the issues seen recently, newest first")
    ls.add_argument("--days", type=int, default=7)
    pr = sub.add_parser("prune", help="delete rows older than the cut")
    pr.add_argument("--keep-days", type=int, default=DEFAULT_KEEP_DAYS)
    args = p.parse_args(argv)
    if "DATABASE_URL" not in os.environ:
        print("ops issue: DATABASE_URL is not set; refusing the prod default")
        return 2
    from db.session import connect

    conn = connect()
    try:
        if args.cmd == "prune":
            n = prune(conn, keep_days=args.keep_days)
            conn.commit()
            print(f"ops issue: pruned {n} row(s) older than {args.keep_days} day(s)")
            return 0
        rows = list_recent(conn, days=args.days)
        conn.rollback()
    finally:
        conn.close()
    for r in rows:
        print(
            f"{r.last_at:%Y-%m-%d %H:%M} {r.area:<9} {r.kind:<22} n={r.n:<5} "
            f"{r.subject or '-'}: {r.last_message}"
        )
    print(f"ops issue: {len(rows)} issue(s) in the last {args.days} day(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
