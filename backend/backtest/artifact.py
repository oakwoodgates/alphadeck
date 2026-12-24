"""Reading backtest runs and sweep curves back off disk for the ``/backtest`` route.

The API serves the JSON artifacts a CLI run left behind and never computes. Only JSON is read: the
Parquet files need pyarrow, which the api image may not carry. Nothing here raises: a missing store,
run or file reads as ``None`` or empty. So does a file that cannot be read, which is also named
in the caller's ``unread`` list so the page can say so.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from backtest import store
from backtest.ledger import LEDGER_NAME, BacktestLedger
from backtest.manifest import BacktestManifest, read_manifest
from backtest.pooled import PooledReport

_log = logging.getLogger("alphadeck.backtest")

SWEEP_NAME = "sweep.json"
SWEEPS_DIRNAME = "sweeps"


def _read_object(path: Path, unread: list[str] | None = None) -> dict[str, Any] | None:
    """One JSON artifact's object, or ``None`` when it is absent or unreadable; an unreadable one is
    logged and its file name added to ``unread``."""
    if not path.is_file():
        return None
    try:
        blob = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(blob, dict):
            raise ValueError("not a JSON object")
        return blob
    except (OSError, ValueError) as exc:  # ValueError covers bad JSON and bad UTF-8
        _log.warning("backtest artifact unreadable at %s: %s", path, exc)
        if unread is not None:
            unread.append(path.name)
        return None


def store_exists(root: str | Path | None = None) -> bool:
    """Is there a backtest store on this stack at all? Whether one is mounted is the whole gate."""
    return store.index_path(root).is_file() or store.runs_root(root).is_dir()


def list_runs(
    root: str | Path | None = None, unread: list[str] | None = None
) -> list[store.RunSummary]:
    """The registry, newest first. Empty when there is no store, or when it is named in ``unread``."""
    return store.list_runs(root, unread)


def dial_trial_counts(runs: list[store.RunSummary]) -> dict[str, int]:
    """How many runs have touched each dial — "count your trials", answerable per DIAL.

    Derived from the registry rather than stored, so it cannot fall out of date, and surfaced beside the
    manifest because a result read without knowing how many times its dial was swept is a result read
    without its multiple-comparisons context."""
    counts: dict[str, int] = {}
    for r in runs:
        for dial in r.dials_moved:
            counts[dial] = counts.get(dial, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def read_run(
    run_id: str, root: str | Path | None = None, unread: list[str] | None = None
) -> dict[str, Any] | None:
    """One run's whole served payload, or ``None`` when it has no readable manifest.

    Every other part degrades to ``None`` or empty: a run written before the pooled view existed has no
    ``pooled``. ``unread`` names the files that are there and could not be read."""
    path = store.run_dir(run_id, root)
    if path is None:
        return None
    manifest: BacktestManifest | None = read_manifest(path, unread)
    if manifest is None:
        return None
    blob = _read_object(path / "episodes.json", unread)
    episodes = blob.get("episodes") if blob is not None else []
    if not isinstance(episodes, list) or not all(isinstance(e, dict) for e in episodes):
        if unread is not None:
            unread.append("episodes.json")
        episodes = []
    return {
        "manifest": manifest,
        "pooled": _read_pooled(path, unread),
        # NB `metrics.json` is deliberately NOT served. It scores every outcome; the LEDGER's own
        # metric set scores the eligible ones (matured + non-censored — the Scoreboard's rule) and is
        # the set whose rows are on screen beside it. Serving both would put two differently-gated
        # numbers on one page with nothing on the wire to tell them apart. The file stays in the run
        # directory for analysis.
        "episodes": episodes,
        "ledger": read_ledger(path, unread),
    }


def _read_pooled(run_path: Path, unread: list[str] | None = None) -> PooledReport | None:
    """The run's pooled report, validated like the ledger, so a damaged one never fails the response."""
    blob = _read_object(run_path / "pooled.json", unread)
    if blob is None:
        return None
    try:
        return PooledReport.model_validate(blob)
    except ValidationError as exc:
        _log.warning("backtest pooled report did not validate at %s: %s", run_path, exc)
        if unread is not None:
            unread.append("pooled.json")
        return None


def read_ledger(run_path: Path, unread: list[str] | None = None) -> BacktestLedger | None:
    """The run's per-thesis ledger, validated, or ``None`` when it is absent or does not parse (then
    named in ``unread``).

    Validated, unlike the other artifacts here, because the route indexes into it: a shape surprise
    becomes "no ledger" here instead of a 500 later."""
    blob = _read_object(run_path / LEDGER_NAME, unread)
    if blob is None:
        return None
    try:
        return BacktestLedger.model_validate(blob)
    except ValidationError as exc:
        _log.warning("backtest ledger did not validate at %s: %s", run_path, exc)
        if unread is not None:
            unread.append(LEDGER_NAME)
        return None


def _curve_key(blob: dict[str, Any]) -> str:
    """The dial key a curve is addressed by — the same ``"-".join(dial_names) or "grid"`` the writer
    uses for its filename, derived from the CONTENTS so the two cannot drift."""
    dials = [str(d) for d in blob.get("dial_names") or []]
    return "-".join(dials) or "grid"


def list_sweeps(
    root: str | Path | None = None, unread: list[str] | None = None
) -> list[dict[str, Any]]:
    """Every kept curve under ``sweeps/`` as a header (no points), newest pass first.

    A header carries what a reader picks a curve by, plus the clock and mirror hash that decide
    whether two curves may be read together. An unreadable file is left out and named in ``unread``.
    """
    out: list[dict[str, Any]] = []
    d = Path(root or store.DEFAULT_ROOT) / SWEEPS_DIRNAME
    if not d.is_dir():
        return out
    for path in sorted(d.glob("*.json")):
        blob = _read_object(path, unread)
        if blob is None:
            continue  # quiet: the read names an unreadable file in `unread`
        points = blob.get("points") or []
        out.append(
            {
                "pass_id": str(blob.get("pass_id") or ""),
                "dial": _curve_key(blob),
                "dial_names": [str(x) for x in blob.get("dial_names") or []],
                "metric_slice": str(blob.get("metric_slice") or ""),
                "hypothesis": str(blob.get("hypothesis") or ""),
                "decision_rule": str(blob.get("decision_rule") or ""),
                "clock": str(blob.get("clock") or "record"),
                "window_start": str(blob.get("window_start") or ""),
                "window_end": str(blob.get("window_end") or ""),
                "n_windows": len(blob.get("windows") or []),
                "n_points": len(points),
                "plateau_width": len(blob.get("plateau") or []),
                # A curve written before the rule was a parameter had its band keyed on the
                # pre-registered field; the fallback states that fact rather than an unknown.
                "plateau_rule": str(blob.get("plateau_rule") or "sign_agreement"),
                "mirror_hash": str(blob.get("mirror_hash") or ""),
                "mirror_reused": bool(blob.get("mirror_reused")),
                "pass_curves": [str(x) for x in blob.get("pass_curves") or []],
            }
        )
    # Newest pass first: a pass id begins with its own UTC timestamp, so this is chronological without
    # a second field to trust. Within a pass this is reverse-lexicographic by (dial, slice) -- NOT
    # the writer's ladder order, which is preserved separately in each row's `pass_curves`.
    out.sort(key=lambda r: (r["pass_id"], r["dial"], r["metric_slice"]), reverse=True)
    return out


def read_sweep(
    root: str | Path | None = None,
    *,
    pass_id: str | None = None,
    dial: str | None = None,
    metric_slice: str | None = None,
    unread: list[str] | None = None,
) -> dict[str, Any] | None:
    """One sweep curve, or ``None`` when there is none to serve.

    With no selector, the latest-only ``sweep.json``. With one, the kept copy under ``sweeps/`` by pass,
    dial and slice; a ``metric_slice`` of ``None`` matches any slice and ``""`` means pooled. When nothing
    is served, ``unread`` names the unreadable files the curve could be in.
    """
    if pass_id is None and dial is None and metric_slice is None:
        return _read_object(Path(root or store.DEFAULT_ROOT) / SWEEP_NAME, unread)
    d = Path(root or store.DEFAULT_ROOT) / SWEEPS_DIRNAME
    if not d.is_dir():
        return None
    # PARTIAL selection (not all three parts) can match several curves; this returns the FIRST in
    # ascending filename order -- the OLDEST pass -- whereas list_sweeps is newest-first. The
    # /backtest route always sends the full, unique (pass_id, dial, metric_slice) triple, so order
    # only matters to a library/manual caller; kept explicit so the asymmetry isn't read as a bug.
    passed_over: list[str] = []
    for path in sorted(d.glob("*.json")):
        blob = _read_object(path, passed_over)
        if blob is None:
            continue  # quiet: the read names an unreadable file, reported below when nothing matches
        if pass_id is not None and str(blob.get("pass_id") or "") != pass_id:
            continue  # quiet: another pass's curve
        if dial is not None and _curve_key(blob) != dial:
            continue  # quiet: another dial's curve
        if metric_slice is not None and str(blob.get("metric_slice") or "") != metric_slice:
            continue  # quiet: the same dial read on another slice
        return blob
    if unread is not None:
        unread.extend(passed_over)
    return None
