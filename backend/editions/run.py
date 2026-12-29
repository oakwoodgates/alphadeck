"""``python -m editions.run`` — the editions CLI.

``trial`` writes a run directory only, never Postgres. ``publish`` stores Edition 1 from such a
run. ``nightly`` pages the current edition (``editions.nightly``). ``cut`` runs the automatic cut
by hand (``editions.cut``). ``reset`` retires one workspace's editions (``editions.reset``);
``purge`` deletes its retired ones (``editions.purge``). Every write command is a dry run unless
``--apply``; publish and every cut store an edition through
``store_edition`` in one transaction. The ``calls`` log is only read.
"""

from __future__ import annotations

import argparse
import json
import shutil
import time
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from db.session import DEFAULT_TENANT_ID, connect
from domain.call import CallCard
from domain.config import DEFAULT_CONFIG
from domain.rule_log import rule_ids
from domain.scopes import FOUNDING_WORKSPACE_ID
from domain.settings import get_settings
from editions.engine import Prepared, latest_recorded_night, prepare, run_jobs, thesis_body
from editions.entry import Entry
from editions.fingerprint import engine_fingerprint
from editions.preview import compare_to_record, render
from editions.selfcheck import live_edge
from notify.logsafe import install_redaction, quiet_http_loggers
from repositories import editions_repo
from repositories.editions_repo import Edition


def run_trial(
    conn: psycopg.Connection,
    out: Path,
    *,
    end: date | None = None,
    known_by: datetime | None = None,
    workers: int = 1,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    frozen: dict[UUID, dict[UUID, Entry]] | None = None,
    keep_mirror: bool = True,
) -> dict[str, Any]:
    """The whole re-run into ``out``. Returns the ``run.json`` content. ``frozen`` = join dates that
    win over the rule's; ``keep_mirror=False`` removes the mirror once the run is done.
    """
    out.mkdir(parents=True, exist_ok=False)
    t0 = time.perf_counter()
    prep = prepare(
        conn, out / "mirror", end=end, known_by=known_by, tenant_id=tenant_id, frozen=frozen
    )
    return finish_run(
        conn,
        out,
        prep,
        workers=workers,
        tenant_id=tenant_id,
        keep_mirror=keep_mirror,
        timings={"prepare_s": round(time.perf_counter() - t0, 1)},
    )


def finish_run(
    conn: psycopg.Connection,
    out: Path,
    prep: Prepared,
    *,
    workers: int,
    tenant_id: UUID,
    keep_mirror: bool = True,
    timings: dict[str, float] | None = None,
) -> dict[str, Any]:
    """The rest of ``run_trial`` once ``prepare`` has read the cut into ``out/mirror``: the engine run, the
    cards / entries / bodies files, the live edge, the preview and ``run.json``. Split out so the automatic
    cut (``editions.cut``) can look at the prepared jobs (the onboarding hold) before it spends the run.
    """
    timings = dict(timings or {})
    cut = prep.cut
    t0 = time.perf_counter()
    cards = run_jobs(cut.path, prep.jobs, cfg=DEFAULT_CONFIG, workers=workers)
    timings["rerun_s"] = round(time.perf_counter() - t0, 1)

    (out / "cards").mkdir()
    for tid, cs in cards.items():
        (out / "cards" / f"{tid}.json").write_text(
            json.dumps([c.model_dump(mode="json") for c in cs]), encoding="utf-8"
        )
    (out / "entries.json").write_text(
        json.dumps([e.as_json() for es in prep.entries.values() for e in es.values()], indent=1),
        encoding="utf-8",
    )
    # the thesis bodies the run read, frozen with the edition so a later rules trial holds them
    # fixed
    (out / "bodies.json").write_text(
        json.dumps({str(j.thesis_id): thesis_body(j.base) for j in prep.jobs}, indent=1),
        encoding="utf-8",
    )

    edge = live_edge(
        conn,
        cards,
        known_by=cut.known_by,
        night=prep.end,
        cfg=DEFAULT_CONFIG,
        code_sha=get_settings().image_sha,
        tenant_id=tenant_id,
    )
    conn.commit()
    (out / "selfcheck.json").write_text(
        json.dumps([r.as_json() for r in edge], indent=1), encoding="utf-8"
    )

    t0 = time.perf_counter()
    preview = compare_to_record(conn, cards, end=prep.end)
    timings["preview_s"] = round(time.perf_counter() - t0, 1)
    (out / "preview.json").write_text(json.dumps(preview, indent=1), encoding="utf-8")
    (out / "preview.txt").write_text(render(preview) + "\n", encoding="utf-8")

    meta = {
        "kind": "trial",
        "tenant_id": str(tenant_id),
        "end": prep.end.isoformat(),
        "known_by": cut.known_by.isoformat(),
        "snapshot_at": cut.snapshot_at.isoformat(),
        "clock": cut.manifest.get("clock"),
        "engine": engine_fingerprint(DEFAULT_CONFIG),
        "workers": workers,
        "timings": timings,
        "n_theses": sum(1 for cs in cards.values() if cs),
        "n_pages": sum(len(cs) for cs in cards.values()),
        "n_entries": sum(len(es) for es in prep.entries.values()),
        "n_entries_estimated": sum(
            1 for es in prep.entries.values() for e in es.values() if e.estimated
        ),
        "live_edge": {
            o: sum(1 for r in edge if r.outcome == o) for o in ("match", "mismatch", "no_page")
        },
        "mirror": {
            k: cut.manifest.get(k)
            for k in ("excluded_tables", "blind_detectors", "identity_table", "split_table")
        },
        "insider_rows_dropped_no_acceptance": (
            cut.manifest["tables"].get("fact_insider_txn", {}).get("rows_dropped_null_clock")
        ),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if not keep_mirror:
        shutil.rmtree(out / "mirror", ignore_errors=True)
        meta["mirror_removed"] = True
    (out / "run.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return meta


def load_run(path: Path) -> tuple[dict[str, Any], dict[UUID, list[CallCard]], list[Entry]]:
    """Read a trial run directory back: ``(run.json, cards by thesis, entries)``."""
    meta = json.loads((path / "run.json").read_text(encoding="utf-8"))
    cards = {
        UUID(p.stem): [
            CallCard.model_validate(c) for c in json.loads(p.read_text(encoding="utf-8"))
        ]
        for p in sorted((path / "cards").glob("*.json"))
    }
    entries = [
        Entry.from_json(x) for x in json.loads((path / "entries.json").read_text(encoding="utf-8"))
    ]
    return meta, cards, entries


def load_bodies(path: Path) -> dict[str, Any]:
    """The thesis bodies a run read (``bodies.json``; ``{}`` when the file is absent)."""
    p = path / "bodies.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _default_out(kind: str) -> Path:
    return Path("data/editions/runs") / f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{kind}"


# --- publish --------------------------------------------------------------------------------------

INITIAL_NUMBER = 1
INITIAL_LABEL = "first re-run"
INITIAL_CAUSES = ("initial",)


class PublishRefused(Exception):
    """The publish cannot go ahead (the edition already exists for the tenant, or the workspace has nothing to
    re-run yet); nothing ran and nothing was written. The CLI prints the sentence and exits 2."""


# the two refusals of a workspace's first publish (the rule: docs/EDITIONS.md)
NO_LIVE_CARDS = "REFUSED: this workspace has no live cards; there is nothing to re-run. Nothing was run or written."
NO_RECORDED_NIGHT = (
    "REFUSED: this workspace has no nightly call on record yet; publish Edition 1 after its first nightly "
    "run. Nothing was run or written."
)


def _nothing_to_run(
    conn: psycopg.Connection, tenant_id: UUID, known_by: datetime | None, end: date | None
) -> str | None:
    """Why a publish has nothing to re-run, or ``None``: no non-archived card in the workspace, or
    (when ``end`` is not given) no recorded night on the workspace's own record by the cut. Checked
    before the engine runs, so an empty workspace gets a sentence, never a traceback.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM thesis WHERE tenant_id = %s AND archived_at IS NULL) AS live",
            (tenant_id,),
        )
        live = cur.fetchone()["live"]
    if not live:
        return NO_LIVE_CARDS
    if end is None:
        from db.clock import db_now

        cut = known_by or db_now(conn)
        if latest_recorded_night(conn, known_by=cut, tenant_id=tenant_id) is None:
            return NO_RECORDED_NIGHT
    return None


def _refusal(conn: psycopg.Connection, tenant_id: UUID, known_by: datetime | None) -> str | None:
    prior = editions_repo.get_by_number(conn, tenant_id=tenant_id, number=INITIAL_NUMBER)
    if prior is None and known_by is not None:
        prior = editions_repo.get_by_cut(conn, tenant_id=tenant_id, data_known_by=known_by)
    if prior is None:
        return None
    return (
        f"REFUSED: Edition {prior.number} ({prior.label}) is already published, cut "
        f"{prior.data_known_by.isoformat()}, {prior.n_pages} pages. Editions are immutable; a later "
        "edition is cut by a rule change or a data repair (S7). Nothing was run or written."
    )


def publish_plan(
    conn: psycopg.Connection,
    meta: dict[str, Any],
    cards: dict[UUID, list[CallCard]],
    entries: list[Entry],
    *,
    tenant_id: UUID,
    number: int = INITIAL_NUMBER,
    label: str = INITIAL_LABEL,
    causes: Sequence[str] = INITIAL_CAUSES,
) -> dict[str, Any]:
    """What ``--apply`` would store, from a finished run: the pages (every thesis-night), the join dates of
    THIS tenant's theses (the trial's entries list carries every tenant's), and the counts. Edition 1 and a
    later edition the automatic cut publishes (``editions.cut``) plan the same way."""
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM thesis WHERE tenant_id = %s", (tenant_id,))
        own = {r["id"] for r in cur.fetchall()}
    conn.commit()
    pages = [c for tid in sorted(cards, key=str) for c in cards[tid]]
    kept = [e for e in entries if e.thesis_id in own]
    nights = [p.asof for p in pages]
    return {
        "number": number,
        "label": label,
        "causes": list(causes),
        "data_known_by": meta["known_by"],
        "first_night": min(nights).isoformat() if nights else None,
        "last_night": max(nights).isoformat() if nights else None,
        "engine": meta["engine"],
        "n_pages": len(pages),
        "n_theses": sum(1 for cs in cards.values() if cs),
        "n_entries": len(kept),
        "n_entries_estimated": sum(1 for e in kept if e.estimated),
        "pages": pages,
        "entries": kept,
    }


_RUN_KEYS = (
    "end",
    "known_by",
    "snapshot_at",
    "clock",
    "workers",
    "timings",
    "n_theses",
    "n_pages",
    "n_entries",
    "n_entries_estimated",
    "live_edge",
    "mirror",
    "insider_rows_dropped_no_acceptance",
)
_EVENT_KEYS = (
    "n_pages",
    "n_theses",
    "n_entries",
    "n_entries_estimated",
    "first_night",
    "last_night",
    "live_edge",
)


def store_edition(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID,
    plan: Mapping[str, Any],
    meta: Mapping[str, Any],
    out: Path,
    parent: Edition | None = None,
    bodies: Mapping[str, Any] | None = None,
    reason_extra: Mapping[str, Any] | None = None,
    event_extra: Mapping[str, Any] | None = None,
    cause_rows: Sequence[Mapping[str, Any]] = (),
    close: Edition | None = None,
) -> UUID:
    """The one write of a new edition, in one transaction: the edition row, its join dates and
    ``rerun`` pages, the ``published`` event with the frozen bodies, ``cause_rows``, and when
    ``close`` is given that edition's ``closed`` event and ink. Commits; rolls back and re-raises on
    any fault. A number or cut the tenant already holds raises ``EditionExists``."""
    cut = datetime.fromisoformat(str(meta["known_by"]))
    try:
        edition_id = editions_repo.publish_edition(
            conn,
            tenant_id=tenant_id,
            number=int(plan["number"]),
            label=str(plan["label"]),
            causes=list(plan["causes"]),
            engine=meta["engine"],
            data_known_by=cut,
            pages=plan["pages"],
            entries=[e.as_json() for e in plan["entries"]],
            computed_at=datetime.fromisoformat(str(meta["created_at"])),
            page_kind="rerun",
            parent_id=parent.id if parent is not None else None,
            reason={
                "engine": meta["engine"],
                "run": {k: meta.get(k) for k in _RUN_KEYS},
                "run_dir": str(out),
                "rule_log": rule_ids(),
                **dict(reason_extra or {}),
            },
            event_detail={
                **{k: plan[k] for k in _EVENT_KEYS if k in plan},
                "live_edge": meta.get("live_edge"),
                "bodies": dict(bodies or {}),
                **dict(event_extra or {}),
            },
        )
        if cause_rows:
            editions_repo.append_causes(
                conn, tenant_id=tenant_id, edition_id=edition_id, rows=cause_rows
            )
        if close is not None:
            from editions.nightly import (
                ink_running_at_close,  # the scoreboard read, only on a close
            )

            editions_repo.append_event(
                conn,
                tenant_id=tenant_id,
                edition_id=close.id,
                kind="closed",
                detail={"by_edition": int(plan["number"]), "by_edition_id": str(edition_id)},
            )
            ink_running_at_close(conn, close, tenant_id=tenant_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return edition_id


def run_publish(
    conn: psycopg.Connection,
    out: Path,
    *,
    apply: bool = False,
    end: date | None = None,
    known_by: datetime | None = None,
    workers: int = 1,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> dict[str, Any]:
    """Publish Edition 1. Returns the plan's counts, and with ``apply`` the new edition's id and the
    table counts before and after. Raises ``PublishRefused`` when the tenant already holds it
    (checked before the run and again at write time) or when ``_nothing_to_run`` gives a reason."""
    refused = _refusal(conn, tenant_id, known_by) or _nothing_to_run(conn, tenant_id, known_by, end)
    conn.commit()
    if refused:
        raise PublishRefused(refused)
    prior_ro = conn.read_only
    conn.read_only = True  # the run itself writes no row, dry-run or not
    try:
        meta = run_trial(
            conn, out, end=end, known_by=known_by, workers=workers, tenant_id=tenant_id
        )
        meta, cards, entries = load_run(out)
        plan = publish_plan(conn, meta, cards, entries, tenant_id=tenant_id)
    finally:
        if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            conn.rollback()
        conn.read_only = prior_ro
    summary = {k: v for k, v in plan.items() if k not in ("pages", "entries")}
    summary["run_dir"] = str(out)
    summary["live_edge"] = meta["live_edge"]
    summary["applied"] = False
    if not apply:
        return summary

    cut = datetime.fromisoformat(meta["known_by"])
    try:
        refused = _refusal(conn, tenant_id, cut)
        if refused:
            raise PublishRefused(refused)
        before = editions_repo.table_counts(conn)
        edition_id = store_edition(
            conn, tenant_id=tenant_id, plan=plan, meta=meta, out=out, bodies=load_bodies(out)
        )
    except editions_repo.EditionExists as exc:
        conn.rollback()
        raise PublishRefused(f"REFUSED: {exc}") from exc
    except PublishRefused:
        conn.rollback()
        raise
    after = editions_repo.table_counts(conn)
    conn.commit()
    summary.update(
        applied=True, edition_id=str(edition_id), counts_before=before, counts_after=after
    )
    return summary


def _print_publish(s: dict[str, Any]) -> None:
    eng = s["engine"]
    print(
        f"Edition {s['number']} · {s['label']} · causes {s['causes']} · cut {s['data_known_by']}\n"
        f"  nights {s['first_night']} .. {s['last_night']} · {s['n_pages']} pages over "
        f"{s['n_theses']} theses · {s['n_entries']} join dates ({s['n_entries_estimated']} estimated)\n"
        f"  engine {eng['fingerprint'][:12]} · policy {eng['config_hash'][:12]} · code "
        f"{eng.get('code_sha') or 'unknown'} · live edge {s['live_edge']}\n"
        f"  run dir {s['run_dir']}"
    )
    if not s["applied"]:
        print("DRY RUN — nothing written to the database (re-run with --apply to publish)")
        return
    print(f"PUBLISHED edition {s['edition_id']}")
    for k in ("edition", "edition_event", "edition_entry", "edition_call", "calls"):
        print(f"  {k:14} {s['counts_before'][k]:>7} -> {s['counts_after'][k]:>7}")


def _ids(workspaces: list[UUID]) -> str:
    return ", ".join(str(w) for w in workspaces)


def _refused_line(
    job: str,
    exc: Exception,
    *,
    exit_code: int,
    workspace: UUID,
    wrote: list[UUID],
    idle: list[UUID],
    failed: list[UUID] | None = None,
) -> str:
    """The sentence a per-workspace job prints when ``workspace`` is refused: what was written for it
    and for each workspace the job reached before it. Workspaces are named by id only."""
    if getattr(exc, "check_recorded", False):
        said = f"No page was written for workspace {workspace}; its trial's no-change check was recorded"
    elif not (wrote or idle or failed):
        return f"{job}: REFUSED — {exc}. Nothing was written (exit {exit_code})"
    else:
        said = f"Nothing was written for workspace {workspace}"
    parts = [said]
    if wrote:
        parts.append(f"Already done and written: {_ids(wrote)}")
    if idle:
        parts.append(f"Already done, nothing to write: {_ids(idle)}")
    if failed:
        parts.append(f"Failed before it (reported above): {_ids(failed)}")
    return f"{job}: REFUSED — {exc}. {'. '.join(parts)} (exit {exit_code})"


def _main_nightly(args: argparse.Namespace) -> None:
    """The ``nightly`` subcommand: exit 0 = ran (or the gate said not tonight), 75 = refused (a lock), any
    other = it failed (a ``crashed`` artifact says so on the Admin page). Imported here, not at the top, so
    ``trial`` / ``publish`` load nothing they do not use."""
    from editions import nightly

    started = datetime.now(timezone.utc)
    batch_id = started.isoformat()
    conn = connect()
    if not args.apply:
        conn.read_only = True
    results = []
    failed: list[UUID] = []
    first_error: Exception | None = None
    try:
        # the editions store is per WORKSPACE: every kind='workspace' tenant gets its own pass, never a default
        for workspace in _workspaces(conn, args.workspace):
            try:
                results.append(
                    nightly.run_nightly(
                        conn,
                        apply=args.apply,
                        end=args.end,
                        workers=args.workers,
                        keep_mirror=args.keep_mirror,
                        max_nights=args.max_nights or nightly.MAX_NIGHTS_PER_RUN,
                        trial_workers=args.trial_workers,
                        tenant_id=workspace,
                        batch_id=batch_id,
                    )
                )
            except nightly.NightlyRefused as exc:
                print(
                    _refused_line(
                        "editions nightly",
                        exc,
                        exit_code=nightly.EXIT_ALREADY_RUNNING,
                        workspace=workspace,
                        wrote=[r.tenant_id for r in results if r.wrote],
                        idle=[r.tenant_id for r in results if not r.wrote],
                        failed=failed,
                    )
                )
                raise SystemExit(nightly.EXIT_ALREADY_RUNNING) from None
            except (
                Exception
            ) as exc:  # noqa: BLE001  # quiet: the other workspaces still run; printed below, and the first is raised at the end
                try:
                    if (
                        not getattr(conn, "closed", False)
                        and conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE
                    ):
                        conn.rollback()
                except (
                    Exception
                ):  # noqa: BLE001  # quiet: a broken connection must not mask the failure reported just below
                    pass
                if args.apply:
                    nightly.crashed_artifact(
                        started_at=datetime.now(timezone.utc),
                        error=exc,
                        tenant_id=workspace,
                        batch_id=batch_id,
                    )
                print(
                    f"editions nightly: FAILED for workspace {workspace} — {type(exc).__name__}: {exc}"
                )
                failed.append(workspace)
                if first_error is None:
                    first_error = exc
    except Exception as exc:
        if args.apply:
            nightly.crashed_artifact(started_at=started, error=exc, batch_id=batch_id)
        raise
    finally:
        conn.close()
    for result in results:
        nightly.print_result(result)
    if first_error is not None:
        raise first_error


def _main_cut(args: argparse.Namespace) -> None:
    """The ``cut`` subcommand: ``editions.cut.run_cut`` by hand, once per workspace. Dry run by
    default (read-only connection). Takes the editions lock and exits 75 while it or the
    call-of-record lock is held. Exit 0 = ran (or nothing to try)."""
    from editions import cut
    from pipeline.run_lock import (
        EXIT_ALREADY_RUNNING,
        EditionsJobRunning,
        acquire_editions_lock,
        held_words,
    )

    try:
        lock = acquire_editions_lock(holder="editions cut")
    except EditionsJobRunning as exc:
        print(f"editions cut: REFUSED — {exc}. Nothing was written (exit {EXIT_ALREADY_RUNNING})")
        raise SystemExit(EXIT_ALREADY_RUNNING) from None
    work = Path("data/editions/cut") / f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    conn = connect()
    try:
        holder = lock.call_of_record_holder()
        if holder:
            print(
                "editions cut: REFUSED — "
                f"{held_words(holder, 'a daily pass, backfill or repair holds the call-of-record lock')}. "
                f"Nothing was written (exit {EXIT_ALREADY_RUNNING})"
            )
            raise SystemExit(EXIT_ALREADY_RUNNING)
        if not args.apply:
            conn.read_only = True
        from db.clock import db_now

        known_by = db_now(conn)
        conn.commit()
        results: list[tuple[UUID, Any]] = []
        try:
            # one cut decision per WORKSPACE (each has its own editions), never a default tenant
            for workspace in _workspaces(conn, args.workspace):
                results.append(
                    (
                        workspace,
                        cut.run_cut(
                            conn,
                            apply=args.apply,
                            known_by=known_by,
                            end=args.end,
                            tenant_id=workspace,
                            work_dir=work / str(workspace),
                            workers=args.workers,
                            keep_mirror=args.keep_mirror,
                            lock_probe=lock.call_of_record_holder,
                        ),
                    )
                )
        except cut.CutRefused as exc:
            print(
                _refused_line(
                    "editions cut",
                    exc,
                    exit_code=EXIT_ALREADY_RUNNING,
                    workspace=workspace,
                    wrote=[w for w, r in results if r.wrote],
                    idle=[w for w, r in results if not r.wrote],
                )
            )
            raise SystemExit(EXIT_ALREADY_RUNNING) from None
    finally:
        conn.close()
        lock.release()
        shutil.rmtree(work, ignore_errors=True)
    for workspace, result in results:
        cut.print_cut(result)
        if args.apply and result.status in ("cut", "no_change"):
            from pipeline import edition_run_log

            edition_run_log.write_edition_run(
                {
                    "kind": "editions_cut",
                    "mode": "apply",
                    "started_at": known_by.isoformat(),
                    "tenant_id": str(workspace),
                    "cut": result.as_json(),
                }
            )


def _main_reset(args: argparse.Namespace) -> None:
    """The ``reset`` subcommand: ``editions.reset.run_reset`` for the one named workspace. Dry run by default
    (read-only connection). Takes the editions lock so no nightly or cut runs beside it; exits 75 while it is
    held, 2 when no such tenant exists."""
    from editions import reset
    from pipeline.run_lock import EXIT_ALREADY_RUNNING, EditionsJobRunning, acquire_editions_lock

    try:
        lock = acquire_editions_lock(holder="editions reset")
    except EditionsJobRunning as exc:
        print(f"editions reset: REFUSED — {exc}. Nothing was written (exit {EXIT_ALREADY_RUNNING})")
        raise SystemExit(EXIT_ALREADY_RUNNING) from None
    conn = connect()
    try:
        if not args.apply:
            conn.read_only = True
        summary = reset.run_reset(conn, tenant_id=args.workspace, apply=args.apply)
    except reset.ResetRefused as exc:
        print(f"editions reset: REFUSED — {exc}")
        raise SystemExit(2) from None
    finally:
        conn.close()
        lock.release()
    reset.print_reset(summary)


def _main_purge(args: argparse.Namespace) -> None:
    """The ``purge`` subcommand: ``editions.purge.run_purge`` for the one named workspace. Dry run by
    default (read-only connection); ``--apply`` also needs ``--confirm-workspace`` naming it again.
    Takes the editions lock; exits 75 while it is held, 2 on a refusal."""
    from editions import purge
    from pipeline.run_lock import EXIT_ALREADY_RUNNING, EditionsJobRunning, acquire_editions_lock

    if args.apply and args.confirm_workspace != args.workspace:
        print(
            "editions purge: REFUSED — --apply needs --confirm-workspace naming the same workspace. "
            "Nothing was written"
        )
        raise SystemExit(2)
    try:
        lock = acquire_editions_lock(holder="editions purge")
    except EditionsJobRunning as exc:
        print(f"editions purge: REFUSED — {exc}. Nothing was written (exit {EXIT_ALREADY_RUNNING})")
        raise SystemExit(EXIT_ALREADY_RUNNING) from None
    conn = connect()
    try:
        if not args.apply:
            conn.read_only = True
        summary = purge.run_purge(
            conn, tenant_id=args.workspace, apply=args.apply, confirm=args.confirm_workspace
        )
    except purge.PurgeRefused as exc:
        print(f"editions purge: REFUSED — {exc}")
        raise SystemExit(2) from None
    finally:
        conn.close()
        lock.release()
    purge.print_purge(summary)


def _workspaces(conn, named: UUID | None) -> list[UUID]:
    """The workspaces a per-workspace job runs for: ``--workspace`` when named, else every ``kind='workspace'``
    tenant (``repositories.tenant_repo.workspaces``). Never the data tenant, never a hard-coded default.
    """
    from repositories import tenant_repo

    return [named] if named is not None else tenant_repo.workspaces(conn)


def main(argv: list[str] | None = None) -> None:
    # notifications go out from this process; no log line may carry a webhook URL
    quiet_http_loggers()
    install_redaction()
    ap = argparse.ArgumentParser(prog="python -m editions.run", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    tr = sub.add_parser("trial", help="re-run everything into a run directory (writes no DB rows)")
    tr.add_argument("--out", type=Path, default=None)
    tr.add_argument(
        "--end",
        type=date.fromisoformat,
        default=None,
        help="last night (default: the latest recorded night)",
    )
    tr.add_argument(
        "--known-by",
        type=datetime.fromisoformat,
        default=None,
        help="the cut (default: now) — an aware ISO instant at or before now",
    )
    tr.add_argument("--workers", type=int, default=1)
    pb = sub.add_parser(
        "publish", help="publish Edition 1 (dry-run unless --apply; refuses a second publish)"
    )
    pb.add_argument("--apply", action="store_true", help="write the edition (default: dry-run)")
    pb.add_argument("--out", type=Path, default=None)
    pb.add_argument(
        "--end",
        type=date.fromisoformat,
        default=None,
        help="last night (default: the latest recorded night)",
    )
    pb.add_argument(
        "--known-by",
        type=datetime.fromisoformat,
        default=None,
        help="the cut (default: now) — an aware ISO instant at or before now",
    )
    pb.add_argument("--workers", type=int, default=1)
    nt = sub.add_parser(
        "nightly",
        help="append tonight's pages to the current edition (dry-run unless --apply)",
    )
    nt.add_argument("--apply", action="store_true", help="write the pages + ink (default: dry-run)")
    nt.add_argument(
        "--end",
        type=date.fromisoformat,
        default=None,
        help="page through this night, bypassing the finished-nightly-pass gate (a manual run)",
    )
    nt.add_argument("--workers", type=int, default=1)
    nt.add_argument(
        "--max-nights",
        type=int,
        default=None,
        help="sessions to page per thesis in one run, oldest first (default 30)",
    )
    nt.add_argument(
        "--keep-mirror", action="store_true", help="keep the run's mirror (default: removed)"
    )
    nt.add_argument(
        "--trial-workers",
        type=int,
        default=None,
        help="workers for the automatic cut's trial, when one runs (default 4)",
    )
    ct = sub.add_parser(
        "cut",
        help="check for a rule change or a data repair and try a new edition (dry-run unless --apply)",
    )
    ct.add_argument(
        "--apply", action="store_true", help="record the trial / cut the edition (default: dry-run)"
    )
    ct.add_argument(
        "--end",
        type=date.fromisoformat,
        default=None,
        help="the new edition's last night (default: the latest recorded night)",
    )
    ct.add_argument("--workers", type=int, default=4)
    ct.add_argument(
        "--keep-mirror",
        action="store_true",
        help="keep a new edition's mirror in its run directory (default: removed)",
    )
    rs = sub.add_parser(
        "reset",
        help="retire every edition of ONE workspace, back to Edition 0, deleting nothing "
        "(dry-run unless --apply)",
    )
    rs.add_argument("--apply", action="store_true", help="write the reset (default: dry-run)")
    rs.add_argument(
        "--workspace",
        type=UUID,
        required=True,
        help="the workspace (tenant id) to reset; required, never every workspace",
    )
    pg = sub.add_parser(
        "purge",
        help="DELETE the retired editions of ONE workspace (dry-run unless --apply "
        "--confirm-workspace; the operator's, after a backup)",
    )
    pg.add_argument("--apply", action="store_true", help="delete them (default: dry-run)")
    pg.add_argument(
        "--workspace",
        type=UUID,
        required=True,
        help="the workspace (tenant id) to purge; required, never every workspace",
    )
    pg.add_argument(
        "--confirm-workspace",
        type=UUID,
        default=None,
        help="the same workspace id again; --apply refuses without it",
    )
    for one in (tr, pb, nt, ct):
        one.add_argument(
            "--workspace",
            type=UUID,
            default=None,
            help="the workspace (tenant id) to run for; nightly / cut default to EVERY workspace, trial / "
            "publish to the founding workspace",
        )
    args = ap.parse_args(argv)
    if args.cmd in ("trial", "publish") and args.workspace is None:
        args.workspace = (
            FOUNDING_WORKSPACE_ID  # a re-run is ONE workspace's; the founding operator's by default
        )

    if args.cmd == "nightly":
        _main_nightly(args)
        return

    if args.cmd == "cut":
        _main_cut(args)
        return

    if args.cmd == "reset":
        _main_reset(args)
        return

    if args.cmd == "purge":
        _main_purge(args)
        return

    if args.cmd == "publish":
        conn = connect()
        try:
            summary = run_publish(
                conn,
                args.out or _default_out("publish"),
                apply=args.apply,
                end=args.end,
                known_by=args.known_by,
                workers=args.workers,
                tenant_id=args.workspace,
            )
        except PublishRefused as exc:
            print(exc)
            raise SystemExit(2) from exc
        finally:
            conn.close()
        _print_publish(summary)
        return

    if args.cmd == "trial":
        conn = connect()
        conn.read_only = True
        try:
            out = args.out or _default_out("trial")
            meta = run_trial(
                conn,
                out,
                end=args.end,
                known_by=args.known_by,
                workers=args.workers,
                tenant_id=args.workspace,
            )
            print((out / "preview.txt").read_text(encoding="utf-8"))
            print(
                f"\nrun dir {out} | cut {meta['known_by']} | {meta['n_theses']} theses, "
                f"{meta['n_pages']} nightly pages | live edge {meta['live_edge']} | "
                f"timings {meta['timings']}"
            )
        finally:
            conn.close()


if __name__ == "__main__":
    main()
