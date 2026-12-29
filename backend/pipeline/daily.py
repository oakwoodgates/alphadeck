"""The daily call-of-record pass: per thesis, refresh its facts and append its call if it changed.

One thesis's failure never stops the rest. Calls go through ``calls_repo.record_if_changed``,
so a re-run on unchanged facts appends nothing. A hand-typed past ``--asof`` exits 2 unless
``--catch-up``, ``--late-ok`` or ``--no-live`` is given.

Exit codes: 0 the night has a record; 1 it has none (``_failed_to_record``); 3 a new partial
night; 4 the as-of is not a session; 75 another pass holds the lock.
"""

from __future__ import annotations

import argparse
import logging
import os
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from functools import partial
from itertools import islice
from pathlib import Path
from time import perf_counter
from uuid import UUID

import psycopg

from db import ops_issue
from db.session import connect, name_session, set_statement_timeout
from domain.config import DEFAULT_CONFIG, config_hash
from domain.feed_kinds import FEED_KINDS, StaleFeedLabel, feed_kind
from domain.market_time import market_now, market_today, market_tz
from domain.scopes import DATA_TENANT_ID, WORKSPACE_ANY, assert_data_tenant
from domain.settings import Settings, get_settings
from domain.thesis import Thesis
from domain.trading_days import is_first_session_of_week, why_not_a_session
from ingest.edgar.client import RECURRING_CACHE_TTL_S, EdgarClient
from ingest.edgar.filing_index import SKIP_REASONS as FILING_INDEX_SKIP_REASONS
from ingest.edgar.form25 import delisted_class_is_other
from ingest.prices.gap_fill import GapSource, default_gap_source, recent_sessions, why_no_source
from ingest.prices.vendor_read import protecting
from notify import (
    ARMED_PUSH,
    CRASH_PAGE,
    EVERY_WORKSPACE,
    REPEAT_LINE,
    Delivery,
    DeliveryRecorder,
    DigestLeft,
    DigestThesis,
    FailureHook,
    HealthEvent,
    LogNotifier,
    Notifier,
    TransitionEvent,
    get_notifier,
    notifier_for_workspace,
)
from notify.escape import one_line
from notify.logsafe import install_redaction, quiet_http_loggers
from pipeline import fund_shares_ahead, onboarding, pass_timings, push_policy
from pipeline.call_for_thesis import call_for_thesis
from pipeline.cron_run_log import (
    RUN_STATUS_RUNNING,
    RunLogs,
    already_ran_live,
    amend_run_block,
    amend_run_timings,
    list_run_logs,
    mark_run_crashed,
    missing_thesis_ids,
    night_fully_recorded,
    previous_called_off,
    previous_ingest_skips,
    previous_name_errors,
    previous_night_final_run,
    previous_settle_audit_end,
    previous_split_defects,
    previous_split_reads,
    previous_stale_tapes,
    write_cron_run_log,
    write_run_start,
)
from pipeline.detect_splits import SplitDetection, SplitDetector, check_called_off
from pipeline.edgar_coverage import EdgarCoverage, company_sets, coverage_of
from pipeline.failed_steps import (
    CATCH_UP_READ,
    JUMP_SCAN,
    MASSIVE_REFERENCE,
    error_class,
    failure_text,
)
from pipeline.fundamentals_failures import FundamentalsPage
from pipeline.ingest_fundamentals import NameResult as FundamentalsResult
from pipeline.ingest_fundamentals import PassMemo
from pipeline.ingest_skips import (
    ROWS_KEY,
    SkipDiff,
    SkipInventory,
    diff_skips,
    known_keys,
    thesis_skips,
)
from pipeline.ingest_thesis import (
    NameResult,
    OnboardingWindow,
    ingest_thesis,
    print_acceptance_line,
    print_closed_day_line,
    print_fill_line,
    print_held_lines,
    print_split_lines,
    print_withheld_line,
)
from pipeline.insider_amendment_scan import (
    AmendmentScan,
    previous_amendment_keys,
    run_amendment_scan,
    run_amendment_sweep,
)
from pipeline.insider_amendment_scan import report_lines as amendment_report_lines
from pipeline.insider_hold_scan import HoldScan, previous_hold_keys, run_hold_scan
from pipeline.insider_hold_scan import report_lines as hold_report_lines
from pipeline.laggard_sessions import laggard_left_out
from pipeline.massive_evidence import ReferenceRun, run_massive_reference
from pipeline.massive_evidence import report_lines as massive_reference_report_lines
from pipeline.massive_reread import KEY as MASSIVE_REREAD_KEY
from pipeline.massive_reread import RereadRun, reread_line, reread_run
from pipeline.missing_closes import MissingCloses, benchmark_reasons, run_missing_closes
from pipeline.missing_closes import report_lines as missing_close_report_lines
from pipeline.name_errors import NameIngestError, dedup_name_errors, name_errors_of
from pipeline.night_coverage import NightTiming, night_timing, read_on_time_theses
from pipeline.nightly_issues import LATE_STEPS_KEY
from pipeline.pass_timings import per_thesis, timed
from pipeline.price_feed import (
    ExpectedPriceMiss,
    excuse_expected_misses,
    expected_miss_reasons,
    mark_acknowledged,
)
from pipeline.price_session import PriceSession, price_session_line, price_session_run
from pipeline.rename_probe import RenameProbe, describe_unpriced, run_auto_adopt, run_rename_probe
from pipeline.rename_probe import describe as describe_rename
from pipeline.run_lock import (
    EXIT_ALREADY_RUNNING,
    PassAlreadyRunning,
    PassLock,
    acquire_pass_lock,
)
from pipeline.schedule import last_expected_asof, parse_run_at
from pipeline.self_audit import (
    AuditContext,
    AuditResult,
    failed_labels,
    run_audit,
    settle_window_since,
)
from pipeline.split_basis import SplitScan, run_split_scan
from pipeline.split_basis import report_lines as split_report_lines
from pipeline.split_jumps import JumpScan, run_jump_scan
from pipeline.split_jumps import report_lines as jump_report_lines
from pipeline.successor_cik import SuccessorScan, previous_successor_keys, run_successor_scan
from pipeline.successor_cik import report_lines as successor_report_lines
from pipeline.tape_crosscheck import STATUS_OFF as TAPE_FETCH_OFF
from pipeline.tape_crosscheck import (
    GroupedFetch,
    TapeCrossCheck,
    fetch_grouped,
    fetch_reread,
    run_tape_crosscheck,
)
from pipeline.tape_crosscheck import report_lines as tape_crosscheck_report_lines
from pipeline.tape_health import StaleTape, stale_fund_shares, stale_tapes
from pipeline.vendor_share_evidence import ShareEvidenceRun, run_vendor_share_evidence
from pipeline.vendor_share_evidence import report_lines as vendor_share_report_lines
from pipeline.walk_memo import WalkMemo, print_reuse_line
from repositories import calls_repo, price_feed_repo, thesis_repo, user_meta_repo
from securities import master
from skips.kinds import RADAR_KINDS
from skips.tally import Skip

_log = logging.getLogger(__name__)


def _pass_connect() -> psycopg.Connection:
    """A connection for the daily pass: ``connect()`` plus ``Settings.cron_statement_timeout_s``.

    The timeout makes a lock wait or stuck read raise inside the pass's per-thesis isolation instead
    of hanging the whole loop. Every connection ``run_daily_pass`` opens comes from here.
    """
    conn = connect()
    try:
        set_statement_timeout(conn, get_settings().cron_statement_timeout_s)
    except BaseException:
        conn.close()
        raise
    # The name another writer sees when it finds a company this pass holds (fail-open, cosmetic)
    name_session(conn, "alphadeck-writer:daily-pass")
    return conn


def _is_set(v: object) -> bool:
    return isinstance(v, str) and bool(v.strip())


def env_fingerprint(
    notifier: Notifier,
    *,
    environ: Mapping[str, str] | None = None,
    settings: Settings | None = None,
) -> dict:
    """The non-secret environment the pass ran under, for the run artifact.

    Clock settings are recorded as values, so a drift between them shows; every secret or delivery
    switch is recorded only as set or unset, never its value. ``notifier`` names the class in use.
    """
    env = os.environ if environ is None else environ
    s = settings or get_settings()
    return {
        "tz": env.get("TZ"),
        "market_tz": s.market_tz,
        "run_at": env.get("RUN_AT"),
        "cron_at": s.cron_run_at,
        "user_agent_set": _is_set(s.user_agent),
        "slack_webhook_set": _is_set(s.slack_webhook_url),
        "polygon_api_key_set": _is_set(s.polygon_api_key),
        "heartbeat_url_set": _is_set(env.get("HEARTBEAT_URL")),
        "notifier": type(notifier).__name__,
    }


def _crash_label(exc: BaseException) -> str:
    """``"<ExceptionType>: <first line, clipped>"`` — the H3 page's description of the crash. Clipped so a
    long driver message cannot flood the page; one line so it reads in Slack."""
    msg = " ".join(str(exc).split())[:200]
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def _page_crash(notifier: Notifier, asof: date | None, exc: BaseException) -> None:
    """H3 — send ONE health page for a pass that died on an unhandled exception, then return so the caller
    re-raises the ORIGINAL. FAIL-OPEN by contract: nothing raised in here (a notifier bug, a Slack outage,
    even a second interrupt) may replace or mask the exception being reported."""
    try:
        notifier.notify_health(
            HealthEvent(
                asof=asof or datetime.now(timezone.utc).date(),
                theses=0,
                withheld_no_live=0,
                withheld_failure=0,
                errored=0,
                edgar_fetches=0,
                frozen=False,
                crashed=_crash_label(exc),
            )
        )
    except (
        BaseException
    ) as fault:  # noqa: BLE001 # quiet: re-raised by the caller, and marked crashed
        ops_issue.operator_slack_failed(CRASH_PAGE, f"was not sent ({type(fault).__name__})")
        _log.exception("the crash page itself failed (fail-open — re-raising the original)")


@dataclass
class ThesisRunResult:
    """Per-thesis outcome. ``recorded``: True = a new call-of-record was appended, False = unchanged (no
    row), None = the call step failed (see ``error``). ``transition``: the state/verdict move vs the
    latest call-of-record at or before this as-of (None = no move — the overwhelmingly common, quiet case).
    """

    thesis_id: UUID
    name: str
    ingested: list[NameResult] = field(default_factory=list)
    recorded: bool | None = None
    transition: str | None = None
    error: str | None = None
    # EDGAR network pulls this thesis's ingest ATTEMPTED (`EdgarClient.live_fetches` — a cache miss or a
    # stale-mutable refresh, counted before the request, so a pull that then failed counts too). Recorded
    # into the cron run log as `edgar_fetches`. It is not what the freeze page reads.
    edgar_fetches: int = 0
    # the attempts that COMPLETED (`EdgarClient.live_completed` — a 2xx body arrived): THE FREEZE
    # DETECTOR. A frozen index and a healthy nothing-filed night produce identical fact tallies (0
    # appended); this is the one number that differs, and unlike the attempt count it also reads 0 when
    # every pull FAILED. 0 across the theses a live pass processed = no EDGAR data reached it =
    # a freeze (`assess_health`). None = not measured: a thesis a --catch-up SKIPPED (no client
    # was built), and a result rebuilt from an older artifact without the field.
    edgar_fetches_completed: int | None = None
    # THE RATIO FLOOR's per-company facts (``pipeline/edgar_coverage.py``): the CIKs of the EDGAR-ELIGIBLE
    # companies this thesis's ingest walked (a CIK, and its EDGAR legs ran), and those among them with >= 1
    # COMPLETED EDGAR fetch while they ran. SETS, not counts: the pass judges the UNION across its theses (a
    # company another thesis fetched minutes earlier is a fresh-cache hit here, and fresh for the pass; a row
    # reusing that walk, `pipeline/walk_memo.py`, carries its CIK and completed count). None =
    # not measured — a thesis a --catch-up SKIPPED, and every result rebuilt from an artifact (the Admin
    # history re-judges the floor from the artifact's run-level coverage instead).
    edgar_ciks: frozenset[str] | None = None
    edgar_ciks_fresh: frozenset[str] | None = None
    # R2a — why the call-of-record was WITHHELD (not recorded), or None if it was recorded/attempted. A run
    # that didn't meaningfully refresh has no business writing the log of record: "no-live" (a cache-only dev
    # run, Source A) or "total ingest failure" (the ingest raised, or EVERY name errored, Source C). A healthy
    # OR partial run still records (the partial one marked via the calls ingest_fresh column, R2b).
    withheld_reason: str | None = None
    # This thesis's names whose monitored FEED has gone stale (judged below against this run's
    # asof): price tapes and ETF fund-shares samples together, each row carrying its `kind`. A MONITOR
    # field: it rides on the run result and the run-of-record artifact and NEVER on the CallCard —
    # a day-varying card field would flap record_if_changed's substance compare and break the cron's
    # idempotency. Empty on a --no-live pass (not evaluated) and on a healthy universe. A price row
    # whose name has a SEC delisting form carries `closed_at`: it stays in this inventory (never dropped,
    # #9) but renders quietly as "closed" and is skipped from the loud newly-stale page (#7/WB#3).
    tape_stale: tuple[StaleTape, ...] = ()
    # M2 — why a --catch-up pass SKIPPED this thesis outright (no ingest, no call): it already holds an
    # ON-TIME call-of-record for the night (`night_coverage.on_time_window`). None = processed as usual.
    # A skipped thesis HAS its night's record — every "did the night record" reader counts it as such.
    skipped: str | None = None
    # T3 — this thesis's EXPECTED price 404s (`pipeline/price_feed.py`): a vendor 404 on a name whose tape
    # tonight's pass classified CLOSED, or that the operator ACKNOWLEDGED unpriceable. Removed from the
    # names' errors (so they do not spoil `ingest_fresh`) and kept HERE — on the artifact and in one quiet
    # report line — so the excuse stays visible (#9). Empty on a --no-live pass (nothing is classified).
    expected_price_misses: tuple[ExpectedPriceMiss, ...] = ()
    # Q17 — this thesis's FUNDAMENTALS refresh (step 1b, ``_refresh_fundamentals``): one result per member
    # it handled (a member another thesis already handled this pass is not repeated), and a thesis-level
    # failure of that step, if any. Printed as one pass summary; never part of ``error`` — a fundamentals
    # fault is a passenger and never withholds or fails the call.
    fundamentals: tuple[FundamentalsResult, ...] = ()
    fundamentals_error: str | None = None
    # the CIK of each security the step read from the master (``_refresh_fundamentals`` already holds the rows,
    # so no extra query): the run artifact names a failing company by it (``pipeline/fundamentals_failures.py``)
    fundamentals_ciks: dict[UUID, str | None] = field(default_factory=dict)
    # members the recorded call's laggard check left out (``pipeline/laggard_sessions.py``)
    laggard_skips: tuple[Skip, ...] = ()


@timed("fundamentals")  # X5 — the step's wall time on a metered pass (`pipeline/pass_timings.py`)
def _refresh_fundamentals(
    conn: psycopg.Connection,
    thesis: Thesis,
    names: list[NameResult],
    client: EdgarClient,
    memo: PassMemo,
    ciks: dict[UUID, str | None] | None = None,
) -> list[FundamentalsResult]:
    """The filing-gated companyfacts refresh for the members this thesis's ingest just walked.

    Runs after the submissions re-pull, so a quarter filed today reaches tonight's call. ``memo``
    spans the pass: a company is refreshed at most once. ``ciks``, when given, is filled with each
    security's CIK so the artifact can name a failing company or one another writer held."""
    from pipeline.fetch_ahead import fetch_workers
    from pipeline.ingest_fundamentals import ingest_fundamentals_for_securities

    secs = []
    for n in names:
        if n.security_id in memo.securities:
            continue  # quiet: an earlier thesis tonight already refreshed this company
        if getattr(n, "lock_busy", None) or getattr(n, "onboarding_deferred", False):
            # The ingest did not walk it (another writer held the company past the wait): it is not
            # refreshed here either, rather than waiting out the same holder a second time. Nor is a name
            # the pass DEFERRED past its onboarding cap (the job loads its fundamentals with its history)
            if ciks is not None and getattr(n, "lock_busy", None):
                # the artifact lists a held company as skipped, unless it has no CIK to refresh
                held = master.get(conn, n.security_id, tenant_id=DATA_TENANT_ID)
                if held is not None:
                    ciks[held.id] = held.cik
            continue  # quiet: the lock-wait and onboarding lines of the report name it
        # the master and the fundamentals are DATA (domain.scopes): read + written under the data tenant
        sec = master.get(conn, n.security_id, tenant_id=DATA_TENANT_ID)
        if sec is not None:
            secs.append(sec)
    if ciks is not None:
        ciks.update({s.id: s.cik for s in secs})
    workers = (
        fetch_workers(bool(getattr(client, "allow_live", False)))
        if get_settings().nightly_fundamentals_prefetch
        else 1
    )
    return ingest_fundamentals_for_securities(
        conn,
        secs,
        client=client,
        tenant_id=DATA_TENANT_ID,
        memo=memo,
        # passed only with a pool: off, the call is exactly the one before the prefetch existed
        **({"prefetch_workers": workers} if workers > 1 else {}),
    )


# The data-quality screen re-judges every cached document each pass, so its historical rejections repeat
# nightly; only rows from filings this recent are printed one by one (the ones tonight's filings produced,
# where a false positive would otherwise vanish unseen). Every rejection, old or new, is COUNTED on the
# summary line and recorded on the run artifact.
_SCREEN_NEW_DAYS = 7


def _print_fundamentals(results: list[ThesisRunResult], asof: date | None = None) -> None:
    """Print the pass's one fundamentals summary line, then per-row detail lines.

    Detail: each screened row filed within ``_SCREEN_NEW_DAYS`` of ``asof``, each real failure, and
    each thesis whose whole step failed.
    """
    fund = [f for r in results for f in r.fundamentals]
    quarters = sum(f.appended for f in fund)
    known_absent = sum(1 for f in fund if f.error and f.known_absent)
    errs = [f.error for f in fund if f.error and not f.known_absent]
    absent = f", {known_absent} known without companyfacts (404, cached)" if known_absent else ""
    screened = [(f.ticker or str(f.security_id), x) for f in fund for x in f.screened]
    by_reason = Counter(x.reason for _t, x in screened)
    scr = (
        f", {len(screened)} revenue row(s) screened out (data quality: "
        + ", ".join(f"{k} {v}" for k, v in sorted(by_reason.items()))
        + ")"
        if screened
        else ""
    )
    # a successor issuer whose predecessor's share counts were held out (share basis not shown 1:1):
    # counted with the names, never silent; the data flag ``predecessor_share_basis`` says why on read
    held = sorted({f.ticker or str(f.security_id) for f in fund if getattr(f, "held_out", ())})
    hold = (
        f", predecessor share counts held out for {len(held)} name(s) ({', '.join(held)}): "
        "share basis not shown 1:1"
        if held
        else ""
    )
    print(f"fundamentals refresh: +{quarters} quarters, {len(fund)} names{absent}{scr}{hold}")
    if asof is not None:
        cutoff = asof - timedelta(days=_SCREEN_NEW_DAYS)
        for name, x in screened:
            if x.filed >= cutoff:
                print(
                    f"  fundamentals screened (new filing): {name} {x.reason} — quarter ending "
                    f"{x.period_end} filed {x.filed} value {x.value:,.0f} vs {x.reference:,.0f} "
                    f"({x.accession}); kept out of the series, never stored"
                )
    for err in errs:
        print(f"  fundamentals refresh ERROR: {err}")
    for r in results:
        if r.fundamentals_error:
            print(f"WARNING: {r.name}: fundamentals refresh failed: {r.fundamentals_error}")


# How many of the newest run artifacts the fundamentals assessment and the passenger repeat line read back.
_RECENT_RUNS = 20


def _newest_runs(runs: Iterable[dict] | None) -> list[dict]:
    """The newest ``_RECENT_RUNS`` parsed artifacts: from the pass's shared view (``cron_run_log.RunLogs``, so no
    file is parsed twice) when one is handed in, else one bounded read."""
    if runs is None:
        return list_run_logs(limit=_RECENT_RUNS)
    return list(islice(runs, _RECENT_RUNS))


def _assess_fundamentals(
    results: list[ThesisRunResult],
    *,
    allow_live: bool,
    asof: date,
    started_at: datetime,
    runs: Iterable[dict] | None = None,
) -> FundamentalsPage:
    """The fundamentals refresh's outcome against the earlier run artifacts (``fundamentals_failures.assess``),
    BEFORE this pass's artifact is written, so the artifact saves what the page says and Admin re-derives it.
    Fail-open: a fault is logged and reads as not evaluated (an empty page), so the artifact is still written.
    """
    from pipeline import fundamentals_failures as ff

    try:
        return ff.assess(
            results,
            _newest_runs(runs),
            allow_live=allow_live,
            asof=asof,
            exclude_started_at=started_at.isoformat(),
        )
    except Exception:  # noqa: BLE001 # quiet: not evaluated, which Admin shows
        _log.exception("fundamentals refresh assessment failed (fail-open)")
        return FundamentalsPage()


def _print_filing_index(results: list[ThesisRunResult]) -> None:
    """Print the pass's one filing-index line, then one ``filing index ERROR:`` line per failure.

    Counts are deduped by company across theses. Prints nothing on a night with nothing indexed,
    skipped, set aside or failed (invariant #7)."""
    appended: dict[UUID, int] = {}
    set_aside: dict[UUID, int] = {}
    skips: dict[UUID, dict[str, str]] = {}
    errors: dict[UUID, str] = {}
    labels: dict[UUID, str] = {}
    for r in results:
        for x in r.ingested:
            sid = x.security_id
            labels.setdefault(sid, x.ticker or str(sid))
            appended[sid] = appended.get(sid, 0) + (getattr(x, "filing_index_appended", 0) or 0)
            set_aside[sid] = set_aside.get(sid, 0) + (
                getattr(x, "filing_index_accepted_set_aside", 0) or 0
            )
            for key, why in getattr(x, "filing_index_skips", ()) or ():
                skips.setdefault(sid, {})[key] = why
            err = getattr(x, "filing_index_error", None)
            if err:
                errors.setdefault(sid, err)
    total = sum(appended.values())
    names = sum(1 for n in appended.values() if n)
    skipped = [why for per in skips.values() for why in per.values()]
    aside = sum(set_aside.values())
    if total or skipped or aside:
        by_reason = Counter(
            next((k for k in FILING_INDEX_SKIP_REASONS if why.startswith(k)), why)
            for why in skipped
        )
        sk = (
            f" · {len(skipped)} index row(s) skipped ("
            + ", ".join(f"{k} {v}" for k, v in sorted(by_reason.items()))
            + ")"
            if skipped
            else ""
        )
        aw = (
            f" · {aside} listed acceptance time(s) set aside (not on the filing date within EDGAR's "
            "hours; stored without one)"
            if aside
            else ""
        )
        print(f"filing index: +{total} filing(s) indexed for {names} name(s){sk}{aw}")
    for sid, err in errors.items():
        print(f"  filing index ERROR: {labels[sid]}: {err}")


def _acknowledged_ids(conn: psycopg.Connection) -> set[UUID]:
    """The security ids acknowledged unpriceable (an active ``price_feed_ack``).

    Fails open toward loud: a failed read returns ``set()`` with a warning, so no name is silenced
    on a guess. Runs in a savepoint so a fault never poisons the caller's transaction."""
    try:
        with conn.transaction():
            return price_feed_repo.acknowledged_security_ids(conn)
    except Exception as e:  # noqa: BLE001 — never the reason a pass does not run
        print(
            f"WARNING: could not read the acknowledged-unpriceable names ({e}) — every unpriceable name "
            "stays LOUD this pass and its price 404 counts as an error"
        )
        return set()  # quiet: fails loud: every name with no price stays an error tonight


def _pending_onboarding(conn: psycopg.Connection) -> dict[tuple[UUID, UUID], str]:
    """``(tenant_id, security_id) -> status`` for every name still onboarding.

    Fails open toward the full walk: a failed read returns ``{}`` with a warning. Runs in a
    savepoint so a fault never poisons the caller's transaction."""
    try:
        with conn.transaction():
            return onboarding.pending_status(conn)
    except Exception as e:  # noqa: BLE001 — never the reason a pass does not run
        print(
            f"WARNING: could not read the onboarding queue ({e}) — every member gets the full ingest "
            "this pass (a name still onboarding pays its cold history walk inside the pass)"
        )
        return {}  # quiet: no name is dropped: each gets the full walk


@dataclass
class _OnboardingPlan:
    """The pass's treatment of names still onboarding, so the pass stays bounded.

    The first ``cap`` distinct names met get the windowed walk (filings since ``since``); later ones
    are deferred. A name met again keeps the treatment it got first."""

    pending: Mapping[tuple[UUID, UUID], str]
    since: date
    cap: int  # 0 = no cap
    walked: set[UUID] = field(default_factory=set)
    deferred: set[UUID] = field(default_factory=set)

    @classmethod
    def for_pass(cls, pending: Mapping[tuple[UUID, UUID], str], asof: date) -> _OnboardingPlan:
        if not pending:  # the common night: no setting is read at all
            return cls(pending, asof, 0)
        s = get_settings()
        return cls(
            pending,
            asof - timedelta(days=max(0, s.onboard_nightly_window_days)),
            max(0, s.onboard_nightly_max_names),
        )

    def windows(self, thesis: Thesis) -> dict[UUID, OnboardingWindow]:
        out: dict[UUID, OnboardingWindow] = {}
        for m in thesis.basket:
            sid = m.security_id
            # the onboarding queue is DATA (domain.scopes): keyed on the data tenant, one load per company
            status = self.pending.get((DATA_TENANT_ID, sid)) if sid is not None else None
            if sid is None or status is None or sid in out:
                continue  # quiet: not loading its history, or its window is already set
            if sid not in self.walked and sid not in self.deferred:
                if self.cap and len(self.walked) >= self.cap:
                    self.deferred.add(sid)
                else:
                    self.walked.add(sid)
            out[sid] = OnboardingWindow(status, self.since, defer=sid in self.deferred)
        return out


def _catch_up_skip_set(
    conn: psycopg.Connection, asof: date, failed_steps: dict[str, str] | None = None
) -> dict[UUID, datetime]:
    """``thesis_id -> earliest on-time recorded_at`` for ``asof`` (``night_coverage``).

    Fails open toward running: a failed read returns ``{}`` with a warning, so the catch-up
    processes every thesis rather than skip one with no record. The failure goes in ``failed_steps``,
    which the pass puts on its run record."""
    try:
        skip = read_on_time_theses(
            conn, asof, run_at=parse_run_at(get_settings().cron_run_at), tz=market_tz()
        )
        conn.rollback()  # end the read transaction; the loop opens its own per-thesis work
        return skip
    except Exception as e:  # noqa: BLE001 — never the reason a catch-up does not run
        conn.rollback()
        if failed_steps is not None:
            failed_steps[CATCH_UP_READ] = failure_text(e)
        print(
            f"WARNING: catch-up could not read the on-time rows for {asof} ({e}) — processing EVERY "
            "thesis (an on-time row may be superseded by a late one)"
        )
        return {}  # quiet: on the run record, which Admin's Nightly issues reads


def _push_timing(asof: date) -> NightTiming:
    """``night_coverage.night_timing`` for a transition pushed now on the market clock.

    Any fault returns "current": a push label must never cost the night its record."""
    try:
        return night_timing(asof, market_now(), tz=market_tz())
    except Exception:  # noqa: BLE001 — a label never risks the record
        return "current"  # quiet: only the push's past or late label is lost


class _WorkspaceNotifiers:
    """The push destination per workspace, read once at construction (docs/FEED_LOOP.md).

    After construction ``for_workspace`` is a pure dict lookup, so nothing queries inside a
    per-thesis transaction. A workspace missing from the map gets the log notifier; an explicit
    ``override`` answers for every workspace. A failed read leaves the map empty: every workspace
    logs, and no push goes to an unconfirmed destination.
    """

    def __init__(self, conn: psycopg.Connection, override: Notifier | None = None) -> None:
        self._override = override
        self._map: dict[UUID, Notifier] = {}
        self._hooks: dict[UUID, FailureHook] = {}
        self._log_only: Notifier = notifier_for_workspace((), has_super_admin=False)
        if override is not None:
            return
        try:
            destinations = user_meta_repo.webhooks_by_workspace(conn)  # ONE query
            self._hooks = {
                wid: ops_issue.message_not_sent if d.urls else ops_issue.operator_slack_failed
                for wid, d in destinations.items()
            }
            self._map = {
                wid: notifier_for_workspace(
                    d.urls,
                    has_super_admin=d.has_super_admin,
                    recorder=_delivery_recorder(conn, d.users_by_url),
                    on_failure=self._hooks[wid],
                )
                for wid, d in destinations.items()
            }
        except Exception as exc:  # noqa: BLE001 — fail-open to the record-only notifier
            ops_issue.report(
                "message_not_sent",
                subject=EVERY_WORKSPACE,
                message=f"the webhooks could not be read ({type(exc).__name__}): any due went to the log only",
            )
            _log.warning("workspace notifier lookup failed (fail-open: log only)", exc_info=True)
        finally:
            conn.rollback()  # end the read transaction; the loop opens its own per-thesis work

    def for_workspace(self, workspace_id: UUID) -> Notifier:
        if self._override is not None:
            return self._override
        return self._map.get(workspace_id, self._log_only)

    def failure_hook(self, workspace_id: UUID) -> FailureHook | None:
        """Where a message this workspace was due on Slack is recorded when it cannot be built; ``None`` when
        its messages only reach the log."""
        if isinstance(self.for_workspace(workspace_id), LogNotifier):
            return None
        return self._hooks.get(workspace_id, ops_issue.message_not_sent)


def _delivery_recorder(
    conn: psycopg.Connection, users_by_url: dict[str, tuple[UUID, ...]]
) -> DeliveryRecorder:
    """The last-delivery recorder a workspace's Slack notifier calls after each POST.

    Writes only when ``conn`` is idle, so an open record transaction is never committed early.
    Never raises: a failed write is rolled back and logged.
    """

    def record(url: str, kind: str, outcome: Delivery) -> None:
        ids = users_by_url.get(url)
        if not ids:
            return
        try:
            if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                _log.warning("slack delivery record skipped: the connection is mid-transaction")
                return
            user_meta_repo.record_slack_delivery(
                conn,
                ids,
                url,
                kind=kind,
                delivered=outcome.delivered,
                detail=outcome.code,
            )
            conn.commit()
        except Exception:  # noqa: BLE001 — the record of a delivery never costs the pass
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass  # quiet: a dead connection raises on the pass's next query
            _log.warning(
                "slack delivery record failed (fail-open)", exc_info=True
            )  # quiet: the notifier's failure hook already recorded a failed post

    return record


def _send_transition(notifier: Notifier, evt: TransitionEvent) -> None:
    """Send one committed transition through its workspace's notifier. Never raises: a lost push is
    logged, and the record is already committed."""
    try:
        timed("notify")(notifier.notify)(evt)
    except Exception as exc:  # noqa: BLE001 — a push never costs the record or the pass
        if isinstance(notifier, LogNotifier):
            return  # quiet: no push was due; the record is committed
        ops_issue.report(
            "message_not_sent",
            subject=ARMED_PUSH,
            message=f"was not sent ({type(exc).__name__})",
        )
        _log.warning(
            "transition push failed for %s (fail-open; the record is committed)",
            one_line(evt.label, limit=None),
            exc_info=True,
        )


def run_daily(
    conn: psycopg.Connection,
    *,
    asof: date | None = None,
    known_at: datetime | None = None,
    allow_live: bool = True,
    force_refresh: bool = True,
    user_agent: str | None = None,
    notifier: Notifier | None = None,
    run_kind: str = "manual",
    catch_up: bool = False,
    known_skips: Collection[str] | None = None,
    split_detector: SplitDetector | None = None,
    gap_source: GapSource | None = None,
    failed_steps: dict[str, str] | None = None,
) -> list[ThesisRunResult]:
    """Run the daily pass over every thesis (the contract is ``_run_daily_loop``'s docstring). A thin shell: it
    owns the ``ExitStack`` that shuts down the pass's background fund-shares fetch (``fund_shares_ahead``) however
    the pass ends, so no thread outlives this call."""
    with ExitStack() as closers:
        return _run_daily_loop(
            conn,
            asof=asof,
            known_at=known_at,
            allow_live=allow_live,
            force_refresh=force_refresh,
            user_agent=user_agent,
            notifier=notifier,
            run_kind=run_kind,
            catch_up=catch_up,
            known_skips=known_skips,
            split_detector=split_detector,
            gap_source=gap_source,
            failed_steps=failed_steps,
            closers=closers,
        )


def _run_daily_loop(
    conn: psycopg.Connection,
    *,
    asof: date | None = None,
    known_at: datetime | None = None,
    allow_live: bool = True,
    force_refresh: bool = True,
    user_agent: str | None = None,
    notifier: Notifier | None = None,
    run_kind: str = "manual",
    catch_up: bool = False,
    known_skips: Collection[str] | None = None,
    split_detector: SplitDetector | None = None,
    gap_source: GapSource | None = None,
    failed_steps: dict[str, str] | None = None,
    closers: ExitStack,
) -> list[ThesisRunResult]:
    """Run the daily pass over every thesis; one ``ThesisRunResult`` each, never raising for one.

    ``force_refresh`` re-pulls fresh bars. ``run_kind`` is stamped on every recorded row and
    defaults to ``"manual"``, so a hand run never passes as the nightly record. With ``catch_up``,
    a thesis already holding an on-time record for the night is skipped entirely.
    """
    # the two tenant scopes (docs/TENANT_SCOPES.md): every ingest leg below writes the data tenant — refuse
    # the pass, loudly, when its row is missing or not kind='data' (never a silent default)
    assert_data_tenant(conn)
    asof = asof or market_today()
    # ONE explicit cfg for the whole pass, used for BOTH the assemble and its fingerprint. Holding it in a
    # local (rather than letting `call_for_thesis` default it and hashing DEFAULT_CONFIG separately) is what
    # makes the stamp HONEST: if this pass ever runs a non-default cfg, the hash follows it automatically
    # instead of describing a policy that did not produce these cards.
    cfg = DEFAULT_CONFIG
    cfg_hash = config_hash(cfg)
    code_sha = get_settings().image_sha
    ws_notifiers = _WorkspaceNotifiers(conn, notifier)
    # The canonical-primary health guard: a master with multi-row CIKs but ZERO is_primary flags resolves
    # every multi-sibling CIK to an ARBITRARY row (warrant / preferred / OTC foreign ordinary) — and nothing
    # errors, so the state is invisible unless something says it. The cron is the daily surface; the line
    # prints only in the broken state (loudness marks the exception) and names the one-command fix.
    for gap in master.primary_flag_gaps(conn):
        if gap["flagged_rows"] == 0:
            print(
                f"WARNING: tenant {gap['tenant_id']}: {gap['multi_row_ciks']} multi-row CIKs but ZERO "
                "is_primary flags — CIK->security resolution is picking ARBITRARY siblings; "
                "run `python -m pipeline.populate_master --live --apply` to stamp the canonical primaries"
            )
    # M2 — the catch-up's skip set: theses that already hold an ON-TIME row for this night
    skip = _catch_up_skip_set(conn, asof, failed_steps) if catch_up else {}
    tz = market_tz() if skip else None
    # Q8/T3 — the operator's acknowledged-unpriceable names, read once (a live pass only: nothing is
    # classified on a --no-live pass, so there is nothing to mark or excuse)
    acknowledged = _acknowledged_ids(conn) if allow_live else set()
    # Q17 — the fundamentals refresh's pass memory: one companyfacts pull per company per pass
    fund_memo = PassMemo()
    # WALK ONCE PER PASS (`pipeline/walk_memo.py`): a company an earlier thesis walked CLEANLY this pass is not
    # walked again; its rows reuse that walk's state facts with zero event counts. None = the kill switch
    # (`Settings.nightly_walk_once` false): every thesis walks its whole basket, the loop exactly as before.
    walk_memo = WalkMemo() if get_settings().nightly_walk_once else None
    # X1 — the names whose HISTORY is still loading in the staged onboarding job, read ONCE: each thesis walks
    # them with the per-filing legs windowed (never their 300-600 s cold walk) and records ingest_fresh=false
    pending_onboarding = _pending_onboarding(conn)
    onboarding_plan = _OnboardingPlan.for_pass(pending_onboarding, asof)
    # O4 (Q13) — this pass's newly-armed-names digest, one line per already-armed thesis
    digest: dict[UUID, list[DigestThesis]] = (
        {}
    )  # by the card's workspace: each group goes to its own channel
    left: dict[UUID, list[DigestLeft]] = {}  # the theses that left Armed, by workspace likewise
    out: list[ThesisRunResult] = []
    # X5 — `per_thesis` makes each thesis a timing scope on a metered pass (a pass-through otherwise)
    theses = thesis_repo.list_all(conn, workspace=WORKSPACE_ANY)
    # FETCH FUND SHARE COUNTS AHEAD (`pipeline/fund_shares_ahead.py`): a live pass only; None = the kill switch
    # (`Settings.nightly_fund_shares_ahead` false), a --no-live pass or nothing to fetch: the leg reads in line
    fund_ahead = (
        fund_shares_ahead.start(conn, theses, skip=skip, force_refresh=force_refresh)
        if allow_live and get_settings().nightly_fund_shares_ahead
        else None
    )
    if fund_ahead is not None:
        closers.callback(fund_ahead.close)
    for thesis in per_thesis(theses):
        res = ThesisRunResult(thesis_id=thesis.id, name=thesis.name)
        on_time_at = skip.get(thesis.id)
        if on_time_at is not None:
            # M2 — the night's honest on-time record stands; nothing later may supersede it
            res.skipped = (
                f"on-time call-of-record already recorded "
                f"{on_time_at.astimezone(tz).strftime('%Y-%m-%d %H:%M %Z')}"
            )
            out.append(res)
            continue  # quiet: the result says its on-time record stands, and the report counts it
        # (1) refresh facts — ingest_thesis already isolates per-name; wrap defensively so even a thesis-level
        # failure (e.g. a malformed thesis) is captured, not fatal. A fact failure does NOT block the call.
        # a fresh client PER THESIS so its live_fetches count is that thesis's own (the freeze detector)
        #
        # THE RECURRING TTL: a recurring pass must never read a submissions index warmed by a
        # daytime read, or it misses every filing accepted since. Not zero, so the filing legs'
        # back-to-back reads of one index stay free. Rationale:
        # ``ingest.edgar.client.RECURRING_CACHE_TTL_S``.
        # A per-client dial, never a per-call flag threaded through callers.
        edgar_client = EdgarClient(
            allow_live=allow_live, user_agent=user_agent, cache_ttl_s=RECURRING_CACHE_TTL_S
        )
        onboarding_windows = onboarding_plan.windows(thesis)
        # WALK ONCE PER PASS — the members an earlier thesis already walked cleanly (and not onboarding here):
        # only the rest are walked. None reusable = the unit is called exactly as before (no scope passed).
        reusable = (
            walk_memo.reusable(thesis, onboarding_windows) if walk_memo is not None else frozenset()
        )
        to_walk = WalkMemo.to_walk(thesis, reusable) if reusable else None
        walked: list[NameResult] | None = None
        try:
            if to_walk is not None and not to_walk:
                walked = []  # every member reused: nothing left to walk
            else:
                walked = ingest_thesis(
                    conn,
                    thesis.id,
                    allow_live=allow_live,
                    force_refresh=force_refresh,
                    user_agent=user_agent,
                    edgar_client=edgar_client,
                    # X1 — the not-yet-warm names, windowed (passed only when there are any: the common night
                    # calls the unit exactly as before X1)
                    **({"onboarding": onboarding_windows} if onboarding_windows else {}),
                    # The pass's split detector (each company checked once, before its price leg)
                    **({"split_detector": split_detector} if split_detector is not None else {}),
                    # W6-3b — the pass's price gap fill (Massive.com's raw bar for a close the vendor lacks)
                    **({"gap_source": gap_source} if gap_source is not None else {}),
                    # walk once per pass — only the members no earlier thesis walked cleanly
                    **({"only_security_ids": to_walk} if to_walk is not None else {}),
                    # fund share counts fetched ahead on one thread (the first read of each ETF's ticker)
                    **({"fund_source": fund_ahead.source} if fund_ahead is not None else {}),
                )
            res.ingested = (
                walk_memo.merge(thesis, walked, reusable)
                if walk_memo is not None and reusable
                else walked
            )
        except Exception as e:  # noqa: BLE001 — one thesis's ingest never aborts the cron
            conn.rollback()  # quiet: the next line puts the error on the thesis's result, which pages
            res.error = f"ingest: {e}"
            walked = None  # a thesis whose ingest raised is never memoized
        # (1b) Q17 — THE FUNDAMENTALS REFRESH, HERE and not before the loop: the companyfacts gate keys off
        # each member's submissions index, and the ingest above JUST re-pulled those at the recurring TTL —
        # so the gate reads TONIGHT's filings and a quarter accepted today is stored before this thesis's
        # call is assembled (a pre-loop leg read last night's indexes: one pass late). Live passes only.
        # FAILURE ISOLATION: the step commits per name and rolls back per name; a fault escaping it is
        # rolled back here and recorded on `fundamentals_error`, never on `error` — it can never withhold or
        # fail the call. A rollback HERE discards nothing: every ingest leg above already committed or rolled
        # back, and the call's own transaction has not begun. (Not a SAVEPOINT: the step commits per name,
        # which a savepoint forbids — the savepoint trap is a fault INSIDE the call's transaction, and this
        # step never runs in it.)
        if allow_live and res.ingested:
            try:
                res.fundamentals = tuple(
                    _refresh_fundamentals(
                        conn,
                        thesis,
                        res.ingested,
                        edgar_client,
                        fund_memo,
                        ciks=res.fundamentals_ciks,
                    )
                )
            except Exception as e:  # noqa: BLE001 — a fundamentals fault is a passenger
                conn.rollback()  # quiet: recorded as this thesis's fundamentals error, which Admin shows
                res.fundamentals_error = str(e)
        # capture the count even on a thesis-level failure — a mid-ingest raise still made real network
        # pulls, and "0 fetches" must mean the freeze, not "we bailed before the counter was read"
        res.edgar_fetches = edgar_client.live_fetches
        res.edgar_fetches_completed = edgar_client.live_completed  # O5 — what the freeze page reads
        # the ratio floor's per-company facts (a thesis whose ingest raised walked nothing: two empty sets)
        res.edgar_ciks, res.edgar_ciks_fresh = company_sets(res.ingested)
        # THE FEED-RECENCY JUDGMENT, both feeds. `ingest_thesis` reported each name's EDGES (facts:
        # the latest stored price bar, and for an ETF sleeve the latest stored shares sample); the judgment
        # belongs HERE because this is the layer that holds the run's `asof` — time stays a parameter, never
        # an ambient clock inside the ingest unit. Gated on `allow_live`: a cache-only pass must not reset
        # the newly-stale baseline the next live pass diffs against (its artifact records
        # `tape_evaluated: false`), and it is withheld from the record anyway.
        # ONE settings read, TWO thresholds: the feeds have different cadences (a price tape gets a bar
        # every session; a sleeve's sample carries the source page's own stated as-of date, measurably up
        # to two days behind the pull), so one number cannot serve both. Either at <= 0 disables that feed's
        # monitor independently — `is_tape_stale` honors it too; the gates here just skip the work. The two
        # row sets ride ONE field because they are the same question about two feeds; each row carries its
        # `kind`, and the dedup is per (kind, security) so a name stale on both is reported once per feed.
        if allow_live:
            s = get_settings()
            rows: tuple[StaleTape, ...] = ()
            # X1 — a name DEFERRED past the pass's onboarding cap ran no leg tonight: its (likely empty) edge
            # is not news and must not page as a stopped / never-priced tape. It stays listed as onboarding.
            judged = [x for x in res.ingested if not getattr(x, "onboarding_deferred", False)]
            if s.tape_stale_days > 0:
                rows += stale_tapes(
                    judged,
                    asof=asof,
                    stale_days=s.tape_stale_days,
                    closed_before_days=s.tape_closed_before_days,
                    closed_after_days=s.tape_closed_after_days,
                    # Q6 — a Form 25 that removed ANOTHER class (warrants, units ...) is not a close;
                    # its document is read through this thesis's client (forms/* cache forever)
                    removes_other_class=partial(delisted_class_is_other, edgar_client),
                )
            if s.fund_shares_stale_days > 0:
                rows += stale_fund_shares(judged, asof=asof, stale_days=s.fund_shares_stale_days)
            # Q8 — an UNPRICEABLE row the operator acknowledged goes quiet (no newly-stale page, a quiet
            # count on Admin) but stays in the inventory (#9). Only an unpriceable row can be marked.
            rows = mark_acknowledged(rows, acknowledged)
            res.tape_stale = rows
            # T3 — EXPECTED price 404s: a vendor 404 on a name tonight's classification calls CLOSED, or
            # that the operator acknowledged unpriceable, is not a name error — so it does not count toward
            # `ingest_errors` below, does not make `ingest_fresh` false, and does not page. Moved onto
            # `expected_price_misses` (artifact + one quiet report line), never dropped. A renamed (not yet
            # adopted) or unacknowledged unpriceable name's 404 stays an error: it needs the operator. The
            # fetch itself still ran — a closed name whose tape revives is noticed because it did
            # (`pipeline/price_feed.py`).
            reasons = expected_miss_reasons(rows)
            if reasons:
                res.ingested, res.expected_price_misses = excuse_expected_misses(
                    res.ingested, reasons
                )
        # WALK ONCE PER PASS — remember this thesis's CLEAN walks for the theses after it, from what the unit
        # RETURNED (before the T3 excuse: a name whose price 404 was excused is not clean, and is walked again
        # by the next thesis that holds it, as before)
        if walk_memo is not None and walked is not None:
            walk_memo.remember(walked, known_skips)
        # R2a — THE RECORDING GATE: a run that didn't meaningfully refresh must not write the log of record.
        # TWO conditions, closing two do-nothing shapes that a fact-count test can't (a --no-live run over a
        # warm cache is fast, clean, appends nothing, and does NOT error):
        #   - no-live (Source A) → allow_live False. A cache-only dev run has no business recording, period.
        #   - total ingest failure (Source C) → the ingest raised (res.error), OR names existed and EVERY one
        #     errored. NOT "appended 0" — a current thesis appends 0 on a HEALTHY run and MUST still record.
        # A partial failure (some errored, some clean) DOES record, marked via ingest_fresh (R2b).
        ingest_errors = sum(1 for x in res.ingested if x.error)
        # Names whose company another writer (a Workbench ingest, a CLI run) held past the bounded wait:
        # their legs did not run in THIS pass. NOT errors — they never count toward the recording gate below,
        # so a Workbench ingest can never withhold (or fail) a night — but the call does rest on a name this
        # pass did not refresh, so the row is stamped `ingest_fresh=false`.
        lock_busy = sum(1 for x in res.ingested if getattr(x, "lock_busy", None))
        # X1 — names whose history is still loading in the onboarding job: walked with the per-filing legs
        # windowed, so the call rests on a name this pass did not fully load — `ingest_fresh=false` (R2b's
        # meaning, exactly), never an error and never a withheld call
        onboarding_names = sum(1 for x in res.ingested if getattr(x, "onboarding", None))
        if res.error:
            res.withheld_reason = "total ingest failure"  # Source C (the ingest raised)
        elif not allow_live:
            res.withheld_reason = "no-live"  # Source A
        elif res.ingested and ingest_errors == len(res.ingested):
            res.withheld_reason = "total ingest failure"  # Source C (every name errored)
        if res.withheld_reason is not None:
            # the missing `continue`: skip assemble/notify/record entirely — a call built on a failed or
            # cache-only ingest is exactly the record the freeze investigation found masquerading as real
            out.append(res)
            continue  # quiet: the withheld reason is on the result, the report and the run record
        # (2)+(3) assemble today's call WITHOUT writing, then append only if it changed.
        committed_evt: TransitionEvent | None = None  # set only once the record is committed
        committed = False  # the record's commit returned
        try:
            card = timed("call")(call_for_thesis)(
                conn, thesis.id, asof, known_at=known_at, cfg=cfg, record=False
            )
            # (4) TRANSITION DETECTION (the notify seam): compare against the call-of-record AT OR
            # BEFORE this as-of. An event is a state or verdict move, a name newly armed on a card
            # Armed on both rows, or an Armed first call (`push_policy.pushable`); other churn
            # versions the log via record_if_changed without an event. Delivery is the adapter's
            # concern.
            #
            # `<=`, NOT `<`: THE BASELINE IS THE LATEST RECORD AT OR BEFORE THIS AS-OF, so a
            # second pass on the same day does not re-push a move the first already announced. It
            # is the same row `record_if_changed` compares against, so "unchanged card -> no row"
            # and "unchanged card -> no page" are one rule. It includes `reconstructed` rows.
            prior = calls_repo.latest_at_or_before(conn, thesis.id, asof)
            evt: TransitionEvent | None = None
            if push_policy.pushable(prior, card):
                # The event carries what the Q13 push policy classifies on (grade + armed-name count, off
                # the two cards) and, enriched FAIL-OPEN inside a SAVEPOINT, the company-level detail and a
                # quiet push's card-carried reasons (`pipeline/push_policy.py` — the SAVEPOINT-in-the-cron-
                # loop trap is documented there: this runs inside the try that rolls the record back).
                # N1 — a push about a past or LATE night says so ("asof D, recorded late").
                # The event is BUILT here and SENT only after the commit below (`_send_transition`).
                evt = push_policy.transition_event(
                    conn, thesis, prior, card, asof=asof, timing=_push_timing(asof)
                )
            # R2b — stamp the run's ingest health on the recorded row (PROVENANCE, off the card). We reach
            # here only on a healthy OR partial ingest; ingest_fresh False marks the partial one so the
            # Scoreboard can discount a call resting on names that failed to refresh.
            res.recorded = timed("record")(calls_repo.record_if_changed)(
                conn,
                card,
                thesis.tenant_id,
                ingest_fresh=(ingest_errors == 0 and lock_busy == 0 and onboarding_names == 0),
                ingest_errors=ingest_errors,
                # 0044 — the RUN IDENTITY, stamped beside the ingest health and outside `_canonical`'s
                # compare, so a deploy or a dial edit alone never re-records an unchanged card.
                config_hash=cfg_hash,
                code_sha=code_sha,
                run_kind=run_kind,
                # the row read above, handed over so the compare does not read the history again: it is
                # `record_if_changed`'s own prior only when it sits ON this as-of (the card is assembled
                # for `asof`); an earlier night's row means the thesis holds none here yet
                prior=prior if prior is not None and prior.asof == asof else None,
            )
            conn.commit()
            committed = True
            # the record is committed: only now may its move be pushed (sent below, outside this try)
            committed_evt = evt
            # O4 (Q13) — names newly armed inside an already-armed thesis, for the pass-end digest. AFTER
            # the commit (the record is safe) and never raising; a name this thesis's push already listed
            # (an upgrade push) is not repeated.
            entry = push_policy.digest_entry(
                conn,
                thesis,
                prior,
                card,
                covered=push_policy.covers_names(evt),
                on_failure=ws_notifiers.failure_hook(thesis.tenant_id),
            )
            if entry is not None:
                digest.setdefault(thesis.tenant_id, []).append(entry)
            # leaving Armed, or a de-arm no push named, is never pushed; the digest names the names
            gone = push_policy.left_entry(
                conn,
                thesis,
                prior,
                card,
                evented=evt is not None,
                on_failure=ws_notifiers.failure_hook(thesis.tenant_id),
            )
            if gone is not None:
                left.setdefault(thesis.tenant_id, []).append(gone)
        except Exception as e:  # noqa: BLE001 — one thesis's call never aborts the cron
            conn.rollback()  # quiet: put on the thesis's error below, which pages
            # `recorded` is set before the commit: a commit that raised rolled the row back, so the result
            # must not say it was recorded (None = the call step failed, the field's documented meaning). A
            # raise AFTER the commit (the digest read) leaves the committed row's answer standing. Only True
            # is reset: False wrote nothing, so the night's identical earlier row still stands.
            if not committed and res.recorded is True:
                res.recorded = None
            res.error = (f"{res.error}; " if res.error else "") + f"call: {e}"
        # THE PUSH FOLLOWS THE RECORD. A move is pushed only once its call-of-record is committed: a record that
        # raised (a statement timeout, a constraint, a dropped connection) rolled back above and sends nothing,
        # so no user holds an "ARMED" push with no row behind it, and the next pass, comparing against the same
        # prior, announces the move once. Sent outside the try and outside any open transaction (the commit and
        # the digest read both ended theirs), so a slow or failing push can never roll back or fail the record.
        if committed_evt is not None:
            res.transition = committed_evt.label
            _send_transition(ws_notifiers.for_workspace(thesis.tenant_id), committed_evt)
        if committed:
            res.laggard_skips = laggard_left_out(
                conn, thesis, card, asof=asof, known_at=known_at, cfg=cfg
            )
        out.append(res)
    # O4 (Q13) — ONE quiet digest per pass, after the loop, only when a name newly armed or a thesis left Armed
    # (fail-open: a digest fault never costs a record or another push). A catch-up / late pass carries N1's label.
    for workspace_id in dict.fromkeys([*digest, *left]):
        # X5 — its own pass-level leg (the re-arm history read + the push), one digest PER WORKSPACE
        timed("digest")(push_policy.send_digest)(
            conn,
            ws_notifiers.for_workspace(workspace_id),
            digest.get(workspace_id, []),
            asof=asof,
            timing=_push_timing(asof),
            left=left.get(workspace_id, []),
            on_failure=ws_notifiers.failure_hook(workspace_id),
        )
    return out


def assess_health(
    results: list[ThesisRunResult],
    *,
    asof: date,
    allow_live: bool,
    catch_up: bool = False,
    freeze_check: bool = True,
    benchmark_errors: int = 0,
    benchmark_leg_failed: bool = False,
    tape_stale_new: tuple[StaleFeedLabel, ...] = (),
    name_errors_new: tuple[str, ...] = (),
    audit_failed: tuple[str, ...] = (),
    split_defects_new: tuple[str, ...] = (),
    successor_cik_new: tuple[str, ...] = (),
    insider_amendments_new: tuple[str, ...] = (),
    insider_amendments_more: int = 0,
    insider_holds_new: tuple[str, ...] = (),
    insider_holds_more: int = 0,
    edgar_coverage: EdgarCoverage | None = None,
    split_called_off_new: tuple[str, ...] = (),
    fundamentals_failed_new: tuple[str, ...] = (),
    fundamentals_thesis_errors_new: int = 0,
    fundamentals_missing_new: tuple[str, ...] = (),
) -> HealthEvent | None:
    """The run's health page, or None when the run was clean (invariant #7). Pure.

    Unhealthy: a freeze (a live pass whose processed theses completed no EDGAR fetch, or whose
    ``edgar_coverage`` is starved), a withheld call, a thesis error, a failed benchmark refresh, or
    any newly reported item passed in. Results with no completed count are judged by attempts.
    """
    theses = len(results)
    # split withheld by its ACTUAL reason — a --no-live dev run is benign, a total failure is an alarm; a page
    # must report which one, not a generic "(no-live / total ingest failure)" that reads as a fault either way
    withheld_no_live = sum(1 for r in results if r.withheld_reason == "no-live")
    withheld_failure = sum(1 for r in results if r.withheld_reason == "total ingest failure")
    errored = sum(1 for r in results if r.error)
    edgar_fetches = sum(r.edgar_fetches for r in results)  # ATTEMPTS — reported, the pre-O5 verdict
    # O5 — the theses the pass PROCESSED: a --catch-up's M2-skipped theses ingested nothing by construction
    processed = [r for r in results if not r.skipped]
    edgar_fetches_completed: int | None = None
    freeze_theses: int | None = None
    if processed and all(r.edgar_fetches_completed is not None for r in processed):
        edgar_fetches_completed = sum(r.edgar_fetches_completed or 0 for r in processed)
        freeze_theses = len(processed)
        # the RATIO FLOOR beside the zero rule: too few of the eligible companies got fresh SEC data
        starved = edgar_coverage is not None and edgar_coverage.starved
        frozen = freeze_check and allow_live and (edgar_fetches_completed == 0 or starved)
    else:
        # the PRE-O5 rule, for results rebuilt from an artifact that carries no completed count — and for a
        # pass that processed nothing (every thesis skipped, or no roster), which it can never call frozen
        frozen = freeze_check and not catch_up and allow_live and theses > 0 and edgar_fetches == 0
    if not (
        withheld_no_live
        or withheld_failure
        or errored
        or frozen
        or benchmark_errors
        or benchmark_leg_failed
        or tape_stale_new
        or name_errors_new
        or audit_failed
        or split_defects_new
        or split_called_off_new
        or successor_cik_new
        or insider_amendments_new
        or insider_amendments_more
        or insider_holds_new
        or insider_holds_more
        or fundamentals_failed_new
        or fundamentals_thesis_errors_new
        or fundamentals_missing_new
    ):
        return None  # healthy — no page
    return HealthEvent(
        asof=asof,
        theses=theses,
        withheld_no_live=withheld_no_live,
        withheld_failure=withheld_failure,
        errored=errored,
        edgar_fetches=edgar_fetches,
        frozen=frozen,
        edgar_fetches_completed=edgar_fetches_completed,
        freeze_theses=freeze_theses,
        edgar_companies=edgar_coverage.eligible if edgar_coverage is not None else None,
        edgar_companies_fresh=edgar_coverage.fresh if edgar_coverage is not None else None,
        freeze_completed_floor=edgar_coverage.floor if edgar_coverage is not None else None,
        benchmark_errors=benchmark_errors,
        benchmark_leg_failed=benchmark_leg_failed,
        tape_stale_new=tape_stale_new,
        name_errors_new=tuple(name_errors_new),
        audit_failed=tuple(audit_failed),
        split_defects_new=tuple(split_defects_new),
        split_called_off_new=tuple(split_called_off_new),
        successor_cik_new=tuple(successor_cik_new),
        insider_amendments_new=tuple(insider_amendments_new),
        insider_amendments_more=insider_amendments_more,
        insider_holds_new=tuple(insider_holds_new),
        insider_holds_more=insider_holds_more,
        fundamentals_failed_new=tuple(fundamentals_failed_new),
        fundamentals_thesis_errors_new=fundamentals_thesis_errors_new,
        fundamentals_missing_new=tuple(fundamentals_missing_new),
    )


@dataclass
class DailyPassOutcome:
    """One completed daily pass: the per-thesis results plus the run metadata the artifact carries.

    The Admin "run now" job rebuilds its poll payload from this object, so the payload and the
    artifact read the same values. ``log_path`` is
    ``None`` when the fail-open artifact write failed."""

    results: list[ThesisRunResult]
    asof: date
    allow_live: bool
    started_at: datetime
    finished_at: datetime
    log_path: Path | None
    catch_up: bool = False
    benchmark_errors: int = 0
    benchmark_leg_failed: bool = False
    # Did this pass EVALUATE feed recency (live + at least one monitor enabled), and which names
    # became stale since the previous evaluated live pass — (kind, label) pairs, the label being the ticker
    # or the security id when ticker-less. The THRESHOLDS each feed was judged under ride here too:
    # the Admin panel describes an inventory, and describing it with a number the pass did not use — because
    # the setting changed between the pass and the read — would misstate what is on screen. 0 is a real
    # value (that feed's monitor was off), so readers must check for presence, never truthiness.
    tape_evaluated: bool = False
    tape_stale_new: tuple[StaleFeedLabel, ...] = ()
    tape_stale_days: int = 0
    fund_shares_stale_days: int = 0
    # I1/I2 — the run identity + the non-secret env fingerprint (``env_fingerprint``) the artifact carries
    code_sha: str | None = None
    config_hash: str | None = None
    run_kind: str | None = None
    env: dict | None = None
    # O1 — the per-name error diff, computed ONCE in the pass (the artifact and the Admin poll payload must
    # agree): was it evaluated (a live pass), the NEWLY failing (security, leg) rows, the known-failing count
    name_errors_evaluated: bool = False
    name_errors_new: tuple[NameIngestError, ...] = ()
    name_errors_known: int = 0
    # V1 — the self-audit's results (``pipeline/self_audit.py``)
    audit: tuple[AuditResult, ...] = ()
    # T4 — the split-basis monitor's outcome (``pipeline/split_basis.py``): computed ONCE in the pass, so
    # the artifact and the Admin poll payload carry the same inventory and the same new-defect diff
    split: SplitScan = field(default_factory=SplitScan)
    # T2 — the rename probe's outcome (`pipeline/rename_probe.py`): the splice-verified recommendations for
    # tonight's renamed tapes, computed ONCE in the pass so the artifact, the printed report and the Admin
    # panel all read the same probe
    rename_probe: RenameProbe = field(default_factory=RenameProbe)
    # T7 — the successor-CIK detector's outcome (`pipeline/successor_cik.py`), computed ONCE in the pass
    successor: SuccessorScan = field(default_factory=SuccessorScan)
    # Q18 — the skipped-filing diff (``pipeline/ingest_skips.py``): computed ONCE in the pass, so the
    # artifact and the Admin poll payload carry the same inventory, the same known counts and the same new
    skips: SkipDiff = field(default_factory=SkipDiff)
    # X5 — where the pass spent its time, requests and memory (`pipeline/pass_timings.py`): the snapshot the
    # artifact was first written with, replaced by the FINAL block once the post-artifact legs ran
    timings: dict | None = None
    # The Form 4/A inventory owed an operator decision (``pipeline/insider_amendment_scan.py``),
    # computed ONCE in the pass so the artifact, the printed report and the page agree
    amendments: AmendmentScan = field(default_factory=AmendmentScan)
    # 0082 — the held insider rows (``pipeline/insider_hold_scan.py``): the count by reason and the rows NEW
    # since the last evaluated pass, computed ONCE in the pass so the artifact, the printed report and the page
    # agree
    holds: HoldScan = field(default_factory=HoldScan)
    # the freeze page's RATIO FLOOR (``pipeline/edgar_coverage.py``): the pass's per-company EDGAR freshness
    # and the floor it was judged under, computed ONCE so the artifact, the Admin poll payload and the page
    # agree. None = not measured (the pass processed no thesis).
    edgar_coverage: EdgarCoverage | None = None
    # The LAST live pass's per-name split reads (``cron_run_log.previous_split_reads``, read BEFORE this
    # pass's artifact exists): the printed report announces a divide-back only when it changed. Not an
    # artifact field — the artifact carries THIS pass's reads (``split_reads``).
    split_reads_prev: dict | None = None
    # The nightly split detection (``pipeline/detect_splits.py``): the new split-list rows, the filings it
    # could not place, the Massive.com source's status — computed in the pass, so the artifact and the poll agree
    split_detect: SplitDetection = field(default_factory=SplitDetection)
    # The split-night hold's escalation (``pipeline/split_jumps.py``): released split-shaped jumps no source
    # listed, for one quiet report line (the Admin Splits panel reads them live). Not an artifact field.
    jumps: JumpScan = field(default_factory=JumpScan)
    # MISSING CLOSES (``pipeline/missing_closes.py``): the companies with no close for the night's
    # session after their price leg, the older sessions' closes still missing (loud), and the late ones that
    # arrived — computed ONCE in the pass, so the artifact, the printed report and the Admin poll agree
    missing_closes: MissingCloses = field(default_factory=MissingCloses)
    # W6-3a — THE TAPE CROSS-CHECK (``pipeline/tape_crosscheck.py``): what Yahoo answered for tonight against Massive.com's
    # raw grouped day (a count per class, the disagreements, closes we lack, stale rows that traded tonight) —
    # computed ONCE in the pass, so the artifact, the printed report and the Admin poll agree. Never paged.
    tape_crosscheck: TapeCrossCheck = field(default_factory=TapeCrossCheck)
    # the previous session's Massive.com file read once more (``pipeline/massive_reread.py``): what it changed
    massive_reread: RereadRun = field(default_factory=RereadRun)
    # the pass's price legs, counted and timed (``pipeline/price_session.py``)
    price_session: PriceSession = field(default_factory=PriceSession)
    # the pass's own steps that failed while it carried on (``pipeline/failed_steps.py``): step -> what failed
    failed_steps: dict[str, str] = field(default_factory=dict)
    # the fundamentals refresh's per-company outcome and what it pages (``pipeline/fundamentals_failures.py``),
    # computed ONCE against the earlier artifacts, so the artifact, the page and the Admin row agree
    fundamentals: FundamentalsPage = field(default_factory=FundamentalsPage)
    # W6-4 — the Massive.com reference reads for the stale price rows (``pipeline/massive_evidence.py``): the
    # evidence itself rides each row (``StaleTape.massive_ref``, in the artifact); this is the reads' count for
    # the one report line. Not an artifact field; a failure is noted in ``failed_steps``.
    massive_reference: ReferenceRun = field(default_factory=ReferenceRun)
    # V2 W3c — the platform-extraction step's block (``pipeline/nightly_extraction.py``): LATE in the pass,
    # added to the FINISHED artifact afterwards (``cron_run_log.amend_run_block``). Not a ``payload_kwargs`` field:
    # it does not exist yet when the artifact is written. None = the step did not report (a direct caller).
    platform_extraction: dict | None = None
    # The audit's missing filings (``pipeline/audit_submissions.py``): a late step, its block added to the FINISHED
    # artifact the same way. None = the step did not report (a direct caller).
    audit_submissions: dict | None = None
    # The bounded retry of first loads that failed or never finished (``pipeline/onboard_retry.py``): a late step,
    # its block added to the FINISHED artifact the same way. None = the step did not report (a direct caller).
    onboarding_retry: dict | None = None
    # The steward queue's Massive.com share reads (``pipeline/vendor_share_evidence.py``), after the extraction
    # step: the readings themselves are rows of ``vendor_share_reading``; this is the reads' count for the one
    # report line. Not an artifact field.
    vendor_share_evidence: ShareEvidenceRun = field(default_factory=ShareEvidenceRun)
    # The passenger legs that failed, as ``_record_passengers`` adds them to the FINISHED artifact. None = none did.
    passenger_failures: dict | None = None

    def payload_kwargs(self) -> dict:
        """Every run-level field ``cron_run_log.build_run_payload`` / ``write_cron_run_log`` take, from this
        outcome — ONE mapping, so the artifact the pass writes and the payload the Admin "Run daily now"
        poll rebuilds cannot drift by a forgotten keyword."""
        return {
            "asof": self.asof,
            "allow_live": self.allow_live,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "catch_up": self.catch_up,
            "benchmark_errors": self.benchmark_errors,
            "benchmark_leg_failed": self.benchmark_leg_failed,
            "tape_evaluated": self.tape_evaluated,
            "tape_stale_new": self.tape_stale_new,
            "tape_stale_days": self.tape_stale_days,
            "fund_shares_stale_days": self.fund_shares_stale_days,
            "code_sha": self.code_sha,
            "config_hash": self.config_hash,
            "run_kind": self.run_kind,
            "env": self.env,
            "name_errors_evaluated": self.name_errors_evaluated,
            "name_errors_new": self.name_errors_new,
            "name_errors_known": self.name_errors_known,
            "audit": self.audit,
            "split": self.split,
            "rename_probe": self.rename_probe,
            "successor": self.successor,
            "skips": self.skips,
            "timings": self.timings,
            "amendments": self.amendments,
            "holds": self.holds,
            "edgar_coverage": self.edgar_coverage,
            "split_detect": self.split_detect,
            "missing_closes": self.missing_closes,
            "tape_crosscheck": self.tape_crosscheck,
            "massive_reread": self.massive_reread,
            "price_session": self.price_session,
            "fundamentals": self.fundamentals,
            "failed_steps": self.failed_steps,
        }


# How many market sessions back the SPAC and fund radars read SEC's daily index, the pass's own included.
RADAR_SESSIONS = 3


def radar_days(asof: date) -> int:
    """The calendar days ending at ``asof`` that hold its last ``RADAR_SESSIONS`` sessions, so a Monday pass
    reads the Friday before again. The days between are read too: SEC can publish an index on a market holiday.
    """
    return (asof - recent_sessions(asof, RADAR_SESSIONS)[0]).days + 1


def build_gap_source(
    grouped: GroupedFetch | None, *, allow_live: bool, reread: GroupedFetch | None = None
) -> GapSource | None:
    """W6-3b — the pass's price gap fill context (``gap_fill.default_gap_source``) over tonight's grouped day and
    the previous session's ``reread``, or ``None`` (off, no key, or a fault reading the settings: printed, never raised — the pass fills nothing).
    """
    try:
        return default_gap_source(
            tonight=grouped.day if grouped is not None else None,
            allow_live=allow_live,
            reread=reread.day if reread is not None else None,
        )
    except Exception as e:  # noqa: BLE001 — a fill that cannot start never costs the pass
        print(f"WARNING: price gap fill off for this pass: {type(e).__name__}: {e}")
        return None  # quiet: the closes it would have filled stay on Admin's missing-closes list


def run_daily_pass(
    *,
    asof: date | None = None,
    allow_live: bool = True,
    notifier: Notifier | None = None,
    catch_up: bool = False,
    run_kind: str = "manual",
    run_lock: PassLock | None = None,
    on_started: Callable[[datetime, date], None] | None = None,
) -> DailyPassOutcome:
    """The cron's full unit of work, under the call-of-record lock and the crash page.

    ``run_lock`` is a lock the caller took; it is released however the pass ends
    (``None`` takes it here). Another holder raises ``PassAlreadyRunning`` before anything runs.
    Any other escaping exception sends one crash page and is re-raised unchanged.
    ``on_started`` is called once the start artifact is written."""
    # an EXPLICIT notifier answers for every push (a test seam); None = the per-workspace destinations. The OPS
    # notifier (the health / crash pages, the run fingerprint) is always the env one when none is passed.
    thesis_notifier = notifier
    notifier = notifier or get_notifier(on_failure=ops_issue.operator_slack_failed)
    lock = run_lock
    resolved_asof = asof
    started_at: datetime | None = None
    timer: pass_timings.PassTimer | None = None
    timer_token = None
    try:
        resolved_asof = asof or market_today()
        if lock is None:
            lock = acquire_pass_lock(holder=run_kind)
        started_at = datetime.now(timezone.utc)
        # X5 — the pass's meter (`pipeline/pass_timings.py`), ACTIVE for the whole pass: measurement only,
        # fail-open (a meter that cannot start leaves the pass unmeasured, never failed)
        timer = pass_timings.start()
        timer_token = pass_timings.activate(timer)
        start_path = _write_start_artifact(
            notifier,
            asof=resolved_asof,
            allow_live=allow_live,
            started_at=started_at,
            catch_up=catch_up,
            run_kind=run_kind,
        )
        _checkpoint_timings(timer, start_path, started_at)
        if on_started is not None:
            try:
                on_started(started_at, resolved_asof)
            except Exception:  # noqa: BLE001 # quiet: the record itself says the pass began
                _log.exception("the on_started hook failed (fail-open — the pass runs regardless)")
        outcome = _run_daily_pass_locked(
            asof=resolved_asof,
            allow_live=allow_live,
            notifier=notifier,
            thesis_notifier=thesis_notifier,
            catch_up=catch_up,
            run_kind=run_kind,
            started_at=started_at,
        )
        _finish_timings(outcome, timer)
        return outcome
    except PassAlreadyRunning:
        raise  # a refusal, not a crash — nothing ran, nothing to page
    except BaseException as exc:
        if not isinstance(exc, (SystemExit, GeneratorExit)):
            _page_crash(notifier, resolved_asof, exc)
            if started_at is not None:
                _mark_crashed(started_at, exc, timer)
        raise
    finally:
        pass_timings.deactivate(timer_token)
        if lock is not None:
            lock.release()


def _checkpoint_timings(
    timer: pass_timings.PassTimer | None, start_path: Path | None, started_at: datetime
) -> None:
    """After each thesis, write the timings so far onto this pass's start artifact, so a pass killed
    mid-loop still shows where it spent its time.
    """
    if timer is None or start_path is None:
        return

    def _checkpoint(timings: dict) -> None:
        amend_run_timings(
            start_path, started_at=started_at, timings=timings, status=RUN_STATUS_RUNNING
        )

    timer.on_thesis_end = _checkpoint


def _finish_timings(outcome: DailyPassOutcome, timer: pass_timings.PassTimer | None) -> None:
    """Put the final timings block onto the outcome and into the finished artifact. Fail-open: a
    fault leaves the artifact's first snapshot standing."""
    try:
        final = pass_timings.snapshot(timer)
        if final is None:
            return
        outcome.timings = final
        if outcome.log_path is not None:
            amend_run_timings(outcome.log_path, started_at=outcome.started_at, timings=final)
    except Exception:  # noqa: BLE001 # quiet: the record keeps its earlier timings
        _log.exception(
            "final pass timings failed (fail-open — the artifact keeps its first snapshot)"
        )


def _write_start_artifact(
    notifier: Notifier,
    *,
    asof: date,
    allow_live: bool,
    started_at: datetime,
    catch_up: bool,
    run_kind: str,
) -> Path | None:
    """Write the pass's start artifact with the same run identity the final one carries.

    Fail-open as a whole: returns the file's path, or ``None`` when it could not be written."""
    try:
        return write_run_start(
            asof=asof,
            allow_live=allow_live,
            started_at=started_at,
            catch_up=catch_up,
            code_sha=get_settings().image_sha,
            config_hash=config_hash(DEFAULT_CONFIG),
            run_kind=run_kind,
            env=env_fingerprint(notifier),
        )
    except Exception:  # noqa: BLE001 — the start record is best-effort, never the pass's driver
        _log.exception("cron start artifact failed (fail-open — the pass runs regardless)")
        return None  # quiet: the finished record is written on its own, and Admin alarms on a night with none


def _mark_crashed(
    started_at: datetime, exc: BaseException, timer: pass_timings.PassTimer | None = None
) -> None:
    """Re-mark this pass's start artifact ``crashed``, with the timings up to the crash.

    Fail-open against ``BaseException``: it runs while another exception propagates."""
    try:
        mark_run_crashed(
            started_at=started_at,
            crashed_at=datetime.now(timezone.utc),
            error=_crash_label(exc),
            timings=pass_timings.snapshot(timer) if timer is not None else None,
        )
    except BaseException:  # noqa: BLE001 # quiet: Admin alarms on a run left "running"
        _log.exception("the crash marker itself failed (fail-open — re-raising the original)")


def _run_daily_pass_locked(
    *,
    asof: date,
    allow_live: bool,
    notifier: Notifier,
    thesis_notifier: Notifier | None = None,
    catch_up: bool,
    run_kind: str,
    started_at: datetime | None = None,
) -> DailyPassOutcome:
    """The pass body, run by ``run_daily_pass`` under the lock and the crash page.

    Refresh legs, ``run_daily``, the run artifact, the health page and the late legs. The Admin
    "Run daily now" button runs this same body. ``started_at`` is the start artifact's stamp, so the
    final write finalizes that same file; ``None`` stamps it here.
    """
    started_at = started_at or datetime.now(timezone.utc)
    # The benchmark leg's outcome, initialized CLEAN so a --no-live pass (which skips the leg) reports
    # nothing to page. `benchmark_errors` counts individual benchmark pulls that failed; the separate
    # `benchmark_leg_failed` marks the leg raising before it produced any per-benchmark result, because "1
    # of 2 benchmarks is stale" and "nothing refreshed at all" are different news and a single count cannot
    # say which. The fundamentals refresh runs per thesis inside `run_daily` and reports below.
    benchmark_errors = 0
    benchmark_leg_failed = False
    # Q18 — THE SKIPPED-FILING BASELINE, read BEFORE the loop: an unstorable filing is re-tried every
    # pass. A filing that skipped the same way in its thesis's last-known inventory (the per-thesis
    # carry-forward, so a catch-up counts for the theses it covered — `previous_ingest_skips`) is
    # "known": the diff below counts it quietly and prints only the new, and a walk that left only known
    # unparseable filings may be reused (`walk_memo`). `None` (no baseline yet) makes everything new.
    # The read is fail-open by construction and changes only what is PRINTED and reused.
    #
    # THE RUN HISTORY, ONE VIEW FOR THE PASS (`cron_run_log.RunLogs`): every baseline below reads the earlier
    # passes' artifacts, and each used to re-glob and re-parse the whole directory (about a dozen times a
    # pass). One lazy, memoized, newest-first view is handed to all of them: a file is parsed once, when a
    # reader first reaches it. Same answers: every one of these readers counts only FINISHED artifacts, and
    # nothing finishes one while this pass runs (the run lock; this pass's own artifact reads `running` until
    # it is finalized after the last reader).
    runs = RunLogs()
    prior_skips = timed("baselines")(previous_ingest_skips)(runs=runs)
    # The split reads' baseline, read for the same reason (before this pass's artifact exists): fail-open
    # by construction, and it changes only what is PRINTED
    prior_split_reads = previous_split_reads(runs=runs)
    # THE FORM 4/A SWEEP (`pipeline/insider_amendment_scan.run_amendment_sweep`): apply every Form 4/A
    # resolved to a definite original that an older ingest left without a decision (one SYSTEM `apply` each,
    # `recorded_at = now` — a replay pinned before tonight still reads the pending state it held). BEFORE the
    # per-thesis loop, so tonight's calls read the applied state (new 4/As are applied at ingest, inside the
    # loop). Idempotent (an amendment with any decision is never touched — the operator's stay the operator's);
    # own connection + transaction; fail-open (a fault is printed loud and rides the artifact via the scan).
    amendment_sweep = timed("amendment_sweep")(run_amendment_sweep)(
        allow_live=allow_live, connect=_pass_connect
    )
    if amendment_sweep.error:
        print(f"WARNING: Form 4/A sweep failed: {amendment_sweep.error}")
    # THE SPLIT DETECTION (`pipeline/detect_splits.py`): the pass's ONE Massive.com split-reference request
    # here (fail-open: off / failed / uncached is a status on the outcome), then each company is checked inside
    # its ingest, after its 8-K leg and before its price leg. Its outcome rides the artifact + one report line.
    split_detector = timed("split_detect_start")(SplitDetector.start)(
        asof=asof, allow_live=allow_live
    )
    # W6-3a — THE TAPE CROSS-CHECK's ONE Massive.com read (`pipeline/tape_crosscheck.py`): tonight's grouped raw
    # bars, fetched once here, beside the split reference, shared with the price fill (either switch alone reads
    # it). Fail-open: off (no MASSIVE_API_KEY, or both switches off), not served yet (HTTP 403 before Massive.com's end
    # of day), uncached on a --no-live pass or failed is a status on the outcome. Judged after the loop.
    grouped = timed("tape_crosscheck_fetch")(fetch_grouped)(asof=asof, allow_live=allow_live)
    # THE PREVIOUS SESSION'S FILE, READ ONCE MORE (one request): Massive.com revises a file after the night that
    # first read it. The price legs bring the bars stored from it up to date and fill a late symbol. Fail-open:
    # a failed read changes nothing, is counted (`pipeline/massive_reread.py`) and never pages.
    reread = timed("massive_reread_fetch")(fetch_reread)(asof=asof, allow_live=allow_live)
    if allow_live and reread.day is None and reread.status != TAPE_FETCH_OFF:
        print(f"Massive.com re-read of {reread.session}: {reread.status}, {reread.note}")
    # W6-3b — THE PRICE GAP FILL's context (`ingest/prices/gap_fill.py`), built once: tonight's session reads the
    # grouped day above (no request), an older one costs one range read per name, capped per night. Fail-open:
    # off (`price_gap_fill = "off"`, no MASSIVE_API_KEY) or a fault building it is no fill, never a failed pass.
    gap_source = timed("price_gap_fill_start")(build_gap_source)(
        grouped, allow_live=allow_live, reread=reread
    )
    # THE BENCHMARK TAPE (SPY, IWM), before the loop so every read of tonight sees it, and after the grouped
    # day above so a close Yahoo lacks is filled from it. Own connection, fail-open: a fault is counted and
    # paged, never the pass's. Skipped on --no-live (`python -m pipeline.ingest_benchmarks` is the manual path).
    bench_results = []
    if allow_live:
        try:
            from pipeline.ingest_benchmarks import ingest_benchmarks

            # force_refresh=True: the recurring path MUST bypass a stale cache HIT and re-pull fresh SPY/IWM
            # bars — else the tape freezes and benchmark_rs degrades silently (the same reason
            # run_daily force-refreshes ingest_thesis).
            bench_conn = _pass_connect()
            try:
                bench_results = timed("benchmarks")(ingest_benchmarks)(
                    bench_conn, allow_live=True, force_refresh=True, gap_source=gap_source
                )
            finally:
                bench_conn.close()
            bench_bars = sum(r.bars_appended for r in bench_results)
            bench_errs = [r.error for r in bench_results if r.error]
            benchmark_errors = len(bench_errs)  # carried to the artifact + the health page
            # In-window restatements and unsettled (today's in-progress) bars, only when nonzero
            bench_rs = sum(r.bars_restated for r in bench_results)
            bench_wh = sum(r.bars_withheld for r in bench_results)
            bench_cd = sum(r.bars_closed_day for r in bench_results)  # F5 — no-session dates
            rs = f", {bench_rs} restated" if bench_rs else ""
            wh = f", {bench_wh} unsettled bar(s) withheld" if bench_wh else ""
            cd = f", {bench_cd} bar(s) dated a day with no session not stored" if bench_cd else ""
            filled = [r.ticker for r in bench_results if r.filled_dates]
            fl = f", {' and '.join(filled)} from Massive.com (Yahoo had no close)" if filled else ""
            print(
                f"benchmarks refresh: +{bench_bars} bars{rs}{wh}{cd}{fl}, {len(bench_results)} benchmarks"
            )
            for r in bench_results:
                if r.fill_error:
                    print(f"  {r.ticker} not filled from Massive.com: {r.fill_error}")
            for err in bench_errs:  # loud only when nonzero (loudness marks the exception)
                print(f"  benchmarks refresh ERROR: {err}")
        except Exception as e:  # noqa: BLE001 — a refresh leg is a passenger, never the driver
            benchmark_leg_failed = True  # G4 — still fail-open for the RUN, but no longer silent # quiet: the health page and the record say the benchmark leg failed
            print(f"WARNING: benchmarks refresh leg failed: {e}")
    failed_steps: dict[str, str] = {}
    conn = _pass_connect()
    try:
        results = run_daily(
            conn,
            asof=asof,
            allow_live=allow_live,
            notifier=thesis_notifier,
            run_kind=run_kind,
            catch_up=catch_up,
            known_skips=known_keys(prior_skips),
            split_detector=split_detector,
            **({"gap_source": gap_source} if gap_source is not None else {}),
            **({"failed_steps": failed_steps} if catch_up else {}),
        )
    finally:
        conn.close()
    if allow_live:
        _print_fundamentals(results, asof)
    # the filing index (0070) runs on every pass (a cache-only one reads the cached index): its ONE line
    _print_filing_index(results)
    finished_at = datetime.now(timezone.utc)
    # G5a — THE NEWLY-STALE DIFF, computed BEFORE the artifact is written (ordering is load-bearing: once
    # this run's artifact exists it would be its own "previous" and nothing could ever read as newly stale).
    # The diff is keyed on security_id, NOT ticker — a ticker-less name must still be able to page, and a
    # ticker changing under a name is half of why this monitor exists. `previous_stale_tapes()` returns None
    # when no evaluated live artifact exists yet (the first pass after the deploy): that is deliberately
    # treated as "everything currently stale is news", so the operator gets the inventory ONCE instead of a
    # silent first night. Thereafter only genuinely-new names page (a handful of known-dead tapes must not
    # re-page forever). A --no-live pass evaluates nothing and records `tape_evaluated: false`, so it can
    # never reset the baseline the next live pass diffs against.
    settings = get_settings()
    tape_stale_days = settings.tape_stale_days
    fund_shares_stale_days = settings.fund_shares_stale_days
    # "Evaluated" = this pass LOOKED at at least one feed. Either threshold alone is enough, so disabling
    # one monitor never demotes the artifact as a baseline for the other. The one consequence, deliberate
    # and never silent: re-ENABLING a feed later diffs against an artifact holding none of its rows, so its
    # whole current inventory pages once — the same designed behavior as the first pass after deploy.
    tape_evaluated = allow_live and (tape_stale_days > 0 or fund_shares_stale_days > 0)
    tape_stale_new: tuple[StaleFeedLabel, ...] = ()
    if tape_evaluated:
        # The diff key is `kind:security_id` — the KIND matters as much as the id now: one name can go
        # stale on its price tape and later on its fund-shares sample, and the second is news the operator
        # has not been told, with a different repair. Keyed on the id (never the ticker) because a
        # ticker-less name must still be able to page and a ticker can change under a name.
        #
        # G5b — CLOSED tapes are EXCLUDED from the diff, so a name that stopped trading (delisted / acquired
        # / deregistered) NEVER pages as newly-stale: it is not a feed gap to repair and paging "set the
        # vendor price symbol" for it would be wrong (#7/WB#3 — a page true of an expected event is noise).
        # It stays in each thesis's `tape_stale` (so the panel renders it quietly as "closed" and #9 holds
        # — never dropped from the monitor); only the loud NEWLY-STALE page skips it. T1 — the baseline
        # (`previous_stale_tapes`) skips closed rows too, so a name RECLASSIFIED closed → repair (VRME, whose
        # "closed" rested on a 2025 warrant delisting) is absent from it and pages ONCE, as the news it is.
        # Q8 — an ACKNOWLEDGED unpriceable row is quiet the same way (`StaleTape.quiet`): the operator
        # ratified "keep it, unpriced", so it never pages; a REVOKED acknowledgment is absent from the
        # baseline (which skips quiet rows too) and pages ONCE as the news it then is.
        current = {
            f"{s.kind}:{s.security_id}": s for r in results for s in r.tape_stale if not s.quiet
        }
        # The baseline is PER THESIS (`cron_run_log.carried_inventory`): each thesis as the newest pass that
        # COVERED it saw it — so a --catch-up that skipped theses (M2) counts for the ones it covered, a name
        # it first flagged pages once, and a name it saw clear pages again when it comes back.
        prior = timed("baselines")(previous_stale_tapes)(runs=runs)
        new_keys = sorted(current) if prior is None else sorted(set(current) - prior)
        tape_stale_new = tuple(
            StaleFeedLabel(kind=current[k].kind, label=current[k].label) for k in new_keys
        )
    # O1 — THE NEWLY-FAILING NAME DIFF, the stale-tape diff's twin and computed in the same place for the
    # same reason (before this run's artifact exists, or it would be its own baseline). Keyed on
    # `security_id:leg` (`pipeline/name_errors.py`): the ticker can change under a name, and the error TEXT
    # can embed a URL or retry count that would read as "new" every night. Deduped across theses — one dead
    # leg is one row. `previous_name_errors()` is None before any evaluated artifact exists (the first pass
    # after this deploys), which pages the current inventory ONCE; thereafter only a newly-failing
    # (name, leg) pages and the known ones collapse to a quiet count (`_report`). A --no-live pass's errors
    # are cache misses, not tonight's feed: it records its rows but is not evaluated (never a baseline).
    name_errors_evaluated = allow_live
    name_errors_new: tuple[NameIngestError, ...] = ()
    name_errors_known = 0
    if name_errors_evaluated:
        current_errors = dedup_name_errors(name_errors_of(x for r in results for x in r.ingested))
        prior_errors = timed("baselines")(previous_name_errors)(runs=runs)
        new_error_keys = (
            sorted(current_errors)
            if prior_errors is None
            else sorted(set(current_errors) - prior_errors)
        )
        name_errors_new = tuple(current_errors[k] for k in new_error_keys)
        name_errors_known = len(current_errors) - len(name_errors_new)
    # Q18 — THE SKIPPED-FILING DIFF, the name-error diff's twin, computed here for the same reason (before
    # this pass's artifact exists, or it would be its own baseline) against the SAME baseline the legs
    # muted on. Deduped across theses (one filing is one row). A --no-live pass is recorded but not
    # evaluated: it is never a baseline.
    tonight_skips = [s for r in results for s in thesis_skips(r)]
    tonight_skips += [s for b in bench_results for s in getattr(b, "ingest_skips", ())]
    skips = diff_skips(tonight_skips, prior_skips, evaluated=allow_live)
    # the one writer at the edge for the skip kinds routed to the issue log (``skips.kinds``)
    ops_issue.report_skips(tonight_skips)
    # T4 — THE SPLIT-BASIS MONITOR (`pipeline/split_basis.py`): one read-only, windowed scan of the active
    # basket union's stored tapes for a mixed split basis (an island, a lone cliff, a flapping bar). AFTER
    # `run_daily`, so it reads the bars tonight's price legs just re-versioned; BEFORE this run's artifact
    # is written, for the same reason as the two diffs above (once the artifact exists it would be its own
    # baseline). Flag only: nothing it finds reaches a detector or the card (abstaining on a flag was closed
    # as superseded: the split list repairs the bars, the split-night hold covers a split's first nights).
    # Fail-open for the pass — a scan fault comes back as `split.error`, which the self-audit fails on (and
    # so pages).
    split = timed("split_scan")(run_split_scan)(
        asof=asof,
        allow_live=allow_live,
        connect=_pass_connect,
        previous=partial(previous_split_defects, runs=runs),
        clock=perf_counter,
    )
    # THE SPLIT CALL-OFFS (`pipeline/detect_splits.check_called_off`): the filings tonight's split detection
    # read with call-off wording, matched against the list's newest versions by the one matcher under the
    # `split_calloff_*` settings. Each match is one report line; a NEW one (absent from `previous_called_off`, which
    # never reads a catch-up) pages once, benign-class (display only: nothing decides on it). AFTER `run_daily`
    # (the list as tonight's detection left it), BEFORE this run's artifact (else it would be its own baseline).
    # Its settings read, its read-only connection and its baseline read sit in its own fail-open try.
    timed("split_calloffs")(check_called_off)(
        split_detector.result,
        allow_live=allow_live,
        tenant_id=DATA_TENANT_ID,  # the split list is DATA (domain.scopes)
        connect=_pass_connect,
        previous=partial(previous_called_off, runs=runs),
    )
    # MISSING CLOSES (`pipeline/missing_closes.py`): every live basket company
    # with no close for tonight's session after its price leg (judged on every scheduled, settled session: the
    # market calendar decides; a night short of closes is LOUD on Admin the same night), and the previous pass's missing closes re-checked against the stored
    # bars (arrived = quiet, with the lag; still missing after a later session's pass = LOUD on Admin). A
    # MONITOR: never a call input, never paged. AFTER `run_daily` (it reads the edges tonight's price legs left)
    # and BEFORE this run's artifact is written (its previous pass is the newest FINISHED evaluated artifact —
    # this pass's own start artifact reads `running`, never a baseline). Its own read-only connection;
    # fail-open (a fault rides `missing_closes.error`, printed loud and shown on Admin).
    missing_closes = timed("missing_closes")(run_missing_closes)(
        results=results,
        asof=asof,
        allow_live=allow_live,
        started_at=started_at,
        tenant_id=DATA_TENANT_ID,  # the price tape is DATA (domain.scopes)
        connect=_pass_connect,
        payloads=lambda: runs,
        clock=perf_counter,
        benchmark_why=benchmark_reasons(
            bench_results,
            no_fill=why_no_source() if gap_source is None else None,
            file_status=grouped.status,
        ),
    )
    # W6-3a — THE TAPE CROSS-CHECK (`pipeline/tape_crosscheck.py`): the companies the missing-close check judged,
    # what Yahoo itself answered for tonight (its close, else its last price that day) against Massive.com's raw bar
    # (agree / disagree / one source / no Massive.com trade; traded with nothing stored), and each open stale
    # price row whose symbol traded tonight (a vendor gap, not a
    # rename). Then the earlier passes' findings in the artifacts, re-checked against the stored closes (no request):
    # each stays until its close agrees. A MONITOR: no tape write, never a call input, never paged. AFTER `run_daily`
    # (it reads tonight's stored closes) and BEFORE the artifact; its own read-only connections; fail-open (a fault
    # rides `error` or `carried_error`).
    tape_crosscheck = timed("tape_crosscheck")(run_tape_crosscheck)(
        results=results,
        asof=asof,
        allow_live=allow_live,
        grouped=grouped,
        tenant_id=DATA_TENANT_ID,  # the price tape and the split list are DATA (domain.scopes)
        connect=_pass_connect,
        payloads=lambda: runs,
        clock=perf_counter,
        tolerance=settings.tape_crosscheck_tolerance,
        enabled=settings.tape_crosscheck,
        protecting=protecting(),
        reread=reread.day,
    )
    massive_reread = reread_run(reread, results, bench_results, tape_crosscheck)
    price_session = price_session_run(
        results,
        tape_crosscheck,
        bench_results,
        session=asof,
        source=settings.price_session_source,
        protecting=protecting(),
    )
    # W6-4 — MASSIVE.COM'S WORD ON THE STALE PRICE ROWS (`pipeline/massive_evidence.py`): each open stale price row
    # carries what Massive.com says of its symbol (listed, active, type, delisted date) and whether it traded
    # tonight (off the grouped day above: no request). EVIDENCE, never a class. The overview is read only for a row
    # no earlier pass read (carried from the artifacts), at most `massive_reference_max_names` a night, newest
    # stale first. AFTER `run_daily` (it reads the rows the loop judged) and BEFORE the artifact (the rows carry
    # it). Fail-open: off (no key, a cap of 0), a failed read or a fault is a status, never a failed pass.
    massive_reference = timed("massive_reference")(run_massive_reference)(
        results=results,
        asof=asof,
        allow_live=allow_live,
        grouped=grouped,
        payloads=lambda: runs,
    )
    # THE SPLIT-NIGHT HOLD's ESCALATION (`pipeline/split_jumps.py`): a split-shaped jump the hold has
    # released (three sessions on) that no source ever listed goes to the operator — one quiet report line,
    # never a page (#7). The hold itself is on tonight's cards. Its own read-only connection; fail-open.
    jumps = timed("split_jumps")(run_jump_scan)(
        asof=asof,
        allow_live=allow_live,
        tenant_id=DATA_TENANT_ID,  # the price tape + the dismissals are DATA (domain.scopes)
        connect=_pass_connect,
    )
    # neither has a block of its own on the run record, so a failure is noted for Admin's Nightly issues:
    # its class name only (the full text is on the report's own line)
    for step, fault in (
        (MASSIVE_REFERENCE, massive_reference.error or massive_reference.failed_type),
        (JUMP_SCAN, jumps.error),
    ):
        if fault:
            failed_steps[step] = error_class(fault)
    # T2 — THE RENAME PROBE (`pipeline/rename_probe.py`, operator Q7 = nightly): for every stopped price
    # tape T1 marked `renamed`, ONE vendor fetch per EDGAR-listed candidate into a throwaway cache, spliced
    # against our stored tape (>= 5 shared dates, median close ratio within 1% = verified). A pending
    # RECOMMENDATION only — it writes nothing; the operator's Adopt on the Admin page applies it. Fail-open
    # for the pass (a fault rides `rename_probe.error`, printed loud and shown on Admin). Nothing to probe
    # (the common night) opens no connection and makes no request. W4-1 — the same probe also fetches the
    # OTHER symbols EDGAR lists for a never-priced (unpriceable, unacknowledged) name, marks each one's
    # listing class, and recommends only a same-class candidate whose tape is fresh by `tape_stale_days`.
    rename_probe = timed("rename_probe")(run_rename_probe)(
        results=results,
        asof=asof,
        allow_live=allow_live,
        connect=_pass_connect,
        clock=perf_counter,
        stale_days=tape_stale_days,
    )
    # THE AUTO-ADOPT (the company-list refresh's hand-off): a renamed name the refresh PINNED to its
    # old ticker (`system:rename-pin`) whose probe splice-verifies SEC's NEW ticker under the strict rule
    # (>= 20 shared bars, x1.000) is adopted onto it through the existing Adopt path (author
    # `system:auto-adopt`, shown on Admin, undoable; an undone one is never re-applied). Nothing else is ever
    # adopted on its own — every other recommendation stays the operator's click. Fail-open: a fault rides
    # `rename_probe.auto_adopt_error`. A night with no PINNED renamed row (the common night) returns the probe
    # unchanged and opens no connection.
    rename_probe = timed("rename_auto_adopt")(run_auto_adopt)(
        rename_probe, results=results, allow_live=allow_live, connect=_pass_connect
    )
    # THE SUCCESSOR-CIK DETECTOR (`pipeline/successor_cik.py`): for EVERY ingested member (fresh tapes
    # too), a stored CIK whose submissions list no tickers + SEC's ticker map assigning our symbol to another
    # CIK = the company now files under a successor issuer, and our filing legs read the dead CIK. A pending
    # RECOMMENDATION (the operator's Adopt applies it); BEFORE the artifact, so its own rows are never the
    # baseline it diffs against. Fail-open for the pass (a fault rides `successor.error`). Relevance: each
    # predecessor-link row is judged on THIS pass's asof (never the wall clock, #1); only an owed row pages.
    successor = timed("successor_scan")(run_successor_scan)(
        results=results,
        allow_live=allow_live,
        connect=_pass_connect,
        previous=partial(previous_successor_keys, runs=runs),
        clock=perf_counter,
        asof=asof,
    )
    # THE FORM 4/A INVENTORY (`pipeline/insider_amendment_scan.py`): every stored 4/A of the
    # active basket union OWED the operator's decision (only what the system cannot resolve: an
    # ambiguous link touching a signal row inside the review horizon), read whole from the amendment tables and
    # diffed against the last evaluated pass so a NEW one pages once; plus the count of SYSTEM applications
    # recorded since this pass started (the sweep above + tonight's ingest — one quiet report line, never a
    # page). BEFORE the artifact, for the same reason as the diffs above. Fail-open (a fault rides `error`).
    amendments = timed("amendment_scan")(run_amendment_scan)(
        asof=asof,
        allow_live=allow_live,
        connect=_pass_connect,
        previous=partial(previous_amendment_keys, runs=runs),
        clock=perf_counter,
        since=started_at,
        sweep=amendment_sweep,
    )
    # 0082 — THE HELD INSIDER ROWS (`pipeline/insider_hold_scan.py`): every row the ingest holds because its
    # filing's transaction date cannot be true (`insider_txn_hold`), read whole from the table and diffed
    # against the last evaluated pass so a NEW one is told once (the page names it; the known ones are one
    # quiet count). BEFORE the artifact, for the same reason as the diffs above. Fail-open (a fault rides
    # `error`).
    holds = timed("hold_scan")(run_hold_scan)(
        allow_live=allow_live,
        connect=_pass_connect,
        previous=partial(previous_hold_keys, runs=runs),
        clock=perf_counter,
    )
    # I1/I2 — THE RUN IDENTITY on the artifact: the same sha / cfg hash / run kind `run_daily` stamped on
    # every row it wrote (the identical expressions — `run_daily` holds its cfg local as DEFAULT_CONFIG and
    # reads `image_sha` the same way), plus the non-secret env fingerprint the Admin page alarms on.
    code_sha = settings.image_sha
    cfg_hash = config_hash(DEFAULT_CONFIG)
    env = env_fingerprint(notifier)
    # V1 — THE SELF-AUDIT, after the loop committed and before the artifact is written (its results ride
    # the artifact). It reads the TABLE through its own read-only connection (`_pass_connect`, so it carries
    # the statement ceiling too). Building the context can fail on a malformed RUN_AT / market zone — that
    # is reported as a FAILED audit, never a silently absent one, and never a failed pass.
    # The SETTLE check judges the price rows recorded since the previous pass that judged them (read from
    # the artifacts BEFORE this pass's own is finalized — its start artifact is `running`, never a baseline),
    # floored at the guard's deploy (`self_audit.settle_window_since`).
    try:
        settle_prev = timed("baselines")(previous_settle_audit_end)(runs=runs)
        audit_ctx = AuditContext(
            asof=asof,
            started_at=started_at,
            allow_live=allow_live,
            run_kind=run_kind,
            code_sha=code_sha,
            results=results,
            run_at=parse_run_at(settings.cron_run_at),
            tz=market_tz(),
            connect=_pass_connect,
            split=split,
            settle_at=settings.price_settle_time,
            bars_since=settle_window_since(started_at, settle_prev),
        )
        audit: tuple[AuditResult, ...] = tuple(timed("self_audit")(run_audit)(audit_ctx))
    except Exception as e:  # noqa: BLE001 # quiet: a failed audit check, which pages
        audit = (AuditResult("audit", False, f"the self-audit could not start: {_crash_label(e)}"),)
    # THE FREEZE PAGE's RATIO FLOOR — the per-company EDGAR freshness over the theses this pass processed,
    # judged against the floor in force NOW; computed once for the artifact (so the Admin history re-judges
    # it under this same floor, whatever the setting says later) and the page below.
    edgar_coverage = coverage_of(results, floor=settings.freeze_completed_floor)
    # the fundamentals refresh against the earlier artifacts (read before this pass's artifact is finished): the
    # per-company lists and what pages (two failing passes running; a thesis's whole step newly raising)
    fundamentals = _assess_fundamentals(
        results, allow_live=allow_live, asof=asof, started_at=started_at, runs=runs
    )
    outcome = DailyPassOutcome(
        results=results,
        asof=asof,
        allow_live=allow_live,
        started_at=started_at,
        finished_at=finished_at,
        log_path=None,
        catch_up=catch_up,
        benchmark_errors=benchmark_errors,
        benchmark_leg_failed=benchmark_leg_failed,
        tape_evaluated=tape_evaluated,
        tape_stale_new=tape_stale_new,
        tape_stale_days=tape_stale_days,
        fund_shares_stale_days=fund_shares_stale_days,
        code_sha=code_sha,
        config_hash=cfg_hash,
        run_kind=run_kind,
        env=env,
        name_errors_evaluated=name_errors_evaluated,
        name_errors_new=name_errors_new,
        name_errors_known=name_errors_known,
        audit=audit,
        split=split,
        rename_probe=rename_probe,
        successor=successor,
        skips=skips,
        # X5 — the timings so far; `run_daily_pass` amends the artifact with the final block (post-legs)
        timings=pass_timings.snapshot(),
        amendments=amendments,
        holds=holds,
        edgar_coverage=edgar_coverage,
        split_reads_prev=prior_split_reads,
        split_detect=split_detector.result,
        jumps=jumps,
        missing_closes=missing_closes,
        tape_crosscheck=tape_crosscheck,
        massive_reread=massive_reread,
        price_session=price_session,
        massive_reference=massive_reference,
        fundamentals=fundamentals,
        failed_steps=failed_steps,
    )
    # The cron's run-of-record, so the next freeze is noticed by the platform, not by eye. Written
    # AFTER the run from the collected results (write-only, no DB); fail-open, so it never fails the cron.
    # The path is the started-at instant, so this FINALIZES the start artifact (status "finished").
    outcome.log_path = timed("artifact_write")(write_cron_run_log)(
        results, **outcome.payload_kwargs()
    )
    # The DURABLE page: a freeze / withheld / errored run alerts through the notifier (Slack when
    # configured, else a loud log line). Healthy runs are silent. This is what makes the platform
    # notice its own blindness. Fail-open (notify_health never raises). The FREEZE predicate reads
    # COMPLETED fetches over the theses the pass processed: a catch-up's skipped theses are out of
    # it and the rest are judged like any pass (`catch_up` matters only when re-deriving an older
    # artifact). The benchmark leg's counts page here too, and they are on the artifact above so the
    # admin history re-derives the SAME verdict this run paged (never a green row over a night that
    # alerted).
    health = assess_health(
        results,
        asof=asof,
        allow_live=allow_live,
        catch_up=catch_up,
        benchmark_errors=benchmark_errors,
        benchmark_leg_failed=benchmark_leg_failed,
        tape_stale_new=tape_stale_new,
        # O1 + V1 — the newly-failing names and the failed audit checks page through the SAME event
        name_errors_new=tuple(e.label for e in name_errors_new),
        audit_failed=failed_labels(audit),
        # T4 — the NEW split-basis defects page once (benign-class: a vendor tape defect, flag only)
        split_defects_new=split.new_labels,
        # The listed splits a filing NEWLY calls off page once (benign-class: display only)
        split_called_off_new=split_detector.result.called_off_new_labels,
        # the fundamentals refresh: companies failing two passes running, theses whose step newly raised (benign)
        fundamentals_failed_new=fundamentals.paged,
        fundamentals_thesis_errors_new=fundamentals.thesis_errors_new,
        fundamentals_missing_new=fundamentals.missing,
        # T7 — the NEW successor-CIK rows page once (benign-class: a data gap the operator's Adopt repairs)
        successor_cik_new=successor.new_labels,
        # The NEW Form 4/A amendments owed a decision page once (benign-class)
        insider_amendments_new=amendments.new_labels,
        insider_amendments_more=amendments.new_more,
        # 0082 — the NEW held insider rows page once (benign-class: a filer's impossible date, held)
        insider_holds_new=holds.new_labels,
        insider_holds_more=holds.new_more,
        # the RATIO FLOOR: too few of the eligible companies got fresh SEC data pages FROZEN too
        edgar_coverage=edgar_coverage,
    )
    if health is not None:
        timed("health_page")(notifier.notify_health)(health)
    _mark_late_steps(outcome, finished=False)
    # The SPAC shell sweep (facts-only blank-check enrichment) — BEFORE the radar leg, so the same
    # night's run_spac_radar (which reads known_shell_ciks at its start) sees freshly-enriched
    # shells and collects their 8-K/proxy/25 events. The units-U / "Acquisition Corp" pattern only
    # SELECTS which CIKs to fetch; the SEC sicDescription is the sole shell-or-not authority (#3 —
    # the existing spacClass classifier does the flagging). Same discipline as the legs above: own
    # connection + lazy import + fail-open; a sweep fault never fails the call cron. The week's FIRST
    # session adds the de-SPAC re-enrich (reenrich=True re-pulls the current Blank Checks set, least-
    # recently-enriched first) so a completed merger's SIC flip stops the flag within a week — the gate
    # must be a SESSION because the cron fires on sessions only (pipeline/schedule.py), and it is the
    # first session rather than Monday because a Monday holiday has no pass (the Tuesday after
    # it carries the week's re-enrich). Skipped on --no-live
    # (the recording-gate philosophy; `python -m pipeline.spac_sweep --live` is the manual path).
    # Each leg below that raises, or reports per-item errors, is recorded in `passengers` for the artifact.
    passengers: list[dict] = []
    radar_skips: list[Skip] = []
    if allow_live:
        try:
            from radar.shell_sweep import run_shell_sweep

            sweep_conn = _pass_connect()
            try:
                sw = timed("shell_sweep")(run_shell_sweep)(
                    sweep_conn, allow_live=True, reenrich=is_first_session_of_week(asof)
                )
            finally:
                sweep_conn.close()
            print(f"shell sweep: {sw.summary}")
            for err in sw.errors:
                print(f"  shell sweep ERROR: {err}")
            _note_passenger(passengers, "shell_sweep", errors=sw.errors)
        except Exception as e:  # noqa: BLE001 # quiet: listed as a failed leg on Admin
            print(f"WARNING: shell sweep leg failed: {e}")
            _note_passenger(passengers, "shell_sweep", raised=e)
    # The SPAC Radar's universe-level leg (docs/FEED_LOOP.md, passenger legs) — deliberately
    # OUTSIDE run_daily: its own connection + EdgarClient, so it can never pollute the per-thesis
    # edgar_fetches freeze counters or the recording gate. Fail-open: a radar fault never fails the
    # call cron (printed loud, not raised). Skipped on --no-live (the recording-gate philosophy — a
    # cache-only run can't scan new indexes; the CLI `python -m pipeline.spac_radar` is the manual path).
    # The nightly leg passes the notifier so a shell that transitions INTO `announced` AND matches a
    # thesis fires an ANNOUNCED-only page (#7); the page runs after the radar's own commits and is
    # fail-open inside run_spac_radar, so it can never roll back radar facts or fail this leg.
    if allow_live:
        try:
            from radar.spac import run_spac_radar

            radar_conn = _pass_connect()
            try:
                # the page goes to each card's OWN workspace destination (the per-thesis pushes' rule),
                # never the ops channel; the match leg reads every workspace's cards (WORKSPACE_ANY)
                ws_notifiers = _WorkspaceNotifiers(radar_conn, thesis_notifier)
                rr = timed("spac_radar")(run_spac_radar)(
                    radar_conn,
                    until=asof,
                    days=radar_days(asof),
                    allow_live=True,
                    notifier_for=ws_notifiers.for_workspace,
                    workspace=WORKSPACE_ANY,
                )
            finally:
                radar_conn.close()
            print(f"SPAC radar: {rr.summary}")
            for err in rr.errors:
                print(f"  SPAC radar ERROR: {err}")
            _note_passenger(passengers, "spac_radar", errors=rr.errors)
            radar_skips.extend(getattr(rr, "skips", ()))
        except Exception as e:  # noqa: BLE001 # quiet: listed as a failed leg on Admin
            print(f"WARNING: SPAC radar leg failed: {e}")
            _note_passenger(passengers, "spac_radar", raised=e)
    # The fund launch radar (docs/FUND_RADAR.md) — one more passenger leg, the SPAC radar's shape: own connection
    # + own recurring-TTL EdgarClient, lazy import, `allow_live` only (a cache-only run cannot scan new
    # indexes; `python -m pipeline.fund_radar` is the manual path), fail-open (printed loud, never raised).
    # Display only: it never imports `calls/`, so it cannot fire, arm or grade anything.
    if allow_live:
        try:
            from radar.funds import run_fund_radar

            fund_conn = _pass_connect()
            try:
                fr = timed("fund_radar")(run_fund_radar)(
                    fund_conn, until=asof, days=radar_days(asof), allow_live=True
                )
            finally:
                fund_conn.close()
            print(f"fund radar: {fr.summary}")
            for err in fr.errors:
                print(f"  fund radar ERROR: {err}")
            _note_passenger(passengers, "fund_radar", errors=fr.errors)
            radar_skips.extend(getattr(fr, "skips", ()))
        except Exception as e:  # noqa: BLE001 # quiet: listed as a failed leg on Admin
            print(f"WARNING: fund radar leg failed: {e}")
            _note_passenger(passengers, "fund_radar", raised=e)
    if radar_skips:
        _record_radar_skips(outcome, radar_skips, walk=tonight_skips, previous=prior_skips)
    # THE AUDIT'S MISSING FILINGS (`pipeline/audit_submissions.py`): the complete submission of each filing a
    # steward cited that the share-count audit cannot read from the cache, at most `MAX_FETCHES_PER_NIGHT`, through
    # the nightly's recurring client. Before the extraction step, so that step stays last (its block says the
    # passenger legs are reported, `nightly_issues.LEGS_REPORTED_KEYS`). Fail-open; a raise or a failed fetch is a
    # passenger failure (Admin's Nightly issues).
    submissions_failed, submission_errors = _audit_submissions_leg(
        outcome=outcome, allow_live=allow_live, runs=runs
    )
    _note_passenger(
        passengers, "audit_submissions", errors=submission_errors, raised=submissions_failed
    )
    # THE DATA FLAGS' INPUTS (`pipeline/flag_inputs.py`): which files and records the flags need could not be read,
    # on this pass's finished artifact, so it sees what a reader sees now. Display and monitoring only.
    _note_passenger(
        passengers, "flag_inputs", raised=_flag_inputs_leg(outcome=outcome, allow_live=allow_live)
    )
    # THE PLATFORM-EXTRACTION STEP, after everything above: every thesis's call of
    # record was written and committed in `run_daily` above, the artifact is finished, the health page sent, the
    # passenger legs done.
    # Nothing it writes is read by the call path; it never raises; its block is added to the finished artifact.
    extraction_failed = _platform_extraction_leg(outcome=outcome, allow_live=allow_live)
    if extraction_failed is not None:
        _note_passenger(passengers, "platform_extraction", raised=extraction_failed)
    # FIRST LOADS THAT FAILED OR NEVER FINISHED (`pipeline/onboard_retry.py`): a few names a night, on the cron's
    # live pass only, after extraction so it spends only the time that step left. Nothing it loads reaches tonight's
    # calls (recorded above). A raise, a name that failed again or an early stop is a passenger failure.
    retry_failed, retry_errors = _onboarding_retry_leg(outcome=outcome, allow_live=allow_live)
    _note_passenger(passengers, "onboarding_retry", errors=retry_errors, raised=retry_failed)
    # the passengers' failures: on the finished artifact, and one plain line when a leg raised two passes running
    _record_passengers(outcome, passengers, runs=runs)
    # MASSIVE.COM'S SHARE COUNT FOR THE STEWARD'S QUEUE (`pipeline/vendor_share_evidence.py`), AFTER the extraction
    # step, so a company whose share-count candidate that step flagged tonight (committed on its own connections)
    # is in the queue this read sees and gets its second-source reading the same night. Steward evidence only: it
    # appends to `vendor_share_reading`, never a platform value, and nothing on the call path reads a reading. It
    # ends with the filing search (`pipeline/vendor_share_filing_search.py`): for a queue company whose latest
    # reading differs, one EDGAR full-text search for the vendor's number, stored as evidence the same way. Its
    # own connection, a commit per company, at most `vendor_share_evidence_max_names` reads (20 x 13 s, about 4.3
    # minutes), and no read once less than its reserve of the pass's time bound is left. It never raises: every
    # outcome is a status on the outcome and one quiet report line. Never paged.
    outcome.vendor_share_evidence = timed("vendor_share_evidence")(run_vendor_share_evidence)(
        allow_live=allow_live, connect=_pass_connect, pass_started_at=outcome.started_at
    )
    _mark_late_steps(outcome, finished=True)
    return outcome


def _record_radar_skips(
    outcome: DailyPassOutcome,
    radar: list[Skip],
    *,
    walk: list[Skip],
    previous: SkipInventory | None,
) -> None:
    """Add the filings the radars left out to the pass's skip diff, on the outcome and on its finished
    artifact (the radars run after both are first written)."""
    outcome.skips = diff_skips([*walk, *radar], previous, evaluated=outcome.allow_live)
    ops_issue.report_skips(radar)
    for s in outcome.skips.new:
        if s.kind in RADAR_KINDS:
            print(f"  {s.line()}")
    if outcome.log_path is not None:
        block = outcome.skips.payload()
        for key in ("ingest_skips", ROWS_KEY):
            amend_run_block(
                outcome.log_path, started_at=outcome.started_at, key=key, block=block[key]
            )


def _mark_late_steps(outcome: DailyPassOutcome, *, finished: bool) -> None:
    """Say on this pass's finished artifact whether its late steps ran to their end. Fail-open."""
    if outcome.log_path is not None:
        amend_run_block(
            outcome.log_path,
            started_at=outcome.started_at,
            key=LATE_STEPS_KEY,
            block={"finished": finished},
        )


def _platform_extraction_leg(*, outcome: DailyPassOutcome, allow_live: bool) -> str | None:
    """Run the platform-extraction step (``pipeline/nightly_extraction.py``) fail-open.

    Its block rides the outcome and is added to this pass's finished artifact. Returns the step's
    failure text (its block's ``error``, or the exception text), else None.
    """
    try:
        from pipeline import nightly_extraction as leg

        if allow_live:
            block = timed("platform_extraction")(leg.run_nightly_extraction)(
                pass_started_at=outcome.started_at, live=True, connect=_pass_connect
            )
        else:
            block = leg.skipped_no_live_block()
        outcome.platform_extraction = block
        if outcome.log_path is not None:
            amend_run_block(
                outcome.log_path, started_at=outcome.started_at, key=leg.BLOCK_KEY, block=block
            )
        line = str(block.get("admin_line", ""))
        print(f"WARNING: {line}" if block.get("attention") else line)
        if block.get("status") == "error":
            return str(block.get("error") or "the step reported status error")
    except Exception as e:  # noqa: BLE001 — the step is a passenger, never the driver
        print(f"WARNING: platform extraction step failed: {e}")
        return f"{type(e).__name__}: {e}"  # quiet: the caller lists it as a failed leg on Admin
    return None


def _flag_inputs_leg(*, outcome: DailyPassOutcome, allow_live: bool) -> str | None:
    """Check the data flags' inputs (``pipeline/flag_inputs.py``) and put the block on this pass's finished
    artifact. Fail-open: returns the failure text, else None."""
    try:
        from pipeline import flag_inputs as leg

        block = timed("flag_inputs")(leg.run)(
            live=allow_live,
            connect=_pass_connect,
            asof=outcome.asof,
            started_at=outcome.started_at,
        )
        if outcome.log_path is not None:
            amend_run_block(
                outcome.log_path, started_at=outcome.started_at, key=leg.BLOCK_KEY, block=block
            )
        print(leg.report_line(block))
        return block.get("error")
    except Exception as e:  # noqa: BLE001 — the step is a passenger, never the driver
        print(f"WARNING: data flag input step failed: {e}")
        return f"{type(e).__name__}: {e}"  # quiet: the caller records it as a passenger failure


def _audit_submissions_leg(
    *, outcome: DailyPassOutcome, allow_live: bool, runs: Iterable[dict] | None = None
) -> tuple[str | None, list[str]]:
    """Run the missing-filings audit (``pipeline/audit_submissions.py``) as a fail-open passenger.

    Its block rides the outcome and is added to this pass's finished artifact. Returns the step's
    failure text or None, and one text per failed fetch plus one for an early stop.
    """
    try:
        from pipeline import audit_submissions as leg

        prev = _previous_live_runs(outcome.started_at, n=1, runs=runs) if allow_live else []
        block = timed("audit_submissions")(leg.run)(
            live=allow_live,
            connect=_pass_connect,
            pass_started_at=outcome.started_at,
            previous_block=prev[0].get(leg.BLOCK_KEY) if prev else None,
        )
        outcome.audit_submissions = block
        if outcome.log_path is not None:
            amend_run_block(
                outcome.log_path, started_at=outcome.started_at, key=leg.BLOCK_KEY, block=block
            )
        failed = block.get("status") == leg.STATUS_ERROR
        line = str(block.get("admin_line", ""))
        print(f"WARNING: {line}" if failed or block.get("failed") or block.get("stopped") else line)
        errors = [str(e) for e in block.get("errors") or []]
        if block.get("stopped"):
            errors.insert(
                0, f"stopped early ({block['stopped']}); {block.get('left', 0)} left for tomorrow"
            )
        return (
            str(block.get("error") or "the step reported status error") if failed else None,
            errors,
        )
    except Exception as e:  # noqa: BLE001 — the step is a passenger, never the driver
        print(f"WARNING: audit filings step failed: {e}")
        return f"{type(e).__name__}: {e}", []  # quiet: the caller lists it as a failed leg on Admin


def _onboarding_retry_leg(
    *, outcome: DailyPassOutcome, allow_live: bool
) -> tuple[str | None, list[str]]:
    """Run the first-load retry (``pipeline/onboard_retry.py``) as a fail-open passenger.

    Its block rides the outcome and is added to this pass's finished artifact. Returns the step's
    failure text or None, and one text per name that failed again plus one for an early stop.
    """
    try:
        from pipeline import onboard_retry as leg

        block = timed("onboarding_retry")(leg.run)(
            live=allow_live,
            run_kind=outcome.run_kind or "manual",
            asof=outcome.asof,
            connect=_pass_connect,
            pass_started_at=outcome.started_at,
        )
        outcome.onboarding_retry = block
        if outcome.log_path is not None:
            amend_run_block(
                outcome.log_path, started_at=outcome.started_at, key=leg.BLOCK_KEY, block=block
            )
        failed = block.get("status") == leg.STATUS_ERROR
        errors = [str(e) for e in block.get("errors") or []]
        if block.get("stopped"):
            errors.insert(
                0,
                f"stopped early ({block['stopped']}); {block.get('left', 0)} left for the next night",
            )
        line = str(block.get("admin_line", ""))
        print(f"WARNING: {line}" if failed or errors else line)
        return (
            str(block.get("error") or "the step reported status error") if failed else None,
            errors,
        )
    except Exception as e:  # noqa: BLE001 # quiet: returned, and recorded as a failed leg
        print(f"WARNING: onboarding retry step failed: {e}")
        return f"{type(e).__name__}: {e}", []


# The passenger legs' failures on the finished artifact (``_record_passengers``): the top-level key, how many
# item error texts each leg keeps, and how long each text may be (one line).
PASSENGER_BLOCK_KEY = "passenger_failures"
PASSENGER_SAMPLES = 3
PASSENGER_TEXT_CHARS = 200


def _note_passenger(
    out: list[dict],
    leg: str,
    *,
    errors: Collection[object] = (),
    raised: BaseException | str | None = None,
) -> None:
    """Add one passenger leg's failure to ``out``: the leg failed whole (``raised``: the exception, or the failure
    text a leg reports instead of raising), or it finished with per-item errors (``errors``). A leg that finished
    with none adds nothing (loud only when there is something)."""
    texts = [one_line(e, PASSENGER_TEXT_CHARS) for e in (errors or ())]
    if raised is None and not texts:
        return
    if isinstance(raised, BaseException):
        raised = f"{type(raised).__name__}: {raised}"
    out.append(
        {
            "leg": leg,
            "raised": raised is not None,
            "error": one_line(raised, PASSENGER_TEXT_CHARS) if raised is not None else None,
            "errors": len(texts),
            "samples": texts[:PASSENGER_SAMPLES],
        }
    )


def _previous_live_runs(
    started_at: datetime, n: int = 2, *, runs: Iterable[dict] | None = None
) -> list[dict]:
    """The newest ``n`` FINISHED live artifacts other than this pass's (any run kind), newest first. A file read
    only."""
    from pipeline.cron_run_log import is_finished

    me = started_at.isoformat()
    out: list[dict] = []
    for doc in _newest_runs(runs):
        if len(out) >= n:
            break
        if doc.get("started_at") == me:
            continue  # quiet: this pass's own record
        if is_finished(doc) and doc.get("mode") == "live":
            out.append(doc)
    return out


def _legs_of(doc: Mapping | None) -> dict[str, Mapping]:
    """One artifact's ``passenger_failures`` entries by leg (none when the block is absent)."""
    block = (doc or {}).get(PASSENGER_BLOCK_KEY)
    legs = block.get("legs") if isinstance(block, Mapping) else None
    return {
        str(x.get("leg")): x
        for x in (legs if isinstance(legs, list) else [])
        if isinstance(x, Mapping) and x.get("leg")
    }


def _repeat_legs(raised: list[str], previous: list[dict]) -> list[str]:
    """The legs that just became "raised on two passes running": raised tonight AND on the previous finished live
    pass, where that pass neither sent the line already (``repeat_paged``) nor followed another raise of the same
    leg (it then already qualified). So a leg that keeps raising sends one line, on its second night.
    """
    prev = _legs_of(previous[0]) if previous else {}
    before = _legs_of(previous[1]) if len(previous) > 1 else {}
    out = []
    for leg in raised:
        p = prev.get(leg)
        if not (p and p.get("raised")) or p.get("repeat_paged"):
            continue  # quiet: it did not also fail last time, or that line was already sent
        b = before.get(leg)
        if b and b.get("raised"):
            continue  # quiet: it already failed twice running, when the line was sent
        out.append(leg)
    return out


def _record_passengers(
    outcome: DailyPassOutcome, passengers: list[dict], *, runs: Iterable[dict] | None = None
) -> None:
    """Put the passenger legs' failures on the outcome and on this pass's finished artifact. Fail-open.

    No page on a first failure. A leg that failed whole on the previous finished live pass too gets
    one plain line through the env webhook, only on the night that first becomes true."""
    if not passengers:
        return
    block = {"legs": passengers}
    outcome.passenger_failures = block
    recorded = False
    try:
        raised = [p["leg"] for p in passengers if p["raised"]]
        repeat = (
            _repeat_legs(raised, _previous_live_runs(outcome.started_at, runs=runs))
            if raised
            else []
        )
        for p in passengers:
            if p["leg"] in repeat:
                p["repeat_paged"] = True
        if outcome.log_path is not None:
            amend_run_block(
                outcome.log_path,
                started_at=outcome.started_at,
                key=PASSENGER_BLOCK_KEY,
                block=block,
            )
        recorded = True  # a block not written is counted by its writer
        if not repeat:
            return
        text = (
            f"cron {outcome.asof}: passenger leg(s) failed on two passes running: "
            f"{', '.join(repeat)} (the call record is unaffected; details in the run artifact)"
        )
        _log.warning("%s", text)
        url = get_settings().slack_webhook_url
        if url:
            import notify

            delivered, detail = notify.post_text(url, text)
            if not delivered:
                ops_issue.operator_slack_failed(REPEAT_LINE, detail)
                _log.warning("passenger repeat line not delivered: %s (fail-open)", detail)
    except Exception as exc:  # noqa: BLE001  # quiet: counted in the issue log below
        _log.exception("passenger failure record failed (fail-open)")
        if recorded:
            ops_issue.operator_slack_failed(REPEAT_LINE, type(exc).__name__)
        else:
            ops_issue.run_record_not_saved(PASSENGER_BLOCK_KEY, type(exc).__name__)


def print_lock_waits(results: list[ThesisRunResult]) -> None:
    """Print what the per-company write lock cost this pass, deduped per security.

    Loud, one line per name another writer held past the wait (not ingested by this pass); one
    quiet line for the names waited for and then ingested. Nothing when neither happened.
    """
    busy: dict[UUID, str] = {}
    waited: dict[UUID, float] = {}
    for r in results:
        for x in r.ingested:
            if getattr(x, "lock_busy", None):
                busy[x.security_id] = f"{x.ticker or x.security_id}: {x.lock_busy}"
            elif getattr(x, "lock_waited_s", 0.0):
                waited[x.security_id] = max(x.lock_waited_s, waited.get(x.security_id, 0.0))
    if busy:
        print(
            f"COMPANY LOCK — {len(busy)} name(s) NOT ingested by this pass (another writer held the "
            "company past the wait; its theses recorded with ingest_fresh=false):"
        )
        for line in busy.values():
            print(f"  {line}")
    if waited:
        print(
            f"{len(waited)} name(s) waited for another writer's company lock, then ingested "
            f"(longest {max(waited.values()):.0f}s)"
        )


def print_onboarding(results: list[ThesisRunResult], *, show: int = 30) -> None:
    """Print one quiet line naming the names still onboarding (the first ``show``, then a count).

    Quiet on purpose: onboarding is an expected state, not news (invariant #7).
    """
    names: dict[UUID, tuple[str, str, bool]] = {}
    since: date | None = None
    for r in results:
        for x in r.ingested:
            status = getattr(x, "onboarding", None)
            if status:
                deferred = bool(getattr(x, "onboarding_deferred", False))
                names.setdefault(x.security_id, (x.ticker or str(x.security_id), status, deferred))
                since = getattr(x, "filed_since", None) or since
    if not names:
        return
    shown = [
        f"{label}{' (onboarding FAILED)' if st == 'failed' else ''}{' (deferred)' if dfr else ''}"
        for label, st, dfr in names.values()
    ]
    deferred_n = sum(1 for _, _, dfr in names.values() if dfr)
    more = f" … and {len(shown) - show} more (Admin → Onboarding)" if len(shown) > show else ""
    window = f"tonight read their filings since {since} only" if since else "not ingested tonight"
    cap = (
        f" ({deferred_n} past tonight's onboarding cap were not ingested at all — the job loads them)"
        if deferred_n
        else ""
    )
    print(
        f"{len(names)} name(s) still onboarding — their history loads outside the nightly window; {window}"
        f"{cap}; their theses recorded with ingest_fresh=false: {', '.join(shown[:show])}{more}"
    )


def _report(
    results: list[ThesisRunResult],
    *,
    name_errors_new: tuple[NameIngestError, ...] = (),
    name_errors_known: int = 0,
    name_errors_evaluated: bool = True,
    split: SplitScan | None = None,
    probe: RenameProbe | None = None,
    successor: SuccessorScan | None = None,
    skips: SkipDiff | None = None,
    amendments: AmendmentScan | None = None,
    split_reads_prev: dict | None = None,
    holds: HoldScan | None = None,
) -> int:
    """Print a per-thesis summary; return the number of theses that errored.

    The count is not the exit signal (``_failed_to_record`` is). Monitor blocks print new items
    loud, one line each, and known ones as one quiet count; theses a ``--catch-up`` skipped
    collapse into one quiet line.
    """
    appended = sum(1 for r in results if r.recorded)
    unchanged = sum(1 for r in results if r.recorded is False)
    withheld = [r for r in results if r.withheld_reason]
    errored = [r for r in results if r.error]
    skipped = [r for r in results if r.skipped]
    for r in results:
        if r.skipped:
            continue  # quiet: the report's one catch-up line counts it
        if r.error:
            mark = f"ERROR: {r.error}"
        elif r.withheld_reason:
            mark = f"WITHHELD ({r.withheld_reason}) — call NOT recorded"
        elif r.recorded:
            mark = "call-of-record APPENDED"
        else:
            mark = "unchanged (no new row)"
        facts = sum(
            x.form4_appended + x.price_bars_appended + x.fund_shares_appended for x in r.ingested
        )
        # its own name: `skipped` above is the list of catch-up-skipped theses the closing lines read
        form4_skipped = sum(x.form4_skipped for x in r.ingested)
        sk = f" · {form4_skipped} form4 skipped" if form4_skipped else ""  # loud only when nonzero
        # P1 — TRANSACTIONS the sanity bound refused (a filer's impossible date: a leading-zero year, or a
        # year after the accession's own filing year) and this pass newly HELD (`insider_txn_hold`, 0082 —
        # never stored as a fact). Loud only when nonzero, like every other exception count on this line. It
        # is an AGGREGATE for a gate to watch; the per-row detail (accession, insider, sequence, raw date,
        # reason) already printed in full during the ingest leg above — the count accompanies that report
        # and must never be read as a substitute for it.
        rejected = sum(x.form4_txn_rejected for x in r.ingested)
        rj = f" · {rejected} insider txn held (impossible date)" if rejected else ""
        rv = sum(x.price_bars_reversioned for x in r.ingested)
        rvs = (
            f" · {rv} bars RE-VERSIONED (restated)" if rv else ""
        )  # a split re-base — loud only then
        frv = sum(x.fund_shares_reversioned for x in r.ingested)
        frvs = (
            f" · {frv} fund shares RE-VERSIONED (restated)" if frv else ""
        )  # a corrected same-day count — loud only then
        print(f"  {r.name}: +{facts} facts{sk}{rj}{rvs}{frvs} · {mark}")
    # transitions get their own LOUD block — and only when there ARE any (loudness marks the
    # exception; the common all-quiet night prints nothing here)
    transitions = [r.transition for r in results if r.transition]
    if transitions:
        print("TRANSITIONS:")
        for t in transitions:
            print(f"  {t}")
    # The per-company write lock (`db/write_lock.py`), deduped ACROSS theses per security
    print_lock_waits(results)
    # X1 — the names whose history is still loading in the staged onboarding job (one quiet line)
    print_onboarding(results)
    # The stale-feed inventory, deduped ACROSS theses per (kind, security) — one dead feed, not one
    # per holder — and printed only when there is one (loudness marks the exception). ONE BLOCK PER FEED
    # KIND, each headed with that feed's own noun and repair advice from `domain/feed_kinds`, because the
    # two are not the same problem and a merged list would give half the rows the wrong instruction. stdout
    # is the first place an operator looks at a cron run; the durable copies are the run-log artifact and
    # the Admin freshness panel.
    #
    # CLOSED tapes (a name that delisted / was acquired / deregistered) are split OUT of the loud
    # STALE-repair blocks and printed in their own QUIET block: they need no repair, so listing them under
    # "set the vendor price symbol" would give the wrong instruction, and shouting an expected event is
    # noise (#7). Quiet by casing: the STALE headers are UPPERCASE (loud), the closed header is lowercase.
    stale = {f"{s.kind}:{s.security_id}": s for r in results for s in r.tape_stale}
    recs = probe.by_security() if probe is not None else {}
    unpriced_recs = probe.unpriced_by_security() if probe is not None else {}
    for kind in FEED_KINDS.values():
        rows = [s for s in stale.values() if feed_kind(s.kind).key == kind.key and not s.quiet]
        if not rows:
            continue  # quiet: no stopped feed of this kind tonight
        print(f"STALE {kind.noun.upper()}S ({kind.advice}):")
        for s in rows:
            # T1 — a renamed row names the symbol(s) EDGAR lists now; T2 — and the splice probe's verdict
            # (the verified successor to Adopt on the Admin page). Shown, NEVER adopted: the write is the
            # operator's click (#3).
            renamed = (
                f" · renamed — EDGAR lists {', '.join(s.edgar_tickers or ())}" if s.renamed else ""
            )
            if s.renamed and s.security_id in recs:
                renamed += f" · {describe_rename(recs[s.security_id])}"
            # Q8 — never priced, and neither closed nor renamed: set a symbol, acknowledge, or remove
            unpriceable = (
                " · UNPRICEABLE — no stored bar ever; set a price symbol, acknowledge it, or remove it "
                "(Admin page)"
                if s.unpriceable
                else ""
            )
            # W4-1 — and the never-priced probe's verdict on the OTHER symbols EDGAR lists for it (a
            # cross-class one named with both class marks, never offered as the Adopt)
            if s.unpriceable and s.security_id in unpriced_recs:
                unpriceable += f" · {describe_unpriced(unpriced_recs[s.security_id])}"
            # W4-2 — EDGAR lists no symbol and the company filed a Form 15: the form, its date and the 8-K
            # events before it with SEC's item titles, and the recommended action (the steward's click)
            if s.deregistered is not None:
                unpriceable += (
                    f" · DEREGISTERED — {s.deregistered.describe()}; recommended: remove it from the "
                    "basket (basket editor)"
                )
            # W6-4 — what Massive.com says of the symbol (evidence: listed, active, type, delisted, traded)
            if s.massive_ref is not None and s.massive_ref.describe():
                unpriceable += f" · {s.massive_ref.describe()}"
            print(
                f"  {s.label}: last {kind.edge_noun} {s.edge.isoformat() if s.edge else 'never'}"
                f"{renamed}{unpriceable}"
            )
    acked = [s for s in stale.values() if s.acknowledged]
    if acked:
        # Q8 — the operator acknowledged these ("keep it, unpriced"): quiet, still listed (#9)
        print(
            f"{len(acked)} acknowledged unpriceable name(s) — kept unpriced by the operator (quiet; "
            f"revocable on the Admin page): {', '.join(s.label for s in acked)}"
        )
    if probe is not None and probe.error:
        print(
            f"RENAME PROBE FAILED — {probe.error} (tonight's renamed tapes have no splice verdict; "
            "the rows above still name EDGAR's symbols)"
        )
    if probe is not None:
        # the company-list refresh's pins, adopted onto SEC's new ticker under the strict rule — one quiet
        # line each (a FAILED write is the loud exception: an uppercase header)
        for a in probe.auto_adopted:
            line = a.describe()
            print(f"RENAME AUTO-ADOPT FAILED — {line}" if a.error else f"price feed: {line}")
        if probe.auto_adopt_error:
            kept = sum(1 for a in probe.auto_adopted if not a.error)
            print(
                f"RENAME AUTO-ADOPT FAILED — {probe.auto_adopt_error} (the step stopped before it "
                f"finished; {kept} adopted before that)"
            )
    closed = [s for s in stale.values() if s.closed]
    if closed:
        print(
            "closed tapes (stopped trading — a delisting form filed near the last bar, no repair needed):"
        )
        for s in closed:
            edge = s.edge.isoformat() if s.edge else "never"
            print(f"  {s.label}: last bar {edge} · delisting filed {s.closed_at.isoformat()}")
    # O1 — NEW name errors loud (uppercase header, one line each with the reason), KNOWN ones one quiet
    # count (lowercase — the closed-tape block's casing convention); nothing at all on a clean night.
    if name_errors_new:
        print(
            "NAME ERRORS — NEWLY FAILING since the last pass (the thesis still recorded; reasons also "
            "in the run artifact):"
        )
        for e in name_errors_new:
            print(f"  {e.label}: {e.error}")
    if name_errors_evaluated and name_errors_known:
        print(
            f"{name_errors_known} known name error(s) — the same names and legs as the last pass "
            "(quiet; reasons in the run artifact)"
        )
    if not name_errors_evaluated:
        undiffed = len(dedup_name_errors(name_errors_of(x for r in results for x in r.ingested)))
        if undiffed:
            print(
                f"{undiffed} name error(s) — not diffed (a --no-live pass is never a baseline); "
                "reasons in the run artifact"
            )
    if split is not None:
        for line in split_report_lines(split):
            print(line)
    # T7 — the successor-CIK block: NEW rows loud, known ones one quiet line, a failed scan loud
    if successor is not None:
        for line in successor_report_lines(successor):
            print(line)
    # The Form 4/A block: NEW owed items loud, a failed sweep/scan loud, ONE quiet count line
    # (system applications this pass + the owed inventory)
    if amendments is not None:
        for line in amendment_report_lines(amendments):
            print(line)
    # 0082 — the held insider rows: each NEW one loud (once), the known ones ONE quiet count line
    if holds is not None:
        for line in hold_report_lines(holds):
            print(line)
    # T3 — the EXPECTED price 404s (closed / acknowledged names), deduped across theses: ONE quiet line
    expected: dict[UUID, ExpectedPriceMiss] = {}
    for r in results:
        for m in r.expected_price_misses:
            expected.setdefault(m.security_id, m)
    if expected:
        names = ", ".join(f"{m.ticker or m.security_id} ({m.reason})" for m in expected.values())
        print(
            f"{len(expected)} expected price 404(s) — closed or acknowledged-unpriceable names, not "
            f"errors (ingest_fresh unaffected): {names}"
        )
    # Q18 — the skipped filings, printed here and only here (the legs report to a tally and print
    # nothing): a line per NEW filing, then ONE quiet line per kind
    if skips is not None:
        for line in skips.report_lines():
            print(line)
    # Names whose in-progress bar was withheld (session not yet settled): ONE quiet line, deduped
    print_withheld_line(x for r in results for x in r.ingested)
    # Fresh bars dated a day with no session (the vendor's holiday OTC carries), not stored: ONE quiet
    # line, deduped across theses
    print_closed_day_line(x for r in results for x in r.ingested)
    # Q11 / T5 — names whose older restated bars were held (a vendor revert awaiting a second pull): one
    # quiet line each, deduped across theses
    print_held_lines(x for r in results for x in r.ingested)
    # The split list's reads (one quiet totals line; a line per divide-back that CHANGED since the last
    # live pass, and per first night), deduped
    print_split_lines((x for r in results for x in r.ingested), previous=split_reads_prev)
    # W6-3b — the sessions Massive.com's raw bar filled where the vendor served no close (ONE quiet line, deduped
    # across theses; a failed Massive.com read one line per name)
    print_fill_line(x for r in results for x in r.ingested)
    # the acceptance clock — the new Form 4 / 4/A filings whose listed SEC time was set aside (ONE quiet line)
    print_acceptance_line(x for r in results for x in r.ingested)
    # walk once per pass — the basket rows that reused an earlier thesis's clean walk (ONE quiet line)
    print_reuse_line(x for r in results for x in r.ingested)
    if skipped:
        # M2 — one quiet line (lowercase, the known-errors convention): the catch-up left these alone
        print(
            f"{len(skipped)} thesis(es) skipped — an on-time call-of-record for the night already "
            f"stands and a catch-up never re-records one: {', '.join(r.name for r in skipped)}"
        )
    wh = f" · {len(withheld)} withheld" if withheld else ""  # loud only when it happens
    sk = f" · {len(skipped)} skipped (on-time)" if skipped else ""
    print(
        f"done: {len(results)} theses · {appended} appended · {unchanged} unchanged{wh}{sk} · "
        f"{len(transitions)} transitions · {len(errored)} errored"
    )
    return len(errored)


def _failed_to_record(results: list[ThesisRunResult]) -> bool:
    """The exit signal: True when theses existed and none recorded, not by request.

    It answers "does tonight have a record?", not "did anything go wrong". Not a failure: an empty
    roster, any thesis with a bool ``recorded`` or a catch-up skip, or every withhold ``no-live``.
    ``cron_run_log._recorded_for_some_thesis`` answers the same question over an artifact.
    """
    if not results:
        return False  # (1) nothing to record
    # (2) the call step ran for someone (or a skipped thesis's on-time row stands) — a record exists
    if any(isinstance(r.recorded, bool) or r.skipped for r in results):
        return False
    if all(r.withheld_reason == "no-live" for r in results):
        return False  # (3) a deliberate cache-only pass withholds by design
    return True  # (4) theses existed, nothing recorded, and not by request


# The PARTIAL exit: the night has a call-of-record for some thesis, and at least one other
# thesis that should have recorded did not. The sidecar reads it as a recorded night (the heartbeat pings) and
# fires ONE `--catch-up --retry-partial` for the missing theses; 1 keeps its meaning (no record at all).
EXIT_PARTIAL = 3
# NOT A SESSION: a sidecar invocation (`--catch-up`, or the scheduled `--run-kind cron --late-ok`)
# for an as-of Python's calendar says is not a session. Only reachable when the shell's session check fell back
# to Mon-Fri. A loud no-op before the lock, the guard and the start artifact: no artifact, nothing recorded,
# so the shell must not ping "night recorded", page or retry on it. Admin shows the fact for a week
# (``nightly_issues.record_non_session``, a small file beside the artifacts, fail-open).
EXIT_NOT_A_SESSION = 4


def _partial_night(results: list[ThesisRunResult]) -> bool:
    """Did this pass record for some thesis and still miss one it should have recorded?

    A missed thesis was not skipped, has ``recorded is None`` and was not withheld for ``no-live``.
    """
    recorded_some = any(isinstance(r.recorded, bool) or r.skipped for r in results)
    missed_some = any(
        not r.skipped and r.recorded is None and r.withheld_reason != "no-live" for r in results
    )
    return recorded_some and missed_some


def _missing_ids(results: list[ThesisRunResult]) -> set[str]:
    """This pass's missing theses, in ``cron_run_log.missing_thesis_ids``'s terms (ids as strings)."""
    return {
        str(r.thesis_id)
        for r in results
        if not r.skipped and r.recorded is None and r.withheld_reason != "no-live"
    }


def partial_exit_code(missing_now: set[str], previous_final: dict | None) -> int:
    """The exit of a partial pass: ``EXIT_PARTIAL`` only when the partial night is new. Pure.

    0 when every thesis missing tonight was also missing in ``previous_final`` (the earlier
    night's final artifact): a chronic gap already paged. Otherwise, or with no readable earlier
    artifact, 3."""
    if previous_final is None:
        return EXIT_PARTIAL
    before = missing_thesis_ids(previous_final)
    if before is None or not missing_now <= before:
        return EXIT_PARTIAL
    return 0


def _catch_up_is_noop(asof: date, *, retry_partial: bool = False) -> bool:
    """The ``--catch-up`` guard: True, with the no-op line printed, when a live pass for ``asof``
    started at or after that night's ``RUN_AT`` already ran. With ``retry_partial`` it is True only
    when that pass left no thesis missing (``cron_run_log.night_fully_recorded``)."""
    run_at: time = parse_run_at(get_settings().cron_run_at)
    tz: tzinfo = market_tz()
    if retry_partial:
        if night_fully_recorded(asof, run_at=run_at, tz=tz):
            print(
                f"daily-cron: every thesis of the newest live pass for {asof} has a call-of-record — "
                "the partial retry is a no-op"
            )
            return True
        return False
    if already_ran_live(asof, run_at=run_at, tz=tz):
        print(
            f"daily-cron: a live pass for {asof} started at/after {run_at:%H:%M} {tz.key} "
            "already ran — catch-up is a no-op"
        )
        return True
    return False


def past_asof_refusal(asof: date, *, now: datetime, run_at: time) -> str | None:
    """The refusal text when ``asof`` is older than the last expected night at ``now``, else None.

    Pure. Such a pass would assemble a past night with today's knowledge and append a scored
    call-of-record (invariant #1). ``main`` skips it for ``--catch-up``, ``--late-ok`` and
    ``--no-live``."""
    last = last_expected_asof(now, run_at)
    if asof >= last:
        return None
    return (
        f"--asof {asof} is older than the last expected night ({last}, market time). A pass computes its "
        "night with TODAY's knowledge (known_at = now) and would append a SCORED call-of-record that knew "
        "things that night did not. For a missed night run "
        f"`python -m pipeline.backfill --asof {asof}` (a PUBLIC-CLOCK reconstruction: marked "
        "reconstructed, reported, never scored). `--catch-up` is the sidecar's guarded catch-up; pass "
        "`--late-ok` only to record a late night on purpose."
    )


def _asof_arg(raw: str) -> date:
    """``--asof``'s parser: a real ``YYYY-MM-DD``. An empty or malformed value is an argparse error (exit 2),
    never "today": a caller that meant a night and sent nothing must not record a different one."""
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{raw!r} is not a date (YYYY-MM-DD); leave --asof off for today"
        ) from None


def non_session_refusal(asof: date) -> str | None:
    """The refusal text when ``asof`` is not a market session (a weekend or an NYSE full-day closure,
    ``domain.trading_days``), else ``None``. A call recorded for a night with no session ages
    every card a day. ``main`` skips it for ``--no-live`` and ``--allow-non-session``.
    """
    why = why_not_a_session(asof)
    if why is None:
        return None
    return (
        f"--asof {asof} is not a market session ({why}): no pass is expected for it, and a pass would record "
        "a call-of-record for a night with no new bars. Pass --allow-non-session to run it on purpose."
    )


def main(argv: list[str] | None = None) -> None:
    # This process sends the pushes and pages; no log line may carry a webhook URL (`notify/logsafe.py`)
    quiet_http_loggers()
    install_redaction()
    p = argparse.ArgumentParser(
        description="Daily cron: refresh facts + append the call-of-record per thesis."
    )
    p.add_argument(
        "--asof",
        default=None,
        type=_asof_arg,
        help="as-of date YYYY-MM-DD (default: today); an empty value is an error, never today",
    )
    p.add_argument("--no-live", action="store_true", help="cache-only ingest (no network)")
    p.add_argument(
        "--catch-up",
        action="store_true",
        help="R6: run only if a LIVE pass for this asof that STARTED at/after that night's RUN_AT hasn't "
        "already run (the sidecar's boot catch-up of the last expected night, so a host that was off at "
        "RUN_AT self-heals when it comes back, and its late-wake catch-up of the nights a long sleep "
        "skipped); a no-op otherwise. A pre-open manual pass for the same asof does NOT count (it lacks "
        "the night's close). A thesis whose on-time row already stands is skipped (M2); the freeze page "
        "judges the theses it processed, like any pass (O5).",
    )
    p.add_argument(
        "--run-kind",
        choices=("cron", "manual"),
        default="manual",
        help="F1/0044: what KIND of run this is, stamped on every call-of-record row it appends. The cron "
        "sidecar (scripts/daily_cron.sh) passes `cron`; everything else — a hand-typed run, a docker exec, "
        "the Admin button — is `manual`, the default. An explicit flag, never an env var: the sidecar and "
        "an operator invoke this exact same command, so nothing ambient can tell them apart, and a hand run "
        "must never masquerade as the nightly record. (`backfill` is stamped by pipeline.backfill, not "
        "reachable from here.)",
    )
    p.add_argument(
        "--late-ok",
        action="store_true",
        help="C3: allow an --asof OLDER than the last expected night. Without this (or --catch-up / "
        "--no-live) such an as-of is REFUSED: the pass would compute that night with TODAY's knowledge and "
        "append a SCORED call-of-record. For a missed night use `python -m pipeline.backfill --asof <night>` "
        "(public clock, marked reconstructed). The sidecar's scheduled run passes this flag, because "
        "its target night is fixed before the sleep and an overshot sleep makes it late by construction.",
    )
    p.add_argument(
        "--allow-non-session",
        action="store_true",
        help="run for an as-of that is not a market session (a weekend or an NYSE holiday). Without this "
        "(or --no-live) such an as-of, given or today's, is REFUSED (exit 2): a call recorded for a night with "
        "no session ages every card a day. The sidecar never passes it; its own --catch-up and scheduled "
        "--run-kind cron --late-ok invocations exit 4 (a no-op) on such an as-of.",
    )
    p.add_argument(
        "--retry-partial",
        action="store_true",
        help="only with --catch-up: the sidecar's ONE follow-up to a partial night (exit 3). The no-op guard "
        "is stricter: it no-ops only when every thesis of the newest live pass for the as-of that is not "
        "skipped has a call-of-record (or a no-live withhold); a thesis whose on-time row stands is skipped "
        "as on any catch-up, so nothing re-records or re-pushes.",
    )
    args = p.parse_args(argv)
    if args.retry_partial and not args.catch_up:
        p.error(
            "--retry-partial only works with --catch-up (it narrows the catch-up's no-op guard)"
        )
    asof = args.asof if args.asof is not None else market_today()
    allow_live = not args.no_live
    # C3 — refuse a hand-typed past as-of BEFORE anything runs (no lock, no artifact, no row). Bare (no
    # --asof) is today and never older. --no-live is exempt: it withholds every call, so it cannot write
    # the scored row this refusal exists to prevent.
    if args.asof is not None and not (args.catch_up or args.late_ok or args.no_live):
        try:
            run_at = parse_run_at(get_settings().cron_run_at)
        except ValueError as exc:  # quiet: p.error prints the bad setting and exits
            p.error(f"ALPHADECK_CRON_AT is malformed: {exc}")
        refusal = past_asof_refusal(asof, now=market_now(), run_at=run_at)
        if refusal is not None:
            p.error(refusal)
    # No call is recorded for a non-session date by accident: a bare run on a Saturday, or an
    # --asof on a holiday, is refused before anything runs (exit 2). The sidecar's own invocations (--catch-up,
    # the scheduled --run-kind cron --late-ok) get a loud no-op instead (EXIT_NOT_A_SESSION): Python's calendar
    # is the authority, and reaching here means the shell's check fell back to Mon-Fri. --no-live records
    # nothing; --allow-non-session is on purpose.
    if not (args.no_live or args.allow_non_session):
        why = why_not_a_session(asof)
        if why is not None:
            if args.catch_up or (args.run_kind == "cron" and args.late_ok):
                print(
                    f"daily-cron: {asof} is NOT a market session ({why}) — no pass; no run artifact, nothing "
                    f"recorded (exit {EXIT_NOT_A_SESSION})"
                )
                # the fact, kept beside (not inside) the run artifacts so Admin can show it; fail-open: the
                # exit code is the same whatever happens here
                try:
                    from pipeline import nightly_issues

                    nightly_issues.record_non_session(
                        asof,
                        shape=nightly_issues.argv_shape(
                            catch_up=args.catch_up, retry_partial=args.retry_partial
                        ),
                        why=why,
                        run_kind=args.run_kind,
                    )
                except Exception:  # noqa: BLE001 — never the reason the exit code changes
                    pass  # quiet: the writer catches and counts its own failure
                raise SystemExit(EXIT_NOT_A_SESSION)
            p.error(non_session_refusal(asof))
    # over an unreachable database this record is lost too: in the cron, the shell's own failure page follows
    notifier = get_notifier(on_failure=ops_issue.operator_slack_failed)

    # Catch-up guard: a `--catch-up` invocation is a no-op when a LIVE pass for this asof that
    # STARTED at/after that night's RUN_AT already ran. The sidecar fires `--catch-up` on boot for
    # the last expected night (a rebuild after RUN_AT, or a host that was off at RUN_AT) and on a
    # late wake for the nights a long sleep skipped. The mode-filtered run log is the memory that
    # answers "did the night run"; a --no-live dev run never satisfies it, and neither does a
    # pre-open Admin "Run daily now" for the same asof (it ran on the prior session's bars and lacks
    # the night's close), so neither can suppress the real catch-up. The guard is pure; the config
    # it needs (RUN_AT + the market zone) is supplied HERE, never read inside it.
    if args.catch_up and _catch_up_is_noop(asof, retry_partial=args.retry_partial):
        return

    # C1 — THE CROSS-PROCESS LOCK, taken HERE (before the pass) so the catch-up guard can be re-checked
    # UNDER it. A second invocation never queues: it prints one loud line, writes nothing (no calls row, no
    # artifact), pages nothing (the running pass pages its own night) and exits EXIT_ALREADY_RUNNING (75 —
    # see the module docstring). Any OTHER failure to take the lock (the DB unreachable) is a crash: ONE
    # health page (H3), then the original exception propagates (exit 1 — the night has no record).
    try:
        lock = acquire_pass_lock(holder=args.run_kind)
    except PassAlreadyRunning as exc:
        print(
            f"daily-cron: ALREADY RUNNING — {exc}. This invocation wrote NOTHING (no call-of-record, no "
            f"run artifact) and exits {EXIT_ALREADY_RUNNING}; the running pass owns the night"
        )
        raise SystemExit(EXIT_ALREADY_RUNNING) from None
    except BaseException as exc:
        _page_crash(notifier, asof, exc)
        raise
    try:
        # the TOCTOU re-check: a pass that finished (and released) between the guard above and the lock
        # has already written the night's artifact — re-reading it now turns a redundant full pass into the
        # no-op it should be. Cheap (a directory read), and only on --catch-up.
        if args.catch_up and _catch_up_is_noop(asof, retry_partial=args.retry_partial):
            return
        outcome = run_daily_pass(
            asof=asof,
            allow_live=allow_live,
            catch_up=args.catch_up,
            run_kind=args.run_kind,
            run_lock=lock,  # ownership transfers: run_daily_pass releases it when the pass ends
        )
    finally:
        lock.release()  # idempotent — a no-op after the pass released it; the backstop if it never ran
    _report(
        outcome.results,
        name_errors_new=outcome.name_errors_new,
        name_errors_known=outcome.name_errors_known,
        name_errors_evaluated=outcome.name_errors_evaluated,
        split=outcome.split,
        probe=outcome.rename_probe,
        successor=outcome.successor,
        skips=outcome.skips,
        amendments=outcome.amendments,
        split_reads_prev=outcome.split_reads_prev,
        holds=outcome.holds,
    )  # the per-thesis summary + the errored count, printed either way
    # One quiet line (+ Massive.com off / faults); each listed split a filing calls off: NEW loud, the
    # known ones one quiet line
    for line in outcome.split_detect.report_lines():
        print(line)
    for line in jump_report_lines(
        outcome.jumps
    ):  # S5 — one quiet line: unlisted split-shaped jumps
        print(line)
    # MISSING CLOSES — the night's quiet count line (+ the arrivals), LOUD for a night short of closes, an older
    # session's close still missing after a later session's pass, and a failed check
    for line in missing_close_report_lines(outcome.missing_closes):
        print(line)
    # W6-3a — the Massive.com cross-check: one quiet line, the disagreements named, one line per stale row that
    # traded tonight (a vendor gap, not a rename); a failed check loud. Never paged.
    for line in tape_crosscheck_report_lines(outcome.tape_crosscheck):
        print(line)
    if line := reread_line(outcome.massive_reread.payload()[MASSIVE_REREAD_KEY]):
        print(line)
    if line := price_session_line(outcome.price_session):
        print(line)
    # W6-4 — the Massive.com reference reads for the stale rows: one quiet line when any was read, failed or left
    # for a later pass (the evidence itself is on each stale row's line above)
    for line in massive_reference_report_lines(outcome.massive_reference):
        print(line)
    # The steward queue's Massive.com share reads: one quiet line when any was read, failed or left for a later
    # pass. Never paged.
    for line in vendor_share_report_lines(outcome.vendor_share_evidence):
        print(line)
    # X5 — ONE timings line: the total, the three slowest legs, the slowest thesis, the peak RSS
    timings_line = pass_timings.summary_line(outcome.timings)
    if timings_line:
        print(timings_line)
    # WHAT EXIT 1 MEANS TO A WRAPPER: this night has NO call-of-record at all (the pass crashed, or
    # every thesis was withheld/errored for a real reason). The sidecar retries on this code, so a
    # partial failure never uses it: it still prints per thesis, still pages (assess_health ->
    # HealthEvent.errored), and exits 3 (below). Two deliberate exemptions, both exit 0: a pass over
    # NO theses (nothing to record) and a `--no-live` pass (it withholds by design). See
    # _failed_to_record.
    if _failed_to_record(outcome.results):
        raise SystemExit(1)
    # PARTIAL (audit 2026-12): the night has a record, but some thesis that should have recorded did not. Exit
    # 0 hid it, so 11 errored theses of 12 were never retried; 3 makes the sidecar fire ONE
    # `--catch-up --retry-partial`, which records only the missing theses.
    if _partial_night(outcome.results):
        missing = _missing_ids(outcome.results)
        try:
            previous = previous_night_final_run(asof)
        except Exception:  # noqa: BLE001 — no evidence of a chronic failure: treat the night as new
            previous = None  # quiet: with no earlier night to compare, the sidecar retries the missing theses
        if partial_exit_code(missing, previous) == 0:
            print(
                f"daily-cron: partial night {asof}: the {len(missing)} missing thesis(es) were missing on the "
                f"last night ({previous.get('asof') if previous else '?'}) too — no retry (the health page "
                "above names them); exit 0"
            )
            return
        print(
            f"daily-cron: PARTIAL night {asof} — some theses recorded, some did not; exiting {EXIT_PARTIAL} "
            "so the sidecar retries the missing ones"
        )
        raise SystemExit(EXIT_PARTIAL)


if __name__ == "__main__":
    main()
