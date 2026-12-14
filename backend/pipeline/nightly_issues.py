"""Admin's standing "Nightly issues": what about the nightly pass is true NOW, derived on read.

The operator's rule: every issue is visible on an Admin page, not only in a Slack line, a container log or one
night's run row. Each item here stays up for as long as it is true and drops when it stops being true; when nothing
is true the block is empty (honest loudness, WB#3). Visibility only: nothing here writes a shared fact, and nothing
changes a call, a grade, ``ingest_fresh``, an exit code or a Slack rule.

The items, all read from the run artifacts on disk (``cron_run_log.list_run_logs``, the newest 20) except (e), a
Settings value, and (f), a small file beside the artifacts directory:

- (a) ``passenger_issues`` — the passenger legs after the artifact (``pipeline.daily._record_passengers``) that
  failed on the newest finished live pass whose late steps finished (``late_steps_done``): whether the whole leg
  raised, its item error count, the first error text, and how many such passes running it has failed. A pass whose
  late steps did not finish says nothing about the legs; when it is the newest and its run timeout has passed, the
  block says the late steps did not finish.
- (b) ``thesis_errors`` — how many theses' whole fundamentals step raised, each thesis judged on the newest pass that
  evaluated the refresh and RAN it (a catch-up's skipped theses keep their verdict). A count, never a card name.
- (c) ``not_evaluated_since`` — per thesis, its newest passes did not evaluate the fundamentals refresh
  (``fundamentals_evaluated`` false: the assessment failed open): the as-of since which. An artifact written before
  the key existed says nothing.
- (d) the companies the data flags ``fundamentals_refresh_failed`` and ``fundamentals_newly_missing`` hold today:
  the same walk over the same artifacts, with stored fundamentals rows deciding past it.
- (e) ``cron_at_fallback`` — ``ALPHADECK_CRON_AT`` is not a valid ``HH:MM`` by the sidecar's own rule
  (``scripts/daily_cron.sh``: hours 00-23, minutes 00-59), so the sidecar runs at its 22:30 fallback.
- (f) the last non-session no-op: ``pipeline.daily`` exits 4 (``EXIT_NOT_A_SESSION``) for a catch-up or
  scheduled-shape run on a non-session date, writing no artifact; ``record_non_session`` keeps the newest few such
  facts, with who ran it, in ``cron_non_session.json`` beside (not inside) the artifacts directory, so no artifact
  reader sees it. Shown for ``NON_SESSION_DAYS`` days.

The route reads each part on its own (``app.routers.admin._nightly_reads``): a part that raises reads as empty and
the block says part of it could not be read. Every read is fail-open per artifact and per row.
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


# The key the last late step (platform extraction) adds to EVERY live pass's finished artifact, and the key
# ``_record_passengers`` adds when a leg failed: either present = the late steps ran to their end. A pass that has
# neither either is still running its late steps or was killed in them.
LATE_STEPS_MARKERS = ("platform_extraction", "passenger_failures")


def late_steps_done(doc: Mapping[str, Any]) -> bool:
    """Did the passenger legs after the artifact run to their end on this pass (``LATE_STEPS_MARKERS``)?"""
    return any(k in doc for k in LATE_STEPS_MARKERS)


def _started(doc: Mapping[str, Any]) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(doc["started_at"]))
    except (KeyError, ValueError):
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)


def passenger_issues(
    live: list[Mapping[str, Any]], *, now: datetime, timeout_s: float
) -> tuple[list[PassengerIssue], date | None]:
    """(a) over the finished live passes, newest first: ``(legs, late)``. Only a pass whose late steps finished
    (``late_steps_done``) speaks about the legs; one that did not is passed over, so it neither shows a leg clean
    nor resets a leg's count. ``late`` = the newest pass's as-of when its late steps did not finish and its start is
    more than ``timeout_s`` ago (the sidecar's whole-pass bound, ``Settings.cron_run_timeout_s``: past it the pass's
    process is gone); inside the bound the steps may still be running, so nothing is said."""
    late = None
    if live and not late_steps_done(live[0]):
        started = _started(live[0])
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        if started is not None and now - started > timedelta(seconds=timeout_s):
            late = asof_of(live[0])
    done = [d for d in live if late_steps_done(d)]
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
    """(b) ``(count, as-of)``: per thesis of the newest pass's roster, the newest pass that evaluated the refresh
    AND ran that thesis (not ``skipped``: a catch-up or a partial-night retry leaves the other theses alone, which
    must not clear their failure) decides; the count is the theses whose deciding entry carries
    ``fundamentals_error``, the as-of the newest of those deciding passes. A count only: no id leaves here.
    """
    evaluated = [d for d in live if evaluated_pass(d)]
    count, newest = 0, None
    for tid in _roster(live):
        for doc in evaluated:
            entry = _entries(doc).get(tid)
            if entry is None or entry.get("skipped"):
                continue
            if entry.get("fundamentals_error"):
                count += 1
                on = asof_of(doc)
                if on is not None and (newest is None or on > newest):
                    newest = on
            break
    return count, newest


def not_evaluated_since(live: list[Mapping[str, Any]]) -> date | None:
    """(c) per thesis of the newest pass's roster, over the passes that ran it (not ``skipped``), newest first: the
    run of passes carrying ``fundamentals_evaluated`` false; the earliest as-of any such run reaches. ``None`` when
    every thesis's newest run evaluated it (or predates the key: an older artifact says nothing)."""
    out = None
    for tid in _roster(live):
        since = None
        for doc in live:
            entry = _entries(doc).get(tid)
            if entry is None or entry.get("skipped"):
                continue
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


def read_non_session(path: Path | None = None) -> list[dict]:
    """The kept entries, newest first. Fail-open: a missing or unreadable file is none."""
    try:
        doc = json.loads((path or non_session_path()).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — a passenger's record, never a failed read
        return []
    rows = doc.get("entries") if isinstance(doc, dict) else None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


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
    error is swallowed, so the caller's exit code never changes."""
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
    except Exception:  # noqa: BLE001 — fail-open by contract
        pass


@dataclass(frozen=True)
class NonSession:
    asof: date | None
    at: datetime
    shape: str | None
    run_kind: str | None = None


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
    shape, kind = row.get("shape"), row.get("run_kind")
    return NonSession(
        asof=asof,
        at=at,
        shape=shape if isinstance(shape, str) else None,
        run_kind=kind if isinstance(kind, str) else None,
    )
