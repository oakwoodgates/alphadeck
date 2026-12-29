"""Admin's standing "Nightly issues": what about the nightly pass is true now, derived on read.

Each item stays up while it is true and drops when it is not; read-only. Items: (a) failed
passenger legs, (b) theses whose fundamentals step raised, (c) theses whose refresh was not
evaluated, (e) an invalid ``ALPHADECK_CRON_AT``, (f) the last non-session no-op. (a) to (c) read the
run artifacts on disk, failing open per artifact.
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

from db import ops_issue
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
        return None  # quiet: Admin counts a run record with no readable night as unreadable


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


# The pass writes ``{"finished": false}`` under this key before its late steps and ``true`` after the last one.
LATE_STEPS_KEY = "late_steps"
# The key platform extraction adds to every live pass's finished artifact, and the key ``_record_passengers`` adds
# when a leg failed: either present = the passenger legs have been reported.
LEGS_REPORTED_KEYS = ("platform_extraction", "passenger_failures")


def legs_reported(doc: Mapping[str, Any]) -> bool:
    return any(k in doc for k in LEGS_REPORTED_KEYS)


def late_steps_done(doc: Mapping[str, Any]) -> bool:
    """Did every late step run to its end? An artifact with no ``LATE_STEPS_KEY`` is judged by
    ``legs_reported``."""
    block = doc.get(LATE_STEPS_KEY)
    if isinstance(block, Mapping):
        return bool(block.get("finished"))
    return legs_reported(doc)


def _started(doc: Mapping[str, Any]) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(doc["started_at"]))
    except (KeyError, ValueError):
        return None  # quiet: a pass that cannot be aged counts as past its timeout
    return at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)


def passenger_issues(
    live: list[Mapping[str, Any]], *, now: datetime, timeout_s: float
) -> tuple[list[PassengerIssue], date | None]:
    """(a) over the finished live passes, newest first: ``(legs, late)``. Only a pass that reported
    its legs (``legs_reported``) speaks about them. ``late`` is the newest pass's as-of
    when its late steps did not finish and it started more than ``timeout_s`` ago, or at no readable
    time; inside that bound the steps may still be running, so it is ``None``."""
    late = None
    if live and not late_steps_done(live[0]):
        started = _started(live[0])
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        if started is None or now - started > timedelta(seconds=timeout_s):
            late = asof_of(live[0])
    done = [d for d in live if legs_reported(d)]
    if not done:
        return [], late
    out: list[PassengerIssue] = []
    for leg, row in _legs(done[0]).items():
        passes, since = 0, None
        for doc in done:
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
    return out, late


def _entries(doc: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    theses = doc.get("theses")
    return {
        str(t["id"]): t
        for t in (theses if isinstance(theses, list) else [])
        if isinstance(t, Mapping) and t.get("id")
    }


def _roster(live: list[Mapping[str, Any]]) -> list[str]:
    """The theses the newest finished live pass listed (a catch-up lists the ones it skipped too)."""
    return list(_entries(live[0])) if live else []


def thesis_errors(live: list[Mapping[str, Any]]) -> tuple[int, date | None]:
    """(b) ``(count, as-of)``: per thesis of the newest pass's roster, the newest pass that
    evaluated the refresh and covered that thesis (``thesis_covered``) decides. The count is the theses
    whose deciding entry carries ``fundamentals_error``; the as-of is the newest deciding pass. No
    id leaves here.
    """
    evaluated = [d for d in live if evaluated_pass(d)]
    count, newest = 0, None
    for tid in _roster(live):
        for doc in evaluated:
            entry = _entries(doc).get(tid)
            if entry is None or not cron_run_log.thesis_covered(entry):
                continue  # quiet: that pass did not cover this thesis, so an older one decides
            if entry.get("fundamentals_error"):
                count += 1
                on = asof_of(doc)
                if on is not None and (newest is None or on > newest):
                    newest = on
            break
    return count, newest


def not_evaluated_since(live: list[Mapping[str, Any]]) -> date | None:
    """(c) per thesis of the newest pass's roster, over the passes that covered it (``thesis_covered``), newest
    first: the run of passes carrying ``fundamentals_evaluated`` false; the earliest as-of any such run reaches.
    ``None`` when every thesis's newest run evaluated it (or predates the key: an older artifact says nothing).
    """
    out = None
    for tid in _roster(live):
        since = None
        for doc in live:
            entry = _entries(doc).get(tid)
            if entry is None or not cron_run_log.thesis_covered(entry):
                continue  # quiet: that pass did not cover this thesis, so it says nothing of it
            if EVALUATED_KEY not in doc or doc.get(EVALUATED_KEY):
                break
            since = asof_of(doc)
        if since is not None and (out is None or since < out):
            out = since
    return out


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


def read_non_session(path: Path | None = None, *, unread: list[str] | None = None) -> list[dict]:
    """The kept entries, newest first. A missing file is none; one that cannot be read is none too, and is named
    in ``unread``."""
    target = path or non_session_path()
    unread = [] if unread is None else unread
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []  # quiet: no run has met a non-session date
    except Exception:  # noqa: BLE001 — a passenger's record, never a failed read
        unread.append(target.name)
        return []
    rows = doc.get("entries") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        unread.append(target.name)
        return []
    return [r for r in rows if isinstance(r, dict)]


def record_non_session(
    asof: date,
    *,
    shape: str,
    why: str,
    run_kind: str | None = None,
    now: datetime | None = None,
    path: Path | None = None,
) -> None:
    """Keep the fact that a catch-up or scheduled-shape run met a non-session date (the newest
    ``NON_SESSION_KEEP``), with who ran it (``run_kind``: ``cron`` = the sidecar, else a person). FAIL-OPEN: any
    error is counted in the issue log, never raised, so the caller's exit code never changes."""
    try:
        target = path or non_session_path()
        at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        entry = {
            "asof": asof.isoformat(),
            "at": at.isoformat(),
            "shape": shape,
            "why": why,
            "run_kind": run_kind,
        }
        rows = [entry, *read_non_session(target)][:NON_SESSION_KEEP]
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp")
        tmp.write_text(json.dumps({"entries": rows}, indent=2), encoding="utf-8")
        os.replace(tmp, target)
    except Exception as exc:  # noqa: BLE001 — fail-open by contract
        ops_issue.run_record_not_saved("non_session", type(exc).__name__)  # quiet: in the issue log


@dataclass(frozen=True)
class NonSession:
    asof: date | None
    at: datetime
    shape: str | None
    run_kind: str | None = None


def recent_non_session(
    rows: list[dict], *, now: datetime, unread: list[str] | None = None
) -> NonSession | None:
    """The newest entry while it is recent (``NON_SESSION_DAYS``), else ``None``. A malformed entry is none, and is
    named in ``unread``."""
    unread = [] if unread is None else unread
    if not rows:
        return None
    row = rows[0]
    try:
        at = datetime.fromisoformat(str(row["at"]))
    except (KeyError, ValueError):
        unread.append("the newest entry")
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if now - at > timedelta(days=NON_SESSION_DAYS):
        return None
    try:
        asof = date.fromisoformat(str(row.get("asof"))[:10])
    except ValueError:  # quiet: the entry still shows, without its session date
        asof = None
    shape, kind = row.get("shape"), row.get("run_kind")
    return NonSession(
        asof=asof,
        at=at,
        shape=shape if isinstance(shape, str) else None,
        run_kind=kind if isinstance(kind, str) else None,
    )
