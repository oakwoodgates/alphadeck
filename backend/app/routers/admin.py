"""The Admin ops surface: reads over the cron's own instrumentation, plus operator-triggered runs.

The status and history reads use the calls log's MAX(asof), the run-of-record artifacts
(``data/cron_runs/``) and the schedule math. ``POST /run-daily`` fires the live daily pass only on
an explicit click; reads may poll, the trigger never does. Staleness is measured against the last
expected scheduled run (``pipeline/schedule.py``), so a weekend never reads stale, and a bad last
run is its own ``unhealthy`` verdict.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app import warm_hook
from app.auth import CurrentUser, require_super_admin
from app.company_list_conflicts import (
    conflicts_out,
    conflicts_unreadable,
    scan_unread,
    standing_renames_out,
)
from app.deps import get_conn
from app.errors import RETRY_AFTER_S, fail
from app.oauth import store as oauth_store
from app.routers.admin_price_feed import massive_ref_out, price_repairs_out
from app.routers.admin_splits import count_needs_review as splits_needs_review_count
from app.schemas_api import (
    AdminArrivedCloseOut,
    AdminAuditCheckOut,
    AdminCronOut,
    AdminEditionsCutOut,
    AdminEditionsNightlyOut,
    AdminFundamentalsRefreshOut,
    AdminLateOnlyNightOut,
    AdminMasterRefreshOut,
    AdminMissingCloseOut,
    AdminMissingClosesOut,
    AdminNightlyCompanyOut,
    AdminNightlyIssuesOut,
    AdminNightlyNonSessionOut,
    AdminNightlyPassengerOut,
    AdminNightlySkipOut,
    AdminNightlyStepOut,
    AdminNoSecFactsCompanyOut,
    AdminNoSecFactsOut,
    AdminOAuthClientsOut,
    AdminPartialNightOut,
    AdminPassengerFailureOut,
    AdminPlatformExtractionOut,
    AdminPriceRepairsOut,
    AdminReconstructedNightOut,
    AdminRecordOut,
    AdminRunEnvOut,
    AdminRunJobRef,
    AdminRunJobStatus,
    AdminRunOut,
    AdminRunsOut,
    AdminSplitDefectOut,
    AdminSplitOut,
    AdminSplitSettledOut,
    AdminStaleTapeOut,
    AdminStatusOut,
    AdminStatusPart,
    AdminTapeCrosscheckOut,
    AdminTapeCrosscheckRowOut,
    AdminTapeOut,
    AdminUnfinishedRunOut,
    BackupCreateIn,
    BackupJobRef,
    BackupJobStatus,
    BackupOut,
    BackupsOut,
)
from domain.feed_kinds import PRICE, StaleFeedLabel, feed_kind, stale_feed_bits
from domain.insider_amendments import page_text
from domain.insider_holds import page_bit as insider_holds_bit
from domain.market_time import market_now, market_tz
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from domain.trading_days import why_not_a_session
from notify import HealthEvent, fundamentals_bit, split_called_off_bit
from notify.escape import one_line
from pipeline import data_flags as flags_reader
from pipeline import (
    edition_run_log,
    extraction_run_log,
    failed_steps,
    nightly_issues,
    skip_list,
)
from pipeline import fundamentals_failures as fund_failures
from pipeline.backup import BackupInfo, complete_through, list_backups, run_backup
from pipeline.backup_job import BackupRunInFlight, start_backup_job
from pipeline.backup_job import get_job as get_backup_job
from pipeline.bounded_pass import run_admin_pass
from pipeline.cron_run_log import (
    RUN_STATUS_CRASHED,
    RUN_STATUS_RUNNING,
    carried_inventory,
    is_finished,
    latest_run_block,
    list_run_logs,
    run_status,
)
from pipeline.daily import ThesisRunResult, assess_health
from pipeline.daily_job import DailyRunInFlight, get_job, start_daily_job
from pipeline.detect_splits import called_off_new_labels_of as split_called_off_new_labels
from pipeline.edgar_coverage import EdgarCoverage
from pipeline.insider_amendment_scan import new_labels_of as amendment_new_labels
from pipeline.insider_amendment_scan import new_more_of as amendment_new_more
from pipeline.insider_hold_scan import new_labels_of as hold_new_labels
from pipeline.insider_hold_scan import new_more_of as hold_new_more
from pipeline.massive_reread import KEY as MASSIVE_REREAD_KEY
from pipeline.massive_reread import reread_line
from pipeline.missing_closes import (
    filled_line,
    filled_night_line,
    short_night_line,
    standing_filled_night,
    standing_short_night,
)
from pipeline.missing_closes import loud_lines as missing_close_loud_lines
from pipeline.missing_closes import quiet_line as missing_close_quiet_line
from pipeline.night_coverage import NightCoverage, read_night_coverage
from pipeline.populate_master import JOB as MASTER_JOB
from pipeline.populate_master import (
    latest_finished_master_run,
    latest_master_run,
    refresh_problems,
    run_date,
)
from pipeline.run_files import NoReadableRun, UnreadFile, readable, unsaved_at
from pipeline.run_lock import probe_pass_lock
from pipeline.schedule import (
    expected_runs_behind,
    last_expected_asof,
    missed_asofs,
    parse_run_at,
    scheduled_window,
)
from pipeline.split_basis import new_labels_of as split_new_labels
from pipeline.successor_cik import new_labels_of as successor_new_labels
from pipeline.tape_crosscheck import agree_count as crosscheck_agree_count
from pipeline.tape_crosscheck import disagree_line as crosscheck_disagree_line
from pipeline.tape_crosscheck import earlier_line as crosscheck_earlier_line
from pipeline.tape_crosscheck import earlier_rows as crosscheck_earlier_rows
from pipeline.tape_crosscheck import quiet_line as crosscheck_quiet_line
from pipeline.tape_crosscheck import stale_lines as crosscheck_stale_lines
from repositories import (
    calls_repo,
    editions_repo,
    fundamentals_set_aside_repo,
    insider_hold_repo,
)
from scoreboard.late import late_only_nights
from securities import master

router = APIRouter(prefix="/admin", tags=["admin"])
_log = logging.getLogger(__name__)

# The benign marker (mirrors HealthEvent.label's wording): a --no-live withhold is a dev-run note, not
# an alarm — the cron verdict must not read "unhealthy" because someone hand-ran a cache-only pass.
_BENIGN_MARK = "not an error"


def _now() -> datetime:
    """The market wall clock (``domain/market_time.market_now``, tz-aware); a seam so tests pin the
    clock. A test may pin it naive: readers that need tz-aware time attach the market tz."""
    return market_now()


def _problems(health: HealthEvent | None) -> list[str]:
    """The health event decomposed into per-problem lines (alarms first, the benign no-live note last —
    ``HealthEvent.label``'s own order and wording, kept in step with it); ``[]`` for a clean run."""
    if health is None:
        return []
    out: list[str] = []
    # never on an artifact (a crashed pass writes none); kept in step with the label anyway
    if health.crashed:
        out.append(f"PASS CRASHED — {health.crashed}")
    if health.frozen:
        out.append(health.frozen_line)  # the page's own wording (attempted vs completed)
    if health.withheld_failure:
        out.append(f"{health.withheld_failure} call(s) WITHHELD — TOTAL INGEST FAILURE")
    if health.errored:
        out.append(f"{health.errored} thesis error(s)")
    # the shared-input alarms (a stale SPY/IWM tape silently degrades benchmark_rs for every call
    # that night). NOT benign: these make the cron verdict unhealthy.
    if health.benchmark_leg_failed:
        out.append("BENCHMARK REFRESH LEG FAILED — the SPY/IWM tape did not refresh tonight")
    if health.benchmark_errors:
        out.append(
            f"{health.benchmark_errors} benchmark refresh error(s) — benchmark_rs read a stale tape"
        )
    # a FAILED self-audit check is a real alarm (the night's record is not what the pass claims)
    out.extend(f"SELF-AUDIT FAILED — {line}" for line in health.audit_failed)
    # a newly failing name is BENIGN for the verdict (the thesis still recorded) but shows on the
    # run row; the known-failing ones are a quiet count, not here
    if health.name_errors_new:
        out.append(
            f"{len(health.name_errors_new)} name(s) newly failing to ingest: "
            f"{', '.join(health.name_errors_new)} — the thesis still recorded, {_BENIGN_MARK} in this run"
        )
    # the fundamentals refresh (a passenger: the call recorded): companies failing two passes running and theses
    # whose whole step newly raised, benign-marked; the page's own words (`fundamentals_bit`)
    if (
        health.fundamentals_failed_new
        or health.fundamentals_thesis_errors_new
        or health.fundamentals_missing_new
    ):
        words = fundamentals_bit(
            health.fundamentals_failed_new,
            None,
            health.fundamentals_thesis_errors_new,
            health.fundamentals_missing_new,
        )
        out.append(f"{words}, {_BENIGN_MARK} in this run")
    if health.withheld_no_live:
        out.append(
            f"{health.withheld_no_live} call(s) withheld — no-live "
            f"(a cache-only run, {_BENIGN_MARK})"
        )
    # a newly stale FEED, one line per feed kind from the shared `stale_feed_bits` so this row and
    # the notifier's page cannot drift. Benign-marked: the cron did its job, the feed has a gap to
    # repair, and an `unhealthy` chip for a renamed ticker would teach the operator to ignore the
    # chip.
    out.extend(
        f"{bit} — a feed gap to repair, {_BENIGN_MARK} in this run"
        for bit in stale_feed_bits(health.tape_stale_new)
    )
    # a NEW split-basis defect: a vendor tape defect (flag only, the call is unchanged), so
    # benign-marked like a stale feed; the standing inventory lives on the split-basis panel
    # (`split_defects`).
    if health.split_defects_new:
        out.append(
            f"{len(health.split_defects_new)} NEW split-basis defect(s): "
            f"{', '.join(health.split_defects_new)} — a vendor tape defect, flag only, {_BENIGN_MARK} "
            "in this run"
        )
    # a filing NEWLY calls off a listed split: display only (the steward settles it on the Splits
    # panel), so benign-marked; the page's own words (`split_called_off_bit`)
    if health.split_called_off_new:
        out.append(
            f"{split_called_off_bit(health.split_called_off_new)}, {_BENIGN_MARK} in this run"
        )
    # a member NEWLY found filing under a successor CIK: a data gap the steward's Adopt repairs, so
    # benign-marked (the standing list lives on the Price feed repairs panel)
    if health.successor_cik_new:
        out.append(
            f"{len(health.successor_cik_new)} name(s) now file under a NEW CIK: "
            f"{', '.join(health.successor_cik_new)} — Adopt or link on the Price feed repairs panel, "
            f"{_BENIGN_MARK} in this run"
        )
    # a Form 4/A NEWLY owed a person's decision, not a cron fault, so benign-marked (the standing
    # list lives on the Insider amendments panel)
    if health.insider_amendments_new or health.insider_amendments_more:
        n = len(health.insider_amendments_new) + health.insider_amendments_more
        out.append(
            f"{n} Form 4/A amendment(s) newly owed a decision: "
            f"{page_text(health.insider_amendments_new, health.insider_amendments_more)} — decide on the "
            f"Insider amendments panel, {_BENIGN_MARK} in this run"
        )
    # insider rows NEWLY held (the filing's transaction date cannot be true): a filer's typo, not a
    # cron fault, so benign-marked
    if health.insider_holds_new or health.insider_holds_more:
        out.append(
            f"{insider_holds_bit(health.insider_holds_new, health.insider_holds_more)}, "
            f"{_BENIGN_MARK} in this run"
        )
    return out


def _timings_headline(payload: dict) -> tuple[float | None, str | None, float | None]:
    """``(whole-pass seconds, slowest leg, its seconds)`` off the artifact's ``timings`` block,
    each ``None`` when absent or malformed. Lenient: a measurement must never make a run row
    unparseable."""
    t = payload.get("timings")
    if not isinstance(t, dict):
        return None, None, None
    total = t.get("total_s")
    total_s = float(total) if isinstance(total, (int, float)) else None
    legs = t.get("legs")
    timed_legs = (
        [(str(k), float(v)) for k, v in legs.items() if isinstance(v, (int, float))]
        if isinstance(legs, dict)
        else []
    )
    if not timed_legs:
        return total_s, None, None
    leg, secs = min(timed_legs, key=lambda kv: (-kv[1], kv[0]))  # the slowest; ties by name
    return total_s, leg, secs


def _admin_run_out(payload: dict) -> AdminRunOut:
    """One parsed run-of-record payload -> the wire row. A missing or malformed core key raises
    and the caller skips it; later keys use ``.get`` so older artifacts parse. ``healthy`` and
    ``problems`` are ``assess_health``'s, matching the verdict the run paged on, plus a night short
    of closes (never paged). An unfinished pass raises ``ValueError``: it would read as clean."""
    if not is_finished(payload):
        raise ValueError(f"not a finished pass (status {run_status(payload)!r})")
    asof = date.fromisoformat(payload["asof"])
    allow_live = payload["mode"] == "live"
    catch_up = bool(payload.get("catch_up", False))
    # re-derive the benchmark alarm from the artifact, so the history's verdict matches what the run
    # paged (an artifact without these keys reads clean, not broken).
    benchmark_errors = int(payload.get("benchmark_errors") or 0)
    benchmark_leg_failed = bool(payload.get("benchmark_leg_failed", False))
    # the night's newly-stale entries, re-read so the history shows the same per-feed page this run
    # emitted. Two shapes on disk: {kind, label} objects and bare strings, which are price entries.
    tape_stale_new = tuple(
        (
            StaleFeedLabel(kind=str(x.get("kind") or PRICE.key), label=str(x.get("label") or ""))
            if isinstance(x, dict)
            else StaleFeedLabel(kind=PRICE.key, label=str(x))
        )
        for x in (payload.get("tape_stale_new") or ())
    )
    # read with .get: an artifact without the key reads as "not recorded", never as an alarm and
    # never as an unparseable row.
    name_errors_new = tuple(
        f"{e.get('ticker') or e.get('security_id')} ({e.get('leg')})"
        for e in (payload.get("name_errors_new") or ())
        if isinstance(e, dict)
    )
    audit = [
        AdminAuditCheckOut(
            check=str(a.get("check") or ""),
            ok=a.get("ok") if isinstance(a.get("ok"), bool) else None,
            detail=str(a.get("detail") or ""),
        )
        for a in (payload.get("audit") or ())
        if isinstance(a, dict)
    ]
    audit_failed = tuple(f"{a.check}: {a.detail}" for a in audit if a.ok is False)
    # the night's NEW split-basis defects, re-read so the history shows the same page this run
    # emitted
    split_defects_new = split_new_labels(payload)
    # and the listed splits a filing NEWLY called off (the labels as that night paged them)
    split_called_off_new = split_called_off_new_labels(payload)
    env_raw = payload.get("env")
    env = AdminRunEnvOut.model_validate(env_raw) if isinstance(env_raw, dict) else None
    results = [
        ThesisRunResult(
            thesis_id=UUID(t["id"]),
            name=str(t.get("name") or ""),
            recorded=t.get("recorded"),
            transition=t.get("transition"),
            error=t.get("error"),
            edgar_fetches=int(t.get("edgar_fetches") or 0),
            # absent on an older artifact (None), which `assess_health` judges by attempted fetches
            edgar_fetches_completed=_count_or_none(t.get("edgar_fetches_completed")),
            withheld_reason=t.get("withheld_reason"),
            skipped=t.get("skipped") if isinstance(t.get("skipped"), str) else None,
        )
        for t in payload["theses"]
    ]
    health = assess_health(
        results,
        asof=asof,
        allow_live=allow_live,
        catch_up=catch_up,
        benchmark_errors=benchmark_errors,
        benchmark_leg_failed=benchmark_leg_failed,
        tape_stale_new=tape_stale_new,
        name_errors_new=name_errors_new,
        audit_failed=audit_failed,
        split_defects_new=split_defects_new,
        split_called_off_new=split_called_off_new,
        # re-derive the successor-CIK page, so the history shows the same page the run emitted
        successor_cik_new=successor_new_labels(payload),
        # re-derive the Form 4/A page, so the history shows the same page the run emitted
        insider_amendments_new=amendment_new_labels(payload),
        insider_amendments_more=amendment_new_more(payload),
        # re-derive the held-insider-rows page, so the history shows the same page the run emitted
        insider_holds_new=hold_new_labels(payload),
        insider_holds_more=hold_new_more(payload),
        # the RATIO FLOOR, re-judged with the coverage AND the floor this pass recorded (None on an artifact
        # written before the floor existed — that night keeps the rule it was paged under)
        edgar_coverage=EdgarCoverage.from_payload(payload),
        # the fundamentals refresh's page item as the pass saved it (labels and a count; absent = nothing paged)
        fundamentals_failed_new=tuple(
            str(x) for x in (payload.get("fundamentals_failed_new") or ()) if x
        ),
        fundamentals_thesis_errors_new=_count_or_none(payload.get("fundamentals_thesis_errors_new"))
        or 0,
        fundamentals_missing_new=tuple(
            str(x) for x in (payload.get("fundamentals_missing_new") or ()) if x
        ),
    )
    problems = _problems(health)
    closes = payload.get("missing_closes")
    short_night = short_night_line(closes) if isinstance(closes, Mapping) else None
    if short_night:
        problems.insert(0, short_night)
    summary = payload["summary"]
    pass_total_s, top_leg, top_leg_s = _timings_headline(payload)
    passengers, passengers_unread = _passenger_failures_out(payload)
    return AdminRunOut(
        ran_at=str(payload["started_at"]),
        finished_at=str(payload["finished_at"]),
        duration_s=float(payload["duration_s"]),
        asof=asof,
        mode=str(payload["mode"]),
        theses=int(summary["theses"]),
        appended=int(summary["appended"]),
        unchanged=int(summary["unchanged"]),
        withheld=int(summary["withheld"]),
        errored=int(summary["errored"]),
        transitions=int(summary["transitions"]),
        skipped=int(summary.get("skipped") or 0),
        edgar_fetches=int(payload["edgar_fetches"]),
        # the COMPLETED fetches the freeze verdict reads; null on an artifact without the key
        edgar_fetches_completed=_count_or_none(payload.get("edgar_fetches_completed")),
        healthy=health is None and short_night is None,
        problems=problems,
        catch_up=catch_up,
        code_sha=payload.get("code_sha") if isinstance(payload.get("code_sha"), str) else None,
        config_hash=(
            payload.get("config_hash") if isinstance(payload.get("config_hash"), str) else None
        ),
        run_kind=payload.get("run_kind") if isinstance(payload.get("run_kind"), str) else None,
        env=env,
        audit=audit,
        name_errors_new=list(name_errors_new),
        name_errors_known=int(payload.get("name_errors_known") or 0),
        split_defects_new=list(split_defects_new),
        split_called_off_new=list(split_called_off_new),
        pass_total_s=pass_total_s,
        top_leg=top_leg,
        top_leg_s=top_leg_s,
        fundamentals_refresh=_fundamentals_refresh_out(payload),
        passenger_failures=passengers,
        passenger_failures_unreadable=passengers_unread,
    )


def _passenger_failures_out(payload: dict) -> tuple[list[AdminPassengerFailureOut], int]:
    """``(the passenger legs that failed on the pass, the rows that could not be read)`` off the artifact's
    ``passenger_failures`` block, amended after the legs ran. An absent block reads as nothing; a malformed row is
    counted, never an unparseable run row."""
    block = payload.get("passenger_failures")
    legs = block.get("legs") if isinstance(block, dict) else None
    out: list[AdminPassengerFailureOut] = []
    unread = 0
    for x in legs if isinstance(legs, list) else []:
        if not isinstance(x, dict) or not x.get("leg"):
            unread += 1
            continue
        samples = x.get("samples")
        out.append(
            AdminPassengerFailureOut(
                leg=str(x["leg"]),
                raised=bool(x.get("raised")),
                error=str(x["error"]) if x.get("error") else None,
                errors=_count_or_none(x.get("errors")) or 0,
                samples=[str(s) for s in samples] if isinstance(samples, list) else [],
            )
        )
    return out, unread


def _fundamentals_refresh_out(payload: dict) -> AdminFundamentalsRefreshOut | None:
    """The fundamentals refresh's counts off the artifact: never a ``problems`` line, never the verdict (the
    refresh is a passenger). ``None`` when the pass did not evaluate it (``--no-live``, or written before the key).
    """
    if not payload.get("fundamentals_evaluated"):
        return None
    failures = payload.get("fundamentals_failures")
    rows = [f for f in failures if isinstance(f, dict)] if isinstance(failures, list) else []
    return AdminFundamentalsRefreshOut(
        new=sum(1 for f in rows if f.get("first", True)),
        known=sum(1 for f in rows if not f.get("first", True)),
        thesis_errors=sum(
            1
            for t in (payload.get("theses") or ())
            if isinstance(t, dict) and t.get("fundamentals_error")
        ),
    )


def _count_or_none(v: object) -> int | None:
    """A stored count, or None when the artifact does not carry it (an older artifact) — never a coerced
    0, which would read "measured: nothing" where nothing was measured. A bool is not a count."""
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _threshold(doc: dict, key: str, live: int) -> int:
    """One threshold off the artifact, falling back to the live setting only when the artifact does
    not carry it. A stored 0 is real (that feed's monitor was disabled for the pass), so it must not
    fall through to today's setting."""
    v = doc.get(key)
    return int(v) if isinstance(v, int) and not isinstance(v, bool) else live


class _NameGuard:
    """A thesis name belongs to its workspace: the super admin sees another workspace's card only
    as ids. ``label`` returns the name for a card in the caller's own workspace, else ``workspace
    <8 hex> · thesis <8 hex>``; a card not found reads as ids with workspace ``unknown``. One
    read of ``thesis`` per instance."""

    def __init__(self, conn: psycopg.Connection | None, workspace: UUID | None) -> None:
        self._workspace = workspace
        self._owner: dict[UUID, UUID] = {}
        if conn is not None:
            with conn.cursor() as cur:
                cur.execute("SELECT id, tenant_id FROM thesis")
                self._owner = {r["id"]: r["tenant_id"] for r in cur.fetchall()}

    def label(self, thesis_id: UUID | str | None, name: str) -> str:
        try:
            tid = thesis_id if isinstance(thesis_id, UUID) else UUID(str(thesis_id))
        except (ValueError, TypeError):  # quiet: the label shows the start of the id as written
            return f"thesis {str(thesis_id)[:8]}"
        owner = self._owner.get(tid)
        if owner is not None and owner == self._workspace:
            return name
        ws = str(owner)[:8] if owner is not None else "unknown"
        return f"workspace {ws} · thesis {str(tid)[:8]}"


def _tape_out(payloads: list[dict], names: _NameGuard | None = None) -> AdminTapeOut | None:
    """The feed freshness panel (price tapes, fund shares) from the run artifacts, not a DB scan,
    so "stale" means what the page fired on. ``None``: no pass has evaluated recency; raises on a pass
    with no readable date. Rows dedup by ``kind`` + ``security_id``; a closed or ticker-less row is kept
    (invariant #9); a malformed one is counted in ``unreadable``.
    """
    settings = get_settings()
    inv = carried_inventory(payloads, evaluated_key="tape_evaluated")
    if inv is not None:
        doc = inv.newest
        traded, massive_unread = _massive_traded(doc)
        rows: dict[str, AdminStaleTapeOut] = {}
        unread: set[str] = set()  # by content: one bad row under two cards is one
        for t in inv.entries():
            for s in t.get("tape_stale") or []:
                try:
                    kind = feed_kind(s.get("kind")).key
                    key = f"{kind}:{s['security_id']}"
                    if key in rows:
                        continue  # quiet: same feed + security under a second thesis, one dead feed
                    rows[key] = AdminStaleTapeOut(
                        security_id=UUID(str(s["security_id"])),
                        ticker=s.get("ticker"),
                        edge=date.fromisoformat(s["edge"]) if s.get("edge") else None,
                        thesis=(
                            names.label(t.get("id"), str(t.get("name") or ""))
                            if names is not None
                            else str(t.get("name") or "")
                        ),
                        kind=kind,
                        # the delisting classification: a date here reclassifies the row from "stale
                        # — repair" to "closed — stopped trading <date>" (an older artifact lacks
                        # the key and reads None — a plain stale-repair row, the correct reading).
                        closed_at=(
                            date.fromisoformat(s["closed_at"]) if s.get("closed_at") else None
                        ),
                        # the rename marker + EDGAR's current symbols, display only (an older
                        # artifact lacks both keys and reads not-renamed / null).
                        renamed=bool(s.get("renamed")),
                        edgar_tickers=(
                            [str(x) for x in s["edgar_tickers"]]
                            if isinstance(s.get("edgar_tickers"), list)
                            else None
                        ),
                        # never priced (neither closed nor renamed) / acknowledged by the steward;
                        # an older artifact lacks both and reads false
                        unpriceable=bool(s.get("unpriceable")),
                        acknowledged=bool(s.get("acknowledged")),
                        # the same pass's Massive.com cross-check: this symbol traded that session
                        **(traded.get(str(s["security_id"]), {}) if kind == PRICE.key else {}),
                        # what Massive.com says of the symbol (evidence; an older artifact reads
                        # null)
                        massive_ref=(
                            massive_ref_out(s.get("massive_ref")) if kind == PRICE.key else None
                        ),
                    )
                except Exception:  # noqa: BLE001 — one malformed row never blanks the panel
                    unread.add(repr(s))
                    continue
        # the newly-stale entries are {kind, label} objects or bare strings. Either way this field
        # is the LABELS — stringifying the objects would put raw dicts on the wire.
        newly = [
            str(x.get("label") or "") if isinstance(x, dict) else str(x)
            for x in (doc.get("tape_stale_new") or [])
        ]
        return AdminTapeOut(
            asof=date.fromisoformat(doc["asof"]),
            ran_at=str(doc["started_at"]),
            stale_days=_threshold(doc, "tape_stale_days", settings.tape_stale_days),
            fund_shares_stale_days=_threshold(
                doc, "fund_shares_stale_days", settings.fund_shares_stale_days
            ),
            unreadable=len(unread) + inv.unreadable,
            massive_unreadable=massive_unread,
            stale=list(rows.values()),
            newly_stale=newly,
        )
    return None


def _massive_traded(doc: Mapping) -> tuple[dict[str, dict], int]:
    """``({security_id: {massive_traded, massive_close}}, unread rows)`` for each open stale price row the
    pass's Massive.com cross-check found TRADED that session (``tape_crosscheck.stale_traded``); ``({}, 0)`` for
    an artifact without the block or a check that did not run."""
    block = doc.get("tape_crosscheck")
    out: dict[str, dict] = {}
    unread = 0
    if not isinstance(block, Mapping) or not block.get("evaluated"):
        return out, unread
    for r in block.get("stale_traded") or ():
        try:
            out[str(UUID(str(r["security_id"])))] = {
                "massive_traded": date.fromisoformat(str(r["session"])),
                "massive_close": float(r["close"]),
            }
        except Exception:  # noqa: BLE001 — one malformed row never blanks the panel
            unread += 1
            continue
    return out, unread


_CROSS_KINDS = ("disagree", "vendor_gap", "no_trade", "unmapped")


def _crosscheck_row(
    kind: str, r: Mapping, *, session: date | None, earlier: bool = False
) -> AdminTapeCrosscheckRowOut:
    """One artifact cross-check row (``CrossRow.to_json``) as the wire row; raises on a malformed row."""

    def num(v: object) -> float | None:
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    return AdminTapeCrosscheckRowOut(
        security_id=UUID(str(r["security_id"])),
        ticker=r.get("ticker") if isinstance(r.get("ticker"), str) else None,
        kind=kind,
        symbol=r.get("symbol") if isinstance(r.get("symbol"), str) else None,
        ours=num(r.get("ours")),
        massive=num(r.get("massive")),
        first_massive=num(r.get("first_raw")),
        volume=num(r.get("volume")),
        ratio=num(r.get("ratio")),
        split_shaped=bool(r.get("split_shaped")),
        split=r.get("split") if isinstance(r.get("split"), str) else None,
        otc=bool(r.get("otc")),
        by_quote=bool(r.get("by_quote")),
        session=session,
        earlier=earlier,
    )


def _crosscheck_out(doc: Mapping | None) -> AdminTapeCrosscheckOut | None:
    """The pass's Massive.com tape cross-check block (``pipeline/tape_crosscheck.py``); the lines
    are the module's own builders, so the page and the cron log say the same thing. ``None`` = an artifact written before the check; a malformed block is ``status`` ``unreadable``
    with an ``error``, and a malformed row is counted in ``unreadable``."""
    block = doc.get("tape_crosscheck") if isinstance(doc, Mapping) else None
    if block is None:
        return None
    if not isinstance(block, Mapping):
        return _crosscheck_unreadable("the run's record of it is damaged")
    try:
        session = date.fromisoformat(block["session"]) if block.get("session") else None
        rows: list[AdminTapeCrosscheckRowOut] = []
        unread = 0
        for kind in _CROSS_KINDS:
            got, bad = _rows(
                block.get(kind), lambda r, k=kind: _crosscheck_row(k, r, session=session)
            )
            rows.extend(got)
            unread += bad
        earlier, earlier_unread = _rows(
            crosscheck_earlier_rows(block),
            lambda r: _crosscheck_row(
                str(r["kind"]), r, session=date.fromisoformat(str(r["session"])), earlier=True
            ),
        )
        count = {k: len(block.get(k) or []) for k in _CROSS_KINDS}
        return AdminTapeCrosscheckOut(
            session=session,
            status=str(block.get("status") or "not_run"),
            note=block.get("note") if isinstance(block.get("note"), str) else None,
            error=block.get("error") if isinstance(block.get("error"), str) else None,
            massive_status=(
                block.get("massive_status")
                if isinstance(block.get("massive_status"), str)
                else None
            ),
            tolerance=(
                float(block["tolerance"])
                if isinstance(block.get("tolerance"), (int, float))
                else None
            ),
            judged=int(block.get("judged") or 0),
            compared=int(block.get("compared") or 0),
            agree=crosscheck_agree_count(block),
            **{
                k: int(block.get(k) or 0)
                for k in (
                    "by_quote",
                    "one_source",
                    "no_close",
                    "massive_unreadable",
                    "quote_unreadable",
                )
            },
            **count,
            line=crosscheck_quiet_line(block),
            disagree_line=crosscheck_disagree_line(block),
            stale_lines=crosscheck_stale_lines(block),
            earlier=len(earlier) + earlier_unread,
            earlier_line=crosscheck_earlier_line(block),
            earlier_error=(
                block.get("carried_error") if isinstance(block.get("carried_error"), str) else None
            ),
            rows=[*rows, *earlier],
            unreadable=unread + earlier_unread,
            carried_unreadable=_count_or_none(block.get("carried_unreadable")) or 0,
        )
    except Exception as e:  # noqa: BLE001  # quiet: the page shows this error in place of the check
        return _crosscheck_unreadable(f"{type(e).__name__}: {e}"[:200])


def _crosscheck_unreadable(why: str) -> AdminTapeCrosscheckOut:
    """The cross-check whose stored block could not be read: loud, never the quiet "no check on this pass"."""
    return AdminTapeCrosscheckOut(
        status="unreadable",
        error=why,
        line=f"Massive.com cross-check · the last pass's result could not be read: {why}",
    )


def _split_row(d: Mapping) -> dict:
    """One artifact split row (``SplitDefect.to_json``) as the panel's fields; raises on a malformed row."""
    return {
        "security_id": UUID(str(d["security_id"])),
        "ticker": d.get("ticker"),
        "kind": str(d["kind"]),
        "dates": [date.fromisoformat(x) for x in d.get("dates") or []],
        "factor": float(d["factor"]),
        "events": int(d.get("events") or 0),
    }


def _split_out(payloads: list[dict]) -> AdminSplitOut | None:
    """The split-basis panel from the artifacts (no DB query): the newest live, finished one whose
    scan evaluated. ``error``: a newer scan failed. ``None``: no pass has scanned; raises when one has
    and none reads. A malformed row is counted in ``unreadable``; an absent ``split_settled`` reads as
    nothing settled."""
    newest_error: str | None = None
    seen_live = False
    newer_unreadable = 0
    for doc in payloads:
        if doc.get("mode") != "live" or "split_evaluated" not in doc or not is_finished(doc):
            continue  # quiet: not a finished live pass that scanned; an older one answers
        if not doc.get("split_evaluated"):
            if not seen_live and doc.get("split_error"):
                newest_error = str(doc["split_error"])
            seen_live = True
            continue  # quiet: the newest failed scan's error is shown on the panel
        unread = 0
        rows: list[AdminSplitDefectOut] = []
        for d in doc.get("split_defects") or []:
            try:
                rows.append(AdminSplitDefectOut(**_split_row(d)))
            except Exception:  # noqa: BLE001 — one malformed row never blanks the panel
                unread += 1
                continue
        settled: list[AdminSplitSettledOut] = []
        for d in doc.get("split_settled") or []:
            try:
                settled.append(
                    AdminSplitSettledOut(**_split_row(d), reason=str(d.get("reason") or ""))
                )
            except Exception:  # noqa: BLE001 — one malformed row never blanks the panel
                unread += 1
                continue
        try:
            return AdminSplitOut(
                asof=date.fromisoformat(doc["asof"]),
                ran_at=str(doc["started_at"]),
                window_days=int(doc.get("split_window_days") or 0),
                defects=rows,
                settled=settled,
                newly_flagged=list(split_new_labels(doc)),
                error=newest_error,
                unreadable=unread,
                newer_unreadable=newer_unreadable,
            )
        except Exception:  # noqa: BLE001 — a malformed artifact is counted, an older one answers
            newer_unreadable += 1
            continue
    if newer_unreadable:
        raise NoReadableRun("every scan's record is unreadable")
    return None


def _missing_close_row(m: Mapping) -> AdminMissingCloseOut:
    """One artifact missing-close row (``MissingClose.to_json``) as the wire row; raises on a malformed row."""
    return AdminMissingCloseOut(
        security_id=UUID(str(m["security_id"])),
        ticker=m.get("ticker") if isinstance(m.get("ticker"), str) else None,
        session=date.fromisoformat(str(m["session"])),
        edge=date.fromisoformat(str(m["edge"])) if m.get("edge") else None,
        reason=str(m.get("reason") or "no_bar"),
        error=m.get("error") if isinstance(m.get("error"), str) else None,
        loud=bool(m.get("loud")),
        usual_late=bool(m.get("usual_late")),
        late_nights=int(m.get("late_nights") or 0),
        judged_nights=int(m.get("judged_nights") or 0),
        otc=bool(m.get("otc")),
    )


def _rows(raw: object, build) -> tuple[list, int]:
    """``(each artifact row through build, the malformed ones counted)``: one never blanks the panel."""
    out = []
    unread = 0
    for m in raw if isinstance(raw, list) else ():
        try:
            out.append(build(m))
        except Exception:  # noqa: BLE001 — one malformed row never blanks the flag
            unread += 1
            continue
    return out, unread


def _arrived_close_row(a: Mapping) -> AdminArrivedCloseOut:
    """One artifact late-arrived close as the wire row; raises on a malformed row."""
    return AdminArrivedCloseOut(
        security_id=UUID(str(a["security_id"])),
        ticker=a.get("ticker") if isinstance(a.get("ticker"), str) else None,
        session=date.fromisoformat(str(a["session"])),
        lag_h=float(a["lag_h"]),
        otc=bool(a.get("otc")),
    )


def _missing_closes_out(payloads: list[dict]) -> AdminMissingClosesOut | None:
    """The missing-closes flag from the artifacts (no DB query): the newest finished, live one whose
    check evaluated. ``error``: a newer check failed; the rows stay the last evaluated pass's. ``crosscheck``
    is always the newest finished live pass's own. ``None``: no live pass has run the check; raises when one has
    and none reads. ``pipeline/missing_closes.py`` words the lines."""
    crosscheck = _crosscheck_out(
        next((d for d in payloads if d.get("mode") == "live" and is_finished(d)), None)
    )
    error: str | None = None
    newer_unreadable = 0
    for doc in payloads:
        if doc.get("mode") != "live" or not is_finished(doc):
            continue  # quiet: a cache-only or unfinished pass judges no close
        block = doc.get("missing_closes")
        if not isinstance(block, Mapping):
            continue  # quiet: the pass was written before this check existed
        if not block.get("evaluated"):
            if error is None and block.get("error"):
                error = str(block["error"])
            continue  # quiet: the newest failure is shown beside an older pass's rows
        missing, missing_unread = _rows(block.get("missing"), _missing_close_row)
        still, still_unread = _rows(block.get("still_missing"), _missing_close_row)
        arrived, arrived_unread = _rows(block.get("arrived"), _arrived_close_row)
        try:
            return AdminMissingClosesOut(
                asof=date.fromisoformat(doc["asof"]),
                ran_at=str(doc["started_at"]),
                session=date.fromisoformat(block["session"]) if block.get("session") else None,
                is_session=bool(block.get("is_session")),
                judged=int(block.get("judged") or 0),
                line=missing_close_quiet_line(block),
                missing=missing,
                still_missing=still,
                loud_lines=missing_close_loud_lines(block),
                arrived=arrived,
                filled_line=filled_line(block),
                filled_loud=filled_night_line(block) is not None,
                reread_line=reread_line(doc.get(MASSIVE_REREAD_KEY)),
                error=error,
                unreadable=missing_unread
                + still_unread
                + arrived_unread
                + (_count_or_none(block.get("carried_unreadable")) or 0),
                crosscheck=crosscheck,
                newer_unreadable=newer_unreadable,
            )
        except Exception:  # noqa: BLE001 — a malformed artifact is counted, an older one answers
            newer_unreadable += 1
            continue
    if error is not None:
        newest = next(
            (d for d in payloads if d.get("mode") == "live" and is_finished(d) and "asof" in d),
            None,
        )
        if newest is not None:
            return AdminMissingClosesOut(
                asof=date.fromisoformat(newest["asof"]),
                ran_at=str(newest["started_at"]),
                line="Closing prices · not checked — the check could not run on the last pass",
                error=error,
                crosscheck=crosscheck,
                newer_unreadable=newer_unreadable,
            )
    if newer_unreadable:
        raise NoReadableRun("every check's record is unreadable")
    return None


def _short_sha(sha: str) -> str:
    return sha[:12]


# When THIS backend process started — the seam the sha comparison reads (tests pin it).
_PROCESS_STARTED_AT = datetime.now(timezone.utc)


def _backend_started_at() -> datetime:
    return _PROCESS_STARTED_AT


def _started(doc: dict) -> datetime | None:
    try:
        s = datetime.fromisoformat(str(doc["started_at"]))
    except (KeyError, TypeError, ValueError):
        return None  # quiet: the pass then counts as past its timeout, never as one in flight
    return s if s.tzinfo is not None else None


def _identity_alarms(payloads: list[dict], backend_sha: str | None) -> tuple[list[str], str | None]:
    """The run-identity alarms off the run artifacts: ``(alarms, cron_sha)``. The newest cron pass's
    ``code_sha`` must be known and equal this backend's, compared only when that pass started after
    this process did. The newest live pass with an ``env`` must not use ``LogNotifier`` or lack a
    user agent (this backend cannot see the sidecar's environment)."""
    alarms: list[str] = []
    cron_doc = next((d for d in payloads if d.get("run_kind") == "cron" and "code_sha" in d), None)
    cron_sha: str | None = None
    if cron_doc is not None:
        raw = cron_doc.get("code_sha")
        cron_sha = raw if isinstance(raw, str) and raw.strip() else None
        when = f"asof {cron_doc.get('asof')}"
        started = _started(cron_doc)
        comparable = started is not None and started >= _backend_started_at()
        if cron_sha is None:
            alarms.append(
                f"the cron's last pass ({when}) ran with code_sha UNKNOWN — its image was built without "
                "GIT_SHA, so its rows carry NULL code_sha (rebuild with GIT_SHA=$(git rev-parse HEAD))"
            )
        elif not comparable:
            pass  # the pass predates this backend's start — the next cron pass confirms the match
        elif backend_sha is None:
            alarms.append(
                f"this backend's own code_sha is UNKNOWN (built without GIT_SHA) — the cron runs "
                f"{_short_sha(cron_sha)} and the match cannot be confirmed"
            )
        elif cron_sha != backend_sha:
            alarms.append(
                f"the cron runs {_short_sha(cron_sha)} but the backend runs {_short_sha(backend_sha)} — "
                "one image is stale; rebuild it from the same commit"
            )
    env_doc = next(
        (d for d in payloads if d.get("mode") == "live" and isinstance(d.get("env"), dict)), None
    )
    if env_doc is not None:
        env = env_doc["env"]
        kind = env_doc.get("run_kind") or "unknown-kind"
        when = f"asof {env_doc.get('asof')}, {kind}"
        if env.get("notifier") == "LogNotifier":
            alarms.append(
                f"the last live pass ({when}) paged through the LOG notifier — SLACK_WEBHOOK_URL is "
                "unset, so a bad night pages nobody"
            )
        if env.get("user_agent_set") is False:
            alarms.append(
                f"the last live pass ({when}) ran with ALPHADECK_USER_AGENT unset — every EDGAR pull "
                "is refused without it"
            )
    return alarms, cron_sha


def cron_present(payloads: list[dict]) -> bool:
    """Does this stack's run history show the CRON sidecar (a ``run_kind == "cron"`` artifact)? The gate on every
    check that assumes this stack's own scheduler ran: the backup alarm, the orphan-rows alarm, and the Issues tab's
    step-file lines (a copied stack carries the source's step files and run history, never its sidecar's runs).
    """
    return any(isinstance(d, dict) and d.get("run_kind") == "cron" for d in payloads)


def _backup_alarm(
    backups: list[BackupInfo],
    complete: list[BackupInfo],
    payloads: list[dict],
    *,
    now: datetime,
    run_at: time,
    tz: tzinfo,
    stale_hours: float,
) -> str | None:
    """The schedule-aware backup-age alarm: the newest complete dump not in the future must be at or
    after RUN_AT of ``last_expected_asof(now - (stale_hours - 24h))``. ``complete`` is the subset
    passing the boot gate's rule; a newer incomplete file is named. Only with cron runs;
    ``stale_hours <= 0`` disables it. ``None`` means no alarm. Pure."""
    if stale_hours <= 0 or not cron_present(payloads):
        return None
    if now.tzinfo is None:  # the clock seam may be pinned naive in a test — read it as market time
        now = now.replace(tzinfo=tz)
    grace = timedelta(hours=max(stale_hours - 24.0, 0.0))
    due_night = last_expected_asof(now - grace, run_at)
    due_at = datetime.combine(due_night, run_at, tzinfo=tz)
    newest = next((b for b in complete if b.created_at <= now), None)
    complete_names = {b.name for b in complete}
    broken = [
        b.name
        for b in backups
        if b.name not in complete_names and (newest is None or b.created_at > newest.created_at)
    ]
    broken_tail = (
        f"; newer file(s) on disk are INCOMPLETE (no pg_dump trailer or too small): {', '.join(broken)}"
        if broken
        else ""
    )
    if newest is None:
        return (
            f"no complete backup exists — the cron runs here but no complete DB dump is on disk "
            f"(one was due after the {due_night.isoformat()} pass){broken_tail}"
        )
    if newest.created_at >= due_at:
        return None
    age_h = (now - newest.created_at).total_seconds() / 3600
    kind = "labeled" if newest.labeled else "unlabeled"
    return (
        f"the newest complete backup ({newest.name}, {kind}) is {age_h:.0f} h old — no dump since the "
        f"{due_night.isoformat()} pass (due within {stale_hours:g} h of the previous one); the nightly "
        f"backup is failing or not running{broken_tail}"
    )


def _market_stamp(raw: str, tz: tzinfo) -> str:
    """An artifact's ISO instant as a short market-time wall clock (``YYYY-MM-DD HH:MM TZ``) for a
    detail line; the raw string when it does not parse or is naive."""
    try:
        t = datetime.fromisoformat(raw)
    except (TypeError, ValueError):  # quiet: the raw text is shown instead
        return str(raw)
    if t.tzinfo is None:
        return str(raw)
    return t.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")


def _unfinished_run(
    payloads: list[dict], *, now: datetime, tz: tzinfo, timeout_s: float
) -> AdminUnfinishedRunOut | None:
    """The newest artifact, when its pass has not finished (``running`` or ``crashed``). Only the
    newest counts: an older one was followed by a later pass. ``past_timeout`` marks a
    ``running`` one older than ``timeout_s``, or one whose ``started_at`` cannot be aged, so a
    damaged start record never reads as a pass in flight. Pure."""
    if not payloads:
        return None
    doc = payloads[0]
    if is_finished(doc):
        return None
    status = run_status(doc)
    started = _started(doc)
    if now.tzinfo is None:  # the clock seam may be pinned naive in a test — read it as market time
        now = now.replace(tzinfo=tz)
    past = started is None or (now - started).total_seconds() > timeout_s
    try:
        asof = date.fromisoformat(str(doc.get("asof")))
    except ValueError:
        return None  # quiet: ``_hidden_runs`` counts it as a record that could not be read
    err = doc.get("error")
    return AdminUnfinishedRunOut(
        status=status,
        started_at=str(doc.get("started_at")),
        asof=asof,
        mode=str(doc.get("mode") or "unknown"),
        run_kind=doc.get("run_kind") if isinstance(doc.get("run_kind"), str) else None,
        catch_up=bool(doc.get("catch_up", False)),
        past_timeout=status == RUN_STATUS_RUNNING and past,
        timeout_s=timeout_s,
        error=err if isinstance(err, str) else None,
    )


def _hidden_runs(payloads: list[dict], unread: list[UnreadFile]) -> tuple[AdminRunOut | None, int]:
    """``(the newest finished run that can be read, how many newer run records could not be)``. A record counts
    when its file is damaged, when a finished run's fields do not read, or when an unfinished newest one names no
    night. An unfinished run that does read is not counted: ``_unfinished_run`` shows it."""
    bad = 0
    for i, doc in enumerate(payloads):
        if not is_finished(doc):
            bad += i == 0 and _night_of(doc) is None
            continue  # quiet: no run to show; one that names no night is counted above
        try:
            return _admin_run_out(doc), bad + sum(1 for f in unread if f.newer <= i)
        except Exception:  # noqa: BLE001 — a malformed artifact is counted, an older one is shown
            bad += 1
            continue
    return None, bad + len(unread)


def _night_of(doc: Mapping) -> date | None:
    try:
        return date.fromisoformat(str(doc.get("asof")))
    except ValueError:
        return None  # quiet: the caller counts it


def _hidden_runs_alarm(n: int, last_run: AdminRunOut | None) -> str | None:
    """The alarm for nightly run records that could not be read; ``None`` at 0."""
    if not n:
        return None
    what = (
        "the newest nightly run record could not be read"
        if n == 1
        else f"the {n} newest nightly run records could not be read"
    )
    if last_run is None:
        return f"{what}, and no finished run on record can be"
    return f"{what} — the last run shown (asof {last_run.asof.isoformat()}) is the one before"


def _unfinished_alarm(u: AdminUnfinishedRunOut | None, tz: tzinfo) -> str | None:
    """The alarm line for a pass that will never finish, or ``None`` (none, or one still inside
    its timeout — that one reads ``running``, never an alarm)."""
    if u is None:
        return None
    who = f"asof {u.asof.isoformat()}, {u.run_kind or 'unknown-kind'}" + (
        ", catch-up" if u.catch_up else ""
    )
    started = _market_stamp(u.started_at, tz)
    if u.status == RUN_STATUS_CRASHED:
        return (
            f"the last pass CRASHED (started {started}; {who}): {u.error or 'no reason recorded'} — "
            "its night may be partial (see the partial nights)"
        )
    if u.status == RUN_STATUS_RUNNING and not u.past_timeout:
        return None
    if u.status == RUN_STATUS_RUNNING:
        return (
            f"the last pass did not finish (started {started}; {who}) — still marked running past the "
            f"{u.timeout_s:g} s run timeout: it was killed, hung, or the host went down; its night may "
            "be partial (see the partial nights)"
        )
    return f"the last pass's artifact has an unknown status {u.status!r} (started {started}; {who})"


def _orphan_rows_alarm(
    coverage: dict[date, NightCoverage], payloads: list[dict], run_at: time
) -> str | None:
    """An alarm when the newest night with post-``RUN_AT`` rows has no run artifact: the newest
    artifact of any status is for an older night. ``None`` otherwise, or when nothing was recorded.
    Only on a stack with cron runs: a copied stack's rows came from another stack's passes."""
    nights = [d for d, c in coverage.items() if c.any_post_cutoff]
    if not nights or not cron_present(payloads):
        return None
    latest = max(nights)
    asofs = []
    for d in payloads:
        try:
            asofs.append(date.fromisoformat(str(d.get("asof"))))
        except ValueError:  # quiet: a run with no date can never clear this alarm
            continue
    newest = max(asofs, default=None)
    if newest is not None and newest >= latest:
        return None
    seen = newest.isoformat() if newest is not None else "none readable"
    return (
        f"calls rows were recorded after {run_at:%H:%M} for {latest.isoformat()} but no pass left a run "
        f"artifact for that night (the newest artifact is for asof {seen}) — a pass recorded and died "
        "before its start artifact was written, or rows were written outside the daily pass"
    )


def _backup_out(info: BackupInfo) -> BackupOut:
    """One pipeline-layer ``BackupInfo`` -> the wire row (value-free: name, size, created_at, labeled).
    Shared by the create job's result, the list endpoint, and the status ``last_backup`` join."""
    return BackupOut(
        name=info.name, bytes=info.bytes, created_at=info.created_at, labeled=info.labeled
    )


def _run_at() -> time:
    """The schedule wall time the sidecar runs on, off ``Settings.cron_run_at``. A value the sidecar
    rejects (``nightly_issues.run_at_falls_back``) reads as its fallback here too, so the page
    models the schedule that runs and still loads; the "Nightly issues" block names the bad value.
    """
    raw = get_settings().cron_run_at
    if nightly_issues.run_at_falls_back(raw):
        return parse_run_at(nightly_issues.FALLBACK_RUN_AT)
    return parse_run_at(raw)


@dataclass
class CronHealth:
    """What ``cron_health`` derives: the record-freshness read and the one-word cron verdict with its alarms.
    ``GET /admin/status`` renders all of it; the Issues tab reads ``cron`` (``app/routers/admin_issues.py``).
    """

    run_at: Any
    tz: Any
    now: Any
    edge: Any
    expected: Any
    days_behind: Any
    stale: Any
    window_days: Any
    first: Any
    missed: Any
    daytime_only: Any
    unfinished: Any
    coverage: Any
    judged: Any
    partial: Any
    reconstructed: Any
    reason: Any
    last_run: Any
    runs_unreadable: Any
    backups: Any
    last_backup: Any
    status_alarms: Any
    backend_sha: Any
    cron_sha: Any
    cron: Any
    settings: Any


def cron_health(
    conn: psycopg.Connection,
    payloads: list[dict],
    *,
    now: datetime,
    unread: list[UnreadFile],
) -> CronHealth:
    """The record edge, its holes and partial nights, the newest finished run, the backups, the
    status alarms and the cron verdict built from them: one builder for ``GET /admin/status`` and
    the Issues tab, so the two never disagree. ``payloads`` is the caller's newest-first run
    artifacts and ``unread`` the files among them that could not be read."""
    run_at = _run_at()
    edge = calls_repo.record_edge(conn)
    expected = last_expected_asof(now, run_at)
    days_behind = expected_runs_behind(edge, expected)
    stale = bool(days_behind)  # None (never begun) and 0 (current) are both quiet

    # THE HOLE CHECK. The edge check above sees only MAX(asof): a run that fired on the wrong day
    # advances the edge right over the night it skipped. So scan the last N scheduled weekdays for
    # nights with no call-of-record, bounded to the window and to the record's own span (a fresh
    # install has no holes).
    window_days = scheduled_window(expected, get_settings().admin_missed_window)
    first = calls_repo.record_first(conn) if (edge is not None and window_days) else None
    stamps = (
        calls_repo.recorded_asof_stamps(conn, since=window_days[0]) if first is not None else {}
    )
    # A NIGHT IS COVERED ONLY BY A POST-RUN_AT ROW: a pre-open manual run writes a row for today's
    # as-of off the prior session's bars, and counting it would hide a night whose scheduled pass
    # then failed. The cutoff is that night's RUN_AT in market time; a next-morning catch-up row is
    # recorded after it and qualifies, and a `reconstructed` row's stamp is its reconstruction
    # instant, so a backfilled night counts as covered.
    tz = market_tz()
    covered = {d for d, rec in stamps.items() if rec >= datetime.combine(d, run_at, tzinfo=tz)}
    missed = missed_asofs(covered, expected=expected, first=first, window=len(window_days))
    # ``daytime_only`` is a SUBSET OF ``missed``: the holes whose only row is a pre-``RUN_AT`` one.
    # A weekend manual pass leaves pre-cutoff rows on a day no pass is scheduled, which is not a
    # hole. Ascending, since ``missed`` is.
    pre_cutoff = set(stamps) - covered
    daytime_only = [d for d in missed if d in pre_cutoff]

    settings = get_settings()

    # THE PASS THAT HAS NOT FINISHED. A `running` newest artifact is a pass in flight, or, past the
    # run timeout, a pass that was killed. In flight, its own night is not judged yet (a healthy
    # pass mid-loop is partial by construction); dead, it alarms.
    unfinished = _unfinished_run(
        payloads, now=now, tz=tz, timeout_s=float(settings.cron_run_timeout_s)
    )
    in_flight_asof = (
        unfinished.asof
        if unfinished is not None
        and unfinished.status == RUN_STATUS_RUNNING
        and not unfinished.past_timeout
        else None
    )

    # PER-(THESIS, NIGHT) COVERAGE. `covered` above asks whether ANY row landed after the cutoff, so
    # a pass killed partway would read as covered. Every window night in the record's span is judged
    # per thesis by the nightly self-audit's rule (`pipeline/night_coverage.py`). A night in
    # `missed` stays there; any other night with an unresolved thesis is PARTIAL. A gap a backfill
    # filled is resolved: the night reads quiet, kept visible as a reconstructed count, never an
    # alarm.
    cov_nights = [d for d in window_days if first is not None and d >= first]
    coverage = read_night_coverage(conn, cov_nights, run_at=run_at, tz=tz) if cov_nights else {}
    missed_set = set(missed)
    judged = [d for d in cov_nights if d not in missed_set and d != in_flight_asof]
    partial = [coverage[d] for d in judged if not coverage[d].resolved]
    reconstructed = [
        coverage[d] for d in judged if coverage[d].resolved and coverage[d].reconstructed_only
    ]
    # the verdict's view of the edge/hole checks: the night an in-flight pass is recording is not missing yet
    # (`record.*` keeps the raw edge-check meaning; only the one-word verdict reads through the in-flight pass)
    missed_eff = [d for d in missed if d != in_flight_asof]
    stale_eff = stale and not (
        in_flight_asof is not None and in_flight_asof == expected and days_behind == 1
    )

    if edge is None:
        reason = "the record has never begun — no call-of-record logged yet"
    elif stale:
        reason = (
            f"{days_behind} expected run(s) behind — last expected as-of {expected.isoformat()}"
        )
    elif missed:
        # the edge is current, but the window is not clean — the reason must not say "no run is missing"
        tail = f" ({len(daytime_only)} with a daytime row only)" if daytime_only else ""
        reason = (
            f"current at the edge — but {len(missed)} of the last {len(window_days)} scheduled "
            f"run(s) have no post-{run_at:%H:%M} call-of-record{tail}"
        )
    elif partial:
        reason = (
            f"current at the edge — but {len(partial)} of the last {len(window_days)} scheduled "
            f"night(s) are PARTIAL (not every thesis has a post-{run_at:%H:%M} call-of-record)"
        )
    else:
        reason = "current — no scheduled run is missing"

    # The newest READABLE FINISHED artifact (`_admin_run_out` refuses a running / crashed one).
    last_run, runs_unreadable = _hidden_runs(payloads, unread)

    # The newest DB snapshot, a directory read; None = the quiet "no snapshots yet" state.
    backups = list_backups()
    last_backup = _backup_out(backups[0]) if backups else None

    # the STATUS-level alarms (not one run's health): the run identity and the backup age. Both read
    # files only (the artifacts + the backups dir).
    backend_sha = settings.image_sha
    status_alarms, cron_sha = _identity_alarms(payloads, backend_sha)
    backup_alarm = _backup_alarm(
        backups,
        # the boot gate's completeness rule, read lazily: newest-first down to the newest complete
        # dump not in the future (the alarm reads nothing older)
        complete_through(now if now.tzinfo is not None else now.replace(tzinfo=tz), infos=backups),
        payloads,
        now=now,
        run_at=run_at,
        tz=tz,
        stale_hours=settings.backup_stale_hours,
    )
    if backup_alarm:
        status_alarms.append(backup_alarm)
    hidden_alarm = _hidden_runs_alarm(runs_unreadable, last_run)
    if hidden_alarm:
        status_alarms.append(hidden_alarm)
    # the last pass did not finish or crashed; else a recorded night with no run artifact at all
    # (skipped when either alarm above explains the night: the dead pass's artifact, or an unreadable one).
    unfinished_alarm = _unfinished_alarm(unfinished, tz)
    if unfinished_alarm:
        status_alarms.append(unfinished_alarm)
    elif not hidden_alarm:
        orphan = _orphan_rows_alarm(coverage, payloads, run_at)
        if orphan:
            status_alarms.append(orphan)

    # the newest judged night was short of closes; skipped when the last run's own problems say so
    short_night = standing_short_night(payloads)
    if short_night and (last_run is None or short_night not in last_run.problems):
        status_alarms.append(short_night)

    # the per-night PARTIAL line, shared by the gappy detail below ("<asof>: 4 of 12 theses")
    partial_detail = "; ".join(f"{c.asof.isoformat()}: {c.describe()}" for c in partial)

    if last_run is None and in_flight_asof is not None:
        cron = AdminCronOut(
            status="running",
            detail=f"the first pass is running (started {_market_stamp(unfinished.started_at, tz)}, "
            f"asof {in_flight_asof.isoformat()}) — no pass has finished yet",
            alarms=status_alarms,
        )
    elif last_run is None and hidden_alarm:
        cron = AdminCronOut(
            status="unhealthy", detail="; ".join(status_alarms), alarms=status_alarms
        )
    elif last_run is None:
        cron = AdminCronOut(
            status="never_ran",
            detail="no daily run has been recorded yet — run one below, or bring the cron sidecar up",
            alarms=status_alarms,
        )
    else:
        # the REAL alarms (frozen / total ingest failure / errors / a failed self-audit / a night short of
        # closes) — the benign notes
        # excluded (a hand-run dev pass, a newly stale price tape — a FEED gap — and a newly failing name,
        # whose thesis still recorded), so none paints the cron unhealthy (honest loudness; the stale tape
        # lives on the freshness panel instead) — PLUS the status-level identity / backup alarms above
        run_alarms = [p for p in last_run.problems if _BENIGN_MARK not in p]
        if run_alarms or status_alarms:
            parts = []
            if run_alarms:
                parts.append(
                    f"last run (asof {last_run.asof.isoformat()}, {last_run.mode}) needs "
                    "attention: " + "; ".join(run_alarms)
                )
            parts.extend(status_alarms)
            cron = AdminCronOut(status="unhealthy", detail="; ".join(parts), alarms=status_alarms)
        elif stale_eff:
            cron = AdminCronOut(
                status="stale",
                detail=f"record edge {edge.isoformat() if edge else '—'} is {days_behind} expected "
                f"run(s) behind (last expected as-of {expected.isoformat()})",
            )
        elif missed_eff or partial:
            # gappy: the edge is current and the last run clean, yet a recent night has no
            # post-RUN_AT record. As loud as stale; a clean window never mentions holes. The shapes
            # are named distinctly because they call for different things: a night with nothing at
            # all is a run that never fired; a night whose only row is a daytime one had a
            # post-close pass that failed or never happened; a PARTIAL night (some thesis has no
            # on-time row) is named per night.
            parts = []
            if missed_eff:
                daytime_set = set(daytime_only)
                marked = ", ".join(
                    f"{d.isoformat()} (daytime row only)" if d in daytime_set else d.isoformat()
                    for d in missed_eff
                )
                parts.append(
                    f"record has {len(missed_eff)} hole(s) in the last {len(window_days)} scheduled "
                    f"runs: {marked} — a run fired on the wrong day, failed after a daytime pass, or "
                    'never fired (see FEED_LOOP.md "Known gaps")'
                )
            if partial:
                parts.append(
                    f"{len(partial)} PARTIAL night(s) — not every thesis has a post-{run_at:%H:%M} "
                    f"call-of-record: {partial_detail} (a pass killed mid-loop, or a thesis that failed)"
                )
            cron = AdminCronOut(status="gappy", detail="; ".join(parts))
        elif in_flight_asof is not None:
            cron = AdminCronOut(
                status="running",
                detail=f"a pass is running (started {_market_stamp(unfinished.started_at, tz)}, asof "
                f"{in_flight_asof.isoformat()}) — last finished run asof {last_run.asof.isoformat()} "
                f"({last_run.mode}) · record edge {edge.isoformat() if edge else 'not begun yet'}",
            )
        else:
            cron = AdminCronOut(
                status="healthy",
                detail=f"last run asof {last_run.asof.isoformat()} ({last_run.mode}) — "
                f"{last_run.appended} appended · {last_run.unchanged} unchanged · record edge "
                f"{edge.isoformat() if edge else 'not begun yet'}",
            )

    return CronHealth(
        run_at=run_at,
        tz=tz,
        now=now,
        edge=edge,
        expected=expected,
        days_behind=days_behind,
        stale=stale,
        window_days=window_days,
        first=first,
        missed=missed,
        daytime_only=daytime_only,
        unfinished=unfinished,
        coverage=coverage,
        judged=judged,
        partial=partial,
        reconstructed=reconstructed,
        reason=reason,
        last_run=last_run,
        runs_unreadable=runs_unreadable,
        backups=backups,
        last_backup=last_backup,
        status_alarms=status_alarms,
        backend_sha=backend_sha,
        cron_sha=cron_sha,
        cron=cron,
        settings=settings,
    )


@router.get("/status", response_model=AdminStatusOut)
def get_admin_status(
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> AdminStatusOut:
    """The freshness + health summary the admin page opens on — READ-ONLY (writes nothing, owns no
    tables). ``record`` measures the calls-log edge against the last EXPECTED Mon-Fri+RUN_AT run
    (container-local clock; a Friday edge on a Monday morning is CURRENT — never a weekend false
    alarm); ``edge: null`` is the quiet "record has never begun" state. ``last_run`` is the newest
    readable run-of-record artifact. ``cron.status`` is the one-word verdict: ``never_ran`` (no
    artifact), ``unhealthy`` (the last run froze / errored / totally failed / could not refresh the
    shared benchmark tape — as loud as stale, so a bad run can't hide behind green), ``stale`` (the
    record missed an expected run), ``gappy`` (the edge is current but a night inside the last
    ``ALPHADECK_ADMIN_MISSED_WINDOW`` scheduled runs has no call-of-record recorded at/after that night's
    ``RUN_AT`` — a run that fired on the wrong day, or failed after a daytime pass; the edge check alone
    cannot see either), else ``healthy``. ``record.missed_asofs`` lists the holes (empty on a clean
    window) and ``record.daytime_only_asofs`` names the subset whose only row is a pre-``RUN_AT`` one.
    ``tape`` is the FEED freshness panel (G5a price tapes · F1 ETF fund shares): every basket
    name whose stored EOD tape or fund-shares sampling has stopped, each row naming which feed, read from
    the newest run artifact that evaluated recency — ``null`` until a pass has looked. A stale feed is a
    FEED gap, not a cron fault, so it never changes ``cron.status``. A row whose ``closed_at`` is set (G5b)
    is a name that CLOSED — delisted / acquired / deregistered per a SEC delisting form filed near its last
    bar — so its tape correctly ended and needs no repair; it stays on the panel (never dropped, #9) but
    renders quietly as "closed" and never pages. A row with ``renamed`` set (T1) is a repair row whose
    company EDGAR lists under other symbols (``edgar_tickers``). ``cron.alarms`` are the status-level
    alarms (Phase 1B) that make the verdict
    ``unhealthy`` though no single run failed: the cron's ``code_sha`` unknown or different from this
    backend's (``backend_sha`` / ``cron_sha``), the last live pass paging through the LOG notifier or
    running without a User-Agent, and the newest COMPLETE DB dump (labeled or not, by the cron boot gate's
    completeness rule) older than the schedule-aware backup window. ``last_run.audit`` is the latest pass's nightly self-audit; a failed check is a run problem.

    M1 — a killed or partial pass never reads healthy. A pass writes its artifact ``running`` at its start
    and finalizes it at the end: ``last_run`` is the newest FINISHED pass, and ``unfinished_run`` describes
    a newer one that has not finished. Past the sidecar's run timeout (``ALPHADECK_CRON_RUN_TIMEOUT_S``) a
    still-``running`` pass alarms "the last pass did not finish", a ``crashed`` one alarms at once, and a
    recorded night with no run artifact at all alarms too; inside the timeout the verdict is ``running``.
    ``record.partial_nights`` judges every window night PER THESIS (the self-audit's own rule): each thesis
    in that night's roster needs a non-reconstructed call-of-record at/after ``RUN_AT``, else the night is
    partial ("4 of 12 theses") and the verdict ``gappy`` — unless ``pipeline.backfill`` reconstructed that
    thesis's night: the backfill resolves the hole, so the night stays QUIET and is listed in
    ``record.reconstructed_nights`` (a count, never an alarm). The night a pass is still running for is not
    judged until it finishes. A LATE row (recorded at/after the next weekday's 06:00 ET EDGAR open) still
    covers its night here, but the Scoreboard sets late rows aside (L1), so ``record.late_only_nights`` names
    every judged (thesis, night) with a late row and no row the Scoreboard scores — "covered" here, a gap
    there.
    Informational: it never changes ``reason``, the verdict, or ``cron.alarms``, and never pages.

    ``split_defects`` (T4) is the split-basis panel — every basket name whose stored tape mixes two split
    bases (island / cliff / flap) as some reader sees it, from the newest artifact that scanned; flag only,
    never the verdict. Its ``settled`` rows are flaps no reader sees on two bases — quiet, never an alarm.

    ``missing_closes`` is the missing-closing-price flag: a QUIET line every night ("21 of 679 companies had no
    close for Oct 23 at the night's run"), and a LOUD line for an older session's close still missing after a
    later session's pass — from the newest artifact that ran the check; never paged. Neither changes the verdict.
    A night more than 10% of whose judged companies had no close does: ``unhealthy``, and a
    ``nightly_issues.missing_closes`` line, until a later session is judged or the night is run again in full.
    ``filled_line`` counts the closes stored from Massive.com because Yahoo had none; past the same 10% it is
    loud here and on ``nightly_issues.filled_closes``, and the verdict stays as it is.
    """
    now = _now()
    # The run artifacts, newest-first (a bounded file read): every artifact-sourced read below comes
    # from this one list.
    unread_runs: list[UnreadFile] = []
    payloads = list_run_logs(limit=20, unread=unread_runs)
    h = cron_health(conn, payloads, now=now, unread=unread_runs)
    tz, edge, expected, days_behind, stale = h.tz, h.edge, h.expected, h.days_behind, h.stale
    window_days, missed, daytime_only, unfinished = (
        h.window_days,
        h.missed,
        h.daytime_only,
        h.unfinished,
    )
    judged, partial, reconstructed, reason = h.judged, h.partial, h.reconstructed, h.reason
    last_run, last_backup, backend_sha, cron_sha, cron = (
        h.last_run,
        h.last_backup,
        h.backend_sha,
        h.cron_sha,
        h.cron,
    )
    settings = h.settings
    # LATE-ONLY thesis-nights (the Scoreboard's late judge over the judged nights): informational,
    # never the verdict.
    late_only = late_only_nights(conn, asofs=judged, tz=tz)

    # the feed freshness panel, from the artifacts already read above. None until a pass has
    # evaluated recency.
    names = _NameGuard(conn, user.workspace_id)
    unread: list[AdminStatusPart] = []  # the parts left blank below because their read failed
    tape = None
    try:
        tape = _tape_out(payloads, names)
    except Exception:  # noqa: BLE001 — the panel is a passenger on the status read
        unread.append("tape")
        _log.exception("feed freshness panel failed (fail-open — the status read is unaffected)")
    # the split-basis panel, from the same artifacts (no second read, no DB query)
    split_defects = None
    try:
        split_defects = _split_out(payloads)
    except Exception:  # noqa: BLE001 — the panel is a passenger on the status read
        unread.append("split_defects")
        _log.exception("split-basis panel failed (fail-open — the status read is unaffected)")
    # MISSING CLOSES — the night's quiet line + the loud still-missing closes, from the same artifacts (no DB)
    missing_closes = None
    try:
        missing_closes = _missing_closes_out(payloads)
    except Exception:  # noqa: BLE001 — the panel is a passenger on the status read
        unread.append("missing_closes")
        _log.exception("missing-closes panel failed (fail-open — the status read is unaffected)")
    # the price-feed repairs panel: the same artifacts' inventory overlaid with the LIVE repair log.
    # In a SAVEPOINT and fail-open: a fault reading the repair log costs the panel (null, and named in
    # ``unread``), never the status read.
    price_repairs = None
    try:
        with conn.transaction():
            price_repairs = price_repairs_out(conn, payloads)
    except Exception:  # noqa: BLE001 — the panel is a passenger on the status read
        unread.append("price_repairs")
        _log.exception(
            "price-feed repairs panel failed (fail-open — the status read is unaffected)"
        )

    # how many splits on the list one source could not settle (the panel's loud count). A SELECT in
    # a SAVEPOINT, fail-open like the repairs panel: a fault costs the count (null), never the read.
    splits_needs_review = None
    try:
        with conn.transaction():
            splits_needs_review = splits_needs_review_count(conn)
    except Exception:  # noqa: BLE001  # quiet: the Splits card counts its own list
        _log.exception("split list count failed (fail-open — the status read is unaffected)")

    # how many held insider rows are OWED a steward decision (the "Held insider rows" panel's
    # loud count). SELECTs in a SAVEPOINT, fail-open like the split count.
    insider_holds_owed = None
    try:
        with conn.transaction():
            insider_holds_owed = insider_hold_repo.count_owed(conn, tenant_id=DATA_TENANT_ID)
    except Exception:  # noqa: BLE001  # quiet: the Held insider rows card counts its own read
        _log.exception("held insider rows count failed (fail-open — the status read is unaffected)")

    # how many stored fundamentals versions the data-quality set-aside skips (one QUIET line:
    # informational, never a cron verdict). A SELECT in a SAVEPOINT, fail-open like the split count.
    fundamentals_set_aside = None
    try:
        with conn.transaction():
            fundamentals_set_aside = fundamentals_set_aside_repo.count_active(
                conn, tenant_id=DATA_TENANT_ID
            )
    except Exception:  # noqa: BLE001 — the count is a passenger on the status read
        unread.append("fundamentals_set_aside")
        _log.exception("set-aside count failed (fail-open — the status read is unaffected)")

    # the Scoreboard editions' nightly page job, as its newest APPLIED run's one line (a file
    # read; no DB). Fail-open like the panels above: a fault costs the line (null), never the status read.
    editions_nightly = None
    try:
        passed_over: list[UnreadFile] = []
        doc = readable(edition_run_log.latest_edition_run(unread=passed_over), passed_over)
        editions_nightly = _editions_nightly_out(
            doc,
            newer_unreadable=len(passed_over),
            unsaved=unsaved_at(conn, edition_run_log.JOB, shown=doc),
        )
    except Exception:  # noqa: BLE001 — the line is a passenger on the status read
        unread.append("editions_nightly")
        _log.exception("editions nightly line failed (fail-open — the status read is unaffected)")

    # cards left on the DATA tenant (should be 0: a card belongs to a workspace). Fail-open.
    data_tenant_theses: int | None = None
    try:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT count(*) AS n FROM thesis WHERE tenant_id = %s", (DATA_TENANT_ID,)
                )
                data_tenant_theses = int(cur.fetchone()["n"])
    except Exception:  # noqa: BLE001 — the count is a passenger on the status read
        unread.append("data_tenant_theses")
        _log.exception(
            "data-tenant thesis count failed (fail-open — the status read is unaffected)"
        )

    # share counts and cash/burn under any workspace (should be 0: both are read from the data
    # tenant only). Both tables are small. Fail-open like its neighbors.
    platform_rows_in_workspaces: int | None = None
    try:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT (SELECT count(*) FROM fact_shares_outstanding WHERE tenant_id <> %s) "
                    "+ (SELECT count(*) FROM fact_cash_burn WHERE tenant_id <> %s) AS n",
                    (DATA_TENANT_ID, DATA_TENANT_ID),
                )
                platform_rows_in_workspaces = int(cur.fetchone()["n"])
    except Exception:  # noqa: BLE001 — the count is a passenger on the status read
        unread.append("platform_rows_in_workspaces")
        _log.exception(
            "platform-rows-in-workspaces count failed (fail-open — the status read is unaffected)"
        )

    # the registered OAuth clients, static and self-registered (a count only). Fail-open.
    oauth_clients = None
    try:
        with conn.transaction():
            oauth_clients = AdminOAuthClientsOut(**oauth_store.count_clients(conn))
    except Exception:  # noqa: BLE001 — the count is a passenger on the status read
        unread.append("oauth_clients")
        _log.exception("oauth client count failed (fail-open — the status read is unaffected)")

    # the automatic editions cut's one line, for seven days after it published the newest edition (a
    # DB read of that edition). Fail-open like the line above.
    editions_cut = None
    try:
        with conn.transaction():
            notice = editions_repo.newest_cut_notice(conn, now=datetime.now(timezone.utc))
        if notice is not None:
            editions_cut = AdminEditionsCutOut(
                line=notice.line(),
                published_at=notice.published_at,
                number=notice.number,
                attention=notice.unexplained,
            )
    except Exception:  # noqa: BLE001 — the line is a passenger on the status read
        unread.append("editions_cut")
        _log.exception("editions cut line failed (fail-open — the status read is unaffected)")

    # the company-list refresh, as its newest APPLIED run's one line (a file read), plus the
    # conflict list from the newest FINISHED run, overlaid live (SELECTs in a SAVEPOINT, with the
    # price-repairs read above). Fail-open.
    master_refresh = None
    try:
        passed_over, passed_over_finished = [], []
        doc = readable(latest_master_run(unread=passed_over), passed_over)
        master_refresh = _master_refresh_out(
            doc,
            finished=latest_finished_master_run(unread=passed_over_finished),
            newer_unreadable=len(passed_over),
            conflicts_newer_unreadable=len(passed_over_finished),
            unsaved=unsaved_at(conn, MASTER_JOB, shown=doc),
            conn=conn,
            repairs=price_repairs,
            repairs_unread="price_repairs" in unread,
        )
    except Exception:  # noqa: BLE001 — the line is a passenger on the status read
        unread.append("master_refresh")
        _log.exception("company-list line failed (fail-open — the status read is unaffected)")

    # background extraction's one line: the newer of the nightly pass's block and the newest
    # backfill / onboarding / by-hand run (two directory reads; no DB). Fail-open like the lines
    # above.
    platform_extraction = None
    try:
        passed_over = []
        docs = (
            latest_run_block("platform_extraction", unread=passed_over),
            extraction_run_log.latest_extraction_run(unread=passed_over),
        )
        platform_extraction = _platform_extraction_out(*docs, unread=passed_over)
        if platform_extraction is not None:
            platform_extraction.unsaved_at = unsaved_at(
                conn,
                extraction_run_log.JOB,
                shown={"started_at": platform_extraction.ran_at.isoformat()},
            )
    except Exception:  # noqa: BLE001 — the line is a passenger on the status read
        unread.append("platform_extraction")
        _log.exception("shared-facts line failed (fail-open — the status read is unaffected)")

    # the standing "Nightly issues" block (what is true now) and, outside it, the quiet count of companies SEC has no
    # fundamentals for: from the same artifacts plus SELECTs in SAVEPOINTs. Each part fails on its own
    # (``read_error``); nothing here can fail the status read.
    issues, no_sec_facts = _nightly_reads(
        conn, payloads, now=now, timeout_s=float(settings.cron_run_timeout_s)
    )

    return AdminStatusOut(
        record=AdminRecordOut(
            edge=edge,
            today=now.date(),
            expected_asof=expected,
            days_behind=days_behind,
            stale=stale,
            reason=reason,
            missed=len(missed),
            missed_asofs=missed,
            daytime_only_asofs=daytime_only,
            window_days=len(window_days),
            partial_nights=[
                AdminPartialNightOut(
                    asof=c.asof,
                    covered=len(c.covered),
                    expected=len(c.expected),
                    reconstructed_only=len(c.reconstructed_only),
                    daytime_only=len(c.daytime_only),
                    late=len(c.covered - c.on_time),
                )
                for c in partial
            ],
            reconstructed_nights=[
                AdminReconstructedNightOut(
                    asof=c.asof,
                    reconstructed=len(c.reconstructed_only),
                    expected=len(c.expected),
                )
                for c in reconstructed
            ],
            late_only_nights=[
                AdminLateOnlyNightOut(
                    thesis_id=n.thesis_id,
                    thesis_name=names.label(n.thesis_id, n.thesis_name),
                    asof=n.asof,
                    recorded_at=n.recorded_at.astimezone(tz),
                    edgar_open=n.edgar_open.astimezone(tz),
                    n_rows=n.n_rows,
                )
                for n in late_only
            ],
        ),
        last_run=last_run,
        runs_unreadable=h.runs_unreadable,
        cron=cron,
        last_backup=last_backup,
        tape=tape,
        backend_sha=backend_sha,
        cron_sha=cron_sha,
        unfinished_run=unfinished,
        split_defects=split_defects,
        price_repairs=price_repairs,
        splits_needs_review=splits_needs_review,
        insider_holds_owed=insider_holds_owed,
        fundamentals_set_aside=fundamentals_set_aside,
        editions_nightly=editions_nightly,
        missing_closes=missing_closes,
        editions_cut=editions_cut,
        master_refresh=master_refresh,
        platform_extraction=platform_extraction,
        data_tenant_theses=data_tenant_theses,
        platform_rows_in_workspaces=platform_rows_in_workspaces,
        oauth_clients=oauth_clients,
        unread=unread,
        nightly_issues=issues,
        fundamentals_no_sec_facts=no_sec_facts,
    )


# the most characters each text in the Nightly issues block carries (one line each): the API's own bound, so an
# old or malformed artifact or a long env value never grows the status read
_LEG_CHARS, _SAMPLE_CHARS, _ERROR_CHARS, _CRON_AT_CHARS, _ID_CHARS = 60, 200, 300, 40, 20


def _identities(
    conn: psycopg.Connection, ids: list[UUID]
) -> tuple[dict[UUID, str | None], dict[UUID, str | None]]:
    """``(tickers, ciks)`` off the company list for ``ids`` (two SELECTs in a SAVEPOINT)."""
    if not ids:
        return {}, {}
    with conn.transaction():
        return (
            master.tickers_for(conn, ids, tenant_id=DATA_TENANT_ID),
            master.ciks_for(conn, ids, tenant_id=DATA_TENANT_ID),
        )


def _artifact_ciks(payloads: list[dict]) -> dict[str, str]:
    """The artifact's own CIK for a failing or skipped company (its row carries it), for one the list lacks."""
    out: dict[str, str] = {}
    for doc in payloads:
        for key in (fund_failures.FAILURES_KEY, fund_failures.SKIPPED_KEY):
            rows = doc.get(key) if isinstance(doc, dict) else None
            for r in rows if isinstance(rows, list) else []:
                if isinstance(r, dict) and r.get("security_id") and isinstance(r.get("cik"), str):
                    out.setdefault(str(r["security_id"]), r["cik"])
    return out


def _bounded(text: object, chars: int) -> str | None:
    return one_line(text, chars) if text not in (None, "") else None


def _nightly_reads(
    conn: psycopg.Connection, payloads: list[dict], *, now: datetime, timeout_s: float
) -> tuple[AdminNightlyIssuesOut | None, AdminNoSecFactsOut | None]:
    """``(the Nightly issues block, the no-SEC-fundamentals count)``. A part that raises reads as
    empty and sets ``read_error``, so a fault never reads as "nothing wrong". The block is
    ``None`` only when nothing is true and every part was read; the count is ``None`` when there
    are none or the stored-rows read failed."""
    failed_parts: list[str] = []

    def safe(what: str, fn, default):
        try:
            return fn()
        except Exception:  # noqa: BLE001 — one part of a passenger block, never the status read
            _log.exception("nightly issues: %s could not be read (fail-open)", what)
            failed_parts.append(what)
            return default

    live = safe("runs", lambda: nightly_issues.finished_live(payloads), [])
    legs, late = safe(
        "passenger legs",
        lambda: nightly_issues.passenger_issues(live, now=now, timeout_s=timeout_s),
        ([], None),
    )
    errors, errors_asof = safe(
        "thesis errors", lambda: nightly_issues.thesis_errors(live), (0, None)
    )
    not_evaluated = safe("evaluation", lambda: nightly_issues.not_evaluated_since(live), None)
    failed = safe("refresh failures", lambda: fund_failures.last_failures(payloads), {})
    skipped = safe("refresh skips", lambda: fund_failures.last_skips(payloads), {})
    found, unproven = safe("newly missing", lambda: fund_failures.missing_walk(payloads), ({}, {}))
    # the SAME reads the data flag makes (``pipeline.data_flags``): stored rows decide past the walk, and a company
    # the steward decided gone for good (a standing permanent Stale companies reason) moves to the quiet line
    stored = safe(
        "stored fundamentals",
        lambda: flags_reader.stored_fundamentals(conn, list(unproven), tenant_id=DATA_TENANT_ID),
        None,
    )
    missing = dict(found)
    for sid in stored or ():
        missing.setdefault(
            sid, fund_failures.NewlyMissing(since=unproven[sid], last_clean=None, beyond_walk=True)
        )
    no_facts = (
        safe("no SEC fundamentals", lambda: fund_failures.no_facts(payloads, stored), [])
        if stored is not None
        else []
    )
    # a failed decisions read keeps every flag (loud beats hidden) and sets read_error
    decided = safe(
        "steward decisions",
        lambda: flags_reader.permanent_decisions(conn, [*missing, *no_facts]),
        {},
    )
    moved = [s for s in missing if s in decided]
    for sid in moved:
        missing.pop(sid)
    no_facts = [*no_facts, *moved]
    row_cik = safe("artifact CIKs", lambda: _artifact_ciks(payloads), {})
    tickers, ciks = safe(
        "company list",
        lambda: _identities(conn, [*failed, *skipped, *missing, *no_facts]),
        ({}, {}),
    )
    raw_at = get_settings().cron_run_at
    fallback = safe("cron time", lambda: nightly_issues.run_at_falls_back(raw_at), False)
    ns = safe(
        "non-session record",
        lambda: _recent_non_session(now),
        None,
    )
    steps = safe(
        "failed steps", lambda: failed_steps.failed_steps(live, nightly_issues.asof_of), []
    )
    short_night = safe("missing closes", lambda: standing_short_night(payloads), None)
    filled_night = safe("closes from Massive.com", lambda: standing_filled_night(payloads), None)
    new_skips = safe("skipped filings", lambda: skip_list.new_loss_lines(payloads), [])

    def company(sid: UUID, ticker: str | None = None, **kw) -> AdminNightlyCompanyOut:
        return AdminNightlyCompanyOut(
            security_id=str(sid),
            ticker=_bounded(tickers.get(sid) or ticker, _ID_CHARS),
            cik=_bounded(ciks.get(sid) or row_cik.get(str(sid)), _ID_CHARS),
            **kw,
        )

    def order(c) -> tuple[str, str]:
        return (c.ticker or "", c.security_id)

    refresh_failed = sorted(
        (
            company(sid, ticker=f.ticker, since=f.asof, error=_bounded(f.error, _ERROR_CHARS))
            for sid, f in failed.items()
        ),
        key=order,
    )
    refresh_skipped = sorted(
        (
            company(sid, ticker=s.ticker, since=s.asof, error=_bounded(s.held_by, _ERROR_CHARS))
            for sid, s in skipped.items()
        ),
        key=order,
    )
    newly_missing = sorted(
        (
            company(sid, since=m.since, last_clean=m.last_clean, beyond_walk=m.beyond_walk)
            for sid, m in missing.items()
        ),
        key=order,
    )
    out = AdminNightlyIssuesOut(
        asof=nightly_issues.asof_of(live[0]) if live else None,
        passenger_failures=[
            AdminNightlyPassengerOut(
                leg=one_line(p.leg, _LEG_CHARS),
                raised=p.raised,
                errors=p.errors,
                passes=p.passes,
                since=p.since,
                sample=_bounded(p.sample, _SAMPLE_CHARS),
            )
            for p in legs
        ],
        failed_steps=[
            AdminNightlyStepOut(
                step=s.step,
                what=s.what,
                detail=_bounded(s.detail, _SAMPLE_CHARS),
                passes=s.passes,
                since=s.since,
            )
            for s in steps
        ],
        thesis_fundamentals_errors=errors,
        thesis_fundamentals_errors_asof=errors_asof if errors else None,
        fundamentals_not_evaluated_since=not_evaluated,
        refresh_failed=refresh_failed,
        refresh_skipped=refresh_skipped,
        newly_missing=newly_missing,
        cron_at_fallback=fallback,
        cron_at_configured=one_line(raw_at, _CRON_AT_CHARS) if fallback else None,
        non_session=(
            AdminNightlyNonSessionOut(
                asof=ns.asof,
                at=ns.at,
                shape=_bounded(ns.shape, _LEG_CHARS),
                run_kind=_bounded(ns.run_kind, _LEG_CHARS),
            )
            if ns is not None
            else None
        ),
        late_steps_unfinished_asof=late,
        skipped_filings_new=[
            AdminNightlySkipOut(kind=k.spec.key, label=k.spec.label, new=k.new) for k in new_skips
        ],
        missing_closes=_bounded(short_night, _SAMPLE_CHARS),
        filled_closes=_bounded(filled_night, _SAMPLE_CHARS),
        read_error=bool(failed_parts),
    )
    anything = (
        out.passenger_failures
        or out.failed_steps
        or out.thesis_fundamentals_errors
        or out.fundamentals_not_evaluated_since
        or out.refresh_failed
        or out.refresh_skipped
        or out.newly_missing
        or out.cron_at_fallback
        or out.non_session
        or out.late_steps_unfinished_asof
        or out.skipped_filings_new
        or out.missing_closes
        or out.filled_closes
        or out.read_error
    )
    facts = (
        AdminNoSecFactsOut(
            count=len(no_facts),
            companies=sorted(
                (
                    AdminNoSecFactsCompanyOut(
                        security_id=str(s),
                        ticker=_bounded(tickers.get(s), _ID_CHARS),
                        cik=_bounded(ciks.get(s), _ID_CHARS),
                        decided=_bounded(decided.get(s), _ID_CHARS),
                    )
                    for s in no_facts
                ),
                key=order,
            ),
        )
        if no_facts
        else None
    )
    return (out if anything else None), facts


def _recent_non_session(now: datetime) -> nightly_issues.NonSession | None:
    """The newest non-session night on record; raises when the record cannot be read."""
    unread: list[str] = []
    rows = nightly_issues.read_non_session(unread=unread)
    return readable(nightly_issues.recent_non_session(rows, now=now, unread=unread), unread)


def _master_refresh_out(
    doc: Mapping | None,
    *,
    finished: Mapping | None = None,
    conn: psycopg.Connection | None = None,
    repairs: AdminPriceRepairsOut | None = None,
    repairs_unread: bool = False,
    newer_unreadable: int = 0,
    conflicts_newer_unreadable: int = 0,
    unsaved: datetime | None = None,
) -> AdminMasterRefreshOut | None:
    """The company-list refresh's newest artifact -> its one Admin line (``None`` until it has run).
    The conflicts come from ``finished``, the newest finished run (``conflicts_from`` names its date
    when it is older than ``doc``), overlaid live. ``attention`` is true while an owed conflict
    stands or the newest run failed, whole or in part (WB#3). ``renames`` lists the standing renames.
    """
    if not doc or not doc.get("admin_line") or not doc.get("started_at"):
        return None
    if finished is None and doc.get("status") == "finished":
        finished = doc
    conflicts, error = conflicts_out(conn, finished, repairs, repairs_unread=repairs_unread)
    renames = []
    if conn is not None:
        try:
            with conn.transaction():
                renames = standing_renames_out(conn)
        except Exception as e:  # noqa: BLE001  # quiet: the conflict card shows this error
            error = error or f"{type(e).__name__}: {e}"[:300]
    refreshed_on = run_date(dict(finished)) if finished else None
    failed = doc.get("status") != "finished" and bool(doc.get("attention"))
    problems = refresh_problems(doc)
    return AdminMasterRefreshOut(
        line=" · ".join([str(doc["admin_line"]), *problems]),
        ran_at=datetime.fromisoformat(str(doc.get("finished_at") or doc["started_at"])),
        attention=failed or bool(problems) or any(c.owed for c in conflicts),
        renames=renames,
        refreshed_on=refreshed_on,
        conflicts_from=(
            refreshed_on
            if finished is not None and finished.get("started_at") != doc.get("started_at")
            else None
        ),
        conflicts=conflicts,
        conflicts_unreadable=conflicts_unreadable(finished),
        conflicts_error=error,
        successor_scan_unread=scan_unread(repairs, repairs_unread),
        newer_unreadable=newer_unreadable,
        conflicts_newer_unreadable=conflicts_newer_unreadable,
        unsaved_at=unsaved,
    )


def _platform_extraction_out(
    *docs: Mapping | None, unread: list[UnreadFile]
) -> AdminPlatformExtractionOut | None:
    """The newer of background extraction's run summaries (the nightly block, the newest run file) as
    its own line (``ExtractionRun.admin_line``); ``None`` until one has run. ``unread``: both sources' unreadable
    files; the ones started since the run shown are counted, and with no run to show they raise."""
    best: tuple[datetime, Mapping] | None = None
    for doc in docs:
        if not doc or not doc.get("admin_line") or not doc.get("started_at"):
            continue  # quiet: a source that has not run yet has no line to show
        at = datetime.fromisoformat(str(doc.get("finished_at") or doc["started_at"]))
        if best is None or at > best[0]:
            best = (at, doc)
    if best is None:
        return readable(None, unread)
    at, doc = best
    since = datetime.fromisoformat(str(doc["started_at"]))
    return AdminPlatformExtractionOut(
        line=str(doc["admin_line"]),
        ran_at=at,
        run_kind=str(doc.get("run_kind") or "nightly"),
        attention=bool(doc.get("attention")),
        newer_unreadable=sum(1 for f in unread if f.is_since(since)),
    )


def _editions_nightly_out(
    doc: Mapping | None, *, newer_unreadable: int, unsaved: datetime | None
) -> AdminEditionsNightlyOut | None:
    """The editions nightly page job's artifact -> its one Admin line (``None`` until it has run applied).
    The line is the job's own (``editions.nightly.admin_line``) — composed once, where the run's facts are.
    """
    if not doc or not doc.get("admin_line") or not doc.get("started_at"):
        return None
    end = doc.get("end")
    return AdminEditionsNightlyOut(
        line=str(doc["admin_line"]),
        ran_at=datetime.fromisoformat(str(doc.get("finished_at") or doc["started_at"])),
        night=date.fromisoformat(end) if end else None,
        attention=bool(doc.get("attention")),
        newer_unreadable=newer_unreadable,
        unsaved_at=unsaved,
    )


@router.get("/runs", response_model=AdminRunsOut)
def get_admin_runs(
    limit: int = Query(20, ge=1, le=200, description="how many runs, newest first"),
) -> AdminRunsOut:
    """The run history — the last N run-of-record artifacts parsed, newest first. A pure FILE read (no
    DB, no network, writes nothing). A run that did not finish is not in it; a record among them that cannot be
    read is left out and counted in ``unreadable``."""
    runs: list[AdminRunOut] = []
    unread: list[UnreadFile] = []
    unreadable = 0
    for p in list_run_logs(limit=limit, unread=unread):
        if not is_finished(p):
            continue  # quiet: the Cron health card shows a run that did not finish
        try:
            runs.append(_admin_run_out(p))
        except Exception:  # noqa: BLE001 — one damaged record never blanks the history
            unreadable += 1
            continue
    return AdminRunsOut(runs=runs, unreadable=unreadable + len(unread))


def not_a_session_detail(today: date, why: str) -> str:
    """The 409 "Run daily now" answers on a day that is not a market session."""
    return (
        f"No pass is expected today: {today} is not a market session ({why}). The scheduled run records "
        "each session's night; a missed one is recovered by the cron sidecar's catch-up at its next boot, "
        "or by `python -m pipeline.backfill --asof <night>`."
    )


# The fixed 503 when the run lock cannot be probed (never the connection text alone).
RUN_LOCK_UNREACHABLE = "The daily-run lock could not be checked because the database cannot be reached. Try again in a moment."


@router.post("/run-daily", status_code=202, response_model=AdminRunJobRef)
def start_run_daily(request: Request) -> AdminRunJobRef:
    """KICK OFF the full daily pass as a background JOB and return immediately (**202** + ``job_id``);
    poll ``GET /admin/run-daily/jobs/{job_id}``. Fires ONLY on this explicit request — never on a page
    load, mount, or poll (cost is the operator's to spend; the pass does a LIVE EDGAR pull and can run
    ~65 minutes cold). Runs the cron's EXACT unit (``run_daily_pass``): live ingest + call-of-record +
    the run-log artifact + the health page — a manual run lands in the run history like the nightly
    one. **409** when a run is already in progress ANYWHERE: another process (the cron sidecar, a hand
    ``pipeline.daily``, a ``pipeline.backfill``) holding the cross-process call-of-record lock, or this
    process's own single slot (a double-click can never stack a second pass). The lock is probed here and
    then taken for real by the pass itself, which holds it start to finish; a pass that loses the race to
    another process in between fails VISIBLY on the poll ("already running"), never runs alongside it.
    **503** when the database cannot be reached to check. Safe to re-click once finished: the pass is
    idempotent (``record_if_changed`` appends nothing on unchanged facts). The job opens its OWN DB
    connection (it outlives this request). **Bounded like the sidecar's pass:** it runs in a child process
    for at most the run timeout (``ALPHADECK_CRON_RUN_TIMEOUT_S``, default 5400 s — the one value the
    sidecar's ``RUN_TIMEOUT_S`` uses); past it the process is stopped, the run lock is released with it,
    its run artifact is marked ``crashed`` and the poll fails with the timeout. **409** too on a day that is
    not a market session (a weekend or an NYSE holiday): no pass is expected, and one would record a call for
    a night with no new bars."""
    today = _now().date()
    why = why_not_a_session(today)
    if why is not None:
        raise HTTPException(status_code=409, detail=not_a_session_detail(today, why))
    try:
        holder = probe_pass_lock()
    except Exception as exc:  # noqa: BLE001 — an unreachable DB is a visible 503, never a 500
        raise fail(
            503,
            RUN_LOCK_UNREACHABLE,
            exc,
            request=request,
            headers={"Retry-After": str(RETRY_AFTER_S)},
        ) from exc
    if holder is not None:
        raise HTTPException(
            status_code=409,
            detail=f"a daily run is already in progress in another process (held by {holder})",
        )

    def _run() -> AdminRunOut:
        # asof=today, live — the cron's exact unit of work (it takes the run lock itself), in a child
        # process bounded by the run timeout (`pipeline/bounded_pass.py`). The payload is the ONE mapping
        # off the outcome (`build_run_payload(**payload_kwargs())`, built in the child), so this poll can
        # never disagree with the artifact the SAME pass wrote.
        out = _admin_run_out(run_admin_pass())
        warm_hook.request_warm(reason="admin_daily")
        return out

    try:
        job_id = start_daily_job(_run)
    except DailyRunInFlight as exc:
        raise HTTPException(status_code=409, detail="a daily run is already in progress") from exc
    return AdminRunJobRef(job_id=job_id, status="running")


@router.get("/run-daily/jobs/{job_id}", response_model=AdminRunJobStatus)
def get_run_daily_job(job_id: str) -> AdminRunJobStatus:
    """POLL a kicked-off daily run. ``done`` → ``result`` (the finished pass, the run-history row
    shape); ``failed`` → an operator-facing ``error``. **404** if the job is unknown / expired, or the
    registry was wiped by a restart — the run itself may still have completed server-side (the run
    history + record edge are the durable authority), so the FE shows "lost from view", never an
    infinite spinner."""
    job = get_job(job_id)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail="daily-run job not found (it may have expired or the server restarted — "
            "check the run history)",
        )
    return AdminRunJobStatus(
        job_id=job.job_id, status=job.status, result=job.result, error=job.error
    )


# --- Backups: the operator DB-snapshot button — create + list + retain (NEVER restore) ---
# Like /admin/runs, none of these takes a get_conn dep: create kicks a job (the job shells pg_dump with
# its OWN connection), the poll reads the in-process registry, and the list is a file read.


@router.post("/backup", status_code=202, response_model=BackupJobRef)
def start_backup(body: BackupCreateIn | None = None) -> BackupJobRef:
    """KICK OFF a ``pg_dump`` snapshot as a background JOB and return immediately (**202** + ``job_id``);
    poll ``GET /admin/backup/jobs/{job_id}``. Fires ONLY on this explicit request — never on a page load,
    mount, or poll (cost is the operator's to spend; the reads may poll, the trigger never does). The dump
    is READ-ONLY (``pg_dump``) and mutates no row; it writes a ``.sql`` under ``/data/backups`` (a host
    bind, so it is copyable off-box) and prunes old dumps (keep-last-N UNLABELED; a ``label`` marks a
    named snapshot, kept 90 days or while among the newest 20 labeled). **409** when a snapshot is
    already in progress (the single-slot in-process guard — a double-click can never stack a second
    dump). **RESTORE is deliberately CLI-only** (a destructive drop-schema + reload; never a button):
    ``docker exec -i alphadeck-postgres-1 psql -U alphadeck -d alphadeck < ./data/backups/<file>``. The job opens its OWN subprocess (it outlives this
    request)."""
    label = body.label if body else None

    def _run() -> BackupOut:
        result = run_backup(label=label)  # read-only pg_dump -> a file; mutates no row
        return _backup_out(result)

    try:
        job_id = start_backup_job(_run)
    except BackupRunInFlight as exc:
        raise HTTPException(status_code=409, detail="a snapshot is already in progress") from exc
    return BackupJobRef(job_id=job_id, status="running")


@router.get("/backup/jobs/{job_id}", response_model=BackupJobStatus)
def get_backup_job_status(job_id: str) -> BackupJobStatus:
    """POLL a kicked-off snapshot. ``done`` → ``result`` (the finished ``BackupOut``, the same shape the
    list shows — the ``.sql`` on disk is the durable record regardless); ``failed`` → an operator-facing
    ``error``. **404** if the job is unknown / expired, or the registry was wiped by a restart — the dump
    may still have completed server-side (the backups list is the durable authority), so the FE shows
    "lost from view", never an infinite spinner."""
    job = get_backup_job(job_id)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail="snapshot job not found (it may have expired or the server restarted — "
            "check the backups list)",
        )
    return BackupJobStatus(job_id=job.job_id, status=job.status, result=job.result, error=job.error)


@router.get("/backups", response_model=BackupsOut)
def get_admin_backups() -> BackupsOut:
    """The snapshot list — every ``.sql`` under the backups dir, NEWEST-FIRST. A pure FILE read (no DB,
    no network, writes nothing); an unreadable/foreign entry is skipped fail-open so a stray file never
    blanks the list. RESTORE stays a documented CLI act (see ``POST /admin/backup``); this endpoint only
    surfaces what exists."""
    return BackupsOut(backups=[_backup_out(i) for i in list_backups()])
