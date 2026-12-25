"""Put fresh vendor bars on the split list's scale before the restatement compare. Pure.

For a bar before a split in force, fresh/stored reads the vendor's scale: lacking listed splits
is scaled up; a doubled split or wrong factor is divided back; anything else passes. A run is
scaled only when proven (store continuous at a local edge, ``boundary`` agreeing,
``RUN_MATCH_SHARE`` matching). A split's first night rescales a raw pre-split history. Bars on or
after the last split are untouched.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from itertools import combinations
from statistics import median

from domain.splits import STATUS_CONFIRMED, ListedSplit

# A fresh bar's scale relative to the stored one is read within x1.25 of a candidate ratio (the band the
# split-tape diagnosis used) — narrowed to half the log-distance to the nearest OTHER candidate, so two
# candidates never share a bar.
SCALE_BAND = 1.25
# Below this factor a step is not readable on the tape (a 20% day is ordinary on these names): a split's first
# session, or a run edge, that small is UNREADABLE — never taken as either state.
BOUNDARY_MIN_FACTOR = 1.8
# The levels either side of a first session (or a run edge): medians of up to this many bars, beside the 1-bar
# step across it.
BOUNDARY_BARS = 5
# A run edge is read only LOCALLY: at most this many bars (in the store's or the vendor's series)
# between its two sides. A serial reverse splitter's price can fall by about k between its splits,
# so a step read across months says nothing about a scale.
EDGE_MAX_GAP = 2
# A bar the store does not hold (a hole, a pre-split tail bar on a first night) is read against a decided
# neighbor at most this many sessions away in the vendor's own series, or left as served.
NEIGHBOR_MAX_SESSIONS = 2
# The first-night application needs a split of at least x3 either way, beyond a genuine split-day
# move.
FIRST_NIGHT_MIN_FACTOR = 3.0
# Vendor noise: two vendors' closes, the vendor's own factor rounding. A scaled bar "equals" the
# stored one within this.
VENDOR_NOISE = 0.03
# A proven run: at least this share of its bars equal the store once scaled (the rest land through T6 as
# corrections on the proven scale).
RUN_MATCH_SHARE = 0.9
# A mis-factor: at least this many same-scale overlap bars in one segment, 90% of them agreeing within half a
# percent on one residual ratio that is beyond vendor noise. The 10% slack lets a genuine one-bar correction
# in the segment pass through T6 instead of costing the whole repair.
MISFACTOR_MIN_BARS = 5
MISFACTOR_AGREE = 0.005
MISFACTOR_SHARE = 0.9
MISFACTOR_NOISE = VENDOR_NOISE

STORE_RAW = "raw"  # the store's pre-split run lacks the split at its first session
STORE_CONTINUOUS = "continuous"  # the store is flat across the first session: it carries the split
STORE_UNREADABLE = (
    "unreadable"  # neither can be told (too small a factor, a genuine move as big as the split,
)
# a split-sized price step without the inverse volume move, missing bars) — never read as either

REASON_VENDOR_RAW = "vendor_raw"
REASON_VENDOR_DOUBLED = "vendor_doubled"
REASON_MIS_FACTORED = "mis_factored"
REASON_FIRST_NIGHT = "first_night"
# a protected Massive.com bar rescaled from the store (``protected_scale``), counted under this key in the
# price leg's per-reason counts
REASON_PROTECTED = "protected"
# not a rescale: a hole left as served beside a rescaled neighbor (``Normalized.as_served``), counted under this
# key in the price leg's per-reason counts
REASON_HOLE_AS_SERVED = "hole_as_served"
# the reasons that DIVIDE BACK a vendor's bar — the exceptions the pass summary names per name (and logs at
# WARNING) when they CHANGE from the last pass; a first night is always named. vendor_raw, the steady absorb
# of a vendor still serving the unadjusted basis, is counted in the totals line only
DIVIDE_BACK_REASONS = frozenset({REASON_VENDOR_DOUBLED, REASON_MIS_FACTORED})

# why pre-split bars were left as served without their scale being settled (``ScaleUnread.why``)
UNREAD_FIRST_PULL = "first_pull"  # a first history that lacks the split, not safe to rescale
UNREAD_UNPROVEN = "unproven"  # off the store by a split-sized ratio nothing proves
UNREAD_NO_NEIGHBOR = "no_neighbor"  # new to the store, no decided bar near enough to read against


@dataclass(frozen=True)
class ScaleUnread:
    """Bars before ``split`` left as served, their scale not settled: a report, never a decision. ``why`` is
    one of ``UNREAD_*``."""

    why: str
    split: ListedSplit
    first: date
    last: date
    bars: int


@dataclass(frozen=True)
class Guard:
    """A split in force whose stored tape is not yet known to carry it: tonight is its first night (the store
    holds no bar on or after its first session), or the store reads RAW at it. Every pre-split write of such a
    company is all-or-nothing (``split_guard.judge``, the price leg)."""

    split: ListedSplit
    first_night: bool
    state: str


@dataclass
class Normalized:
    """What ``normalize`` did: the fresh bars (normalized where needed) and a count per reason.
    ``first_night`` names the splits applied to the stored history for the first time tonight, only
    when one moved at least one bar; a vendor re-basing its own history is not one.
    """

    bars: list[dict]
    scaled: dict[str, int] = field(default_factory=dict)
    first_night: list[str] = field(default_factory=list)
    # holes / pre-split tail bars left AS SERVED although the neighbor they were read against was
    # rescaled (judged already on the store's scale, or no volume to judge by) — counted, never
    # silent; not part of ``total`` (nothing was rescaled)
    as_served: int = 0
    # the first night's WHOLE-COMPANY half: a stored pre-split bar the vendor did not serve tonight (a null
    # close, a date older than its window) -> the factor its stored bar is multiplied by (prices x, volume /).
    # The price leg rescales the STORED bar in the same pass, or nothing at all
    from_store: dict[date, float] = field(default_factory=dict)
    # the splits the first night applies to the whole stored history
    applied: tuple[ListedSplit, ...] = ()
    # the fresh bars the first night rescaled (``scaled[first_night]`` counts them)
    ours: set[date] = field(default_factory=set)
    # the splits whose pre-split writes are all-or-nothing tonight (``Guard``)
    guard: list[Guard] = field(default_factory=list)
    # the bars left as served although their scale could not be settled, per split and reason
    scale_unread: list[ScaleUnread] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(self.scaled.values())


def _log(x: float) -> float:
    return math.log(x)


def _scale(bar: Mapping, c: float) -> dict:
    """``bar`` with prices x ``c`` and volume / ``c`` (a missing field stays missing)."""
    out = dict(bar)
    for f in ("open", "high", "low", "close"):
        if out.get(f) is not None:
            out[f] = float(out[f]) * c
    if out.get("volume") is not None:
        out["volume"] = float(out["volume"]) / c
    return out


def _num(x: object) -> float | None:
    return None if x is None else float(x)  # stored numerics arrive as Decimal


def _steps(cb: Sequence[float], ca: Sequence[float]) -> tuple[float, float]:
    """The log step across a boundary: ``(1-bar, 5-bar)`` — the last close before against the first after, and
    the medians of the closes either side (each oldest first)."""
    return _log(ca[0] / cb[-1]), _log(median(ca) / median(cb))


def _flat(cb: Sequence[float], ca: Sequence[float], lk: float) -> bool:
    """CONTINUOUS across a boundary for a factor ``exp(lk)``: the 1-bar AND the 5-bar step are both
    under half of it (in log terms). The 1-bar step is sharp where a name trends for days after a
    split; the 5-bar one keeps a single odd print from deciding."""
    one, five = _steps(cb, ca)
    half = 0.5 * abs(lk)
    return abs(one) < half and abs(five) < half


def boundary(
    stored: Mapping[date, Mapping],
    tail: Sequence[Mapping],
    split: ListedSplit,
) -> tuple[str, bool]:
    """``(state, first_night)`` of the stored tape at ``split``'s first session, comparing up to
    ``BOUNDARY_BARS`` bars each side (after: the fresh ``tail`` on a first night). ``STORE_RAW``:
    the 5-bar step is within half of k of k, volume not the same way. ``STORE_CONTINUOUS``: both
    steps under half of k. ``STORE_UNREADABLE``: anything else; never read as either.
    """
    s = split.effective_date
    lk = _log(float(split.factor))
    before = [stored[d] for d in sorted(d for d in stored if d < s)][-BOUNDARY_BARS:]
    after_dates = sorted(d for d in stored if d >= s)
    first_night = not after_dates
    after = (
        [stored[d] for d in after_dates[:BOUNDARY_BARS]]
        if after_dates
        else sorted((b for b in tail if b["d"] >= s), key=lambda b: b["d"])[:BOUNDARY_BARS]
    )
    if abs(lk) < _log(BOUNDARY_MIN_FACTOR) or not before or not after:
        return STORE_UNREADABLE, first_night
    cb = [c for b in before if (c := _num(b.get("close")))]
    ca = [c for b in after if (c := _num(b.get("close")))]
    if not cb or not ca:
        return STORE_UNREADABLE, first_night
    _, five = _steps(cb, ca)
    if abs(five - lk) < 0.5 * abs(lk):
        vb = [v for b in before if (v := _num(b.get("volume")))]
        va = [v for b in after if (v := _num(b.get("volume")))]
        if vb and va and _log(median(va) / median(vb)) * lk >= 0:
            # a split-sized price step, the volume not the other way
            return STORE_UNREADABLE, first_night
        return STORE_RAW, first_night
    if _flat(cb, ca, lk):
        return STORE_CONTINUOUS, first_night
    return STORE_UNREADABLE, first_night


def guards(stored: Mapping[date, Mapping], in_force: Sequence[ListedSplit]) -> list[Guard]:
    """The guarded splits of a stored tape on a pull that brings no bar to normalize."""
    reads = [(s, *boundary(stored, (), s)) for s in in_force]
    return [Guard(s, first, st) for s, st, first in reads if first or st == STORE_RAW]


def _clean_run(closes: Sequence[float], factor: float) -> bool:
    """No adjacent step the size of ``factor`` (within ``SCALE_BAND``, either way): the run carries
    no bar already on the split's scale, so rescaling it cannot double one. A big move of another
    size does not count."""
    lk = abs(_log(factor))
    return all(abs(abs(_log(b / a)) - lk) > _log(SCALE_BAND) for a, b in zip(closes, closes[1:]))


def _candidates(
    ahead: Sequence[int], factors: Sequence[float]
) -> list[tuple[float, tuple[int, ...], int]]:
    """``(ratio, splits, sign)``: the vendor relative to the store LACKS (sign -1, ratio 1/K) or CARRIES EXTRA
    (sign +1, ratio K) the splits ``splits`` (up to three of them), K their product; plus the same scale
    (ratio 1, sign 0)."""
    out: list[tuple[float, tuple[int, ...], int]] = [(1.0, (), 0)]
    idx = sorted(ahead)
    for r in range(1, min(len(idx), 3) + 1):
        for c in combinations(idx, r):
            k = math.prod(factors[j] for j in c)
            out.append((1.0 / k, c, -1))
            out.append((k, c, +1))
    return out


def _read(ratio: float, cands: Sequence[tuple[float, tuple[int, ...], int]]):
    """The candidate a fresh / stored ratio reads as, or None: the nearest in log terms, within ``SCALE_BAND``
    and within half the distance to the next-nearest distinct candidate."""
    lr = _log(ratio)
    ranked = sorted(cands, key=lambda c: abs(lr - _log(c[0])))
    best = ranked[0]
    dist = abs(lr - _log(best[0]))
    others = [
        abs(_log(c[0]) - _log(best[0]))
        for c in ranked[1:]
        if abs(_log(c[0]) - _log(best[0])) > 1e-9
    ]
    gap = min(others) if others else math.inf
    return best if dist <= min(_log(SCALE_BAND), gap / 2) else None


def _scale_unread(unread: Mapping[date, str], splits: Sequence[ListedSplit]) -> list[ScaleUnread]:
    """``unread`` (a pre-split date -> why) as one entry per next split and reason, oldest split first."""
    groups: dict[tuple[int, str], list[date]] = {}
    for d in sorted(unread):
        after = sum(1 for s in splits if s.effective_date <= d)
        groups.setdefault((after, unread[d]), []).append(d)
    return [
        ScaleUnread(why, splits[j], days[0], days[-1], len(days))
        for (j, why), days in sorted(groups.items())
    ]


def _first_pull(fresh: Sequence[Mapping], splits: Sequence[ListedSplit]) -> Normalized:
    """The store holds nothing yet: a split in force whose pre-split history the vendor serves decisively RAW
    (``boundary`` on the vendor's own series, x3 or more, one clean run before it) is applied to it.
    """
    factors = [float(s.factor) for s in splits]
    by_d = {b["d"]: b for b in fresh}
    out = Normalized(bars=[])
    apply = []
    for j, s in enumerate(splits):
        pre = sorted(d for d in by_d if d < s.effective_date)
        closes = [c for d in pre if (c := _num(by_d[d].get("close")))]
        if (
            not pre
            or abs(_log(factors[j])) < _log(FIRST_NIGHT_MIN_FACTOR)
            or not _clean_run(closes, factors[j])
        ):
            if boundary(by_d, (), s)[0] == STORE_RAW:
                out.scale_unread.append(
                    ScaleUnread(UNREAD_FIRST_PULL, s, pre[0], pre[-1], len(pre))
                )
            continue  # quiet: reported above when the history lacks the split; else nothing to rescale
        st, _ = boundary(by_d, (), s)  # the vendor's own pre- and post-split bars
        if st == STORE_RAW:
            apply.append(j)
    result = []
    for b in sorted(fresh, key=lambda b: b["d"]):
        c = math.prod(factors[j] for j in apply if b["d"] < splits[j].effective_date)
        if abs(c - 1.0) > 1e-12:
            result.append(_scale(b, c))
            out.scaled[REASON_FIRST_NIGHT] = out.scaled.get(REASON_FIRST_NIGHT, 0) + 1
        else:
            result.append(dict(b))
    out.bars = result
    out.first_night = [f"{splits[j].label} {splits[j].effective_date.isoformat()}" for j in apply]
    return out


@dataclass
class _Run:
    """Consecutive overlap bars (skipping bars that read nothing) with ONE read: the vendor relative to the
    store lacks (``sign`` -1) or carries extra (+1) the splits ``js`` — ``ratio`` the candidate — or is on the
    same scale (0)."""

    ratio: float
    js: tuple[int, ...]
    sign: int
    dates: list[date]


_EDGE_FLAT = "flat"  # the store is continuous across the edge: the step is the vendor's
_EDGE_STEP = "step"  # the store itself steps there: the vendor may be the continuous one
_EDGE_UNREAD = "unread"  # too small a change, or not local


def normalize(
    fresh: Sequence[Mapping],
    stored: Mapping[date, Mapping],
    in_force: Sequence[ListedSplit],
) -> Normalized:
    """Normalize a fresh vendor pull onto the list's scale for every split in force (module docstring).

    ``fresh`` — the settled vendor bars (``d`` / OHLCV dicts); ``stored`` — the latest stored version per date
    (``close`` / ``volume``, as ``eod_loader.stored_bars`` returns them); ``in_force`` — the splits in force on
    the pass's market day (``domain.splits.applicable``)."""
    splits = sorted(in_force, key=lambda s: s.effective_date)
    if not splits or not fresh:
        return Normalized(bars=[dict(b) for b in fresh])
    if not stored:
        last = splits[-1].effective_date
        if not any(b["d"] < last for b in fresh):
            return Normalized(bars=[dict(b) for b in fresh])
        return _first_pull(fresh, splits)
    last = splits[-1].effective_date
    factors = [float(s.factor) for s in splits]
    last_stored = max(stored)
    tail = [b for b in fresh if b["d"] > last_stored]
    fresh_dates = {b["d"] for b in fresh}
    served = {b["d"] for b in fresh if _num(b.get("close"))}
    state: dict[int, str] = {}
    # the store holds no bar on or after the split's first session yet (``boundary``'s first night)
    first_of: dict[int, bool] = {}
    apply_first: set[int] = set()
    guard: list[Guard] = []
    for j, s in enumerate(splits):
        st, first = boundary(stored, tail, s)
        state[j], first_of[j] = st, first
        if first or st == STORE_RAW:
            guard.append(Guard(s, first, st))
        if not (
            first and st == STORE_RAW and abs(_log(factors[j])) >= _log(FIRST_NIGHT_MIN_FACTOR)
        ):
            continue  # quiet: not a first night to rescale; a store that reads raw has its Guard above
        # the run the first night rescales: EVERY stored bar before the first session — the ones the pull
        # covers and the ones it does not (a null close, a date older than the vendor's window), so the whole
        # company moves or none of it does
        run = [
            c
            for d in sorted(d for d in stored if d < s.effective_date)
            if (c := _num(stored[d].get("close")))
        ]
        if run and _clean_run(run, factors[j]):
            apply_first.add(j)
    if not any(b["d"] < last for b in fresh) and not apply_first:
        return Normalized(bars=[dict(b) for b in fresh], guard=guard)

    out = Normalized(bars=[], guard=guard, applied=tuple(splits[j] for j in sorted(apply_first)))
    moved: set[int] = set()  # the first-night splits that moved a bar

    def seg(d: date) -> int:
        return sum(1 for s in splits if s.effective_date <= d)

    def ahead(d: date) -> list[int]:
        return [j for j, s in enumerate(splits) if s.effective_date > d]

    def bump(reason: str) -> None:
        out.scaled[reason] = out.scaled.get(reason, 0) + 1

    # --- 1. the read of every overlap bar — including those on/after the last split (same-scale candidates
    # only): the reference the runs' edges are read against
    by_d = {b["d"]: b for b in fresh}
    reads: list[tuple[date, tuple[float, tuple[int, ...], int] | None]] = []
    neighbors: list[Mapping] = (
        []
    )  # holes and pre-split tail bars: read against a fresh neighbor below
    for b in sorted(fresh, key=lambda b: b["d"]):
        d = b["d"]
        prior = stored.get(d)
        fc = _num(b.get("close"))
        sc = _num(prior.get("close")) if prior else None
        if not fc or not sc:
            if d < last:
                neighbors.append(b)
            continue  # quiet: no stored close to compare; a pre-split one is read against a neighbor in part 5
        reads.append((d, _read(fc / sc, _candidates(ahead(d), factors))))

    # --- 2. runs, and which are PROVEN (the module docstring's conditions)
    runs: list[_Run] = []
    for d, hit in reads:
        if hit is None:
            continue  # quiet: matches no listed split, so it joins no run; part 3 still places the bar
        ratio, js, sign = hit
        if runs and (runs[-1].js, runs[-1].sign) == (js, sign):
            runs[-1].dates.append(d)
        else:
            runs.append(_Run(ratio, js, sign, [d]))
    series = sorted(set(stored) | fresh_dates)
    s_close = {d: c for d in stored if (c := _num(stored[d].get("close")))}
    s_dates = sorted(s_close)

    def edge(a: _Run, b: _Run) -> str:
        lk = _log(b.ratio / a.ratio)  # the read changes by this across the edge
        if abs(lk) < _log(BOUNDARY_MIN_FACTOR):
            return _EDGE_UNREAD
        x, y = a.dates[-1], b.dates[0]
        if bisect_left(series, y) - bisect_right(series, x) > EDGE_MAX_GAP:
            return _EDGE_UNREAD
        cb = [s_close[d] for d in s_dates[: bisect_right(s_dates, x)][-BOUNDARY_BARS:]]
        ca = [s_close[d] for d in s_dates[bisect_left(s_dates, y) :][:BOUNDARY_BARS]]
        return _EDGE_FLAT if cb and ca and _flat(cb, ca, lk) else _EDGE_STEP

    def tail_edge(r: _Run) -> str | None:
        """The edge of a final "lacking" run against the vendor's post-split tail, or None when
        there is none to read. Needs every split after the run on its first night and read
        CONTINUOUS by ``boundary``; compares the stored closes against the tail, local by
        ``EDGE_MAX_GAP``.
        """
        x = r.dates[-1]
        if r.sign >= 0 or r.js != tuple(ahead(x)):
            return None
        if not all(first_of[j] and state[j] == STORE_CONTINUOUS for j in r.js):
            return None
        s_new = max(splits[j].effective_date for j in r.js)
        after = [
            (b["d"], c)
            for b in sorted(tail, key=lambda b: b["d"])
            if b["d"] >= s_new and (c := _num(b.get("close")))
        ][:BOUNDARY_BARS]
        if not after:
            return None
        lk = _log(1.0 / r.ratio)  # the read changes from the run's to the same scale
        if abs(lk) < _log(BOUNDARY_MIN_FACTOR):
            return _EDGE_UNREAD
        if bisect_left(series, after[0][0]) - bisect_right(series, x) > EDGE_MAX_GAP:
            return _EDGE_UNREAD
        cb = [s_close[d] for d in s_dates[: bisect_right(s_dates, x)][-BOUNDARY_BARS:]]
        ca = [c for _, c in after]
        return _EDGE_FLAT if cb and _flat(cb, ca, lk) else _EDGE_STEP

    proven: dict[date, tuple[float, str]] = {}
    spans: list[tuple[date, date, float, str]] = (
        []
    )  # each proven run: first / last date, factor, reason
    unread_runs: list[_Run] = []  # off the store's scale, and nothing proves which side is right
    for i, r in enumerate(runs):
        if r.sign == 0:
            continue  # quiet: already on the store's scale, nothing to prove
        if any(state[j] == STORE_RAW for j in r.js):
            continue  # quiet: the store itself lacks the split, and its Guard judges the write
        if r.sign > 0 and any(state[j] != STORE_CONTINUOUS for j in r.js):
            # "twice" needs the store positively carrying each split it names
            unread_runs.append(r)
            continue
        edges = ([edge(runs[i - 1], r)] if i else []) + (
            [edge(r, runs[i + 1])] if i + 1 < len(runs) else []
        )
        if i + 1 == len(runs) and (t_edge := tail_edge(r)) is not None:
            # a first night: the vendor's post-split tail is the run's next neighbour
            edges.append(t_edge)
        if _EDGE_FLAT not in edges or _EDGE_STEP in edges:
            unread_runs.append(r)
            continue
        c = 1.0 / r.ratio
        match = sum(
            1
            for d in r.dates
            if abs(_log(float(by_d[d]["close"]) * c / s_close[d])) <= _log(1 + VENDOR_NOISE)
        )
        if match < RUN_MATCH_SHARE * len(r.dates):
            unread_runs.append(r)
            continue
        reason = REASON_VENDOR_RAW if r.sign < 0 else REASON_VENDOR_DOUBLED
        for d in r.dates:
            proven[d] = (c, reason)
        spans.append((r.dates[0], r.dates[-1], c, reason))

    # --- 3. per bar: the proven scale, then the first night's factor
    decided: dict[date, float] = {}  # d -> the factor the bar is multiplied by (1.0 = as served)
    reasons: dict[date, str] = {}
    for d, hit in reads:
        if d >= last:
            continue  # quiet: on or after the last split, where the vendor's bar is taken as served
        c, reason = proven.get(d, (1.0, None))
        if hit is None:
            # a correction too big to read (beyond the band) INSIDE a proven run: it was served on the run's
            # scale like its neighbors, so it takes the run's factor and lands as a correction on the store's
            # scale — never as a one-bar raw-scale island
            inside = next(((sc, sr) for a, z, sc, sr in spans if a < d < z), None)
            if inside is not None:
                c, reason = inside
        if hit is not None:
            _, js, sign = hit
            # the first night: the store's run lacks the new split, so the vendor's bar lacks it too unless
            # the read says the vendor carries it — apply it
            first = [j for j in ahead(d) if j in apply_first and not (sign > 0 and j in js)]
            if first:
                c *= math.prod(factors[j] for j in first)
                reason = REASON_FIRST_NIGHT
                moved.update(first)
                out.ours.add(d)
        decided[d] = c
        if reason is not None:
            reasons[d] = reason

    # --- 4. a mis-factor: a segment's SAME-SCALE reads all (90%+) off the store by one ratio m beyond vendor
    # noise, the volume the other way, the NEXT segment agreeing with the store (the offset changes AT this
    # confirmed split, nowhere else) — the vendor applied a different factor; divide it back
    resid: dict[int, list[tuple[date, float, float | None]]] = {}
    for d, hit in reads:
        if hit is None or hit[2] != 0:
            continue  # quiet: not on the store's scale, so it says nothing about a wrong factor
        fb, sb = by_d[d], stored[d]
        fv, sv = _num(fb.get("volume")), _num(sb.get("volume"))
        resid.setdefault(seg(d), []).append(
            (d, float(fb["close"]) / s_close[d], (fv / sv) if (fv and sv) else None)
        )
    for g, rows in resid.items():
        if g >= len(splits) or len(rows) < MISFACTOR_MIN_BARS:
            continue  # quiet: after the last split, or too few bars to prove a wrong factor
        if splits[g].status != STATUS_CONFIRMED or state[g] == STORE_RAW:
            continue  # quiet: only a confirmed split the store carries can show a wrong factor
        m = median(r for _, r, _ in rows)
        agree = sum(1 for _, r, _ in rows if abs(_log(r / m)) <= _log(1 + MISFACTOR_AGREE))
        if agree < MISFACTOR_SHARE * len(rows) or abs(_log(m)) <= _log(1 + MISFACTOR_NOISE):
            continue  # quiet: the bars agree with the store, or share no single ratio
        vr = [v for _, _, v in rows if v]
        if vr and _log(median(vr)) * _log(m) >= 0:
            continue  # quiet: volume moved with price, so it is not a split factor
        nxt = resid.get(g + 1)
        if not nxt or abs(_log(median(r for _, r, _ in nxt))) > _log(1 + MISFACTOR_AGREE):
            continue  # quiet: the offset does not end at this split, so the split did not cause it
        for d, _, _ in rows:
            decided[d] = decided[d] / m
            reasons[d] = REASON_MIS_FACTORED

    # --- 5. a bar the store does not hold yet (a hole the vendor filled, a pre-split tail bar on a first
    # night): its scale is read against a decided neighbor at most NEIGHBOR_MAX_SESSIONS away IN THE
    # VENDOR'S OWN SERIES. A scale change between the two is read only on BOTH tells of a basis: a
    # price ratio reading a factor of x3 or more AND the volume moving the other way by at least
    # half of it; a genuine pump moves price and volume together, and the hole then takes its
    # neighbor's scale. Price alone is not enough: a genuine one-day move can ride on top of the
    # split. A hole judged ALREADY on the store's scale beside a rescaled neighbor, or one with no
    # volume to judge by, is left as served and COUNTED (``Normalized.as_served``).
    f_dates = sorted(fresh_dates)
    pos = {d: i for i, d in enumerate(f_dates)}
    unread_holes: list[date] = []
    for b in neighbors:
        d = b["d"]
        fc = _num(b.get("close"))
        if not fc:
            continue  # quiet: no close, so there is no scale to read
        i = pos[d]
        near_by = [
            x
            for x in f_dates[max(0, i - NEIGHBOR_MAX_SESSIONS) : i + NEIGHBOR_MAX_SESSIONS + 1]
            if x != d and x in decided and seg(x) == seg(d)
        ]
        if not near_by:
            unread_holes.append(d)
            continue
        near = min(near_by, key=lambda x: (abs(pos[x] - i), x))
        nb = by_d[near]
        nc = _num(nb.get("close"))
        c = decided[near]
        if nc:
            hit = _read(fc / nc, _candidates(ahead(d), factors))
            if hit is not None and abs(_log(hit[0])) >= _log(FIRST_NIGHT_MIN_FACTOR):
                fv, nv = _num(b.get("volume")), _num(nb.get("volume"))
                lk = _log(hit[0])
                if not (fv and nv):
                    c = 1.0  # no volume to tell a basis from a pump: as served, counted
                elif _log(fv / nv) * lk < 0 and abs(_log(fv / nv)) >= 0.5 * abs(lk):
                    c = (
                        c / hit[0]
                    )  # price AND volume say a basis change: the hole is on the other scale
                # else: price and volume moved together — a genuine move on the neighbor's scale
        decided[d] = c
        if abs(c - 1.0) > 1e-12:
            reasons[d] = (
                REASON_FIRST_NIGHT if d > last_stored else reasons.get(near, REASON_VENDOR_RAW)
            )
            if reasons[d] == REASON_FIRST_NIGHT:
                out.ours.add(d)
                moved.update(j for j in apply_first if d < splits[j].effective_date)
        elif abs(decided[near] - 1.0) > 1e-12:
            out.as_served += 1

    result: dict[date, dict] = {}
    for b in fresh:
        d = b["d"]
        c = decided.get(d, 1.0)
        if d in reasons and abs(c - 1.0) > 1e-12:
            result[d] = _scale(b, c)
            bump(reasons[d])
        else:
            result[d] = dict(b)
    out.bars = [result[b["d"]] for b in sorted(fresh, key=lambda b: b["d"])]
    # not reported: a few bars off by less than BOUNDARY_MIN_FACTOR (an ordinary correction, which the
    # restatement compare counts), and a bar a first night put on the list's scale
    unread = {
        d: UNREAD_UNPROVEN
        for r in unread_runs
        if abs(_log(r.ratio)) >= _log(BOUNDARY_MIN_FACTOR) or len(r.dates) >= MISFACTOR_MIN_BARS
        for d in r.dates
        if d not in reasons
    }
    unread.update({d: UNREAD_NO_NEIGHBOR for d in unread_holes})
    out.scale_unread = _scale_unread(unread, splits)
    # --- 6. the first night's whole-company half: a stored pre-split bar the vendor did not serve tonight is
    # on the same (raw, proven clean) run as the ones it did, so it takes the same factor — from the STORE
    for d in stored:
        if d in served or not _num(stored[d].get("close")):
            continue  # quiet: served tonight and scaled above, or no close to scale
        js = [j for j in apply_first if d < splits[j].effective_date]
        if js:
            out.from_store[d] = math.prod(factors[j] for j in js)
            moved.update(js)
    out.first_night = [
        f"{splits[j].label} {splits[j].effective_date.isoformat()}" for j in sorted(moved)
    ]
    return out
