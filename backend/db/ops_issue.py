"""The steward's ISSUE LOG (migration 0240, ``ops_issue``): "the platform noticed something went wrong".

The rule it serves: every issue the platform notices must be visible to the steward on an Admin page; a log line or
a Slack line is not enough. A caller that catches a failure it will not raise (a model call, an operator Slack
post, a scheduled job, a change stamp) also calls ``report``, and the issue is counted here: one row per kind,
dedupe key and hour, its ``n`` raised by every repeat.

HOW TO CALL IT::

    from db import ops_issue

    ops_issue.report("model_call_failed", subject="decompose", message=type(exc).__name__)

- ``kind`` must be in ``KINDS`` (an unknown kind is logged and dropped).
- ``message`` and ``subject`` are an exception CLASS NAME or a fixed phrase. NEVER ``str(exc)`` (it can carry a URL,
  a key or a filing's text) and NEVER free user text: never an email, a password, a hash, a token, a webhook URL,
  typed sign-in text, a card or thesis name or a discovery term.
- The writer enforces what it can on top of that discipline: ``message``, ``subject`` and an explicit
  ``dedupe_key`` are flattened to one line, any URL (and a scheme-less ``hooks.slack.com`` path) becomes ``<url>``,
  an argon2 hash and any run of 24 or more characters of the hex or base64-url alphabet become ``<redacted>``
  (unless the run is a plain CamelCase class name, a snake_case identifier or a UUID), then they are cut to ``MESSAGE_MAX`` / ``SUBJECT_MAX`` /
  ``DEDUPE_KEY_MAX``. A ``subject`` or ``dedupe_key`` containing ``@`` (an email, or typed text) is replaced by
  None / the default key, and the report is kept. "Plain CamelCase" is letters only, every capital followed by at
  least one lowercase letter (``IdleInTransactionSessionTimeout``): a url-safe token that merely starts with a
  capital is never kept. The cost, accepted: a long class name with an acronym or a digit (``HTTPStatusError``
  past 24 characters) is redacted too.
- A kind marked ``workspace_sourced`` (it comes from a user's workspace) keeps no ``security_id`` (it is stripped,
  the report kept: a user beside a company would reveal a basket member), and its ``subject`` must be one of the
  fixed phrases the registry declares for it (the LLM seam names for the model kinds); anything else becomes None.
- A ``user_id`` or ``security_id`` the database does not know (a foreign-key violation) is retried once with both
  ids NULL: a report is never lost to an id.

``report`` NEVER raises and ONLY enqueues (microseconds), so it is safe from any thread and from async code. The
bounded in-process queue is drained by one lazily started daemon thread on its own connection, so a report never
joins, commits or disturbs a caller's transaction. ``report_now`` writes synchronously on a short connection of its
own (one-shot CLIs). ``flush`` drains the queue (tests and process exit; one ``atexit`` hook flushes for at most
``ATEXIT_FLUSH_S``). A forked child starts with an empty queue, zeroed counters and no thread.

THE PROD GUARD: ``db/session.py`` defaults ``DATABASE_URL`` to the PROD database, so with no ``DATABASE_URL`` in the
environment nothing is written (a warning at most once a minute instead): a host CLI or script can never write to
prod by accident. The drain thread checks it again before every connection.

The write is ONE statement, ``INSERT ... ON CONFLICT (kind, dedupe_key, bucket) DO UPDATE SET n = n + 1``: exact
across processes, bounded at one row per issue per hour. Operational bookkeeping, never a fact (invariant #1 is
not involved): the counter is updated in place. The nightly prune (``db/housekeeping.py``) calls ``prune``, which
keeps ``DEFAULT_KEEP_DAYS`` days.

THE SINK: every report passes through the module's sink (``DatabaseSink`` in production). The test suite swaps in a
``MemorySink`` for every test (``tests/conftest.py``); a test that needs the real table opts back in with the
``ops_issue_db`` marker.

LAYERING: like ``db/change_stamp.py``, this module imports only psycopg and ``db.session``. Importing it opens no
connection and starts no thread.

CLI: ``python -m db.ops_issue list [--days 7]`` and ``python -m db.ops_issue prune [--keep-days 30]``.
"""

from __future__ import annotations

import argparse
import atexit
import logging
import os
import queue
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

_log = logging.getLogger("alphadeck.ops_issue")

AREAS = ("values", "jobs", "notify", "access", "model", "discovery")  # the migration's CHECK

# The LLM seams (``llm/seams.py`` ``SEAMS``), copied here because this module imports nothing from ``llm/``; a test
# pins the two equal.
MODEL_SEAMS = frozenset({"flag", "decompose", "research", "keyword", "tier_rec", "purity"})
# The discovery runs (``workbench/discovery_issues.py`` ``RUNS``), copied for the same reason; a test pins them equal.
DISCOVERY_RUNS = frozenset({"chain draft", "Build Studio discovery"})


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
    "operator_slack_failed": IssueKind("notify", False, "The operator's Slack post failed"),
    "scheduled_job_failed": IssueKind("jobs", False, "A scheduled job failed"),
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
        conn.rollback()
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
            pass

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
                        )
                        conn = _close(conn)
                        time.sleep(backoff)
                        backoff = min(backoff * 2, BACKOFF_MAX_S)
                    except Exception as exc:  # noqa: BLE001 — any other error: drop this report
                        _log.warning("ops issue writer: write failed (%s)", type(exc).__name__)
                        try:
                            conn.rollback()  # type: ignore[union-attr]
                        except Exception:  # noqa: BLE001
                            conn = _close(conn)
                        break
            except BaseException:  # noqa: BLE001 — the writer thread never dies
                conn = _close(conn)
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
            pass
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
    global _NO_URL_WARNING, _STRIPPED_ONCE, _atexit_lock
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
    ``conn=``) is ignored rather than raising a TypeError outside the guard."""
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
    except Exception:  # noqa: BLE001 — an issue report never costs its caller
        try:
            _log.warning("ops issue report failed (fail-open)", exc_info=True)
        except Exception:  # noqa: BLE001
            pass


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
    keyword is ignored."""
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
    except Exception:  # noqa: BLE001
        try:
            _log.warning("ops issue report failed (fail-open)", exc_info=True)
        except Exception:  # noqa: BLE001
            pass


def operator_slack_failed(phrase: str) -> None:
    """The operator channel's failure hook (``notify.FailureHook``): count one failed post to the env Slack
    webhook. ``phrase`` is the fixed "HTTP 404" or an exception class name, never a label. Wired only where the
    notifier for normal operation is built (never for a user's own webhook, never for ``notify.page``). Never
    raises."""
    report("operator_slack_failed", message=phrase)


def flush(timeout_s: float = ATEXIT_FLUSH_S) -> bool:
    """Drain the queue for at most ``timeout_s``; True when nothing is left. Never raises."""
    try:
        return bool(_sink.flush(timeout_s))
    except Exception:  # noqa: BLE001
        return False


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
    """The issues seen in the last ``days`` (clamped to 1..``max_days``), one per (kind, dedupe_key) across its
    hourly buckets, newest first. Read-only, on the caller's connection (and transaction).

    With ``split_kind`` and ``split_after`` (the Admin Issues tab's change stamps and the newest finished pass's
    end), that kind's buckets whose ``last_at`` is after ``split_after`` form their own summary (``after_split``
    true; counted and dated from those buckets only, read whatever their age within the kept rows), and its older
    buckets the usual one. Without them the result is exactly the plain read."""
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
