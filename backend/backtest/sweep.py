"""``python -m backtest.sweep``: one dial (or a grid) across a range, reported as a curve.

The report carries a curve, a plateau band and per-point agreement across disjoint windows, and
never a best point: with one regime and correlated episodes, the argmax is noise. Every point sweeps
one frozen mirror, so a delta is attributable to the dial. The point-in-time read bounds come from
each point's own cfg (``call_bounds``), so a liveness dial widens its own read window.
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any, Literal, NamedTuple
from uuid import UUID

import psycopg
from pydantic import BaseModel, Field

from backtest import manifest as mf
from backtest import store
from backtest.config_overlay import OverlayError, apply_overlay, load_overlay_ladder
from backtest.manifest import mirror_hash
from backtest.nulls import DEFAULT_DRAWS
from backtest.pair import Key as PairKey
from backtest.pair import _split as pair_split
from backtest.pooled import SLICE_KEYS
from backtest.run import execute
from backtest.windows import DEFAULT_WINDOW_DAYS, default_concurrency, tile
from db.session import DEFAULT_TENANT_ID, connect
from domain.config import DEFAULT_CONFIG, CallConfig, config_hash, short_hash
from domain.scopes import DATA_TENANT_ID, FOUNDING_WORKSPACE_ID
from replay.export import export_snapshot, mirror_clock, read_mirror_manifest

SWEEP_NAME = "sweep.json"

#: the compact console rendering of `WindowStatus` -- ASCII, for a cp1252 console
STATUS_MARK = {"moved_up": "up", "moved_down": "dn", "unchanged": "==", "unmeasurable": "??"}

#: What one window did to a point, named rather than inferred from a signed number.
#:
#: ``unchanged`` means the window had episodes on both sides and the median did not move;
#: ``unmeasurable`` means either side had no episode in the window, so it could not have disagreed.
WindowStatus = Literal["moved_up", "moved_down", "unchanged", "unmeasurable"]

#: Which agreement field the plateau band is keyed on, a parameter so an old curve can be re-read
#: under the rule it was registered with. `strict_measurable_agreement` is for sliced curves, where
#: some windows hold no episode: it excludes and counts unmeasurable windows, while an unchanged
#: window still withholds agreement.
PlateauRule = Literal["strict_sign_agreement", "strict_measurable_agreement", "sign_agreement"]
#: A pass may pre-register a different rule before launch, never after.
DEFAULT_PLATEAU_RULE: PlateauRule = "strict_sign_agreement"


class SweepPoint(BaseModel):
    """One dial setting, its run, and how it behaved — never a rank."""

    dials: dict[str, Any] = Field(default_factory=dict)
    # One run per window; a point is the pooled read across them.
    run_ids: list[str] = Field(default_factory=list)
    config_short: str
    n_episodes: int = 0
    n_scored: int = 0
    metric: float | None = (
        None  # the pooled median forward return at this point, across all windows
    )
    delta_vs_baseline: float | None = None
    # the same delta recomputed on each window, in order
    window_deltas: list[float | None] = Field(default_factory=list)
    # Every window has a delta, at least two, and `all(d >= 0) or all(d <= 0)`: a window whose delta
    # is exactly 0.0 counts as agreeing. The band keys on it only under
    # `plateau_rule="sign_agreement"`.
    sign_agreement: bool = False
    #: every window strictly the same non-zero direction (none unchanged or unmeasurable), at least
    #: two; the default plateau rule
    strict_sign_agreement: bool = False
    #: the sliced-pass variant: every measurable window strictly the same non-zero direction, at
    #: least two measurable. An unchanged window withholds it; an unmeasurable one is excluded and
    #: counted in `n_unmeasurable`. Never read without that count.
    strict_measurable_agreement: bool = False
    #: how many windows held nothing this point could be measured on. Rides beside the two strict fields
    #: because "agrees across the 7 windows that had episodes" and "agrees across 9" are different claims.
    n_unmeasurable: int = 0
    #: what each window actually did, in window order — see `WindowStatus`
    window_status: list[WindowStatus] = Field(default_factory=list)
    is_baseline: bool = False
    # True when this point's runs are SHARED with another point — two dial settings that resolve to the
    # same config are one measurement, and the baseline is usually shared by every ladder that contains
    # the production default. Stated so a shared point is not read as an independent confirmation.
    runs_shared: bool = False

    # --- Paired against the baseline on (thesis, security, arm_date), separating re-timed episodes
    # from a changed episode set (see `backtest.pair`). A diagnostic; the plateau keys on the pooled
    # delta.
    #: median of the PER-EPISODE differences over the episodes both settings armed
    paired_delta_vs_baseline: float | None = None
    #: the same, recomputed per window, in the report's window order
    paired_window_deltas: list[float | None] = Field(default_factory=list)
    n_shared: int = 0
    n_only_point: int = 0
    n_only_baseline: int = 0
    #: how many shared episodes the dial moved, and the median change among those: a dial that moves
    #: a minority of them has a paired median of 0.0 however much it moved them
    n_changed: int = 0
    median_change_when_changed: float | None = None
    #: what the dropped and the added episodes were worth — the composition side of the same delta
    median_only_baseline: float | None = None
    median_only_point: float | None = None


class SweepReport(BaseModel):
    """The curve. Deliberately carries no winner — see the module docstring."""

    dial_names: list[str] = Field(default_factory=list)
    metric_name: str = "arm_timing_forward_return_median"
    # the PASS span: the first window's start and the last window's end
    window_start: date
    window_end: date
    # the disjoint windows every point was run over, in order; a point's `window_deltas` align with
    # these
    windows: list[tuple[date, date]] = Field(default_factory=list)
    # how many window jobs ran at once — recorded because a saturated box measures contention as well as
    # dials, and a reader comparing two passes should be able to see if they ran under different load
    concurrency: int = 1
    #: the pass id every one of these runs carries on its own manifest and registry row
    pass_id: str = ""
    #: True when this pass SWEPT an existing frozen mirror instead of exporting its own. The hash says
    #: WHICH tape; this says whether the pass froze it — and a pass that inherited a tape is comparable
    #: to the pass that made it, artifact for artifact, rather than only through its pin.
    mirror_reused: bool = False
    #: WHICH agreement field `plateau` was keyed on. On the artifact because a band is meaningless
    #: without it, and because two curves read under two rules must not look alike.
    plateau_rule: PlateauRule = DEFAULT_PLATEAU_RULE
    #: ``"<attr>=<value>"`` when this curve was read on one algorithm slice, else empty.
    #: Every figure on a sliced curve — the metric, the deltas, the paired block — is over that slice, and
    #: the point's ``n_episodes``/``n_scored`` are the slice's, so no figure is ever read against the pool.
    metric_slice: str = ""
    #: This curve's own pre-registration. Runs are shared between ladders and carry the pass's text;
    #: each curve carries its own.
    hypothesis: str = ""
    decision_rule: str = ""
    #: every curve in this pass, by dial — so a reader holding one curve knows the others exist and that
    #: they were measured against the same baseline over the same tape
    pass_curves: list[str] = Field(default_factory=list)
    # Which clock the shared mirror carries: a record and a public sweep are never one series.
    clock: Literal["record", "public"] = "record"
    mirror_hash: str = ""
    #: the short hash of the baseline every delta is measured against -- the point ACTUALLY used
    baseline_config_short: str = ""
    #: False when the grid did not contain the production default and the first point stood in. Every
    #: delta on this curve is then relative to a chosen setting rather than to today's behavior, which is
    #: a different claim and must not be read as "better than production".
    baseline_is_default: bool = True
    points: list[SweepPoint] = Field(default_factory=list)
    # the plateau band as indices into `points` (see `_plateau`); a one-wide band found nothing
    plateau: list[int] = Field(default_factory=list)
    banner: str = ""


@dataclass(frozen=True)
class _Scored:
    n_episodes: int
    values: list[tuple[date, float]]  # (arm_date, forward_return)
    #: the same returns KEYED by the episode's own identity, so a point can be paired against the baseline
    #: without re-reading the Parquet. The key carries the arm date, which is what lets the pairing be
    #: re-filtered per window from the pooled set.
    keyed: dict[PairKey, float] = field(default_factory=dict)


class MissingRunArtifacts(FileNotFoundError):
    """A run this curve cites has no readable outcomes on disk."""


class MetricSliceError(ValueError):
    """A curve was asked to be read on something outside ``pooled.SLICE_KEYS``, or cannot be sliced.

    Slicing by thesis would rank theses (invariant #4), and a typo would read as a null result.
    """


def _pooled(
    run_ids: Sequence[str], root: Path, *, slice_on: tuple[str, str] | None = None
) -> _Scored:
    """The pooled outcomes for one point: its window runs, read and concatenated.

    Raises ``MissingRunArtifacts`` when a cited run has no readable outcomes, rather than silently
    pooling the point over fewer windows."""
    dirs: list[Path] = []
    for rid in run_ids:
        d = store.run_dir(rid, root)
        if d is None or not (d / "outcomes.parquet").is_file():
            raise MissingRunArtifacts(
                f"run {rid!r} is cited by this curve but has no readable outcomes at "
                f"{store.runs_root(root) / rid}. Every launched run is registered before the curve is "
                f"assembled, so this means the store lost an artifact -- the pass stops rather than "
                f"pooling the point over fewer windows without saying so."
            )
        dirs.append(d)
    return _read_scored(dirs, slice_on=slice_on)


def _episode_slice(run_dir: Path, attr: str, value: str) -> set[PairKey]:
    """The keys of the episodes in this run whose ``attr`` equals ``value``.

    Read from ``episodes.parquet``, which carries the algorithm attributes. A run written before an
    attribute existed matches nothing, which reads as an unmeasurable slice."""
    import pyarrow.parquet as pq

    src = run_dir / "episodes.parquet"
    if not src.is_file():
        # LOUD, because the quiet version of this is a curve of empty windows that reads as "the dial
        # changes nothing in this family" when what actually happened is that the family was never read.
        raise MetricSliceError(
            f"run {run_dir.name} has no episodes.parquet, so it cannot be sliced on {attr}={value}; "
            f"an unsliced curve reads only outcomes.parquet and is unaffected"
        )
    out: set[PairKey] = set()
    for e in pq.read_table(src).to_pylist():
        if not e.get("arm_date"):
            continue  # quiet: every stored episode has an arm date, so this row is no episode
        if str(e.get(attr)) == value:
            out.add((str(e["thesis_id"]), str(e["security_id"]), str(e["arm_date"])))
    return out


def _read_scored(
    run_dirs: Path | Sequence[Path], *, slice_on: tuple[str, str] | None = None
) -> _Scored:
    """Read outcomes back off the runs' own Parquet and pool them, optionally on one slice.

    Pooling is a concatenation: the windows are disjoint, and each row keeps its arm date so the
    pooled set can be re-filtered per window.
    """
    import pyarrow.parquet as pq

    dirs = [run_dirs] if isinstance(run_dirs, Path) else list(run_dirs)
    n_episodes = 0
    vals: list[tuple[date, float]] = []
    keyed: dict[PairKey, float] = {}
    for d in dirs:
        table = pq.read_table(d / "outcomes.parquet").to_pylist()
        # The extra read is paid ONLY when a slice is asked for, so an unsliced curve costs what it always
        # did. Filtering here rather than after pooling keeps `n_episodes` the SLICE's count, which is the
        # number every sliced figure has to be read against.
        wanted = _episode_slice(d, *slice_on) if slice_on else None
        if wanted is not None:
            # The join is on identity, so outcomes written without it can only ever match nothing. Refused
            # rather than returned as an empty family, for the same reason as above.
            if table and (table[0].get("thesis_id") is None or table[0].get("security_id") is None):
                raise MetricSliceError(
                    f"run {d.name} writes outcomes without thesis_id/security_id, so its episodes "
                    f"cannot be joined to its returns; a sliced curve over it would be empty, not zero"
                )
            table = [
                r
                for r in table
                if (str(r.get("thesis_id")), str(r.get("security_id")), str(r.get("arm_date")))
                in wanted
            ]
        n_episodes += len(table)
        for r in table:
            if r.get("forward_return") is None or not r.get("arm_date"):
                continue  # quiet: the point shows n_scored beside n_episodes
            vals.append((date.fromisoformat(r["arm_date"]), r["forward_return"]))
            # The identity columns are what the PAIRING keys on. They are read defensively because the
            # pooled metric must not depend on them: an artifact written without them (an older engine, a
            # minimal fixture) still produces a correct curve and simply offers no paired view -- and the
            # caller checks for an EMPTY keyed set rather than pairing against nothing, which would read
            # as "every episode is composition" and be worse than reporting no pairing at all.
            tid, sid = r.get("thesis_id"), r.get("security_id")
            if tid is not None and sid is not None:
                keyed[(str(tid), str(sid), str(r["arm_date"]))] = float(r["forward_return"])
    return _Scored(n_episodes=n_episodes, values=vals, keyed=keyed)


def _median_in(scored: _Scored, lo: date, hi: date) -> float | None:
    vals = [v for d, v in scored.values if lo <= d <= hi]
    return round(median(vals), 6) if vals else None


def _window_status(
    scored: _Scored, baseline: _Scored | None, lo: date, hi: date, delta: float | None
) -> WindowStatus:
    """What one window did to one point.

    Unmeasurable wins when either side has no episode in the window or the delta is ``None``, so a
    window that could not disagree never counts as agreement."""
    here = any(lo <= d <= hi for d, _ in scored.values)
    there = any(lo <= d <= hi for d, _ in (baseline.values if baseline else []))
    if not here or not there or delta is None:
        return "unmeasurable"
    if delta > 0:
        return "moved_up"
    if delta < 0:
        return "moved_down"
    return "unchanged"


def _plateau(points: list[SweepPoint], *, rule: PlateauRule = DEFAULT_PLATEAU_RULE) -> list[int]:
    """The widest contiguous run of points that pass ``rule`` with the pooled-delta sign of the
    agreeing point with the largest ``|delta|``. A band, not a pick.

    Under the strict rules the baseline never agrees, so gains on both sides of it form two runs and
    only the wider (the earlier on a tie) is returned.
    """
    agreeing = [
        i for i, p in enumerate(points) if getattr(p, rule) and p.delta_vs_baseline is not None
    ]
    if not agreeing:
        return []
    best = max(agreeing, key=lambda i: abs(points[i].delta_vs_baseline or 0.0))
    sign = (points[best].delta_vs_baseline or 0.0) >= 0
    runs: list[list[int]] = []
    current: list[int] = []
    for i, p in enumerate(points):
        ok = (
            getattr(p, rule)
            and p.delta_vs_baseline is not None
            and ((p.delta_vs_baseline >= 0) == sign)
        )
        if ok:
            current.append(i)
        else:
            if current:
                runs.append(current)
            current = []
    if current:
        runs.append(current)
    return max(runs, key=len) if runs else []


def variants(grid: dict[str, list[Any]]) -> list[dict[str, Any]]:
    """The cartesian product of the swept dials, in a stable order — so a sweep's points, and therefore
    its curve, are reproducible."""
    names = sorted(grid)
    return [dict(zip(names, combo)) for combo in itertools.product(*(grid[n] for n in names))]


@dataclass(frozen=True)
class Ladder:
    """One curve in a pass: its dials' variants, with its own pre-registration.

    A pass is N ladders sharing one mirror, one pass id and one baseline."""

    dial_names: list[str]
    variants: list[dict[str, Any]]
    hypothesis: str
    decision_rule: str
    #: read this curve on one algorithm slice, ``(attr, value)``: a dial that touches a small family
    #: barely moves the pooled median. A sliced curve is its own pre-registered hypothesis.
    metric_slice: tuple[str, str] | None = None

    def __post_init__(self) -> None:
        # On the LADDER rather than in the CLI so both front doors are guarded by construction: a library
        # caller building a Ladder directly cannot reach the slice without passing this.
        if self.metric_slice is not None and self.metric_slice[0] not in SLICE_KEYS:
            raise MetricSliceError(
                f"{self.metric_slice[0]!r} is not an algorithm dimension; a curve may only be sliced on "
                f"{list(SLICE_KEYS)} (see backtest.pooled -- slicing by thesis is the leaderboard trap)"
            )

    @property
    def key(self) -> str:
        return "-".join(self.dial_names) or "grid"

    @property
    def slice_label(self) -> str:
        """``<attr>=<value>``, or empty. What the report and the kept filename carry."""
        return "=".join(self.metric_slice) if self.metric_slice else ""


def run_sweep(
    conn: psycopg.Connection,
    *,
    grid: dict[str, list[Any]],
    windows: Sequence[tuple[date, date]],
    pin: datetime,
    hypothesis: str,
    decision_rule: str,
    regime: str | None = None,
    workers: int = 1,
    null_draws: int = DEFAULT_DRAWS,
    clock: Literal["record", "public"] | None = None,
    concurrency: int = 1,
    root: str | Path | None = None,
    now: datetime | None = None,
    resume: str | None = None,
    metric_slice: tuple[str, str] | None = None,
    plateau_rule: PlateauRule = DEFAULT_PLATEAU_RULE,
    mirror_dir: str | Path | None = None,
    workspace: UUID = DEFAULT_TENANT_ID,
) -> SweepReport:
    """ONE curve from a cartesian ``grid`` — the single-curve front door onto ``run_pass``."""
    return run_pass(
        conn,
        ladders=[
            Ladder(
                sorted(grid), variants(grid), hypothesis, decision_rule, metric_slice=metric_slice
            )
        ],
        windows=windows,
        pin=pin,
        hypothesis=hypothesis,
        decision_rule=decision_rule,
        regime=regime,
        workers=workers,
        null_draws=null_draws,
        clock=clock,
        concurrency=concurrency,
        root=root,
        now=now,
        resume=resume,
        plateau_rule=plateau_rule,
        mirror_dir=mirror_dir,
        workspace=workspace,
    )[0]


class MirrorReuseError(ValueError):
    """A pass was pointed at a tape it cannot honestly sweep.

    Raised for a directory that is not a frozen mirror, a mirror whose clock disagrees with
    ``--clock``, and (as ``MirrorExists``) a fresh pass about to overwrite an existing mirror."""


class MirrorExists(MirrorReuseError):
    """A fresh pass would have overwritten a mirror another pass's artifacts cite.

    The mirror path is derived from ``(pin, window, clock)``, so two passes can resolve to one
    directory; re-exporting would leave the first pass's manifests citing a hash the mirror lost."""


class ResumeMismatch(ValueError):
    """A ``--resume`` was asked to continue a pass it does not describe.

    Every one of these refuses BEFORE any job launches, because the failure they prevent is silent: a
    resumed pass would carry one ``pass_id`` over two different measurements, and the curve would pool
    them without anything on it saying so."""


@dataclass(frozen=True)
class _ResumeState:
    """What a pass has already done, as the registry and the artifacts record it."""

    #: ``(config_hash, window start, window end) -> run_id`` for the runs that FINISHED
    done: dict[tuple[str, str, str], str]
    #: every registry row under this pass id, finished or not — the evidence of what the pass ran under
    rows: list[store.RunSummary]


def _resume_state(pass_id: str, root: Path) -> _ResumeState:
    """What this pass has already measured.

    Read from the registry, which ``execute`` writes last. A row without readable outcomes is not
    done, but still counts in ``rows`` as evidence of what the pass ran under."""
    unread: list[str] = []
    rows = [r for r in store.list_runs(root, unread) if r.pass_id == pass_id]
    if unread:
        print(
            "WARNING: the run list (index.json) could not be read, so this resume cannot see what the "
            "pass already finished: every window runs again, and the first run to finish replaces the "
            "list. To keep it, stop now and put back a copy of index.json.",
            file=sys.stderr,
        )
    done: dict[tuple[str, str, str], str] = {}
    for r in rows:
        d = store.run_dir(r.run_id, root)
        if d is None or not (d / "outcomes.parquet").is_file():
            continue  # quiet: not finished, so the resumed pass runs it again
        done[(r.config_hash, r.window_start, r.window_end)] = r.run_id
    return _ResumeState(done=done, rows=rows)


def _check_resume_shape(
    state: _ResumeState,
    *,
    pass_id: str,
    windows: Sequence[tuple[date, date]],
    clock: str,
) -> None:
    """Refuse a resume whose WINDOWS or CLOCK are not the ones the pass ran under.

    Otherwise one pass id would cover two spans, or two fact axes, inside one curve."""
    wanted = {(lo.isoformat(), hi.isoformat()) for lo, hi in windows}
    stray = sorted({(r.window_start, r.window_end) for r in state.rows} - wanted)
    if stray:
        raise ResumeMismatch(
            f"pass {pass_id!r} already holds runs over window(s) {stray}, which are not among the "
            f"windows requested ({sorted(wanted)}). Resuming would put two different spans under one "
            f"pass id. Re-run with the pass's own --start/--end/--window-days, or start a new pass."
        )
    clocks = {r.clock for r in state.rows}
    if clocks and clocks != {clock}:
        raise ResumeMismatch(
            f"pass {pass_id!r} ran on clock(s) {sorted(clocks)} and this resume asks for {clock!r}. "
            f"The completed half and the re-run half would sit on different fact axes inside one curve."
        )


def _resume_mirror(state: _ResumeState, *, pass_id: str, mirror: Path, root: Path) -> str | None:
    """The hash of the mirror a resumed pass must sweep, or ``None`` when it has to be exported
    fresh.

    A resume never re-exports. Mirror present: reuse it, refusing if a completed run cites another
    hash. Mirror gone with completed runs: refuse. Mirror gone with nothing completed: ``None``
    (export).
    """
    if read_mirror_manifest(mirror) is None:
        if state.done:
            raise ResumeMismatch(
                f"pass {pass_id!r} has {len(state.done)} completed run(s) but its mirror is gone from "
                f"{mirror}. A fresh export would not be the tape they swept, so the curve could not be "
                f"assembled honestly. Re-run the pass from scratch under a new id."
            )
        return None  # nothing measured yet: a fresh pass wearing an old id
    here = mirror_hash(mirror)
    n_unchecked = 0
    for key, run_id in sorted(state.done.items()):
        m = mf.read_manifest(store.run_dir(run_id, root) or Path())
        if m is None:
            n_unchecked += 1
        elif m.mirror.hash != here:
            raise ResumeMismatch(
                f"completed run {run_id!r} of pass {pass_id!r} cites mirror {m.mirror.hash[:12]}… but "
                f"the mirror at {mirror} now hashes to {here[:12]}…. The tape changed under the pass; "
                f"resuming would pool two different snapshots into one curve. Start a new pass."
            )
    if n_unchecked:
        print(
            f"WARNING: the manifest of {n_unchecked} completed run(s) is missing or could not be read, so "
            f"nothing confirms they swept this mirror",
            file=sys.stderr,
        )
    return here


def run_pass(
    conn: psycopg.Connection,
    *,
    ladders: Sequence[Ladder],
    windows: Sequence[tuple[date, date]],
    pin: datetime,
    hypothesis: str,
    decision_rule: str,
    regime: str | None = None,
    workers: int = 1,
    null_draws: int = DEFAULT_DRAWS,
    clock: Literal["record", "public"] | None = None,
    concurrency: int = 1,
    root: str | Path | None = None,
    now: datetime | None = None,
    resume: str | None = None,
    plateau_rule: PlateauRule = DEFAULT_PLATEAU_RULE,
    mirror_dir: str | Path | None = None,
    workspace: UUID = DEFAULT_TENANT_ID,
) -> list[SweepReport]:
    """Export one mirror, run every distinct (config x window) over it once, and report a curve per
    ladder.

    A point is the pooled read across its windows. Variants are deduplicated by ``config_hash``
    across ladders (shared points are ``runs_shared``). ``resume`` takes a pass id and skips
    finished runs; it refuses another window set, clock or mirror.
    """
    if not windows:
        raise ValueError("a pass needs at least one window")
    if not ladders:
        raise ValueError("a pass needs at least one ladder")
    windows = [(lo, hi) for lo, hi in windows]
    pass_start, pass_end = windows[0][0], windows[-1][1]
    root_path = Path(root or store.DEFAULT_ROOT)
    now = now or datetime.now(timezone.utc)
    supplied = Path(mirror_dir) if mirror_dir is not None else None

    # The clock belongs to the mirror: `clock=None` inherits it, and an explicit clock that
    # disagrees is refused.
    if supplied is not None:
        have = mirror_clock(supplied)
        if clock is not None and clock != have:
            raise MirrorReuseError(
                f"--clock {clock} disagrees with the mirror at {supplied}, which carries the {have} "
                f"clock. The clock is a property of the TAPE: re-export it under the clock you want, or "
                f"drop --clock and inherit this one. A record sweep and a public sweep are two "
                f"experiments and are never one curve."
            )
        clock = have
    clock = clock or "record"
    pass_id = resume or mf.make_pass_id(hypothesis=hypothesis, now=now, clock=clock)

    mirror = supplied or (
        root_path / "mirrors" / f"{pin.strftime('%Y%m%dT%H%M%SZ')}-{pass_start}-{pass_end}-{clock}"
    )
    # EVERY resume guard runs BEFORE the mirror is touched and before a single job launches: the failures
    # they prevent are silent ones, where a curve pools two different measurements under one pass id.
    state = _resume_state(pass_id, root_path) if resume else _ResumeState({}, [])
    reuse_hash: str | None = None
    if resume:
        _check_resume_shape(state, pass_id=pass_id, windows=windows, clock=clock)
    if supplied is not None:
        # Sweep an existing tape, so passes compare on the same bytes rather than on two snapshots.
        if read_mirror_manifest(supplied) is None:
            raise MirrorReuseError(
                f"--mirror-dir {supplied} holds no mirror manifest, so it is not a frozen mirror. "
                f"Exporting into it would make a fresh snapshot wearing the name of a reused one."
            )
        # `_resume_mirror` over an empty `state.done` is exactly the hash read; under a resume it ALSO
        # verifies that every completed run cites this tape. One code path, so reuse and resume cannot
        # drift on what "the pass's mirror" means.
        reuse_hash = _resume_mirror(state, pass_id=pass_id, mirror=supplied, root=root_path)
    elif resume:
        reuse_hash = _resume_mirror(state, pass_id=pass_id, mirror=mirror, root=root_path)
    elif read_mirror_manifest(mirror) is not None:
        raise MirrorExists(
            f"a mirror already exists at {mirror} and a fresh pass would overwrite it, leaving every run "
            f"that cites its hash unable to be re-derived from its own tape. Pass --mirror-dir "
            f'"{mirror}" to sweep it, or a different --pin / --start / --end to export a new one.'
        )
    mirror.mkdir(parents=True, exist_ok=True)
    if reuse_hash is None:
        # One workspace's cards over the shared DATA: ``workspace`` reaches both the export here and
        # every window job's ``execute`` (``_Job.workspace``).
        export_snapshot(conn, mirror, data_tenant=DATA_TENANT_ID, workspace=workspace, clock=clock)

    # every variant of every ladder, resolved to a config -- then ONE job per distinct config_hash
    per_ladder = [[(d, apply_overlay(d)) for d in lad.variants] for lad in ladders]
    flat = [pair for group in per_ladder for pair in group]
    by_hash: dict[str, CallConfig] = {}
    for _, cfg in flat:
        by_hash.setdefault(config_hash(cfg), cfg)
    shared_hashes = {h for h in by_hash if sum(1 for _, c in flat if config_hash(c) == h) > 1}

    already = state.done
    run_ids: dict[tuple[str, int], str] = {}
    jobs: list[_Job] = []
    keys: list[tuple[str, int]] = []
    for h, cfg in by_hash.items():
        for w, (lo, hi) in enumerate(windows):
            done = already.get((h, lo.isoformat(), hi.isoformat()))
            if done is not None:
                run_ids[(h, w)] = done
                continue  # quiet: already measured; its run joins the curve from the registry
            keys.append((h, w))
            jobs.append(
                _Job(
                    mirror=str(mirror),
                    start=lo.isoformat(),
                    end=hi.isoformat(),
                    pin=pin.isoformat(),
                    cfg_json=cfg.model_dump_json(),
                    workers=workers,
                    null_draws=null_draws,
                    # One seed for the whole pass, so an episode draws the same nulls in every point
                    # and a resumed pass draws identically.
                    null_seed=pass_id,
                    hypothesis=hypothesis,
                    decision_rule=decision_rule,
                    regime=regime,
                    pass_id=pass_id,
                    root=str(root_path),
                    workspace=str(workspace),
                )
            )
    run_ids.update(zip(keys, _launch(jobs, concurrency), strict=True))

    scored_by_hash: dict[tuple[str, tuple[str, str] | None], _Scored] = {}
    reports: list[SweepReport] = []
    curve_keys = [lad.key for lad in ladders]
    for lad, cfgs in zip(ladders, per_ladder, strict=True):
        points: list[SweepPoint] = []
        for dials, cfg in cfgs:
            h = config_hash(cfg)
            ids = [run_ids[(h, w)] for w in range(len(windows))]
            # `if not in` rather than `setdefault`: the latter evaluates its default EAGERLY, so every
            # point sharing a config would re-read all N Parquet files only to discard them.
            # keyed by (config, slice): one pass may read two ladders on two different slices, and the
            # same config then has two legitimately different scored sets
            ck = (h, lad.metric_slice)
            if ck not in scored_by_hash:
                scored_by_hash[ck] = _pooled(ids, root_path, slice_on=lad.metric_slice)
            scored = scored_by_hash[ck]
            points.append(
                SweepPoint(
                    dials=dials,
                    run_ids=ids,
                    config_short=short_hash(h) or "",
                    n_episodes=scored.n_episodes,
                    n_scored=len(scored.values),
                    metric=_median_in(scored, pass_start, pass_end),
                    is_baseline=h == config_hash(DEFAULT_CONFIG),
                    runs_shared=h in shared_hashes,
                )
            )

        # THE BASELINE ACTUALLY USED. When the ladder contains the production default it is that point;
        # when it does not -- a ladder that brackets today's value without including it -- the first point
        # stands in, and the report says so rather than reporting DEFAULT_CONFIG's hash for a baseline
        # that is not it.
        baseline_point = next((p for p in points if p.is_baseline), points[0] if points else None)
        baseline = (
            scored_by_hash[(config_hash(apply_overlay(baseline_point.dials)), lad.metric_slice)]
            if baseline_point
            else None
        )
        for p in points:
            scored = scored_by_hash[(config_hash(apply_overlay(p.dials)), lad.metric_slice)]
            base_overall = _median_in(baseline, pass_start, pass_end) if baseline else None
            p.delta_vs_baseline = (
                None
                if p.metric is None or base_overall is None
                else round(p.metric - base_overall, 6)
            )
            deltas: list[float | None] = []
            for lo, hi in windows:
                here, there = _median_in(scored, lo, hi), (
                    _median_in(baseline, lo, hi) if baseline else None
                )
                deltas.append(None if here is None or there is None else round(here - there, 6))
            p.window_deltas = deltas

            # ...and the PAIRED view of the same comparison, through the one implementation of the
            # arithmetic (`backtest.pair`), so the CLI and the curve can never drift apart.
            if baseline is not None and scored is not baseline and scored.keyed and baseline.keyed:
                whole = pair_split(scored.keyed, baseline.keyed)
                p.paired_delta_vs_baseline = whole.paired_delta
                p.n_shared, p.n_only_point = whole.n_shared, whole.n_only_point
                p.n_only_baseline = whole.n_only_baseline
                p.n_changed = whole.n_changed
                p.median_change_when_changed = whole.median_change_when_changed
                p.median_only_baseline = whole.median_only_baseline
                p.median_only_point = whole.median_only_point
                p.paired_window_deltas = [
                    pair_split(
                        {
                            k: v
                            for k, v in scored.keyed.items()
                            if lo.isoformat() <= k[2] <= hi.isoformat()
                        },
                        {
                            k: v
                            for k, v in baseline.keyed.items()
                            if lo.isoformat() <= k[2] <= hi.isoformat()
                        },
                    ).paired_delta
                    for lo, hi in windows
                ]
            # WHAT EACH WINDOW DID, named. `unchanged` (the dial could move this window and did not) and
            # `unmeasurable` (the window held nothing the dial could touch) are the two the pre-registered
            # rule cannot tell apart, and on a sliced curve that difference decides whether an "agreement"
            # means anything at all.
            p.window_status = [
                _window_status(scored, baseline, lo, hi, d)
                for (lo, hi), d in zip(windows, deltas, strict=True)
            ]
            p.strict_sign_agreement = len(p.window_status) >= 2 and (
                all(st == "moved_up" for st in p.window_status)
                or all(st == "moved_down" for st in p.window_status)
            )
            # ...and the same test over the windows that COULD answer. `unchanged` stays in the
            # population (the dial had its chance and declined it); `unmeasurable` leaves it and is
            # counted. Two is the same floor as the other rules: one window cannot agree with anything.
            measurable = [st for st in p.window_status if st != "unmeasurable"]
            p.n_unmeasurable = len(p.window_status) - len(measurable)
            p.strict_measurable_agreement = len(measurable) >= 2 and (
                all(st == "moved_up" for st in measurable)
                or all(st == "moved_down" for st in measurable)
            )
            known = [d for d in deltas if d is not None]
            # EVERY window must agree, and a window with no data does not get to abstain into a yes: a
            # point measurable on only some of the pass has not demonstrated stability. Two is the floor --
            # one window cannot agree with anything, so a single-window pass reports no agreement at all,
            # which is the honest answer rather than a vacuous True.
            p.sign_agreement = (
                len(known) == len(deltas)
                and len(known) >= 2
                and (all(d >= 0 for d in known) or all(d <= 0 for d in known))
            )

        reports.append(
            SweepReport(
                dial_names=list(lad.dial_names),
                window_start=pass_start,
                window_end=pass_end,
                windows=windows,
                concurrency=concurrency,
                pass_id=pass_id,
                metric_slice=lad.slice_label,
                hypothesis=lad.hypothesis,
                decision_rule=lad.decision_rule,
                pass_curves=curve_keys,
                clock=clock,  # the axis that one tape carries; every point inherited it
                # the ONE frozen tape every point swept -- on a resume this is the EXISTING mirror's
                # hash, already checked against every completed run's manifest, never a re-export's
                mirror_hash=reuse_hash or mirror_hash(mirror),
                mirror_reused=mirror_dir is not None,
                baseline_config_short=(baseline_point.config_short if baseline_point else ""),
                baseline_is_default=bool(baseline_point and baseline_point.is_baseline),
                points=points,
                plateau=_plateau(points, rule=plateau_rule),
                plateau_rule=plateau_rule,
                banner=(
                    "A CURVE, NOT A WINNER. One regime, with episodes that are not independent, cannot "
                    "support picking the best-scoring point -- that is fitting the tape. Read the PLATEAU "
                    "(a contiguous band where the choice barely matters) and the per-point sign agreement "
                    "ACROSS WINDOWS: each point is pooled over disjoint windows that were run as separate "
                    "measurements, and a point that wins pooled but disagrees across them has found "
                    "nothing. Points marked as sharing runs are one measurement cited twice, not two -- "
                    "the baseline is shared by every curve in this pass. The PAIRED fields beside each "
                    "point (same episodes, re-timed) are a reported DIAGNOSTIC and are not part of the "
                    "decision rule, which still keys on the pooled delta and its cross-window sign "
                    "agreement. THE BAND IS KEYED ON "
                    + plateau_rule
                    + {
                        "strict_sign_agreement": (
                            " -- every window moved the same way, none unchanged and none unmeasurable"
                        ),
                        "strict_measurable_agreement": (
                            " -- every MEASURABLE window moved the same way (an unchanged window still "
                            "withholds agreement; a window with nothing in play is excluded and counted "
                            "as n_unmeasurable, which must be read beside the band)"
                        ),
                        "sign_agreement": (
                            " -- the pre-2026-09-18 rule, under which a window that could not have "
                            "disagreed counts as agreement"
                        ),
                    }[plateau_rule]
                    + "; both agreement fields are reported on every point and neither is ever "
                    "rewritten. Promotion of any dial remains a separate operator decision, on the back "
                    "of run ids."
                ),
            )
        )
    return reports


class _Job(NamedTuple):
    """One window job's whole payload, as primitives.

    Primitives because `spawn` is the start method on Windows: a worker re-imports the module and
    inherits nothing from the parent's memory, which is also why the mirror travels as a PATH rather than
    as an open connection and the config as JSON rather than as a model."""

    mirror: str
    start: str
    end: str
    pin: str
    cfg_json: str
    workers: int
    null_draws: int
    null_seed: str
    hypothesis: str
    decision_rule: str
    regime: str | None
    pass_id: str
    root: str
    workspace: str  # the workspace (tenant id) whose cards the run reads


def _run_window(job: _Job) -> str:
    """Run ONE window job in a fresh process and return its run id.

    The job opens its own database connection: `execute` needs one for the roster reads and a connection
    cannot cross a process boundary. The database is otherwise untouched by a pass after the export, so
    concurrent jobs contend on CPU alone."""
    # `connect` and `execute` come from this module's own top-level imports: a spawned worker re-imports
    # `backtest.sweep` anyway, so a local re-import would buy nothing and shadow the names.
    conn = connect()
    try:
        outcome = execute(
            conn,
            start=date.fromisoformat(job.start),
            end=date.fromisoformat(job.end),
            pin=datetime.fromisoformat(job.pin),
            cfg=CallConfig.model_validate_json(job.cfg_json),
            mirror_dir=job.mirror,  # inherits the mirror's clock; a disagreeing one is refused
            workers=job.workers,
            null_draws=job.null_draws,
            null_seed=job.null_seed,
            hypothesis=job.hypothesis,
            decision_rule=job.decision_rule,
            regime=job.regime,
            pass_id=job.pass_id,
            root=job.root,
            tenant_id=UUID(job.workspace),
        )
        return outcome.run_id
    finally:
        conn.close()


def _launch(jobs: list[_Job], concurrency: int) -> list[str]:
    """Run the window jobs, at most ``concurrency`` at a time, and return their run ids in order.

    ``concurrency <= 1`` runs them in this process. A job that raises takes the pass down. Every job
    must use one interpreter: the Parquet writer stamps its pyarrow build into the file, so a second
    venv changes the bytes and the mirror hash."""
    if concurrency <= 1:
        return [_run_window(job) for job in jobs]
    with ProcessPoolExecutor(max_workers=concurrency) as pool:
        return list(pool.map(_run_window, jobs))


def split_spec(spec: str, flag: str) -> tuple[str, str]:
    """``dial=rest`` -> ``(dial, rest)``. One parser for ``--grid``, ``--ladder`` and the per-ladder
    pre-registration overrides, so they cannot drift on what counts as a well-formed spec."""
    if "=" not in spec:
        raise OverlayError(f"{flag} expects dial=... (got {spec!r})")
    name, raw = spec.split("=", 1)
    if not name.strip():
        raise OverlayError(f"{flag} expects a dial name before the '=' (got {spec!r})")
    return name.strip(), raw


def parse_slice(raw: str | None, flag: str) -> tuple[str, str] | None:
    """``attr=value`` -> the slice, or ``None``. Validated for SHAPE here and for MEANING on the `Ladder`
    (``pooled.SLICE_KEYS``), so a library caller cannot skip the check by not using the CLI."""
    if raw is None:
        return None
    attr, value = split_spec(raw, flag)
    if not value.strip():
        raise MetricSliceError(f"{flag} expects attr=value with a value (got {raw!r})")
    return (attr, value.strip())


def parse_values(raw: str) -> list[Any]:
    """``--values 30,60,90`` -> typed values. JSON per item, so ints, floats, booleans and quoted strings
    all round-trip; a bare word falls back to a string."""
    out: list[Any] = []
    for piece in raw.split(","):
        piece = piece.strip()
        try:
            out.append(json.loads(piece))
        except json.JSONDecodeError:
            out.append(piece)  # quiet: a bare word is taken as a string
    return out


def sliced_plateau_warning(ladders: Sequence[Ladder], plateau_rule: PlateauRule) -> str | None:
    """A sliced curve has unmeasurable windows by construction, so any rule but
    `strict_measurable_agreement` reports an EMPTY band. The one-line warning, or None."""
    if any(lad.metric_slice for lad in ladders) and plateau_rule != "strict_measurable_agreement":
        return (
            "WARNING: a sliced curve has unmeasurable windows by construction, so --plateau-rule "
            f"{plateau_rule} will report an EMPTY band. Pass --plateau-rule "
            "strict_measurable_agreement to key the band on the windows that could answer."
        )
    return None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="backtest.sweep",
        description=(
            "Sweep one dial (or a grid) across a range over ONE frozen mirror and report the CURVE: "
            "per-point deltas, sub-period sign agreement, and the plateau band. Never a winner."
        ),
    )
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument(
        "--workspace",
        type=UUID,
        default=FOUNDING_WORKSPACE_ID,
        help="the workspace (tenant id) whose cards the pass reads (default: the founding workspace)",
    )
    p.add_argument("--pin", default=None, help="the known_at determinism pin (default: now, UTC)")
    p.add_argument("--dial", default=None, help="the dial to sweep (with --values)")
    p.add_argument("--values", default=None, help="comma-separated values for --dial")
    p.add_argument(
        "--grid",
        action="append",
        default=[],
        help=(
            "dial=v1,v2 -- repeatable, for a CARTESIAN variant set producing ONE curve (H3's "
            "on/off/scope comparison). Not the same thing as --ladder."
        ),
    )
    p.add_argument(
        "--ladder",
        action="append",
        default=[],
        help=(
            "dial=v1,v2,... -- repeatable, ONE CURVE PER LADDER in a single pass. Every ladder shares one "
            "mirror export, one pass id and ONE BASELINE: the production default appears in every ladder "
            "and is deduplicated by config_hash ACROSS them, so it is measured once per window rather "
            "than once per dial. MEASURED cost of not doing that: six separate sweeps re-ran their own "
            "baseline -- 45 redundant runs and five redundant exports, about 1.1 h of a 6.5 h pass."
        ),
    )
    p.add_argument(
        "--overlay-ladder",
        action="append",
        default=[],
        metavar="PATH",
        help=(
            "a JSON array of flat overlays (the --config format), one per point -- repeatable, ONE CURVE "
            "PER FILE, in the same pass as any --ladder (one mirror, one pass id, one shared baseline). "
            "For a family whose dials move TOGETHER, which dial=v1,v2 cannot express: F4's unit and "
            "session count are refused one without the other, so every point sets both and the baseline "
            "is the point that sets the unit back to calendar. The curve's dials are the union of the "
            "points' keys; --ladder-hypothesis / -decision-rule / -metric-slice key on the first of them."
        ),
    )
    p.add_argument(
        "--ladder-hypothesis",
        action="append",
        default=[],
        metavar="DIAL=TEXT",
        help=(
            "override the pass's --hypothesis for ONE ladder's curve. The RUNS always carry the pass's "
            "text and must: the baseline run belongs to every curve at once and cannot carry six "
            "different hypotheses. This rides the curve file, which is what a dial's result is quoted "
            "from."
        ),
    )
    p.add_argument(
        "--metric-slice",
        default=None,
        metavar="ATTR=VALUE",
        help=(
            "read THIS curve on one algorithm slice, e.g. key1_source=ratified_catalyst. For "
            "--dial/--grid; use --ladder-metric-slice with --ladder. A dial that touches a small family "
            "cannot move a median over the whole pool -- MEASURED on phase 1, the 46 catalyst-keyed "
            "episodes of 2614 can shift the pooled median by at most 0.995 pp however far they move. "
            "A SLICED CURVE IS A NEW PRE-REGISTERED HYPOTHESIS: say so in --hypothesis."
        ),
    )
    p.add_argument(
        "--ladder-metric-slice",
        action="append",
        default=[],
        metavar="DIAL=ATTR=VALUE",
        help=(
            "slice ONE ladder's curve (see --metric-slice), e.g. "
            "ratified_catalyst_horizon_days=key1_source=ratified_catalyst. Per-ladder and never "
            "pass-wide, because the family a dial can touch is the dial's own: slicing six curves on one "
            "family would measure five dials on episodes they cannot reach."
        ),
    )
    p.add_argument(
        "--ladder-decision-rule",
        action="append",
        default=[],
        metavar="DIAL=TEXT",
        help="override the pass's --decision-rule for ONE ladder's curve (see --ladder-hypothesis)",
    )
    p.add_argument(
        "--resume",
        default=None,
        metavar="PASS_ID",
        help=(
            "continue an interrupted pass: skip every (config, window) already registered under this "
            "pass id WITH readable outcomes, re-run the rest, and assemble the curves from the union. "
            "The nulls draw identically because the seed IS the pass id. NOTE: the dead pass's completed "
            "runs already count as trials in the registry and resume does not mint new ones -- which is "
            "exactly why it is the cheaper recovery."
        ),
    )
    p.add_argument(
        "--window-days",
        type=int,
        default=DEFAULT_WINDOW_DAYS,
        help=(
            f"tile [--start, --end] into disjoint windows of at most this many days (default "
            f"{DEFAULT_WINDOW_DAYS}). THE WINDOW IS THE UNIT OF WORK: each point is run once per window, "
            "its metric is pooled across them and its delta is recomputed on each -- so sign agreement is "
            "agreement across genuinely separate measurements rather than across slices of one run. A "
            "window job that dies also costs ~90 s rather than an hour."
        ),
    )
    p.add_argument(
        "--concurrency",
        type=int,
        default=None,
        help=(
            "how many window jobs run at once (default: this box's measured ceiling, 2). Each job is a "
            "whole backtest.run whose replay phase may itself fan out, and MEASURED usable parallelism "
            "here is ~2.8 cores -- a pass that saturates its box measures contention as well as dials."
        ),
    )
    p.add_argument("--hypothesis", required=True, help="pre-registration: what this sweep tests")
    p.add_argument("--decision-rule", required=True, help="what result would change your mind")
    p.add_argument(
        "--workers",
        type=int,
        default=1,
        help=(
            "replay N theses in parallel WITHIN each sweep point (B5b). The points themselves stay "
            "sequential: they share one mirror and one Postgres, so running two points at once would "
            "contend for both while the wall clock is already bounded by the largest thesis."
        ),
    )
    p.add_argument(
        "--null-draws",
        type=int,
        default=DEFAULT_DRAWS,
        help=(
            "K null draws per episode, PER POINT (B4). A sweep pays this for every point, and the "
            "curve is read off the pooled metric rather than off the nulls, so a wide sweep is a "
            "reasonable place to lower it -- MEASURED: the nulls cost 269 s against 18 s of replay "
            "on a one-week window at K=10, because each timing draw prices the whole basket for its "
            "own benchmark window."
        ),
    )
    p.add_argument(
        "--clock",
        choices=("record", "public"),
        default=None,
        help=(
            "which clock the ONE shared mirror is exported on; every point of the sweep inherits it "
            "(see backtest.run --clock). A record sweep and a public sweep are different experiments "
            "and are never one curve. Default: record — or, with --mirror-dir, THAT MIRROR'S clock, "
            "because the clock is a property of the tape; passing one that disagrees is refused."
        ),
    )
    p.add_argument(
        "--mirror-dir",
        default=None,
        help=(
            "sweep an EXISTING frozen mirror instead of exporting one. One tape, many passes: a later "
            "pass then runs on the earlier one's exact bytes and the two are comparable artifact for "
            "artifact, not merely through a shared pin. The clock is inherited, the hash is recorded on "
            "every run and on every curve, and the export is skipped. Without it, a pass that would "
            "overwrite an existing mirror is REFUSED rather than allowed to strand the runs that cite it."
        ),
    )
    p.add_argument(
        "--plateau-rule",
        choices=("strict_sign_agreement", "strict_measurable_agreement", "sign_agreement"),
        default=DEFAULT_PLATEAU_RULE,
        help=(
            "which cross-window agreement the plateau BAND is keyed on (default "
            "strict_sign_agreement: every window moved the same way, none unchanged and none "
            "unmeasurable). `strict_measurable_agreement` is the same test over the windows that COULD "
            "answer -- the rule a SLICED pass needs, because strict-over-all is unsatisfiable by "
            "construction on a small family. `sign_agreement` is the pre-2026-09-18 rule, kept so a "
            "finished pass can be re-read under the rule it was registered on. ALL THREE fields are "
            "reported on every point whichever is chosen, none is ever rewritten, and the report records "
            "which one its band used."
        ),
    )
    p.add_argument("--regime", default=None)
    p.add_argument("--out-root", default=None)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    curves = args.ladder or args.overlay_ladder
    if curves and (args.dial or args.grid):
        print(
            "ERROR: --ladder / --overlay-ladder is a set of CURVES (one per dial or file) and "
            "--dial/--grid is ONE curve; pass one or the other, not both",
            file=sys.stderr,
        )
        return 2
    if curves and args.metric_slice:
        # Refused rather than applied pass-wide: the family a dial can touch is the dial's own, so one
        # slice over six curves would measure five of them on episodes they cannot reach and report the
        # resulting flat line as a finding.
        print(
            "ERROR: --metric-slice is for ONE curve (--dial/--grid); with --ladder use "
            "--ladder-metric-slice DIAL=ATTR=VALUE, once per curve that needs it",
            file=sys.stderr,
        )
        return 2
    try:
        ladders = _ladders_from_args(args)
    except (OverlayError, MetricSliceError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)  # quiet: printed to the operator, with exit code 2
        return 2
    if not ladders:
        print(
            "ERROR: nothing to sweep -- pass --ladder / --overlay-ladder, or --dial/--values, or --grid",
            file=sys.stderr,
        )
        return 2

    if warning := sliced_plateau_warning(ladders, args.plateau_rule):
        print(warning, file=sys.stderr)

    pin = datetime.fromisoformat(args.pin) if args.pin else datetime.now(timezone.utc)
    if pin.tzinfo is None:
        pin = pin.replace(tzinfo=timezone.utc)

    conn = connect()
    try:
        reports = run_pass(
            conn,
            ladders=ladders,
            pin=pin,
            hypothesis=args.hypothesis,
            decision_rule=args.decision_rule,
            windows=tile(
                date.fromisoformat(args.start), date.fromisoformat(args.end), args.window_days
            ),
            concurrency=(
                args.concurrency if args.concurrency is not None else default_concurrency()
            ),
            regime=args.regime,
            workers=args.workers,
            null_draws=args.null_draws,
            clock=args.clock,
            root=args.out_root,
            resume=args.resume,
            plateau_rule=args.plateau_rule,
            mirror_dir=args.mirror_dir,
            workspace=args.workspace,
        )
    finally:
        conn.close()

    root_path = Path(args.out_root or store.DEFAULT_ROOT)
    kept = [write_curve(r, root_path) for r in reports]
    # `sweep.json` keeps its shape and holds the LAST curve of the pass -- latest-only, unchanged, so the
    # /backtest sweep view renders exactly as before. Every curve of the pass is named in each report's
    # `pass_curves`, and each is kept under `sweeps/<pass_id>-<dial>.json` where nothing overwrites it.
    path = root_path / SWEEP_NAME
    path.write_text(reports[-1].model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    print(
        f"pass {reports[-1].pass_id}: {len(reports)} curve(s) over {len(reports[-1].windows)} "
        f"window(s) on the {reports[-1].clock} clock at concurrency {reports[-1].concurrency}"
        + (f" (resumed {args.resume})" if args.resume else "")
    )
    for report, keep in zip(reports, kept, strict=True):
        sliced = (
            f" ON SLICE {report.metric_slice} (every n below is the slice's);"
            if report.metric_slice
            else ""
        )
        print(f"  {report.dial_names} -> {len(report.points)} point(s);{sliced} kept at {keep}")
        for p in report.points:
            mark = "=" if p.is_baseline else ("~" if p.sign_agreement else " ")
            shared = " (shared runs)" if p.runs_shared else ""
            print(
                f"    {mark} {p.dials} n={p.n_scored:4d} metric={p.metric} "
                f"delta={p.delta_vs_baseline} windows={p.window_deltas}{shared}"
            )
            # ASCII only -- this goes to a cp1252 console. The status line prints even when the two
            # agreement fields agree, because the thing worth seeing is WHICH windows an agreement rests
            # on: a curve that "agrees" on two unmeasurable windows reads identically without it.
            if p.window_status:
                print(
                    f"        windows {' '.join(STATUS_MARK[st] for st in p.window_status)}"
                    f"  agreement: pre-registered={p.sign_agreement} "
                    f"strict={p.strict_sign_agreement} "
                    f"strict-measurable={p.strict_measurable_agreement}"
                    + (f" ({p.n_unmeasurable} unmeasurable)" if p.n_unmeasurable else "")
                )
        print(
            f"    plateau (indices, a BAND not a pick, keyed on {report.plateau_rule}): "
            f"{report.plateau}"
        )
    print(f"  latest curve also at {path}")
    return 0


def write_curve(report: SweepReport, root: Path) -> Path:
    """Keep one curve under ``sweeps/``, named by pass, dials and slice, where the next pass cannot
    overwrite it (``sweep.json`` is latest-only)."""
    # The slice is part of the NAME because a pass can legitimately carry the same dial twice -- once
    # pooled and once sliced -- and those are two different measurements that must not overwrite each
    # other. Sanitized rather than trusted: the label reaches the filesystem.
    tail = "".join(c if c.isalnum() or c in "._-" else "_" for c in report.metric_slice)
    keep = (
        root
        / "sweeps"
        / f"{report.pass_id}-{'-'.join(report.dial_names) or 'grid'}{'-' + tail if tail else ''}.json"
    )
    keep.parent.mkdir(parents=True, exist_ok=True)
    keep.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    return keep


def _ladders_from_args(args: argparse.Namespace) -> list[Ladder]:
    """The pass's curves, from either front door.

    ``--ladder`` is one curve per dial and ``--overlay-ladder`` one per file; both may share a pass.
    ``--dial``/``--grid`` is one curve over a cartesian variant set. Unknown dials fail here, before
    the mirror export.
    """
    overrides = {
        "hypothesis": dict(
            split_spec(spec, "--ladder-hypothesis") for spec in args.ladder_hypothesis
        ),
        "decision_rule": dict(
            split_spec(spec, "--ladder-decision-rule") for spec in args.ladder_decision_rule
        ),
    }
    slices = {
        dial: parse_slice(rest, "--ladder-metric-slice")
        for dial, rest in (
            split_spec(spec, "--ladder-metric-slice") for spec in args.ladder_metric_slice
        )
    }
    ladders: list[Ladder] = []
    # `getattr`: a library caller may hand in a Namespace built before the flag existed
    overlay_ladders: list[str] = getattr(args, "overlay_ladder", None) or []
    if args.ladder or overlay_ladders:
        for spec in args.ladder:
            name, raw = split_spec(spec, "--ladder")
            values = parse_values(raw)
            apply_overlay({name: values[0]})  # unknown dial -> OverlayError, before any work
            ladders.append(
                Ladder(
                    dial_names=[name],
                    variants=[{name: v} for v in values],
                    hypothesis=overrides["hypothesis"].get(name, args.hypothesis),
                    decision_rule=overrides["decision_rule"].get(name, args.decision_rule),
                    metric_slice=slices.get(name),
                )
            )
        for path in overlay_ladders:
            # every point validated -> OverlayError, before any work
            points = load_overlay_ladder(path)
            names = sorted({dial for point in points for dial in point})
            key = names[0]
            ladders.append(
                Ladder(
                    dial_names=names,
                    variants=points,
                    hypothesis=overrides["hypothesis"].get(key, args.hypothesis),
                    decision_rule=overrides["decision_rule"].get(key, args.decision_rule),
                    metric_slice=slices.get(key),
                )
            )
        unknown = set(overrides["hypothesis"]) | set(overrides["decision_rule"]) | set(slices)
        unknown -= {lad.dial_names[0] for lad in ladders}
        if unknown:
            raise OverlayError(
                f"per-ladder pre-registration given for dial(s) with no --ladder: {sorted(unknown)}"
            )
        return ladders

    grid: dict[str, list[Any]] = {}
    if args.dial:
        if not args.values:
            raise OverlayError("--dial requires --values")
        grid[args.dial] = parse_values(args.values)
    for spec in args.grid:
        name, raw = split_spec(spec, "--grid")
        grid[name] = parse_values(raw)
    if not grid:
        return []
    for name, values in grid.items():
        apply_overlay({name: values[0]})
    return [
        Ladder(
            sorted(grid),
            variants(grid),
            args.hypothesis,
            args.decision_rule,
            metric_slice=parse_slice(args.metric_slice, "--metric-slice"),
        )
    ]


def cfg_for(dials: dict[str, Any]) -> CallConfig:
    """The variant config for one point — exposed so a test can assert the read bounds move with it."""
    return apply_overlay(dials)


if __name__ == "__main__":
    raise SystemExit(main())
