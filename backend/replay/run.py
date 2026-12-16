from __future__ import annotations

import argparse
import os
from collections.abc import Mapping
from datetime import date, datetime, timezone
from enum import Enum
from pathlib import Path
from types import UnionType
from typing import Any, Union, get_args, get_origin
from uuid import UUID

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel

from db.session import DEFAULT_TENANT_ID, connect
from domain.config import DEFAULT_CONFIG, CallConfig
from domain.scopes import DATA_TENANT_ID, FOUNDING_WORKSPACE_ID
from replay.episodes import episodes_for
from replay.export import export_snapshot
from replay.harness import replay_all
from replay.metrics import ReplayMetrics, compute_metrics
from replay.pit import connect_mirror
from replay.schema import Episode, Outcome
from replay.scoring import RealizedPrices, score_episodes
from repositories import thesis_repo

# --- the lab's detector master switches (one row per switch: everything about it in ONE place) ------
# (config field, CLI flag stem, force-ON env var, --flag help). The `--<stem>` / `--no-<stem>` argparse
# pair and the precedence in `lab_config` are BOTH derived from this table, so a flag name and the
# config field it drives can never drift apart.
_LAB_SWITCHES: tuple[tuple[str, str, str, str], ...] = (
    (
        "breakdown_dearm_enabled",
        "breakdown-dearm",
        "ALPHADECK_BREAKDOWN_DEARM",
        "force the §2.5/§3.3 structural DE-ARM ON (live default: ON since 2026-08-15).",
    ),
    (
        "insider_sell_enabled",
        "insider-sell",
        "ALPHADECK_INSIDER_SELL",
        "force the Band 03 S1 insider-sell cluster RISK detector ON "
        "(live default: ON since 2026-08-19).",
    ),
    (
        "corporate_catalyst_enabled",
        "corporate-catalyst",
        "ALPHADECK_CORPORATE_CATALYST",
        "force the Band 03 S3 8-K item-code CATALYST trigger ON (live default: OFF — still PARKED, "
        "5.02-only since the 1.01 demotion, so a bare run correctly gets it off).",
    ),
    (
        "corporate_risk_enabled",
        "corporate-risk",
        "ALPHADECK_CORPORATE_RISK",
        "force the Band 03 S3 8-K item-code corporate RISK detector ON (live default: ON since "
        "2026-08-17). Two flags (not one) so the lab can measure the trigger and risk sides "
        "independently.",
    ),
    (
        "share_creep_enabled",
        "share-creep",
        "ALPHADECK_SHARE_CREEP",
        "force the Band 03 S4 share-count-creep (ATM detection) RISK detector ON "
        "(live default: ON since 2026-08-19).",
    ),
    (
        "activist_stake_enabled",
        "activist-stake",
        "ALPHADECK_ACTIVIST_STAKE",
        "force the Band 03 S5 SC 13D activist-stake CONVICTION trigger ON "
        "(live default: ON since 2026-08-20).",
    ),
)


def _env_on(name: str, env: Mapping[str, str]) -> bool:
    return env.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def add_switch_args(p: argparse.ArgumentParser) -> None:
    """Declare the `--<stem>` / `--no-<stem>` pair for every lab switch, from the table above."""
    for _field, stem, env_var, help_on in _LAB_SWITCHES:
        p.add_argument(
            f"--{stem}",
            action="store_true",
            help=(
                f"{help_on} Bare runs INHERIT the production default (see --no-{stem} to force it "
                f"off for an off-leg measure). Also forced on by {env_var}=1."
            ),
        )
        p.add_argument(
            f"--no-{stem}",
            action="store_true",
            help=(
                f"force this switch OFF regardless of the live default — the off-leg of an "
                f"off-vs-on measure. Beats --{stem} and {env_var}."
            ),
        )


def lab_config(
    args: argparse.Namespace,
    *,
    base: CallConfig = DEFAULT_CONFIG,
    env: Mapping[str, str] | None = None,
) -> CallConfig:
    """Build the lab's ``CallConfig`` from the parsed switch flags, inheriting ``base`` by default.

    Per switch: ``--no-<stem>`` gives ``False``; else ``--<stem>`` or its env var gives ``True``;
    else the value in ``base``. The off switch is command-line only, so no env var can silently
    disable a live detector.
    """
    environ = os.environ if env is None else env
    update: dict[str, bool] = {}
    for field, stem, env_var, _help in _LAB_SWITCHES:
        dest = stem.replace("-", "_")
        if getattr(args, f"no_{dest}", False):
            update[field] = False
        else:
            update[field] = bool(
                getattr(args, dest, False) or _env_on(env_var, environ) or getattr(base, field)
            )
    return base.model_copy(update=update)


def _single_name_security(conn: psycopg.Connection, tenant_id: UUID) -> dict[UUID, UUID]:
    """thesis_id -> its sole member's security_id, for single-name theses (the unit the withheld-arm
    metric can price). Multi-name themes are omitted."""
    out: dict[UUID, UUID] = {}
    for t in thesis_repo.list_all(conn, workspace=tenant_id):
        sids = [m.security_id for m in t.basket if m.security_id is not None]
        if len(sids) == 1:
            out[t.id] = sids[0]
    return out


# --- The artifact schema --------------------------------------------------------------------------
# Every artifact file is written with a declared schema, even when empty, so a zero-episode run
# never leaves the previous run's file in place, and the empty and populated files share one schema
# (inference would type an all-None column as null). The types are those of
# ``model_dump(mode="json")``, not of the annotation: a ``date`` is ISO text, not ``date32``; UUIDs
# and str-enums are strings.
_ARROW_BY_TYPE: dict[type, pa.DataType] = {
    bool: pa.bool_(),  # declared BEFORE int: bool is an int subclass
    int: pa.int64(),
    float: pa.float64(),
    str: pa.string(),
    UUID: pa.string(),  # mode="json" stringifies
    date: pa.string(),  # mode="json" renders ISO text, NOT a date32
}


def _arrow_type(annotation: Any) -> pa.DataType:
    """The Arrow type for one model field's annotation, as ``model_dump(mode="json")`` renders it.

    Raises on anything unmapped rather than defaulting to string, so a field of a new type cannot
    change the artifact's shape without someone deciding to."""
    args = [a for a in get_args(annotation) if a is not type(None)]
    if get_origin(annotation) in (Union, UnionType):  # `X | None` -> X
        if len(args) != 1:
            raise TypeError(f"_arrow_type: unsupported union {annotation!r}")
        return _arrow_type(args[0])
    if get_origin(annotation) is list:
        return pa.list_(_arrow_type(args[0]))
    if isinstance(annotation, type):
        if issubclass(annotation, Enum):  # Verdict / Grade are str-enums -> their wire value
            return pa.string()
        for py, arrow in _ARROW_BY_TYPE.items():
            if issubclass(annotation, py):
                return arrow
    raise TypeError(
        f"_arrow_type: no Arrow type declared for {annotation!r} — add one deliberately so the "
        "artifact's schema change is a decision, not a side effect"
    )


def arrow_schema(model: type[BaseModel]) -> pa.Schema:
    """The explicit Parquet schema for a replay model, in field-declaration order."""
    return pa.schema([(n, _arrow_type(f.annotation)) for n, f in model.model_fields.items()])


def _write_parquet(path: Path, rows: list[dict], schema: pa.Schema) -> None:
    """ALWAYS write, schema declared. An empty run writes an EMPTY table with the full schema — never
    nothing, which would leave the previous run's file in place beside a fresh metrics.json."""
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), path)


def run(
    conn: psycopg.Connection,
    *,
    start: date,
    end: date,
    pin: datetime,
    out_dir: str | Path,
    cfg: CallConfig = DEFAULT_CONFIG,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> ReplayMetrics:
    """Export the mirror to ``out_dir``, replay every thesis over ``[start, end]`` at
    ``known_at=pin``, score the arm episodes against realized prices and return the metrics. Writes
    ``outcomes.parquet``, ``episodes.parquet`` and ``metrics.json``. Deterministic for a given
    snapshot, pin, window and ``cfg``."""
    out = Path(out_dir)
    # the two scopes (domain.scopes): DATA tables from the data tenant, the rest from the workspace
    export_snapshot(conn, out, data_tenant=DATA_TENANT_ID, workspace=tenant_id)
    con = connect_mirror(out)
    try:
        result = replay_all(
            conn, con, start=start, end=end, known_at=pin, cfg=cfg, tenant_id=tenant_id
        )
        timeline = result.timelines
        # say when a thesis replayed on today's basket because no snapshot reached that far back;
        # printed only when it happened
        roster_note = result.note()
        if roster_note:
            print(f"ROSTER: {roster_note}")
        episodes = episodes_for(timeline)
        realized = RealizedPrices(con, tenant_id=DATA_TENANT_ID)  # the tape is DATA
        outcomes = score_episodes(episodes, realized)
        metrics = compute_metrics(
            outcomes,
            timeline=timeline,
            realized=realized,
            single_name_security=_single_name_security(conn, tenant_id),
        )
        # always written with the model's schema: a zero-episode run leaves an empty file
        _write_parquet(
            out / "outcomes.parquet",
            [o.model_dump(mode="json") for o in outcomes],
            arrow_schema(Outcome),
        )
        _write_parquet(
            out / "episodes.parquet",
            [e.model_dump(mode="json") for e in episodes],
            arrow_schema(Episode),
        )
        (out / "metrics.json").write_text(
            metrics.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        return metrics
    finally:
        con.close()


def main() -> None:
    p = argparse.ArgumentParser(
        description="Alpha Deck replay/backtest harness (Phase 1, the instrument)."
    )
    p.add_argument("--start", required=True, help="window start, YYYY-MM-DD")
    p.add_argument(
        "--workspace",
        type=UUID,
        default=FOUNDING_WORKSPACE_ID,
        help="the workspace (tenant id) whose cards the replay reads (default: the founding workspace)",
    )
    p.add_argument("--end", required=True, help="window end, YYYY-MM-DD")
    p.add_argument("--pin", required=True, help="the known_at determinism pin, ISO timestamp")
    p.add_argument(
        "--out", required=True, help="output dir for the Parquet mirror + outcomes + metrics"
    )
    add_switch_args(p)
    args = p.parse_args()
    pin = datetime.fromisoformat(args.pin)
    if pin.tzinfo is None:  # the recorded_at axis is tz-aware; assume UTC for a bare timestamp
        pin = pin.replace(tzinfo=timezone.utc)

    # One explicit cfg rides into the whole replay (prod/other callers untouched). A bare run now
    # INHERITS the production defaults — see lab_config for the precedence and why.
    cfg = lab_config(args)
    conn = connect()
    try:
        metrics = run(
            conn,
            start=date.fromisoformat(args.start),
            end=date.fromisoformat(args.end),
            pin=pin,
            out_dir=args.out,
            cfg=cfg,
            tenant_id=args.workspace,
        )
        print(metrics.model_dump_json(indent=2))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
