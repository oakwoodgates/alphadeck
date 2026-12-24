"""Record a missed night's call-of-record, reconstructed on the public clock (invariant 1).

Every fact counts from when it became public, up to the end of that night (``known_at_for_asof``). A
pure recompute over facts already stored: no ingest, no notifier. A thesis created after the night
gets no row and is reported. Every row is marked ``reconstructed``, so the Scoreboard never scores
it. Idempotent; a real run holds the call-of-record lock.

    python -m pipeline.backfill --asof <YYYY-MM-DD> --thesis <uuid> --dry-run
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timezone, tzinfo
from pathlib import Path
from uuid import UUID

import psycopg

from db.session import connect
from domain.config import DEFAULT_CONFIG, config_hash
from domain.market_time import known_at_for_asof, market_today, market_tz
from domain.scopes import WORKSPACE_ANY
from domain.settings import get_settings
from pipeline.backfill_log import write_backfill_log
from pipeline.call_for_thesis import call_for_thesis
from pipeline.run_lock import EXIT_ALREADY_RUNNING, PassAlreadyRunning, acquire_pass_lock
from repositories import calls_repo, thesis_repo

# the provenance artifact's ``known_at_policy``: the night is judged on the PUBLIC clock, capped at the end of
# its market day (the retired record-clock pins were ``explicit`` / ``next-run``)
PUBLIC_CLOCK_POLICY = "public-clock"


@dataclass
class BackfillResult:
    """Per-thesis outcome.

    ``recorded``: True appended, False an identical row was already logged, None dry-run, skipped or
    failed. ``skipped``: why the thesis got no row. ``prior_*``: the row already logged for this
    as-of (None: the night had none)."""

    thesis_id: UUID
    name: str
    state: str | None = None
    verdict: str | None = None
    armed: int = 0
    prior_state: str | None = None
    prior_verdict: str | None = None
    recorded: bool | None = None
    skipped: str | None = None
    error: str | None = None


# --- the existence gate (pure; no DB, no clock) ----------------------------------------------------


def thesis_existed_on(created_at: datetime, asof: date, tz: tzinfo) -> bool:
    """Did a thesis created at ``created_at`` exist on the night of ``asof``? Pure.

    By market-time calendar day: one created during the as-of day existed. ``created_at`` must be
    timezone-aware; a naive instant raises ``ValueError``."""
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        raise ValueError("created_at must be timezone-aware — an instant, never a wall time")
    return created_at.astimezone(tz).date() <= asof


# --- the run -----------------------------------------------------------------------------------------------


def reconstruction_known_at(asof: date) -> datetime:
    """The instant a missed night is judged at: the end of the night ``asof``
    (``known_at_for_asof``)."""
    return known_at_for_asof(asof)


def run_backfill(
    conn: psycopg.Connection,
    *,
    asof: date,
    thesis_id: UUID | None = None,
    dry_run: bool = False,
) -> list[BackfillResult]:
    """Reconstruct the call-of-record for ``asof`` for every listed thesis, or the one named.

    Each thesis commits or rolls back on its own. A thesis that did not exist on the night is
    skipped and carries the reason. ``dry_run`` writes nothing. Raises ``LookupError`` for an
    unknown ``thesis_id``."""
    known_at = reconstruction_known_at(asof)
    if thesis_id is not None:
        one = thesis_repo.get(conn, thesis_id, workspace=WORKSPACE_ANY)
        if one is None:
            raise LookupError(f"thesis not found: {thesis_id}")
        theses = [one]
    else:
        theses = thesis_repo.list_all(conn, workspace=WORKSPACE_ANY)
    tz = market_tz()
    created = thesis_repo.created_at_for(conn, [t.id for t in theses], workspace=WORKSPACE_ANY)
    # One cfg for both the assembly and its fingerprint, so the stamp follows the cfg that produced
    # the card.
    cfg = DEFAULT_CONFIG
    cfg_hash = config_hash(cfg)
    code_sha = get_settings().image_sha
    out: list[BackfillResult] = []
    for thesis in theses:
        res = BackfillResult(thesis_id=thesis.id, name=thesis.name)
        # A thesis created after the night was not in that night's cron. A missing created_at counts
        # as "existed", so the gate never drops a thesis on a data surprise.
        born = created.get(thesis.id)
        if born is not None and not thesis_existed_on(born, asof, tz):
            res.skipped = (
                f"did not exist on {asof} — created {born.astimezone(tz).date()} (market time)"
            )
            out.append(res)
            continue  # quiet: the result carries why it was skipped, printed and written to the run's file
        try:
            # the row this night already has (the missed-night case has none) — reported, never a gate:
            # record_if_changed does its own canonical compare against exactly this row
            prior = next(
                (c for c in calls_repo.latest_for_thesis(conn, thesis.id) if c.asof == asof), None
            )
            if prior is not None:
                res.prior_state, res.prior_verdict = prior.state.value, prior.verdict.value
            # THE reconstruction: the same assembly the cron runs, judged on the PUBLIC clock at the end of
            # the night. record=False — the append below is the ONLY write, and it is the idempotent one.
            card = call_for_thesis(
                conn, thesis.id, asof, known_at=known_at, clock="public", cfg=cfg, record=False
            )
            res.state, res.verdict = card.state.value, card.verdict.value
            res.armed = len(card.armed_members)
            if dry_run:
                conn.rollback()  # nothing to keep — end the read transaction cleanly
            else:
                # reconstructed=True is the Scoreboard's scoring filter; run_kind is the run's
                # identity. ingest_fresh / ingest_errors stay None: there was no ingest.
                res.recorded = calls_repo.record_if_changed(
                    conn,
                    card,
                    thesis.tenant_id,
                    reconstructed=True,
                    config_hash=cfg_hash,
                    code_sha=code_sha,
                    run_kind="backfill",
                )
                conn.commit()
        except Exception as e:  # noqa: BLE001 — one thesis's failure never aborts the backfill
            conn.rollback()  # quiet: the next line puts the error on the thesis's own result
            res.error = f"call: {e}"
        out.append(res)
    return out


@dataclass
class BackfillPassOutcome:
    """One COMPLETED backfill invocation: the per-thesis results + the run metadata the artifact carries.
    ``log_path`` is the written provenance artifact, or ``None`` (a dry run, or the fail-open write).
    """

    results: list[BackfillResult]
    asof: date
    known_at: datetime
    known_at_policy: str
    dry_run: bool
    started_at: datetime
    finished_at: datetime
    log_path: Path | None


def run_backfill_pass(
    *,
    asof: date,
    thesis_id: UUID | None = None,
    dry_run: bool = False,
    log_dir: Path | None = None,
) -> BackfillPassOutcome:
    """Connect, run ``run_backfill`` and write the provenance artifact (skipped on a dry run).

    A real run holds the call-of-record lock the nightly pass holds; ``PassAlreadyRunning``
    propagates before any row is written. A dry run takes no lock.
    """
    started_at = datetime.now(timezone.utc)
    lock = None if dry_run else acquire_pass_lock(holder="backfill")
    try:
        conn = connect()
        try:
            results = run_backfill(conn, asof=asof, thesis_id=thesis_id, dry_run=dry_run)
        finally:
            conn.close()
    finally:
        if lock is not None:
            lock.release()
    finished_at = datetime.now(timezone.utc)
    known_at, known_at_policy = reconstruction_known_at(asof), PUBLIC_CLOCK_POLICY
    log_path = None
    if not dry_run:
        log_path = write_backfill_log(
            results,
            asof=asof,
            known_at=known_at,
            known_at_policy=known_at_policy,
            dry_run=dry_run,
            started_at=started_at,
            finished_at=finished_at,
            base_dir=log_dir,
        )
    return BackfillPassOutcome(
        results=results,
        asof=asof,
        known_at=known_at,
        known_at_policy=known_at_policy,
        dry_run=dry_run,
        started_at=started_at,
        finished_at=finished_at,
        log_path=log_path,
    )


# --- the CLI ---------------------------------------------------------------------------------------------


def _report(results: list[BackfillResult], *, dry_run: bool) -> int:
    """Print a per-thesis summary (``daily._report``'s shape); return the number that errored (the process
    exit signal). A skip prints its own loud line and its own count — it is neither an error nor an
    "unchanged"."""
    appended = sum(1 for r in results if r.recorded)
    unchanged = sum(1 for r in results if r.recorded is False)
    skipped = [r for r in results if r.skipped]
    errored = [r for r in results if r.error]
    for r in results:
        if r.error:
            print(f"  {r.name}: ERROR: {r.error}")
            continue  # quiet: its ERROR line is printed just above
        if r.skipped:
            print(f"  {r.name}: SKIPPED — {r.skipped} (no row written)")
            continue  # quiet: its SKIPPED line is printed just above
        if dry_run:
            mark = "DRY-RUN (nothing written)"
        elif r.recorded:
            mark = "APPENDED"
        else:
            mark = "unchanged (identical row already logged)"
        prior = (
            f"prior row: {r.prior_state} / {r.prior_verdict}"
            if r.prior_state
            else "no row for this as-of yet"
        )
        print(f"  {r.name}: {r.state} / {r.verdict} · {r.armed} armed · {prior} · {mark}")
    dr = " · DRY-RUN (nothing written)" if dry_run else ""
    print(
        f"done: {len(results)} theses · {appended} appended · {unchanged} unchanged · "
        f"{len(skipped)} skipped (did not exist on the night) · {len(errored)} errored{dr}"
    )
    return len(errored)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Backfill a MISSED night's call-of-record, reconstructed on the PUBLIC clock: every fact "
        "counts from when it became public, up to the end of that night, EDGAR's next open (a pure "
        "recompute-and-record over facts already in the store: no ingest, no notify). Every row it writes is "
        "marked reconstructed (the Scoreboard reports, never scores, such rows); a thesis that did not exist "
        "on the night is skipped and reported."
    )
    p.add_argument(
        "--asof", required=True, help="the missed night, YYYY-MM-DD (must be in the past)"
    )
    # Retired record-clock pin, kept only to refuse it with the reason.
    p.add_argument("--known-at", dest="known_at", default=None, help=argparse.SUPPRESS)
    p.add_argument(
        "--thesis", default=None, help="one thesis id (uuid); default = every live thesis"
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="assemble and print (skips included); write NOTHING (no row, no artifact)",
    )
    args = p.parse_args(argv)

    # --- the refusals: every one fires BEFORE a connection is opened ---
    if args.known_at is not None:
        p.error(
            "--known-at is retired: a missed night is reconstructed on the PUBLIC clock (every fact from "
            "when it became public, up to the end of that night, EDGAR's next open) — not on what our database "
            "held at some later instant. Drop --known-at."
        )
    try:
        asof = date.fromisoformat(args.asof)
    except ValueError:  # quiet: p.error prints why and exits
        p.error(f"--asof {args.asof!r} is not a YYYY-MM-DD date")
    today = market_today()
    if asof >= today:
        p.error(
            f"--asof {asof} is not in the past (market today is {today}) — tonight is the cron's job; "
            "a backfill is for a MISSED night"
        )
    tz = market_tz()
    thesis_id: UUID | None = None
    if args.thesis:
        try:
            thesis_id = UUID(args.thesis)
        except ValueError:  # quiet: p.error prints why and exits
            p.error(f"--thesis {args.thesis!r} is not a uuid")

    # the cap the night is judged at, in BOTH clocks, before anything happens
    known_at = reconstruction_known_at(asof)
    dr = " · DRY-RUN" if args.dry_run else ""
    print(
        f"backfill: asof={asof} · public clock, capped at {known_at.isoformat()} (UTC) = "
        f"{known_at.astimezone(tz).isoformat()} (market){dr}"
    )
    try:
        outcome = run_backfill_pass(asof=asof, thesis_id=thesis_id, dry_run=args.dry_run)
    except LookupError as exc:  # quiet: p.error prints the unknown thesis and exits
        p.error(str(exc))
    except PassAlreadyRunning as exc:
        print(
            f"backfill: ALREADY RUNNING — {exc}. Nothing was written; re-run once it finishes "
            f"(exit {EXIT_ALREADY_RUNNING})"
        )
        raise SystemExit(EXIT_ALREADY_RUNNING) from None
    if outcome.log_path is not None:
        print(f"provenance: {outcome.log_path}")
    elif not outcome.dry_run:
        print("provenance: NOT SAVED (this run has no record file; the rows below are unaffected)")
    if _report(outcome.results, dry_run=args.dry_run):
        raise SystemExit(1)  # surface partial failure non-silently (the daily discipline)


if __name__ == "__main__":
    main()
