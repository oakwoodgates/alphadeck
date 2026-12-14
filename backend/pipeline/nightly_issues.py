"""Admin's standing "Nightly issues": what about the nightly pass is true NOW, derived on read.

The operator's rule: every issue is visible on an Admin page, not only in a Slack line, a container log or one
night's run row. Each item here stays up for as long as it is true and drops when it stops being true; when nothing
is true the block is empty (honest loudness, WB#3). Visibility only: nothing here writes a shared fact, and nothing
changes a call, a grade, ``ingest_fresh``, an exit code or a Slack rule.

The items, all read from the run artifacts on disk (``cron_run_log.list_run_logs``, the newest 20) except (e), a
Settings value, and (f), a small file beside the artifacts directory:

- (a) ``passenger_legs`` — the passenger legs after the artifact (``pipeline.daily._record_passengers``) that failed
  on the newest finished live pass: whether the whole leg raised, its item error count, the first error text, and how
  many finished live passes running it has failed (a pass that does not list the leg ends the run; so does an
  artifact written before the block existed).
- (b) ``thesis_errors`` — how many theses' whole fundamentals step raised on the newest pass that evaluated the
  refresh, and that pass's as-of. A count, never a card name (a card name is private workspace data).
- (c) ``not_evaluated_since`` — the newest finished live pass did not evaluate the fundamentals refresh
  (``fundamentals_evaluated`` false: the assessment failed open): the as-of of the oldest pass in that run. An
  artifact written before the key existed says nothing.
- (d) the companies the data flags ``fundamentals_refresh_failed`` and ``fundamentals_newly_missing`` hold today:
  the same walk (``fundamentals_failures.last_failures`` / ``newly_missing``) over the same artifacts.
- (e) ``cron_at_fallback`` — ``ALPHADECK_CRON_AT`` is not a valid ``HH:MM`` by the sidecar's own rule
  (``scripts/daily_cron.sh``: hours 00-23, minutes 00-59), so the sidecar runs at its 22:30 fallback.
- (f) the last non-session no-op: ``pipeline.daily`` exits 4 (``EXIT_NOT_A_SESSION``) for a sidecar run on a
  non-session date, writing no artifact; ``record_non_session`` keeps the newest few such facts in
  ``cron_non_session.json`` beside (not inside) the artifacts directory, so no artifact reader sees it. Shown for
  ``NON_SESSION_DAYS`` days.

Past the 20-artifact walk nothing is known: a company whose clean listing aged out drops from (d), the same day its
flag drops. Every read is fail-open per artifact and per row.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from pipeline import cron_run_log
from pipeline.fundamentals_failures import EVALUATED_KEY, evaluated_pass

# the sidecar's fallback wall time and its HH:MM rule (``scripts/daily_cron.sh``, "RUN_AT MUST BE A REAL HH:MM";
# both pinned against the script by test)
FALLBACK_RUN_AT = "22:30"
_RUN_AT_RULE = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")

NON_SESSION_FILE = "cron_non_session.json"
NON_SESSION_KEEP = 5
NON_SESSION_DAYS = 7
SCHEDULED, CATCH_UP, RETRY = "scheduled", "catch-up", "retry"


def run_at_falls_back(raw: object) -> bool:
    """Does the sidecar fall back to 22:30 for this ``ALPHADECK_CRON_AT``? True unless it is a real ``HH:MM`` by the
    shell's rule (the whole value, no whitespace: the shell's ``case`` pattern matches it as given).
    """
    return not (isinstance(raw, str) and _RUN_AT_RULE.fullmatch(raw) is not None)


def finished_live(payloads: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The finished live passes among ``payloads`` (newest first), in order."""
    return [
        d
        for d in payloads
        if isinstance(d, Mapping) and d.get("mode") == "live" and cron_run_log.is_finished(dict(d))
    ]


def asof_of(doc: Mapping[str, Any]) -> date | None:
    try:
        return date.fromisoformat(str(doc["asof"])[:10])
    except (KeyError, ValueError):
        return None


def _legs(doc: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    block = doc.get("passenger_failures")
    legs = block.get("legs") if isinstance(block, Mapping) else None
    return {
        str(x["leg"]): x
        for x in (legs if isinstance(legs, list) else [])
        if isinstance(x, Mapping) and x.get("leg")
    }


def _count(v: object) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


@dataclass(frozen=True)
class PassengerIssue:
    leg: str
    raised: bool
    errors: int
    passes: int
    since: date | None
    sample: str | None


def passenger_issues(live: list[Mapping[str, Any]]) -> list[PassengerIssue]:
    """(a) over the finished live passes, newest first."""
    if not live:
        return []
    out: list[PassengerIssue] = []
    for leg, row in _legs(live[0]).items():
        passes, since = 0, None
        for doc in live:
            if leg not in _legs(doc):
                break
            passes += 1
            since = asof_of(doc)
        samples = row.get("samples")
        first = next((str(s) for s in samples if s), None) if isinstance(samples, list) else None
        out.append(
            PassengerIssue(
                leg=leg,
                raised=bool(row.get("raised")),
                errors=_count(row.get("errors")),
                passes=passes,
                since=since,
                sample=str(row["error"]) if row.get("error") else first,
            )
        )
    return out


def thesis_errors(live: list[Mapping[str, Any]]) -> tuple[int, date | None]:
    """(b) ``(count, as-of)`` on the newest pass that evaluated the refresh; ``(0, None)`` when none did."""
    for doc in live:
        if not evaluated_pass(doc):
            continue
        n = sum(
            1
            for t in doc.get("theses") or ()
            if isinstance(t, Mapping) and t.get("fundamentals_error")
        )
        return n, asof_of(doc)
    return 0, None


def not_evaluated_since(live: list[Mapping[str, Any]]) -> date | None:
    """(c) the as-of of the oldest of the newest finished live passes running that carry ``fundamentals_evaluated``
    false; ``None`` when the newest one evaluated it or predates the key."""
    since = None
    for doc in live:
        if EVALUATED_KEY not in doc or doc.get(EVALUATED_KEY):
            break
        since = asof_of(doc)
    return since


# --- (f) the non-session no-op record --------------------------------------------------------------------------


def non_session_path() -> Path:
    """``cron_non_session.json`` beside the run artifacts directory (read at call time, so a test's redirect of the
    directory moves it too)."""
    return cron_run_log._DEFAULT_CRON_RUNS.parent / NON_SESSION_FILE


def argv_shape(*, catch_up: bool, retry_partial: bool) -> str:
    """Which sidecar invocation it was: the scheduled run, a catch-up, or the retry after a partial night."""
    if catch_up and retry_partial:
        return RETRY
    return CATCH_UP if catch_up else SCHEDULED


def read_non_session(path: Path | None = None) -> list[dict]:
    """The kept entries, newest first. Fail-open: a missing or unreadable file is none."""
    try:
        doc = json.loads((path or non_session_path()).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — a passenger's record, never a failed read
        return []
    rows = doc.get("entries") if isinstance(doc, dict) else None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def record_non_session(
    asof: date, *, shape: str, why: str, now: datetime | None = None, path: Path | None = None
) -> None:
    """Keep the fact that a sidecar run met a non-session date (the newest ``NON_SESSION_KEEP``). FAIL-OPEN: any
    error is swallowed, so the caller's exit code never changes."""
    try:
        target = path or non_session_path()
        at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        entry = {"asof": asof.isoformat(), "at": at.isoformat(), "shape": shape, "why": why}
        rows = [entry, *read_non_session(target)][:NON_SESSION_KEEP]
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp")
        tmp.write_text(json.dumps({"entries": rows}, indent=2), encoding="utf-8")
        os.replace(tmp, target)
    except Exception:  # noqa: BLE001 — fail-open by contract
        pass


@dataclass(frozen=True)
class NonSession:
    asof: date | None
    at: datetime
    shape: str | None


def recent_non_session(rows: list[dict], *, now: datetime) -> NonSession | None:
    """The newest entry while it is recent (``NON_SESSION_DAYS``), else ``None``. A malformed entry is none."""
    if not rows:
        return None
    row = rows[0]
    try:
        at = datetime.fromisoformat(str(row["at"]))
    except (KeyError, ValueError):
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if now - at > timedelta(days=NON_SESSION_DAYS):
        return None
    try:
        asof = date.fromisoformat(str(row.get("asof"))[:10])
    except ValueError:
        asof = None
    shape = row.get("shape")
    return NonSession(asof=asof, at=at, shape=shape if isinstance(shape, str) else None)
