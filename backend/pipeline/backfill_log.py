"""One write-only JSON provenance artifact per ``pipeline.backfill`` run, under ``data/backfills/``.

The only record of when a night's row was reconstructed and the instant and policy it was judged at.
Opens no connection and computes nothing: it carries each thesis's result, skips included.
Fail-open: a failed write is logged and returns None. Kept out of ``data/cron_runs/`` so a backfill
never reads as a nightly run.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # keep the layering one-way (the pass imports this module, not the reverse)
    from pipeline.backfill import BackfillResult

_log = logging.getLogger("alphadeck.backfill")

# Runtime artifacts live under the repo's gitignored data/ (== the container's volume-mounted /data);
# tests pass an explicit base_dir. Deliberately NOT data/cron_runs (see the module docstring).
_DEFAULT_BACKFILLS = Path(__file__).resolve().parents[2] / "data" / "backfills"


def build_backfill_payload(
    results: list[BackfillResult],
    *,
    asof: date,
    known_at: datetime,
    known_at_policy: str,
    dry_run: bool,
    started_at: datetime,
    finished_at: datetime,
) -> dict:
    """The provenance payload. Pure. ``known_at`` is written as UTC ISO.

    ``dry_run`` is carried, but the pass never writes a dry run's artifact."""
    return {
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "duration_s": round((finished_at - started_at).total_seconds(), 3),
        "asof": asof.isoformat(),
        "known_at": known_at.astimezone(timezone.utc).isoformat(),
        "known_at_policy": known_at_policy,
        "dry_run": dry_run,
        "summary": {
            "theses": len(results),
            "appended": sum(1 for r in results if r.recorded),
            "unchanged": sum(1 for r in results if r.recorded is False),
            "skipped": sum(1 for r in results if r.skipped),
            "errored": sum(1 for r in results if r.error),
        },
        "theses": [
            {
                "id": str(r.thesis_id),
                "name": r.name,
                "state": r.state,
                "verdict": r.verdict,
                "armed": r.armed,
                "recorded": r.recorded,
                "skipped": r.skipped,
                "error": r.error,
            }
            for r in results
        ],
    }


def write_backfill_log(
    results: list[BackfillResult],
    *,
    asof: date,
    known_at: datetime,
    known_at_policy: str,
    dry_run: bool,
    started_at: datetime,
    finished_at: datetime,
    base_dir: Path | None = None,
) -> Path | None:
    """Dump one backfill invocation (``build_backfill_payload``) to ``<base>/<utc-timestamp>.json``; return
    the path (or ``None`` fail-open). The whole write — payload build included — stays inside the fail-open
    try: a provenance fault is a logged exception, never a failed backfill."""
    try:
        payload = build_backfill_payload(
            results,
            asof=asof,
            known_at=known_at,
            known_at_policy=known_at_policy,
            dry_run=dry_run,
            started_at=started_at,
            finished_at=finished_at,
        )
        run_dir = base_dir or _DEFAULT_BACKFILLS
        run_dir.mkdir(parents=True, exist_ok=True)
        # %H%M%S, no colons — legal on Windows too; the started-at instant names the invocation
        path = run_dir / f"{started_at.strftime('%Y%m%dT%H%M%SZ')}.json"
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path
    except (
        Exception
    ):  # noqa: BLE001 — fail-open by contract # quiet: pipeline.backfill prints that no record was saved
        _log.exception("backfill log write failed (fail-open — the backfill itself is unaffected)")
        return None
