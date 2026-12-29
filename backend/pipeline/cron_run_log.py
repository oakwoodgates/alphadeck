"""The daily cron's run-of-record: one JSON artifact per pass, under ``data/cron_runs``.

A pass writes ``status: "running"`` at its start and finalizes the same file to ``"finished"``; an
escaped exception marks it ``"crashed"``, and a hard kill leaves ``"running"``. Writers are atomic
and fail-open (a logged exception and ``None``, never a failed pass); no database connection.

A reader that treats an artifact as "this pass happened" counts only a finished one
(``is_finished``), or a killed night would block its own catch-up.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, tzinfo
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING, Any

from db import ops_issue
from domain.feed_kinds import StaleFeedLabel, feed_kind
from pipeline.edgar_coverage import EdgarCoverage, pass_fresh
from pipeline.failed_steps import FAILED_STEPS_KEY
from pipeline.fundamentals_failures import FundamentalsPage, assess, flat_error
from pipeline.ingest_skips import SkipDiff, stored_names, thesis_skips
from pipeline.insider_amendment_scan import AmendmentScan
from pipeline.insider_hold_scan import HoldScan
from pipeline.massive_reread import RereadRun
from pipeline.missing_closes import MissingCloses
from pipeline.name_errors import NameIngestError, name_errors_of
from pipeline.price_session import PriceSession
from pipeline.rename_probe import RenameProbe
from pipeline.run_files import UnreadFile, newest_first
from pipeline.split_basis import SplitScan, defect_keys_of
from pipeline.successor_cik import SuccessorScan
from pipeline.tape_crosscheck import TapeCrossCheck
from skips.kinds import PRICE_CLOSE_REFUSED, PRICE_RANGE_REFUSED, RADAR_KINDS
from skips.tally import dedup_skips, row_name

if TYPE_CHECKING:  # avoid importing the pipeline module at import time (keeps the layering one-way)
    from pipeline.daily import ThesisRunResult
    from pipeline.self_audit import AuditResult

_log = logging.getLogger("alphadeck.cron")

# Runtime artifacts live under the repo's gitignored data/ (== the container's volume-mounted /data);
# tests pass an explicit base_dir.
_DEFAULT_CRON_RUNS = Path(__file__).resolve().parents[2] / "data" / "cron_runs"

# M1 — the pass status an artifact carries. "running" is written at the start, "finished" at the end, and
# "crashed" when an exception escaped the pass; a hard kill leaves "running".
RUN_STATUS_RUNNING = "running"
RUN_STATUS_FINISHED = "finished"
RUN_STATUS_CRASHED = "crashed"

# how ``pipeline.daily`` starts a thesis's ``error`` when its whole ingest raised (a failed call step starts
# otherwise); pinned against ``run_daily`` by test
INGEST_RAISED_PREFIX = "ingest: "
# X1 — the run's KIND (what it does), stamped on every artifact this module writes: always the nightly here
PASS_KIND_NIGHTLY = "nightly"


def run_status(doc: dict) -> str:
    """The pass status an artifact records. A pre-M1 artifact has NO ``status`` key and reads
    ``"finished"`` (back-compat: it was only ever written at the end of a completed pass). A present but
    non-string value reads ``"unknown"`` — never finished, so a damaged status can never credit a night.
    """
    s = doc.get("status", RUN_STATUS_FINISHED)
    return s if isinstance(s, str) else "unknown"


def is_finished(doc: dict) -> bool:
    """Did this artifact's pass finish (a legacy artifact with no status counts)? The one test every
    "this pass happened" reader applies."""
    return run_status(doc) == RUN_STATUS_FINISHED


def _artifact_path(run_dir: Path, started_at: datetime) -> Path:
    # %H%M%S, no colons — legal on Windows too; the started-at instant names the run, so the start write
    # and the finalize land on the SAME file (one file per pass)
    return run_dir / f"{started_at.strftime('%Y%m%dT%H%M%SZ')}.json"


def _write_atomic(path: Path, payload: dict) -> None:
    """Write ``payload`` to ``path`` via a sibling temp file + ``os.replace`` — a reader (or a kill) never
    sees a half-written artifact. The temp name does not end in ``.json``, so ``*.json`` readers skip it.
    """
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def build_start_payload(
    *,
    asof: date,
    allow_live: bool,
    started_at: datetime,
    catch_up: bool = False,
    code_sha: str | None = None,
    config_hash: str | None = None,
    run_kind: str | None = None,
    env: dict | None = None,
) -> dict:
    """The start artifact's payload (pure): the run's identity and night, and no outcome keys (no
    ``theses`` or ``summary``), so no reader can credit it as a finished pass."""
    return {
        "status": RUN_STATUS_RUNNING,
        "pass_kind": PASS_KIND_NIGHTLY,  # X1 — see `build_run_payload`
        "started_at": started_at.isoformat(),
        "finished_at": None,
        "asof": asof.isoformat(),
        "mode": "live" if allow_live else "no-live",
        "catch_up": catch_up,
        "code_sha": code_sha,
        "config_hash": config_hash,
        "run_kind": run_kind,
        "env": dict(env) if env is not None else None,
    }


def write_run_start(
    *,
    asof: date,
    allow_live: bool,
    started_at: datetime,
    base_dir: Path | None = None,
    catch_up: bool = False,
    code_sha: str | None = None,
    config_hash: str | None = None,
    run_kind: str | None = None,
    env: dict | None = None,
) -> Path | None:
    """Write the pass's start artifact (``status: "running"``) at the path the finalize overwrites.
    Never overwrites an existing file: at start that can only be another pass's record. Fail-open: a
    fault is a logged exception and ``None``."""
    try:
        payload = build_start_payload(
            asof=asof,
            allow_live=allow_live,
            started_at=started_at,
            catch_up=catch_up,
            code_sha=code_sha,
            config_hash=config_hash,
            run_kind=run_kind,
            env=env,
        )
        run_dir = base_dir or _DEFAULT_CRON_RUNS
        run_dir.mkdir(parents=True, exist_ok=True)
        path = _artifact_path(run_dir, started_at)
        if path.exists():
            _log.warning(
                "cron start artifact skipped — %s already exists (another pass's)", path.name
            )
            return None
        _write_atomic(path, payload)
        return path
    except Exception:  # noqa: BLE001 — fail-open by contract: log, never fail the cron
        _log.exception("cron start artifact write failed (fail-open — the pass is unaffected)")
        return None  # quiet: the finished record is written on its own, and Admin alarms on a night with none


def mark_run_crashed(
    *,
    started_at: datetime,
    crashed_at: datetime,
    error: str,
    base_dir: Path | None = None,
    timings: dict | None = None,
) -> Path | None:
    """Re-mark this pass's start artifact ``"crashed"`` with ``crashed_at`` and ``error``. Touches
    only a file still ``running`` with this pass's ``started_at``. ``timings`` replaces the file's
    block when given; ``None`` keeps it. Fail-open: it runs on the crash path and must never raise.
    """
    try:
        path = _artifact_path(base_dir or _DEFAULT_CRON_RUNS, started_at)
        if not path.exists():
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or run_status(doc) != RUN_STATUS_RUNNING:
            return None
        if doc.get("started_at") != started_at.isoformat():
            return None  # not THIS pass's start record — never re-mark another pass

        doc["status"] = RUN_STATUS_CRASHED
        doc["crashed_at"] = crashed_at.isoformat()
        doc["error"] = error
        if timings is not None:
            doc["timings"] = timings
        _write_atomic(path, doc)
        return path
    except Exception:  # noqa: BLE001 — fail-open by contract
        _log.exception("cron crash marker write failed (fail-open)")
        return None  # quiet: the record stays "running", which Admin alarms on as a pass that did not finish


def amend_run_timings(
    path: Path,
    *,
    started_at: datetime,
    timings: dict,
    status: str = RUN_STATUS_FINISHED,
) -> Path | None:
    """Replace the ``timings`` block of this pass's artifact in place. Rewrites only a file whose
    status equals ``status`` and whose ``started_at`` is this pass's, so it never reopens a finished
    record or touches another pass's file. Atomic and fail-open."""
    try:
        if not path.exists():
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or run_status(doc) != status:
            return None
        if doc.get("started_at") != started_at.isoformat():
            return None  # not THIS pass's artifact
        doc["timings"] = timings
        _write_atomic(path, doc)
        return path
    except Exception:  # noqa: BLE001 — fail-open by contract: measurement never fails the cron
        _log.exception("cron run timings write failed (fail-open — the pass is unaffected)")
        return None  # quiet: the record keeps the timings it already had


def _block_lost(key: str, why: str) -> None:
    ops_issue.run_record_not_saved(key, why)


def amend_run_block(path: Path, *, started_at: datetime, key: str, block: dict) -> Path | None:
    """Add or replace one top-level ``key`` on this pass's finished artifact, for a leg that runs
    after the artifact is written. Same guards as ``amend_run_timings``; atomic and fail-open. A block
    that was not written is counted in the issue log, so every caller may ignore the ``None``."""
    try:
        if not path.exists():
            return _block_lost(key, "the record is missing")
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or run_status(doc) != RUN_STATUS_FINISHED:
            return _block_lost(key, "the record is not a finished pass's")
        if doc.get("started_at") != started_at.isoformat():
            return _block_lost(key, "the record is another pass's")
        doc[key] = block
        _write_atomic(path, doc)
        return path
    except Exception as exc:  # noqa: BLE001 — fail-open: a passenger's record never fails the cron
        _log.exception("cron run block write failed (fail-open — the pass is unaffected)")
        return _block_lost(key, type(exc).__name__)  # quiet: counted in the issue log


def latest_run_block(
    key: str,
    *,
    base_dir: Path | None = None,
    limit: int = 20,
    unread: list[UnreadFile] | None = None,
) -> dict | None:
    """The newest FINISHED artifact's ``key`` block (a dict), among the newest ``limit`` artifacts, or ``None``.
    ``unread`` collects the newer files that could not be read. A pure file read."""
    for doc in islice(newest_first(base_dir or _DEFAULT_CRON_RUNS, unread), limit):
        block = doc.get(key)
        if is_finished(doc) and isinstance(block, dict):
            return block
    return None


def _history(runs: Iterable[dict] | None, base_dir: Path | None) -> Iterable[dict]:
    """The run history a baseline reader walks: the pass's shared ``RunLogs`` view when it hands one over
    (``runs``), else a fresh ``list_run_logs`` read (every other caller: the Admin routes, tests).
    """
    return list_run_logs(base_dir=base_dir) if runs is None else runs


def _split_reads(results) -> dict[str, dict]:
    """The pass's per-name split reads (``ingest_thesis.split_reads_of`` over every thesis's names),
    imported lazily to keep this module out of the ingest leg's import graph."""
    from pipeline.ingest_thesis import split_reads_of

    return split_reads_of(x for r in results for x in getattr(r, "ingested", None) or ())


def _price_fills(results) -> dict[str, dict]:
    """W6-3b — the pass's fills per name (``ingest_thesis.fills_of``, deduped across theses; imported lazily for
    the same reason as ``_split_reads``)."""
    from pipeline.ingest_thesis import fills_of

    return fills_of(x for r in results for x in getattr(r, "ingested", None) or ())


def previous_split_reads(
    *, base_dir: Path | None = None, runs: Iterable[dict] | None = None
) -> dict[str, dict[str, int]] | None:
    """``{security_id: {reason: n}}`` from the newest live, finished pass that recorded
    ``split_reads``: the baseline that names a standing divide-back once, not every night. ``None``
    = no such artifact, so every divide-back is news. Pure file read."""
    for doc in _history(runs, base_dir):
        if doc.get("mode") != "live" or not is_finished(doc) or "split_reads" not in doc:
            continue  # quiet: not a baseline: a dev, unfinished or older-format pass
        reads = doc.get("split_reads")
        if not isinstance(reads, dict):
            continue  # quiet: a damaged block is no baseline; without one every divide-back prints
        return {
            str(k): dict((v or {}).get("reasons") or {})
            for k, v in reads.items()
            if isinstance(v, dict)
        }
    return None


def _sum_reasons(counts) -> dict[str, int]:
    """Per-reason totals over the names' split-normalization counts, key-sorted for a stable
    artifact."""
    out: dict[str, int] = {}
    for c in counts:
        for k, n in c.items():
            out[k] = out.get(k, 0) + int(n)
    return dict(sorted(out.items()))


def build_run_payload(
    results: list[ThesisRunResult],
    *,
    asof: date,
    allow_live: bool,
    started_at: datetime,
    finished_at: datetime,
    catch_up: bool = False,
    benchmark_errors: int = 0,
    benchmark_leg_failed: bool = False,
    tape_evaluated: bool = False,
    tape_stale_new: tuple[StaleFeedLabel, ...] = (),
    tape_stale_days: int = 0,
    fund_shares_stale_days: int = 0,
    code_sha: str | None = None,
    config_hash: str | None = None,
    run_kind: str | None = None,
    env: dict | None = None,
    name_errors_evaluated: bool = False,
    name_errors_new: Sequence[NameIngestError] = (),
    name_errors_known: int = 0,
    audit: Sequence[AuditResult] = (),
    split: SplitScan | None = None,
    rename_probe: RenameProbe | None = None,
    successor: SuccessorScan | None = None,
    skips: SkipDiff | None = None,
    timings: dict | None = None,
    amendments: AmendmentScan | None = None,
    holds: HoldScan | None = None,
    edgar_coverage: EdgarCoverage | None = None,
    split_detect: Any = None,
    missing_closes: MissingCloses | None = None,
    tape_crosscheck: TapeCrossCheck | None = None,
    massive_reread: RereadRun | None = None,
    price_session: PriceSession | None = None,
    fundamentals: FundamentalsPage | None = None,
    failed_steps: Mapping[str, str] | None = None,
) -> dict:
    """The run-of-record payload (pure), shared by the artifact writer and the Admin "run now" poll
    (``bounded_pass``), so both show one schema.

    Readers (the catch-up guard, the baselines, the Admin history that re-derives health from it)
    use ``.get``, so a key an older artifact lacks reads as absent, false or empty. On a live pass,
    ``edgar_fetches_completed`` of 0 marks a freeze.
    """
    recorded = sum(1 for r in results if r.recorded)
    edgar_fetches = sum(r.edgar_fetches for r in results)
    # O5 — None per thesis = not measured (a thesis a catch-up SKIPPED builds no client); the run sums the rest
    edgar_fetches_completed = sum(
        r.edgar_fetches_completed for r in results if r.edgar_fetches_completed is not None
    )
    # the ratio floor's per-thesis diagnostic: a thesis's company is fresh if ANY thesis fetched it this pass
    fresh_anywhere = pass_fresh(results)
    # the fundamentals refresh's outcome per company, deduped across theses, and what it paged: the pass computes
    # it against the earlier artifacts (`DailyPassOutcome.fundamentals`); a direct caller without it gets tonight's
    # lists judged against no history (nothing paged). A --no-live pass evaluates nothing.
    fund = fundamentals if fundamentals is not None else assess(results, (), allow_live=allow_live)
    return {
        "status": RUN_STATUS_FINISHED,
        # X1 — WHAT this run does (the `pass_kind` field: nightly or onboard), beside `run_kind` (how it was
        # triggered). Every artifact in this directory is the nightly's; the staged onboarding job writes its
        # own (`pass_kind: "onboard"`) under `data/onboard_runs/`, so no reader here ever sees one.
        "pass_kind": PASS_KIND_NIGHTLY,
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "duration_s": round((finished_at - started_at).total_seconds(), 3),
        "asof": asof.isoformat(),
        "mode": "live" if allow_live else "no-live",  # the R2 recording-gate signal
        "catch_up": catch_up,  # a --catch-up pass (M2 skips its on-time theses; O5 judges the rest)
        # I1/I2 — the run identity + the NON-SECRET env fingerprint (booleans for every secret, never a value)
        "code_sha": code_sha,
        "config_hash": config_hash,
        "run_kind": run_kind,
        "env": dict(env) if env is not None else None,
        # O1 — the newly-failing diff (the per-thesis rows are under each thesis below)
        "name_errors_evaluated": name_errors_evaluated,
        "name_errors_new": [
            {"security_id": str(e.security_id), "ticker": e.ticker, "leg": e.leg}
            for e in name_errors_new
        ],
        "name_errors_known": name_errors_known,
        # V1 — the self-audit (ok: true / false / null = not applicable)
        "audit": [a.to_json() for a in audit],
        # T4 — the split-basis monitor: the inventory + the new-defect diff (flag only, never a call input)
        **(split or SplitScan()).payload(),
        # The split list's reads PER NAME, deduped across theses (``ingest_thesis.split_reads_of``): the
        # baseline the next pass reads (``previous_split_reads``) so a standing divide-back is not re-announced
        # nightly. Readers use `.get` (an older artifact lacks it).
        "split_reads": _split_reads(results),
        # W6-3b — the sessions the vendor served no close for that Massive.com's raw bar FILLED this pass, per name
        # (``ingest_thesis.fills_of``: ``{security_id: {ticker, dates, split, deferred, error}}``; a name whose range
        # read was deferred past the night's cap or failed is listed too). `{}` on a normal night; readers use `.get`.
        "price_fills": _price_fills(results),
        # T2 — the rename probe: splice-verified successor recommendations (pending; never applied)
        **(rename_probe or RenameProbe()).payload(),
        # T7 — the successor-CIK detector: members now filing under another CIK (pending; never applied)
        **(successor or SuccessorScan()).payload(),
        # Q18 — the skipped-filing inventory + its diff (known ones counted, new ones named)
        **(skips or SkipDiff()).payload(),
        # The Form 4/A inventory owed an operator decision + what paged (pending; never applied)
        **(amendments or AmendmentScan()).payload(),
        # 0082 — the held insider rows (a filing's impossible transaction date): the count + the NEW ones
        **(holds or HoldScan()).payload(),
        # The nightly split detection (``pipeline/detect_splits.SplitDetection``): the new split-list rows,
        # the filings it could not place, the Massive.com source's status; absent = not run (readers use ``.get``).
        # Its call-off check rides the same block (``called_off*``; absent = not checked, never a baseline)
        **(split_detect.payload() if split_detect is not None else {}),
        # MISSING CLOSES (``pipeline/missing_closes.MissingCloses.payload``) — one block: ``evaluated``,
        # ``error``, ``session``, ``is_session``, ``not_judged``, ``benchmarks``, ``benchmarks_filled``, ``benchmark_reasons``, ``judged``, ``excluded``, ``missing`` (the
        # session's missing closes, quiet), ``still_missing`` (older sessions' closes still absent; ``loud`` per
        # row), ``arrived`` (late closes now stored, each with ``lag_h``), ``resolved`` (handed to the stale flag
        # / left the basket), ``usual_late_window``, ``duration_s``. ``None`` writes the not-evaluated block.
        **(missing_closes or MissingCloses()).payload(),
        # W6-3a — THE TAPE CROSS-CHECK (``pipeline/tape_crosscheck.TapeCrossCheck.payload``) — one block:
        # ``evaluated``, ``status`` / ``note`` (the Massive.com grouped read: on / off / not_served / uncached /
        # failed / not_run), ``error``, ``session``, ``massive_status``, ``judged``, a count per class, the
        # ``disagree`` / ``vendor_gap`` / ``no_trade`` / ``unmapped`` rows and ``stale_traded`` (open stale rows
        # Massive.com shows traded tonight), and ``carried``, the earlier passes' findings still open (the next
        # pass's baseline when ``carried_ok``; ``carried_error``). ``None`` writes the not-run block.
        **(tape_crosscheck or TapeCrossCheck()).payload(),
        # the previous session's Massive.com file read once more (``pipeline/massive_reread.RereadRun``): counts
        **(massive_reread or RereadRun()).payload(),
        # the pass's price legs, counted and timed (``pipeline/price_session.PriceSession``)
        **(price_session or PriceSession()).payload(),
        # the pass's own steps that failed while it carried on (``pipeline/failed_steps.py``): step -> what failed
        FAILED_STEPS_KEY: dict(failed_steps or {}),
        # EDGAR network pulls this run ATTEMPTED (a pull that then failed counts too) — "times we reached out".
        "edgar_fetches": edgar_fetches,
        # THE FREEZE DETECTOR: the attempts that COMPLETED (a 2xx body arrived). A frozen index
        # and a healthy nothing-filed night both show 0 new facts; this is the number that differs,
        # and unlike the attempt count it is also 0 when every pull failed. 0 on a `live` run over
        # processed theses = a freeze. The Admin history re-derives an artifact without the
        # per-thesis key by the older rule (attempts; a catch-up exempt wholesale).
        "edgar_fetches_completed": edgar_fetches_completed,
        # THE RATIO FLOOR — the per-company freshness the freeze verdict reads beside the zero rule, and the
        # floor THIS pass was judged under (the Admin history re-judges with it). Null = not measured.
        **(
            edgar_coverage.payload()
            if edgar_coverage is not None
            else {
                "edgar_companies": None,
                "edgar_companies_fresh": None,
                "freeze_completed_floor": None,
            }
        ),
        # The shared-input refresh leg (SPY/IWM, feeding benchmark_rs): individual pulls that failed,
        # and whether the leg itself died before producing any result. Run-LEVEL, like edgar_fetches: the
        # leg runs once per pass on its own connection, outside the per-thesis loop.
        "benchmark_errors": benchmark_errors,
        "benchmark_leg_failed": benchmark_leg_failed,
        # The feed-recency monitor. `tape_evaluated` = this pass looked at all (live + at least
        # one feed's monitor enabled); `tape_stale_new` = the names that became stale since the previous
        # EVALUATED live pass, as {kind, label} entries (the label being the ticker, or the security id
        # when ticker-less — never dropped, #9). The pair, not a bare string, so the Admin history can
        # re-derive the SAME per-feed page the run emitted; a bare string from an older artifact reads as
        # a price entry (`_admin_run_out`).
        "tape_evaluated": tape_evaluated,
        "tape_stale_new": [{"kind": s.kind, "label": s.label} for s in tape_stale_new],
        # The THRESHOLDS this pass judged under, one per feed. The Admin panel renders an inventory
        # and states the number it was computed with; reading that number live instead would misdescribe
        # the list whenever the setting changed between the pass and the read. 0 is a REAL value (that
        # feed's monitor was disabled), so the reader checks presence, never truthiness.
        "tape_stale_days": tape_stale_days,
        "fund_shares_stale_days": fund_shares_stale_days,
        # THE FUNDAMENTALS REFRESH (step 1b, ``pipeline/fundamentals_failures.py``, its docstring holds the rules):
        # `fundamentals_evaluated`, the per-company `fundamentals_failures` / `fundamentals_clean` /
        # `fundamentals_absent` (a 404: no companyfacts, never a failure), `fundamentals_skipped` (another job held
        # the company; never pages), and what PAGED: `fundamentals_failed_new`
        # (labels) and `fundamentals_thesis_errors_new` (a count). Readers use `.get`.
        **fund.payload(),
        "summary": {
            "theses": len(results),
            "appended": recorded,
            "unchanged": sum(1 for r in results if r.recorded is False),
            # calls WITHHELD (no-live / total ingest failure); the health page alerts on this
            "withheld": sum(1 for r in results if r.withheld_reason),
            "errored": sum(1 for r in results if r.error),
            "transitions": sum(1 for r in results if r.transition),
            # M2 — theses a --catch-up left alone because an on-time row already stood
            "skipped": sum(1 for r in results if r.skipped),
        },
        # X5 — where the pass spent its time, requests and memory (null = not measured)
        "timings": timings,
        "theses": [
            {
                "id": str(r.thesis_id),
                "name": r.name,
                "recorded": r.recorded,
                "withheld_reason": r.withheld_reason,  # R2a — why the call was NOT recorded (or None)
                # M2 — why a --catch-up SKIPPED this thesis (its on-time row stands), or None
                "skipped": r.skipped,
                "transition": r.transition,
                "error": r.error,
                "edgar_fetches": r.edgar_fetches,  # per-thesis ATTEMPTS
                # O5 — per-thesis COMPLETED fetches (the freeze detector); null = a skipped thesis
                "edgar_fetches_completed": r.edgar_fetches_completed,
                # the RATIO FLOOR, per thesis (diagnostic): its distinct EDGAR-eligible companies, and how
                # many got fresh SEC data ANYWHERE in the pass; null = a skipped thesis (not measured)
                "edgar_companies": len(r.edgar_ciks) if r.edgar_ciks is not None else None,
                "edgar_companies_fresh": (
                    len(r.edgar_ciks & fresh_anywhere) if r.edgar_ciks is not None else None
                ),
                "names_ingested": len(r.ingested),
                "names_errored": sum(1 for x in r.ingested if x.error),
                # O1 — WHY each errored name errored, one row per failed leg (the count above kept only
                # the number; the reasons were discarded). Never a secret: the captured ingest message.
                "name_errors": [
                    {
                        "security_id": str(e.security_id),
                        "ticker": e.ticker,
                        "leg": e.leg,
                        "error": e.error,
                    }
                    for e in name_errors_of(r.ingested)
                ],
                # Q18 — the FILINGS this thesis's legs skipped tonight, one row per (kind, name): the
                # per-thesis inventory the next pass's skip baseline carries forward (`previous_ingest_skips`
                # through `carried_inventory`), so a catch-up counts for the theses it covered. Empty for a
                # thesis the pass did not cover (`thesis_covered`) — the carry-forward reads past it.
                "ingest_skips": [
                    {"kind": s.kind, "accession": s.accession}
                    # words that stand in for an accession number need the company to name the row
                    | ({"security_id": str(s.security_id)} if s.name != s.accession else {})
                    for s in dedup_skips(thesis_skips(r)).values()
                ],
                "form4_appended": sum(x.form4_appended for x in r.ingested),
                "price_bars_appended": sum(x.price_bars_appended for x in r.ingested),
                # Q11 / T5 — older restated bars HELD this pass (a vendor revert awaiting a second
                # agreeing pull); 0 on a normal night. Readers use `.get` (an older artifact lacks it).
                "price_bars_held": sum(x.price_bars_held for x in r.ingested),
                # Bars READ onto the split list's scale this pass, per reason (vendor_raw / vendor_doubled
                # / mis_factored / first_night; most write nothing) and the splits applied to stored history
                # for the first time, never silent. `{}` / `[]` on a normal night; readers
                # use `.get` (an older artifact lacks both).
                "price_bars_split_normalized": _sum_reasons(
                    getattr(x, "price_bars_split_normalized", None) or {} for x in r.ingested
                ),
                "price_split_first_night": sorted(
                    {
                        f"{x.ticker or x.security_id}: {label}"
                        for x in r.ingested
                        for label in getattr(x, "price_split_first_night", ()) or ()
                    }
                ),
                # rule zero (``ingest.prices.split_guard``): a guarded split the vendor re-based itself, and the
                # splits whose pre-split writes were REFUSED (nothing before the split written). `[]` on a
                # normal night; readers use `.get`
                "price_split_vendor_rebased": sorted(
                    {
                        f"{x.ticker or x.security_id}: {label}"
                        for x in r.ingested
                        for label in getattr(x, "price_split_vendor_rebased", ()) or ()
                    }
                ),
                "price_split_refused": sorted(
                    {
                        f"{x.ticker or x.security_id}: {label}"
                        for x in r.ingested
                        for label in getattr(x, "price_split_refused", ()) or ()
                    }
                ),
                "form4_skipped": sum(x.form4_skipped for x in r.ingested),
                # the ETF sleeves' fund-shares samples (net flow) — 0 on an all-equity thesis
                "fund_shares_appended": sum(x.fund_shares_appended for x in r.ingested),
                # the filing index (migration 0070, display only): filings stored for the first time tonight,
                # and the companies whose leg FAILED (a passenger: not a name error, `ingest_fresh` untouched),
                # one row per company. Readers use `.get` (an older artifact lacks both).
                "filing_index_appended": sum(
                    getattr(x, "filing_index_appended", 0) or 0 for x in r.ingested
                ),
                "filing_index_errors": list(
                    {
                        str(x.security_id): {
                            "security_id": str(x.security_id),
                            "ticker": x.ticker,
                            "error": x.filing_index_error,
                        }
                        for x in r.ingested
                        if getattr(x, "filing_index_error", None)
                    }.values()
                ),
                # This thesis's STALE feeds: the durable inventory the Admin panel renders and the
                # next run's diff keys on. `edge` is the latest stored date for that feed (null = none at
                # all); `kind` says WHICH feed stopped, because the two are repaired differently. A row
                # without `kind` is an older artifact's row and reads as `price` (`feed_kind`).
                # `closed_at` is the delisting-form filing date when this stopped tape belongs to a
                # name that CLOSED (delisted / acquired / deregistered), else null (a feed gap to repair).
                # The panel reads it to render the row quietly as "closed" instead of loud "stale — repair"
                # (`_tape_out`); an older artifact's row lacks the key and reads null (`.get`, never a raise).
                "tape_stale": [
                    {
                        "security_id": str(s.security_id),
                        "ticker": s.ticker,
                        "edge": s.edge.isoformat() if s.edge else None,
                        "kind": s.kind,
                        "closed_at": s.closed_at.isoformat() if s.closed_at else None,
                        # T1 — a REPAIR row whose company EDGAR lists under other symbols (the rename-
                        # starved shape), plus EDGAR's list as read this pass (null = not read). Display
                        # only; readers use `.get` so an older artifact reads not-renamed / null.
                        "renamed": s.renamed,
                        "edgar_tickers": (
                            list(s.edgar_tickers) if s.edgar_tickers is not None else None
                        ),
                        # Q8 — never priced (and neither closed nor renamed), and whether the operator
                        # acknowledged it ("keep it, unpriced" — a quiet row that never pages)
                        "unpriceable": s.unpriceable,
                        "acknowledged": s.acknowledged,
                        # W4-2 — a never-priced row EDGAR lists no symbol for: the company's Form 15 and
                        # the 8-K events before it (item CODES; the titles are derived on read), else null
                        "deregistered": (
                            s.deregistered.to_json() if s.deregistered is not None else None
                        ),
                        # W6-4 — an open price row's Massive.com reference evidence (listed, active, type,
                        # delisted date, tonight's trade, the market day read), else null; the next pass carries
                        # a read from here instead of reading it again (`pipeline/massive_evidence.py`)
                        "massive_ref": (
                            s.massive_ref.to_json() if s.massive_ref is not None else None
                        ),
                    }
                    for s in r.tape_stale
                ],
                # T3 — the vendor 404s excused as EXPECTED (a closed or acknowledged name): not name
                # errors, so they do not spoil `ingest_fresh` — and recorded here, never dropped (#9)
                "expected_price_misses": [
                    m.to_json() for m in getattr(r, "expected_price_misses", ()) or ()
                ],
                # The per-company write lock (`db/write_lock.py`): one row per name this thesis's
                # ingest had to WAIT for because another writer (a Workbench ingest, a CLI run) held the
                # company. `ingested` false = still held after the bounded wait, so this pass did not run
                # its legs (not an error; the thesis recorded with `ingest_fresh=false`); `holder` names
                # who held it. Empty on the common night. Readers use `.get` (older artifacts lack it).
                "company_lock_waits": [
                    {
                        "security_id": str(x.security_id),
                        "ticker": x.ticker,
                        "waited_s": getattr(x, "lock_waited_s", 0.0),
                        "ingested": not getattr(x, "lock_busy", None),
                        "holder": getattr(x, "lock_busy", None),
                    }
                    for x in r.ingested
                    if getattr(x, "lock_busy", None) or getattr(x, "lock_waited_s", 0.0)
                ],
                # X1 — the names whose HISTORY was still loading in the staged onboarding job
                # (`pipeline/onboarding.py`): walked with their per-filing legs windowed to filings since
                # `filed_since` (null = not walked here: `deferred` past the pass's onboarding cap, or another
                # writer held the company); the thesis recorded with `ingest_fresh=false`. Listed, never
                # dropped (#9). Readers use `.get`.
                "onboarding": _onboarding_rows(r.ingested),
                # the revenue rows the fundamentals data-quality screen kept OUT of this thesis's names'
                # series tonight (`ingest.fundamentals.ScreenedRow`) — never stored, so recorded here, one
                # row each, never dropped (#9). Readers use `.get` (`fundamentals_screened`, below): an
                # artifact written before the key existed reads as none screened.
                "fundamentals_screened": [
                    {
                        "security_id": str(f.security_id),
                        "ticker": f.ticker,
                        "reason": x.reason,
                        "period_end": x.period_end.isoformat(),
                        "filed": x.filed.isoformat(),
                        "value": x.value,
                        "reference": x.reference,
                        "accession": x.accession,
                    }
                    for f in getattr(r, "fundamentals", ()) or ()
                    for x in getattr(f, "screened", ()) or ()
                ],
                # the thesis-level failure of the fundamentals step (the whole step raised), one line and
                # bounded; null when it did not. A count and a text, never a per-company flag.
                "fundamentals_error": (
                    flat_error(r.fundamentals_error)
                    if getattr(r, "fundamentals_error", None)
                    else None
                ),
            }
            for r in results
        ],
    }


def _onboarding_rows(names: Sequence) -> list[dict]:
    """X1 — one row per security still onboarding (deduped: a name in N segments is N basket rows)."""
    out: dict[str, dict] = {}
    for x in names:
        status = getattr(x, "onboarding", None)
        if not status:
            continue  # quiet: this name's history is loaded, so it has no onboarding row
        since = getattr(x, "filed_since", None)
        out.setdefault(
            str(x.security_id),
            {
                "security_id": str(x.security_id),
                "ticker": x.ticker,
                "status": status,
                "filed_since": since.isoformat() if since else None,
                # past the pass's onboarding cap: listed, not ingested at all tonight
                "deferred": bool(getattr(x, "onboarding_deferred", False)),
            },
        )
    return list(out.values())


def fundamentals_screened(doc: dict) -> dict:
    """The fundamentals data-quality screen's record on one run artifact: ``{count, by_reason,
    rows}``, summed over the theses. Read with ``.get``: an artifact or thesis entry without the key
    reads as nothing screened, never a raise."""
    rows = [
        x
        for t in (doc.get("theses") or [])
        if isinstance(t, dict)
        for x in (t.get("fundamentals_screened") or [])
        if isinstance(x, dict)
    ]
    by_reason: dict[str, int] = {}
    for x in rows:
        reason = str(x.get("reason") or "unknown")
        by_reason[reason] = by_reason.get(reason, 0) + 1
    return {"count": len(rows), "by_reason": by_reason, "rows": rows}


def write_cron_run_log(
    results: list[ThesisRunResult],
    *,
    asof: date,
    allow_live: bool,
    started_at: datetime,
    finished_at: datetime,
    base_dir: Path | None = None,
    catch_up: bool = False,
    benchmark_errors: int = 0,
    benchmark_leg_failed: bool = False,
    tape_evaluated: bool = False,
    tape_stale_new: tuple[StaleFeedLabel, ...] = (),
    tape_stale_days: int = 0,
    fund_shares_stale_days: int = 0,
    code_sha: str | None = None,
    config_hash: str | None = None,
    run_kind: str | None = None,
    env: dict | None = None,
    name_errors_evaluated: bool = False,
    name_errors_new: Sequence[NameIngestError] = (),
    name_errors_known: int = 0,
    audit: Sequence[AuditResult] = (),
    split: SplitScan | None = None,
    rename_probe: RenameProbe | None = None,
    successor: SuccessorScan | None = None,
    skips: SkipDiff | None = None,
    timings: dict | None = None,
    amendments: AmendmentScan | None = None,
    holds: HoldScan | None = None,
    edgar_coverage: EdgarCoverage | None = None,
    split_detect: Any = None,
    missing_closes: MissingCloses | None = None,
    tape_crosscheck: TapeCrossCheck | None = None,
    massive_reread: RereadRun | None = None,
    price_session: PriceSession | None = None,
    fundamentals: FundamentalsPage | None = None,
    failed_steps: Mapping[str, str] | None = None,
) -> Path | None:
    """Write one pass's payload (``build_run_payload``) to ``<base>/<started-at>.json``, atomically
    finalizing the start artifact ``write_run_start`` left at the same path. Returns the path, or
    ``None`` fail-open: the payload build is inside the try, so a fault never fails the cron."""
    try:
        payload = build_run_payload(
            results,
            asof=asof,
            allow_live=allow_live,
            started_at=started_at,
            finished_at=finished_at,
            catch_up=catch_up,
            benchmark_errors=benchmark_errors,
            benchmark_leg_failed=benchmark_leg_failed,
            tape_evaluated=tape_evaluated,
            tape_stale_new=tape_stale_new,
            tape_stale_days=tape_stale_days,
            fund_shares_stale_days=fund_shares_stale_days,
            code_sha=code_sha,
            config_hash=config_hash,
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
            timings=timings,
            amendments=amendments,
            holds=holds,
            edgar_coverage=edgar_coverage,
            split_detect=split_detect,
            missing_closes=missing_closes,
            tape_crosscheck=tape_crosscheck,
            massive_reread=massive_reread,
            price_session=price_session,
            fundamentals=fundamentals,
            failed_steps=failed_steps,
        )
        run_dir = base_dir or _DEFAULT_CRON_RUNS
        run_dir.mkdir(parents=True, exist_ok=True)
        path = _artifact_path(run_dir, started_at)
        _write_atomic(path, payload)
        return path
    except Exception:  # noqa: BLE001 — fail-open by contract: log, never fail the cron
        _log.exception("cron run log write failed (fail-open — the cron run is unaffected)")
        return None  # quiet: the start record stays "running", which Admin alarms on


def _recorded_for_some_thesis(doc: dict) -> bool:
    """Did this artifact's pass reach the call step for at least one thesis? True when some entry's
    ``recorded`` is a bool (appended or unchanged) or a ``--catch-up`` skipped it with a reason. A
    missing or malformed ``theses`` reads False, erring toward a re-run (``record_if_changed`` makes
    a repeat safe). ``isinstance(..., bool)`` because ``1 in (True, False)`` is True."""
    theses = doc.get("theses")
    if not isinstance(theses, list):
        return False
    return any(
        isinstance(t, dict)
        and (
            isinstance(t.get("recorded"), bool)
            or (isinstance(t.get("skipped"), str) and t["skipped"])
        )
        for t in theses
    )


def is_full_roster(doc: dict) -> bool:
    """Did this artifact's pass cover every thesis on its roster (``thesis_covered``)? One that did
    not is never an inventory baseline on its own (``carried_inventory``). An artifact without a
    ``theses`` list reads full."""
    theses = doc.get("theses")
    if not isinstance(theses, list):
        return True
    return all(thesis_covered(t) for t in theses if isinstance(t, dict))


def already_ran_live(asof: date, *, run_at: time, tz: tzinfo, base_dir: Path | None = None) -> bool:
    """The catch-up guard: did a live pass for ``asof`` already run for the night? Counts only a
    finished artifact (``is_finished``) with ``mode == "live"`` that started at or after ``asof``'s
    ``run_at`` in ``tz`` and recorded for some thesis (``_recorded_for_some_thesis``). Errs toward
    running: an unreadable artifact or a missing or naive ``started_at`` is skipped."""
    run_dir = base_dir or _DEFAULT_CRON_RUNS
    if not run_dir.exists():
        return False
    target = asof.isoformat()
    # the night's scheduled instant in market time — the bar a live pass must have STARTED at/after
    cutoff = datetime.combine(asof, run_at, tzinfo=tz)
    for p in run_dir.glob("*.json"):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (
            Exception
        ):  # noqa: BLE001 — a bad artifact never suppresses a catch-up (err toward running)
            continue  # quiet: the data flags list a damaged run record, and the catch-up runs
        if not isinstance(doc, dict) or doc.get("asof") != target or doc.get("mode") != "live":
            continue  # quiet: another night's record, or a cache-only run
        if not is_finished(doc):
            continue  # quiet: an unfinished pass never credits the night
        try:
            started = datetime.fromisoformat(doc["started_at"])
        except (KeyError, TypeError, ValueError):
            continue  # quiet: no start time to trust, so the catch-up runs again
        if started.tzinfo is None or started.utcoffset() is None:
            continue  # quiet: with no zone it cannot be held against the cutoff, so the catch-up runs
        if started >= cutoff and _recorded_for_some_thesis(doc):
            return True
    return False


def _newest_finished_live_run(
    asof: date, *, run_at: time, tz: tzinfo, base_dir: Path | None = None
) -> dict | None:
    """The newest (by ``started_at``) finished live artifact for ``asof`` that started at/after its
    ``run_at`` in market time, read with ``already_ran_live``'s filters and the same fail-open skips (an
    unreadable file or a missing, unparseable or naive ``started_at`` is never evidence)."""
    run_dir = base_dir or _DEFAULT_CRON_RUNS
    if not run_dir.exists():
        return None
    target = asof.isoformat()
    cutoff = datetime.combine(asof, run_at, tzinfo=tz)
    newest: tuple[datetime, dict] | None = None
    for p in run_dir.glob("*.json"):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — a bad artifact is never evidence (err toward running)
            continue  # quiet: the data flags list a damaged run record, and the retry runs
        if not isinstance(doc, dict) or doc.get("asof") != target or doc.get("mode") != "live":
            continue  # quiet: another night's record, or a cache-only run
        if not is_finished(doc):
            continue  # quiet: a running or crashed pass settled nothing
        try:
            started = datetime.fromisoformat(doc["started_at"])
        except (KeyError, TypeError, ValueError):
            continue  # quiet: with no start time it cannot prove the night whole, so the retry runs
        if started.tzinfo is None or started.utcoffset() is None or started < cutoff:
            continue  # quiet: started before the night's run time, or its zone is unknown
        if newest is None or started > newest[0]:
            newest = (started, doc)
    return None if newest is None else newest[1]


def missing_thesis_ids(doc: dict) -> set[str] | None:
    """Ids of the theses this pass should have recorded and did not: not skipped, ``recorded`` not a
    bool, and not withheld for ``no-live``. ``None`` when the artifact cannot say (no ``theses``
    list, or an entry that is not a dict or lacks ``id`` or ``recorded``)."""
    theses = doc.get("theses")
    if not isinstance(theses, list):
        return None
    out: set[str] = set()
    for t in theses:
        if not isinstance(t, dict) or "id" not in t or "recorded" not in t:
            return None
        if isinstance(t.get("skipped"), str) and t["skipped"]:
            continue  # quiet: a catch-up skipped it because its on-time record stands
        if isinstance(t["recorded"], bool) or t.get("withheld_reason") == "no-live":
            continue  # quiet: it recorded, or a cache-only run withheld it on purpose
        out.add(str(t["id"]))
    return out


def night_fully_recorded(
    asof: date, *, run_at: time, tz: tzinfo, base_dir: Path | None = None
) -> bool:
    """The stricter guard behind ``--catch-up --retry-partial``: True only when ``already_ran_live``
    holds and the newest finished live pass for ``asof`` left no thesis missing
    (``missing_thesis_ids`` is empty). An empty or unreadable ``theses`` reads False, so the retry
    runs."""
    if not already_ran_live(asof, run_at=run_at, tz=tz, base_dir=base_dir):
        return False
    doc = _newest_finished_live_run(asof, run_at=run_at, tz=tz, base_dir=base_dir)
    if doc is None or not doc.get("theses"):
        return False
    return missing_thesis_ids(doc) == set()


def previous_night_final_run(asof: date, *, base_dir: Path | None = None) -> dict | None:
    """The FINAL pass of the most recent earlier night that has one: among the finished live artifacts whose
    as-of is before ``asof``, those of the latest such as-of, the newest by ``started_at``. ``None`` when there
    is none. The partial-night exit compares tonight's missing theses with this pass's (``pipeline.daily``);
    a skipped or unreadable file is never evidence."""
    run_dir = base_dir or _DEFAULT_CRON_RUNS
    if not run_dir.exists():
        return None
    best: tuple[str, datetime, dict] | None = None
    for p in run_dir.glob("*.json"):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — a bad artifact is never evidence
            continue  # quiet: the data flags list a damaged run record; an older night is compared
        if not isinstance(doc, dict) or doc.get("mode") != "live" or not is_finished(doc):
            continue  # quiet: a cache-only or unfinished pass is not a night's final run
        night = doc.get("asof")
        try:
            if not isinstance(night, str) or date.fromisoformat(night) >= asof:
                continue  # quiet: not an earlier night
            started = datetime.fromisoformat(doc["started_at"])
        except (KeyError, TypeError, ValueError):
            continue  # quiet: no night or start to order by; the health page still names tonight's missing
        if started.tzinfo is None or started.utcoffset() is None:
            continue  # quiet: a start with no zone cannot be ordered against the others
        if best is None or (night, started) > (best[0], best[1]):
            best = (night, started, doc)
    return None if best is None else best[2]


def thesis_covered(entry: Mapping[str, Any]) -> bool:
    """Did the pass that wrote this per-thesis ``entry`` cover (ingest) that thesis? False for one a
    ``--catch-up`` skipped and one whose ingest raised: their inventories are empty because nothing
    was read, not because all was clean. A call step that failed after the ingest still counts as
    covered."""
    error = entry.get("error")
    raised = isinstance(error, str) and error.startswith(INGEST_RAISED_PREFIX)
    return not entry.get("skipped") and not raised


@dataclass(frozen=True)
class CarriedInventory:
    """The per-thesis inventory a baseline reads (``carried_inventory``). ``passes``: the qualifying
    passes read, newest first, back to the newest full-roster one. ``theses``: each carried entry
    with the index into ``passes`` of the pass it came from, in the newest pass's roster order. ``unreadable``: the
    newest roster's entries that are no entry, so what they held is in no list."""

    passes: tuple[dict, ...]
    theses: tuple[tuple[dict, int], ...]
    unreadable: int = 0

    @property
    def newest(self) -> dict:
        """The newest qualifying pass: the roster, the night the inventory is "as of", what it paged."""
        return self.passes[0]

    def entries(self) -> list[dict]:
        """The carried per-thesis entries (each its own pass's ``theses[]`` element, unmodified)."""
        return [t for t, _ in self.theses]

    def as_doc(self) -> dict:
        """The newest pass's payload with its ``theses`` replaced by the carried entries — the view an
        artifact-shaped reader (the Price feed repairs panel) walks. Built in memory, never written.
        """
        return {**self.newest, "theses": self.entries()}


def _inventory_pass(doc: dict, evaluated_key: str) -> bool:
    """Can ``doc`` contribute to an inventory baseline? A LIVE pass (a ``--no-live`` pass reads cache misses,
    not tonight's feed), that EVALUATED this inventory (``evaluated_key`` — a pre-monitor artifact, or a
    pass with the monitor off, carries none: read as "nothing flagged" it would re-page everything known) and
    FINISHED (M1 — a killed pass's start artifact is never a baseline)."""
    return doc.get("mode") == "live" and bool(doc.get(evaluated_key, False)) and is_finished(doc)


def carried_inventory(payloads: Iterable[dict], *, evaluated_key: str) -> CarriedInventory | None:
    """The per-thesis carry-forward shared by the inventory baselines and the Admin panels that
    render them. ``payloads`` are artifacts, newest first. Each thesis on the newest qualifying
    pass's roster takes its entry from the newest qualifying pass that covered it; the look-back
    ends at the newest full-roster pass. ``None`` = no qualifying pass. Pure."""
    passes: list[dict] = []
    for doc in payloads:
        if not isinstance(doc, dict) or not _inventory_pass(doc, evaluated_key):
            continue  # quiet: a pass that did not judge this inventory is no baseline
        passes.append(doc)
        if is_full_roster(doc):
            break  # a full roster covered every thesis then active: nothing older is newer evidence
    if not passes:
        return None
    slots: list[tuple[dict, int] | None] = []
    pending: dict[str, int] = {}  # thesis id -> its slot, still owed an older covering pass
    roster = passes[0].get("theses")
    unreadable = 0
    for t in roster if isinstance(roster, list) else []:
        if not isinstance(t, dict):
            unreadable += 1
            continue
        if thesis_covered(t):
            slots.append((t, 0))
            continue  # quiet: placed from the newest pass just above
        tid = t.get("id")
        if isinstance(tid, str) and tid and tid not in pending:
            pending[tid] = len(slots)
            slots.append(None)
    for i, doc in enumerate(passes[1:], start=1):
        if not pending:
            break
        older = doc.get("theses")
        for t in older if isinstance(older, list) else []:
            if not isinstance(t, dict) or not thesis_covered(t):
                continue  # quiet: this pass did not cover the thesis, so an older one is asked
            tid = t.get("id")
            if isinstance(tid, str) and tid in pending:
                slots[pending.pop(tid)] = (t, i)
    return CarriedInventory(
        passes=tuple(passes),
        theses=tuple(s for s in slots if s is not None),
        unreadable=unreadable,
    )


def previous_stale_tapes(
    *, base_dir: Path | None = None, runs: Iterable[dict] | None = None
) -> set[str] | None:
    """``"<kind>:<security_id>"`` keys of stale feeds, neither closed nor acknowledged, in the
    carried inventory (``carried_inventory`` over ``tape_evaluated`` passes): the baseline so only
    newly stale feeds page. A row without ``kind`` counts as ``price``. ``None`` (not an empty set)
    = no evaluated artifact yet, so everything stale is news. Pure file read."""
    inv = carried_inventory(_history(runs, base_dir), evaluated_key="tape_evaluated")
    if inv is not None:
        out: set[str] = set()
        for t in inv.entries():
            for s in t.get("tape_stale") or []:
                # A CLOSED row (`closed_at` set) and an ACKNOWLEDGED unpriceable row are not in
                # the baseline: neither ever paged, so a name reclassified closed → repair, or
                # whose acknowledgment is revoked, finds no key here and pages once as newly stale.
                if (
                    isinstance(s, dict)
                    and s.get("security_id")
                    and not s.get("closed_at")
                    and not s.get("acknowledged")
                ):
                    out.add(f"{feed_kind(s.get('kind')).key}:{s['security_id']}")
        return out
    return None


def previous_name_errors(
    *, base_dir: Path | None = None, runs: Iterable[dict] | None = None
) -> set[str] | None:
    """``"<security_id>:<leg>"`` keys of every name that errored in the carried inventory
    (``name_errors_evaluated`` passes): the baseline so only newly failing names page. ``None`` (not
    an empty set) = no evaluated artifact yet, so everything failing is news. Pure file read."""
    inv = carried_inventory(_history(runs, base_dir), evaluated_key="name_errors_evaluated")
    if inv is not None:
        out: set[str] = set()
        for t in inv.entries():
            for e in t.get("name_errors") or []:
                if isinstance(e, dict) and e.get("security_id") and e.get("leg"):
                    out.add(f"{e['security_id']}:{e['leg']}")
        return out
    return None


def previous_ingest_skips(
    *, base_dir: Path | None = None, runs: Iterable[dict] | None = None
) -> dict[str, set[str]] | None:
    """``kind -> {name}`` (``skips.tally.row_name``) for every filing a leg skipped in the carried inventory
    (``ingest_skips_evaluated`` passes): the baseline that makes a filing known. ``None`` = no
    qualifying artifact, or no carried entry has a per-thesis ``ingest_skips`` list, so every skip
    prints. The radars' filings and a benchmark's refused prices come from
    the newest pass's rows. Pure file read."""
    inv = carried_inventory(_history(runs, base_dir), evaluated_key="ingest_skips_evaluated")
    if inv is None:
        return None
    out: dict[str, set[str]] = {}
    attributed = False
    for t in inv.entries():
        rows = t.get("ingest_skips")
        if not isinstance(rows, list):
            continue  # quiet: an older entry with no list: its filings read as new and print once
        attributed = True
        for r in rows:
            if isinstance(r, dict) and r.get("kind") and r.get("accession"):
                name = row_name(str(r["accession"]), r.get("security_id"))
                out.setdefault(str(r["kind"]), set()).add(name)
    if not attributed:
        return None
    for doc in _history(runs, base_dir):
        if doc.get("mode") == "live" and is_finished(doc) and doc.get("ingest_skips_evaluated"):
            for kind in RADAR_KINDS:
                if listed := stored_names(doc, kind):
                    out[kind] = listed
            for kind in (PRICE_CLOSE_REFUSED, PRICE_RANGE_REFUSED):
                if listed := stored_names(doc, kind):
                    held = out.setdefault(kind, set())
                    # a thesis's older entry names the same row by its bare words: one row, counted once
                    held.update({n for n in listed if n.rpartition(":")[0] not in held})
            break
    return out


def previous_split_defects(
    *, base_dir: Path | None = None, runs: Iterable[dict] | None = None
) -> set[str] | None:
    """``"<kind>:<security_id>"`` keys of split-basis defects on the newest live, finished pass with
    ``split_evaluated``: the baseline so only new defects page. A partial ``--catch-up`` counts
    whole, because the scan reads the whole active basket union. ``None`` = no such pass yet, so
    every defect is news. Pure file read."""
    for doc in _history(runs, base_dir):
        if (
            doc.get("mode") != "live"
            or not doc.get("split_evaluated", False)
            or not is_finished(doc)
        ):
            continue  # quiet: a pass that did not check split bases is no baseline
        return defect_keys_of(doc)
    return None


def previous_called_off(
    *, base_dir: Path | None = None, runs: Iterable[dict] | None = None
) -> set[str] | None:
    """``"<security_id>:<key_date>:<accession>"`` keys of listed splits a filing called off, from
    the newest live, finished, non-catch-up pass whose check ran (``called_off_evaluated``): the
    baseline so a call-off pages once. A catch-up checks only its processed theses' companies, so it
    is never the baseline. ``None`` = no such pass yet. Pure file read."""
    from pipeline.detect_splits import called_off_keys_of  # lazy: keep the import graph one-way

    for doc in _history(runs, base_dir):
        block = doc.get("split_detect")
        if (
            doc.get("mode") != "live"
            or doc.get("catch_up")
            or not isinstance(block, dict)
            or block.get("called_off_evaluated") is not True
            or not is_finished(doc)
        ):
            continue  # quiet: its call-off check did not cover every card, so it is no baseline
        return called_off_keys_of(doc)
    return None


def previous_settle_audit_end(
    *, base_dir: Path | None = None, runs: Iterable[dict] | None = None
) -> datetime | None:
    """``finished_at`` of the newest finished pass whose self-audit judged the settle check (``ok``
    a bool, not ``COULD_NOT_RUN``): where tonight's settle window starts, so each bar is judged
    once. Any mode counts; a missing, unparseable or naive ``finished_at`` skips that pass. ``None``
    = no such pass. Pure file read."""
    from pipeline.self_audit import (  # lazy: keep the import graph one-way
        COULD_NOT_RUN,
        SETTLE_CHECK,
    )

    for doc in _history(runs, base_dir):
        if not is_finished(doc):
            continue  # quiet: an unfinished pass judged no bars to the end
        audit = doc.get("audit")
        judged = any(
            isinstance(a, dict)
            and a.get("check") == SETTLE_CHECK
            and isinstance(a.get("ok"), bool)
            and not str(a.get("detail") or "").startswith(COULD_NOT_RUN)
            for a in (audit if isinstance(audit, list) else ())
        )
        if not judged:
            continue  # quiet: its settle check did not run, so tonight's window reaches further back
        try:
            end = datetime.fromisoformat(doc["finished_at"])
        except (KeyError, TypeError, ValueError):
            continue  # quiet: no end time to start from: tonight re-judges those bars
        if end.tzinfo is None or end.utcoffset() is None:
            continue  # quiet: an end with no zone cannot start the window, so those bars are judged again
        return end
    return None


class RunLogs(Sequence[dict]):
    """One pass's lazy, newest-first view of the artifacts ``list_run_logs`` returns: the file list
    is taken once, each file parsed at most once, unreadable files skipped. Handed to baseline
    readers through ``runs``. The payloads are shared; readers must not mutate them. ``parsed``
    counts files parsed; ``unread`` holds the unreadable ones passed over so far."""

    def __init__(self, *, base_dir: Path | None = None) -> None:
        run_dir = base_dir or _DEFAULT_CRON_RUNS
        self._paths: list[Path] = (
            sorted(run_dir.glob("*.json"), reverse=True) if run_dir.exists() else []
        )
        self._next = 0  # the next path to parse
        self._docs: list[dict] = []
        self.parsed = 0
        self.unread: list[UnreadFile] = []

    def _advance(self) -> bool:
        """Parse forward to the next readable object artifact and keep it; ``False`` when none is left."""
        while self._next < len(self._paths):
            path = self._paths[self._next]
            self._next += 1
            self.parsed += 1
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 — the file is named, the next older one is read
                self.unread.append(UnreadFile(path.name, len(self._docs)))
                continue
            if isinstance(doc, dict):
                self._docs.append(doc)
                return True
            self.unread.append(UnreadFile(path.name, len(self._docs)))
        return False

    def __iter__(self):
        i = 0
        while i < len(self._docs) or self._advance():
            yield self._docs[i]
            i += 1

    def _all(self) -> list[dict]:
        while self._advance():
            pass
        return self._docs

    def __len__(self) -> int:
        return len(self._all())

    def __getitem__(self, index):  # type: ignore[override]
        if isinstance(index, int) and index >= 0:
            while index >= len(self._docs) and self._advance():
                pass
            return self._docs[index]
        return self._all()[index]


def list_run_logs(
    *,
    base_dir: Path | None = None,
    limit: int | None = None,
    unread: list[UnreadFile] | None = None,
) -> list[dict]:
    """Parsed run artifacts, newest first (the file name is the started-at instant, so name order is
    time order). An unreadable or non-object file is skipped; a missing directory is an empty
    history. ``limit`` bounds how many are returned (``None`` = all). ``unread`` collects each skipped
    file with how many newer artifacts were read. Pure file read."""
    out = list(islice(newest_first(base_dir or _DEFAULT_CRON_RUNS, unread), limit))
    return out
