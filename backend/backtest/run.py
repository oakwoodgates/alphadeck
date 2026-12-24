"""``python -m backtest.run`` — one immutable, addressable backtest run.

Composes the engine's steps (export, replay, episodes, score, metrics, nulls, ledger) and adds
identity: a fresh directory per run, a manifest naming the code, dials, clock, pin and rosters, and
a registry row so trials can be counted.

    python -m backtest.run --start <date> --end <date> [--config <overlay.json>] \\
        --hypothesis "..." --decision-rule "..."
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq

from backtest import manifest as mf
from backtest import store
from backtest.config_overlay import OverlayError, load_overlay, overlay_diff
from backtest.ledger import LEDGER_NAME, SecurityRef, build_ledger
from backtest.nulls import DEFAULT_DRAWS, draw_nulls
from backtest.parallel import default_workers, replay_all_parallel
from backtest.pooled import build_report
from db.session import DEFAULT_TENANT_ID, connect
from domain.config import DEFAULT_CONFIG, CallConfig, config_hash, short_hash
from domain.market_time import market_today
from domain.scopes import DATA_TENANT_ID, FOUNDING_WORKSPACE_ID
from domain.thesis import Thesis
from replay.episodes import episodes_for
from replay.export import export_snapshot, mirror_clock, read_mirror_manifest
from replay.metrics import compute_metrics
from replay.pit import connect_mirror
from replay.run import arrow_schema
from replay.schema import Episode, Outcome
from replay.scoring import RealizedPrices, score_episodes
from repositories import thesis_repo
from scoreboard.replay_snapshot import ThesisMeta
from securities import master


class MirrorClockMismatch(ValueError):
    """A supplied mirror was handed a ``clock`` it does not carry.

    Raised before the run directory exists, so a refused run leaves nothing behind."""


@dataclass(frozen=True)
class RunOutcome:
    """What a completed run reports to its caller — the run id, where it landed, and its manifest."""

    run_id: str
    path: Path
    manifest: mf.BacktestManifest


def _write_parquet(path: Path, rows: list[dict], schema: pa.Schema) -> None:
    """Always write, with the declared schema: an empty run leaves an empty file with the full
    schema, and two runs' files never disagree on inferred types.
    """
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), path)


def _member_ids(thesis: Thesis) -> list[UUID | None]:
    return [m.security_id for m in thesis.basket]


def _table_counts(tables: dict[str, Any]) -> dict[str, mf.TableCounts]:
    """The mirror manifest's per-table accounting, in the run manifest's vocabulary.

    An entry with ``rows_in`` is taken as is; one with only ``rows`` (a straight copy) becomes
    ``rows_in == rows_out == rows``. An entry with neither is skipped rather than guessed at."""
    out: dict[str, mf.TableCounts] = {}
    for table, c in (tables or {}).items():
        if not isinstance(c, dict):
            continue  # quiet: the exporter writes every table's entry as a dict
        if "rows_in" in c:
            out[table] = mf.TableCounts.model_validate(c)
        elif isinstance(c.get("rows"), int):
            out[table] = mf.TableCounts(
                rows_in=c["rows"], rows_out=c["rows"], rows_set_aside=c.get("rows_set_aside", 0)
            )
    return out


def execute(
    conn: psycopg.Connection,
    *,
    start: date,
    end: date,
    pin: datetime,
    cfg: CallConfig = DEFAULT_CONFIG,
    overlay_path: str | None = None,
    mirror_dir: str | Path | None = None,
    clock: Literal["record", "public"] | None = None,
    workers: int = 1,
    null_draws: int = DEFAULT_DRAWS,
    null_seed: str | None = None,
    hypothesis: str | None = None,
    decision_rule: str | None = None,
    regime: str | None = None,
    pass_id: str | None = None,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    root: str | Path | None = None,
    now: datetime | None = None,
) -> RunOutcome:
    """Run one backtest end to end and leave an immutable, registered artifact behind.

    Writes only into this run's own directory; nothing reaches ``calls``. The clock belongs to the
    mirror: with a supplied ``mirror_dir``, ``clock=None`` inherits it and a disagreeing ``clock``
    raises ``MirrorClockMismatch``. ``known_at_mode`` is derived from the clock: ``lockstep`` on
    public, ``pin`` on record.
    """
    now = now or datetime.now(timezone.utc)
    # derived once and shared by the ledger's banner and the manifest, so the two cannot disagree
    diff = overlay_diff(cfg)
    # Resolved BEFORE the run directory exists: a refused run must leave nothing behind, not an orphan
    # directory that a later `mkdir(exist_ok=False)` would then collide with.
    if mirror_dir is not None:
        supplied = mirror_clock(mirror_dir)
        if clock is not None and clock != supplied:
            raise MirrorClockMismatch(
                f"--clock {clock!r} was passed with a mirror exported on the {supplied!r} clock "
                f"({Path(mirror_dir)}). The clock belongs to the mirror: re-export it, or drop the flag "
                f"and inherit."
            )
        run_clock: Literal["record", "public"] = supplied
    else:
        run_clock = clock or "record"
    # Every consumer below reads `run_clock`, never the nullable `clock` parameter.
    known_at_mode: Literal["pin", "lockstep"] = "lockstep" if run_clock == "public" else "pin"
    # clock and window start are in the id so runs launched together in one second do not collide
    run_id = mf.make_run_id(
        cfg, hypothesis=hypothesis, now=now, clock=run_clock, window_start=start
    )
    out = store.create_run_dir(run_id, root)  # raises if it somehow already exists

    timings: dict[str, float] = {}
    # One frozen mirror, optionally shared: a sweep exports once so a delta is attributable to the
    # dial, not the tape. A shared mirror's facts are not in the run directory; `mirror.hash` ties
    # them.
    mirror = Path(mirror_dir) if mirror_dir else out
    t0 = time.perf_counter()
    if mirror_dir is None:
        # the two scopes (domain.scopes): DATA tables from the data tenant, the rest the workspace's
        export_snapshot(conn, out, data_tenant=DATA_TENANT_ID, workspace=tenant_id, clock=run_clock)
    timings["export_s"] = round(time.perf_counter() - t0, 2)
    # Read back rather than kept from the export's return value, so the SUPPLIED-mirror and
    # SELF-EXPORTED paths derive the manifest's mirror facts from exactly one place: the bytes on disk.
    mirror_manifest = read_mirror_manifest(mirror)

    t0 = time.perf_counter()
    con = connect_mirror(mirror)
    timings["connect_mirror_s"] = round(time.perf_counter() - t0, 2)
    try:
        # ONE workspace's cards (``tenant_id`` is the workspace the run reads; the CLI's --workspace)
        theses = {t.id: t for t in thesis_repo.list_all(conn, workspace=tenant_id)}

        t0 = time.perf_counter()
        # Fans out by thesis (backtest/parallel.py). `mirror`, not `out`: each worker opens the
        # mirror by path, and under a shared mirror the run directory holds no facts.
        result = replay_all_parallel(
            conn,
            mirror,
            start=start,
            end=end,
            known_at=pin,
            cfg=cfg,
            tenant_id=tenant_id,
            workers=workers,
            known_at_mode=known_at_mode,
        )
        timings["replay_s"] = round(time.perf_counter() - t0, 2)

        t0 = time.perf_counter()
        episodes = episodes_for(result.timelines)
        realized = RealizedPrices(con, tenant_id=DATA_TENANT_ID)  # the tape is DATA
        outcomes = score_episodes(episodes, realized)
        timings["score_s"] = round(time.perf_counter() - t0, 2)

        t0 = time.perf_counter()
        single_name = {
            t.id: [m.security_id for m in t.basket if m.security_id is not None][0]
            for t in theses.values()
            if len([m for m in t.basket if m.security_id is not None]) == 1
        }
        metrics = compute_metrics(
            outcomes,
            timeline=result.timelines,
            realized=realized,
            single_name_security=single_name,
        )
        timings["metrics_s"] = round(time.perf_counter() - t0, 2)

        # The two nulls and the pooled view, priced on the scored layer. The seed defaults to the
        # run_id, so a run reproduces its own draws and two runs never share them.
        t0 = time.perf_counter()
        seed = null_seed or run_id
        sessions = sorted({s.asof for snaps in result.timelines.values() for s in snaps})
        rosters = {
            tid: [m.security_id for m in t.basket if m.security_id is not None]
            for tid, t in theses.items()
        }
        nulls = draw_nulls(
            episodes,
            realized,
            # the live basket, whatever the date: the real arm and its null draw from the same
            # roster
            roster_at=lambda tid, _d, _r=rosters: _r.get(tid, []),
            sessions=sessions,
            seed=seed,
            draws=null_draws,
        )
        pooled = build_report(episodes, nulls, draws=null_draws, seed=seed, sessions=len(sessions))
        store.write_metrics(out, pooled, name="pooled.json")
        timings["nulls_s"] = round(time.perf_counter() - t0, 2)

        _write_parquet(
            out / "episodes.parquet",
            [e.model_dump(mode="json") for e in episodes],
            arrow_schema(Episode),
        )
        _write_parquet(
            out / "outcomes.parquet",
            [o.model_dump(mode="json") for o in outcomes],
            arrow_schema(Outcome),
        )
        store.write_metrics(out, metrics)
        # The serving copy of the episodes: the `/backtest` route reads JSON so it needs no pyarrow.
        # Same `model_dump(mode="json")` rows as the Parquet, so the two cannot disagree.
        store.write_metrics(
            out, {"episodes": [e.model_dump(mode="json") for e in episodes]}, name="episodes.json"
        )

        # The ledger (backtest/ledger.py). Identity is resolved here, by the process that holds the
        # DB connection, so a run reports the tickers it resolved, not today's.
        t0 = time.perf_counter()
        sids = {ep.security_id for ep in episodes}
        # ...and every name a trigger fired on, which may not be the armed member (invariant #6).
        sids |= {
            tr.security_id
            for snaps in result.timelines.values()
            for snap in snaps
            for m in snap.members
            for tr in m.triggers
        }
        sids |= {
            m.security_id for snaps in result.timelines.values() for s in snaps for m in s.members
        }
        # the master is DATA (domain.scopes)
        tickers = master.tickers_for(conn, sids, tenant_id=DATA_TENANT_ID)
        names = master.names_for(conn, sids, tenant_id=DATA_TENANT_ID)
        ciks = master.ciks_for(conn, sids, tenant_id=DATA_TENANT_ID)
        ledger = build_ledger(
            result.timelines,
            list(zip(episodes, outcomes, strict=True)),
            thesis_meta={
                t.id: ThesisMeta(
                    tenant_id=t.tenant_id, name=t.name, ticker=t.ticker, basket_size=len(t.basket)
                )
                for t in theses.values()
            },
            securities={
                sid: SecurityRef(ticker=tickers.get(sid), cik=ciks.get(sid), name=names.get(sid))
                for sid in sorted(sids, key=str)
            },
            window_start=start,
            window_end=end,
            pin=pin,
            generated_at=now,
            # maturity is judged against today's market date, not the window end: scoring reads
            # forward without the pin (no-lookahead binds the decision, not its measurement)
            matured_asof=market_today(),
            # `run_clock`, not the nullable `clock` parameter
            clock=run_clock,
            config_hash=config_hash(cfg),
            code_sha=mf.resolve_code_sha(),
            dials_moved=sorted(diff),
            realized=realized,
            single_name_security=single_name,
            roster_fallback_theses=result.fallback_theses,
            roster_source_note=result.note(),
        )
        store.write_metrics(out, ledger, name=LEDGER_NAME)
        timings["ledger_s"] = round(time.perf_counter() - t0, 2)

        entries: list[mf.ThesisEntry] = []
        n_not_in_manifest = 0
        for tid, source in result.roster_sources.items():
            thesis = theses.get(tid)
            if thesis is None:  # it joined after this function listed the theses: no name to record
                n_not_in_manifest += 1
                continue
            # ONE list, hashed and recorded -- so the fingerprint and the roster it fingerprints can
            # never describe different baskets.
            member_ids = _member_ids(thesis)
            entries.append(
                mf.ThesisEntry(
                    thesis_id=tid,
                    name=thesis.name,
                    basket_size=len(thesis.basket),
                    roster_hash=mf.roster_hash(member_ids),
                    member_ids=[str(m) if m is not None else None for m in member_ids],
                    roster_source=source.source,
                    fallback_days=source.fallback_days,
                    total_days=source.total_days,
                )
            )
        entries.sort(key=lambda e: e.name)

        blob = mf.canonical_config_blob(cfg)
        manifest = mf.BacktestManifest(
            run_id=run_id,
            pass_id=pass_id,
            created_at=now.isoformat(),
            code_sha=mf.resolve_code_sha(),
            window_start=start,
            window_end=end,
            # Both derive from the mirror's clock, never from an argument (see execute()'s
            # docstring).
            clock=run_clock,
            known_at_mode=known_at_mode,
            pin=pin.isoformat(),
            config_hash=config_hash(cfg),
            config_short=short_hash(config_hash(cfg)) or "",
            config_canonical_json=blob,
            # the SAME bytes, parsed — a reader should be able to see the dials without re-deriving them,
            # and a test pins `json.loads(config_canonical_json) == config` so the pair cannot drift
            config=json.loads(blob),
            overlay_diff=diff,
            overlay_path=overlay_path,
            workers=workers,
            theses=entries,
            # `mirror`, not `out`: under a shared mirror the run directory holds no facts to hash.
            # The mirror's own accounting (excluded tables, blinded detectors, per-table counts)
            # rides along.
            mirror=mf.MirrorInfo(
                hash=mf.mirror_hash(mirror),
                tables=_table_counts(mirror_manifest.tables if mirror_manifest else {}),
                excluded_tables=list(mirror_manifest.excluded_tables) if mirror_manifest else [],
                blind_detectors=list(mirror_manifest.blind_detectors) if mirror_manifest else [],
                split_table=(
                    mf.SplitTableInfo(rows=mirror_manifest.split_rows or 0)
                    if mirror_manifest and mirror_manifest.split_table
                    else None
                ),
            ),
            null_draws=null_draws,
            null_seed=seed,
            hypothesis=hypothesis,
            decision_rule=decision_rule,
            regime=regime,
            timings=timings,
            n_episodes=len(episodes),
            n_theses=len(entries),
        )
        mf.write_manifest(out, manifest)
        unread: list[str] = []
        store.register_run(
            store.RunSummary(
                run_id=run_id,
                pass_id=pass_id,
                created_at=manifest.created_at,
                hypothesis=hypothesis,
                decision_rule=decision_rule,
                config_short=manifest.config_short,
                config_hash=manifest.config_hash,
                clock=manifest.clock,
                known_at_mode=manifest.known_at_mode,
                window_start=str(start),
                window_end=str(end),
                n_theses=manifest.n_theses,
                n_episodes=manifest.n_episodes,
                dials_moved=sorted(manifest.overlay_diff),
                # the value each moved dial took (the "run" side of `overlay_diff`)
                dial_values={k: v["run"] for k, v in manifest.overlay_diff.items()},
            ),
            root,
            unread,
        )
        if unread:
            print(
                "WARNING: the run list (index.json) could not be read, so it was REPLACED by a list "
                "holding only this run. The earlier runs' folders are untouched, but /backtest no longer "
                "lists them and their trials are no longer counted. Put back a copy of index.json.",
                file=sys.stderr,
            )
        if n_not_in_manifest:
            print(
                f"WARNING: {n_not_in_manifest} replayed thesis/theses joined while the run was starting "
                f"and are missing from its manifest, its ledger and its thesis count",
                file=sys.stderr,
            )
        # The roster caveat is printed; silence means every thesis replayed on a point-in-time
        # roster.
        note = result.note()
        if note:
            print(f"ROSTER: {note}")
        return RunOutcome(run_id=run_id, path=out, manifest=manifest)
    finally:
        con.close()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="backtest.run",
        description=(
            "One immutable, addressable backtest run: replay the call algorithm over a window and "
            "leave a manifest, the episodes, their outcomes and the metrics under "
            "data/backtest/runs/<run_id>/."
        ),
    )
    p.add_argument("--start", required=True, help="window start, YYYY-MM-DD")
    p.add_argument(
        "--workspace",
        type=UUID,
        default=FOUNDING_WORKSPACE_ID,
        help="the workspace (tenant id) whose cards the run replays (default: the founding workspace)",
    )
    p.add_argument("--end", required=True, help="window end, YYYY-MM-DD")
    p.add_argument(
        "--pin",
        default=None,
        help="the known_at determinism pin, ISO timestamp (default: now, UTC)",
    )
    p.add_argument(
        "--clock",
        choices=("record", "public"),
        # None, not "record": the default lives in `execute`, so --mirror-dir can inherit and a
        # typed --clock that disagrees with the mirror is refused.
        default=None,
        help=(
            "which clock the facts enter on -- a property of the MIRROR this run exports. 'record' = "
            "recorded_at, what this system held (the Scoreboard's axis). 'public' = when anyone could "
            "have known (the disclosure instant); it also derives known_at_mode=lockstep, capping the "
            "facts at the end of each session rather than at the run-wide pin, and it EXCLUDES any fact "
            "table with no declared public clock (the manifest names them and the detectors they blind). "
            "Default: record -- or, with --mirror-dir, the mirror's own clock, which a disagreeing "
            "--clock is refused against rather than silently overriding."
        ),
    )
    p.add_argument(
        "--config",
        default=None,
        help=(
            "a JSON overlay of {dial: value} applied to DEFAULT_CONFIG. Requires --hypothesis and "
            "--decision-rule: a run that moves a dial is an experiment, and an experiment is "
            "pre-registered or it is not evidence."
        ),
    )
    p.add_argument("--hypothesis", default=None, help="what this run is testing (pre-registration)")
    p.add_argument(
        "--decision-rule",
        default=None,
        help="what result would change your mind, written BEFORE the run",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=1,
        help=(
            f"replay N theses in parallel over the one frozen mirror (default 1 = the serial harness; "
            f"this machine would default to {default_workers()}). Byte-identical to 1 by test; the wall "
            f"clock is bounded by the LARGEST thesis, not by N."
        ),
    )
    p.add_argument(
        "--null-draws",
        type=int,
        default=DEFAULT_DRAWS,
        help=(
            "K draws per episode for each null model (timing and name-selection). Fewer than K "
            "candidates means the whole population is used -- reporting three peers of a four-name "
            "basket is honest where resampling to K would manufacture confidence."
        ),
    )
    p.add_argument(
        "--null-seed",
        default=None,
        help="the nulls' RNG seed (default: the run_id, so a run reproduces its own draws)",
    )
    p.add_argument("--regime", default=None, help="a label for the market regime the window covers")
    p.add_argument(
        "--mirror-dir",
        default=None,
        help=(
            "replay over an EXISTING frozen mirror instead of exporting one. This is what lets N window "
            "jobs of one pass share a single tape -- a delta between two runs is attributable to the "
            "dial only if they swept the same bytes, and a second export is a second snapshot of a "
            "moving database. The run INHERITS the mirror's clock; passing a --clock that disagrees with "
            "it is refused before any work is done."
        ),
    )
    p.add_argument(
        "--pass-id",
        default=None,
        help=(
            "the curve this run is a point of -- one id shared by every run of one sweep, recorded on the "
            "manifest and in the registry so the grouping survives without sweep.json (which is "
            "latest-only). Set by the sweep runner; rarely passed by hand."
        ),
    )
    p.add_argument(
        "--out-root", default=None, help="the store root (default: <repo>/data/backtest)"
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.config and not (args.hypothesis and args.decision_rule):
        print(
            "ERROR: --config requires --hypothesis and --decision-rule. A dial moved without a "
            "pre-registered hypothesis and decision rule is not a measurement.",
            file=sys.stderr,
        )
        return 2
    try:
        cfg = load_overlay(args.config) if args.config else DEFAULT_CONFIG
    except OverlayError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)  # quiet: printed to the operator, with exit code 2
        return 2

    pin = datetime.fromisoformat(args.pin) if args.pin else datetime.now(timezone.utc)
    if pin.tzinfo is None:  # the recorded_at axis is tz-aware; assume UTC for a bare timestamp
        pin = pin.replace(tzinfo=timezone.utc)

    conn = connect()
    try:
        outcome = execute(
            conn,
            start=date.fromisoformat(args.start),
            end=date.fromisoformat(args.end),
            pin=pin,
            cfg=cfg,
            overlay_path=args.config,
            # passed unconditionally, so `execute` can refuse one that disagrees with the mirror
            clock=args.clock,
            mirror_dir=args.mirror_dir,
            pass_id=args.pass_id,
            workers=args.workers,
            null_draws=args.null_draws,
            null_seed=args.null_seed,
            hypothesis=args.hypothesis,
            decision_rule=args.decision_rule,
            regime=args.regime,
            root=args.out_root,
            tenant_id=args.workspace,
        )
    finally:
        conn.close()

    m = outcome.manifest
    moved = ", ".join(sorted(m.overlay_diff)) or "none (production dials)"
    print(
        f"run {m.run_id}\n"
        f"  {outcome.path}\n"
        f"  window {m.window_start} -> {m.window_end} | clock {m.clock} | known_at {m.known_at_mode}\n"
        f"  policy {m.config_short} | dials moved: {moved}\n"
        f"  theses {m.n_theses} | episodes {m.n_episodes} | timings {m.timings}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
