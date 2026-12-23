from __future__ import annotations

import logging
import os
import re
from urllib.parse import urlsplit
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

DEFAULT_DATABASE_URL = "postgresql://alphadeck:alphadeck@localhost:5544/alphadeck"

# For TESTS and the demo SEED only. Matches 0001_init.sql's seeded row, which migration 0076 marks as THE data
# tenant: it equals ``domain.scopes.DATA_TENANT_ID`` (a test pins the two equal). Production code never names it:
# a DATA read or a feed write names ``DATA_TENANT_ID``, a workspace read the caller's workspace (a test pins that
# nothing under ``app/``, ``dashboards/`` or ``radar/`` imports it). See docs/TENANT_SCOPES.md.
DEFAULT_TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)


# Two ways a CLI names its target database on its first printed line. They print DIFFERENT text, so each CLI
# keeps the one it always printed.
def mask_password(url: str) -> str:
    """``url`` with its userinfo password masked (``user:***@``) and everything else kept: user, host, port,
    database and query. A URL with no ``user:password@`` is returned unchanged; a password carried in the
    query (``?password=``) is NOT masked, so prefer ``host_and_db`` for a new tool."""
    return re.sub(r"://([^:/@]+):[^@]+@", r"://\1:***@", url)


def host_and_db(url: str) -> str:
    """``host:port/dbname`` only: never the user, the password or the query."""
    parts = urlsplit(url)
    return f"{parts.hostname}:{parts.port}{parts.path}"


def connect() -> psycopg.Connection:
    """Open a psycopg connection with dict rows. The caller owns the transaction (commit/rollback)."""
    return psycopg.connect(database_url(), row_factory=dict_row)


def _timeout_options(**seconds: float) -> str:
    """``-c name=<ms>`` for each setting above 0 (0 = off: the option is left out, so the server default holds)."""
    parts = [f"-c {name}={int(round(s * 1000))}" for name, s in seconds.items() if s and s > 0]
    return " ".join(parts)


def _connect_with(options: str, connect_timeout_s: float) -> psycopg.Connection:
    kwargs: dict[str, object] = {}
    if options:
        kwargs["options"] = options
    if connect_timeout_s and connect_timeout_s > 0:
        kwargs["connect_timeout"] = max(1, int(round(connect_timeout_s)))
    return psycopg.connect(database_url(), row_factory=dict_row, **kwargs)


def connect_request() -> psycopg.Connection:
    """A connection for one API request: like ``connect`` plus ``connect_timeout`` and the session's
    ``statement_timeout``, ``lock_timeout`` and ``idle_in_transaction_session_timeout``
    (``Settings.db_*``; 0 = off), set as connection options, so nothing is executed here and a
    rollback never undoes them."""
    from domain.settings import (
        get_settings,  # late: db.session is imported by the settings' own users
    )

    s = get_settings()
    return _connect_with(
        _timeout_options(
            statement_timeout=s.db_statement_timeout_s,
            lock_timeout=s.db_lock_timeout_s,
            idle_in_transaction_session_timeout=s.db_idle_in_transaction_timeout_s,
        ),
        s.db_connect_timeout_s,
    )


def connect_job() -> psycopg.Connection:
    """A connection for a BACKGROUND job the API starts (Build Studio discovery, the member-load ingest): a
    ``lock_timeout`` and a longer ``statement_timeout`` (``Settings.job_*``; 0 = off), plus the request
    ``connect_timeout``. No idle-in-transaction timeout: a job may read, call out and then write. The nightly and the
    CLIs keep ``connect`` and their own settings."""
    from domain.settings import get_settings

    s = get_settings()
    return _connect_with(
        _timeout_options(
            statement_timeout=s.job_statement_timeout_s, lock_timeout=s.job_lock_timeout_s
        ),
        s.db_connect_timeout_s,
    )


def name_session(conn: psycopg.Connection, name: str) -> None:
    """Name the session in ``pg_stat_activity`` (``application_name``), which a writer that finds a
    company lock held reports as the holder. Fail-open: a failure is logged and swallowed. Committed
    at once, as in ``set_statement_timeout``; call it on a fresh connection."""
    try:
        conn.execute("SELECT set_config('application_name', %s, false)", (name[:63],))
        if not conn.autocommit:
            conn.commit()
    except Exception:  # noqa: BLE001 — a name is a convenience, never a reason to fail
        logging.getLogger("alphadeck.db").debug(
            "naming the session failed", exc_info=True
        )  # quiet: only the name is lost
        try:
            conn.rollback()  # never hand the caller an aborted transaction
        except Exception:  # noqa: BLE001
            pass  # quiet: the connection is broken, and the caller's next statement says so


def set_statement_timeout(conn: psycopg.Connection, seconds: float) -> None:
    """Set the session's ``statement_timeout``: a statement on ``conn`` running longer than
    ``seconds`` is canceled (``QueryCanceled``). ``seconds <= 0`` leaves the server default.
    Committed here on purpose: a ``SET`` left in an open transaction is undone by the caller's first
    ``rollback()``. Call it on a fresh connection (it commits whatever transaction is open)."""
    if seconds <= 0:
        return
    conn.execute("SELECT set_config('statement_timeout', %s, false)", (f"{int(seconds * 1000)}",))
    if not conn.autocommit:
        conn.commit()
