"""Block until Postgres accepts a connection: ``python -m db.wait``.

The boot command runs it before ``db.migrate``, because after a Docker VM restart Postgres can take
a while to accept connections. Every ``psycopg.OperationalError`` is retried for the whole wait
(psycopg raises the same class for a wrong password); any other exception propagates at once. Exit 0
= ready, 1 = not ready at the bound, ``ALPHADECK_DB_WAIT_S`` (whole seconds; unset, empty,
non-numeric or < 1 means 300)."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Mapping

import psycopg

from db.session import database_url

DEFAULT_TIMEOUT_S = 300


def default_probe() -> None:
    """One connection attempt against the same DATABASE_URL every CLI uses."""
    psycopg.connect(database_url(), connect_timeout=5).close()


def _one_line(e: BaseException) -> str:
    return type(e).__name__ + ": " + " ".join(str(e).split())


def wait_for_db(
    *,
    timeout_s: float,
    poll_s: float = 1.0,
    probe: Callable[[], None] = default_probe,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    out: Callable[[str], None] = print,
) -> bool:
    """True once ``probe`` passes within ``timeout_s`` (monotonic clock), else False."""
    start = monotonic()
    try:
        probe()
        return True
    except psycopg.OperationalError as e:
        err = _one_line(e)  # quiet: printed on the next line, then polled until the timeout
    out(f"db-wait: database not ready ({err}); waiting up to {timeout_s:g}s")
    while True:
        remaining = start + timeout_s - monotonic()
        if remaining <= 0:
            out(f"db-wait: database still not ready after {monotonic() - start:.0f}s ({err})")
            return False
        sleep(min(poll_s, remaining))
        try:
            probe()
        except psycopg.OperationalError as e:
            err = _one_line(e)  # quiet: polled again; the last error is printed at the timeout
            continue
        out(f"db-wait: database ready after {monotonic() - start:.0f}s")
        return True


def timeout_from_env(env: Mapping[str, str] | None = None) -> int:
    raw = (os.environ if env is None else env).get("ALPHADECK_DB_WAIT_S", "").strip()
    try:
        n = int(raw)
    except ValueError:
        return DEFAULT_TIMEOUT_S  # quiet: unset or not a number: the default wait applies
    return n if n >= 1 else DEFAULT_TIMEOUT_S


def main() -> int:
    return 0 if wait_for_db(timeout_s=timeout_from_env()) else 1


if __name__ == "__main__":
    sys.exit(main())
