"""The price leg's all-or-nothing gate for a split's pre-split writes — pure: no I/O, no clock.

RULE ZERO (the operator's): a flag is always better than a wrong value presented as correct. A pass that moves
part of a company's pre-split history onto a split's scale and leaves the rest on the old one is worse than
moving none of it: the view puts every stored bar on its day's scale assuming the store carries the split
(``domain.splits.on_view_scale``), so the bars left behind read a split-factor off on BOTH sides of the split.
MEASURED on prod, the night of 2026-11-30: a confirmed 1-for-20 whose vendor re-based its own history but served
five sessions null — 26 bars re-versioned, five stayed raw, an island x26 every view read.

WHEN IT RUNS (``judge``). For a company with a ``Guard`` split (``split_normalize``: its first night, or a store
that reads RAW at it), whenever the pass writes any bar dated before the guarded first session — the first
night's own rescale, the vendor's re-base landing through T6/T5, a hole, a correction — and on a first night
whose store reads RAW even when nothing is written (the split NOT applied is named, not left to the audit alone).

THE GATES, on the tape as it would stand after the pass (the stored newest version per date, overlaid with the
pass's writes):

- every guarded split of a readable factor (``BOUNDARY_MIN_FACTOR``) no longer reads ``STORE_RAW`` at its first
  session (``split_normalize.boundary``) — the split is on the tape;
- when the pass writes pre-split bars: no adjacent step the size of a guarded split anywhere in its pre-split
  run (``split_normalize._clean_run``: one scale across the WHOLE stored history, beyond the monitor's window);
  the T4 monitor clean on its window (``pipeline.split_repair.t4_labels``, the repair tool's own gate, strict);
  no step the size of a split left at a first session or at an edge the pass drew (``k_sized_steps``).

No raw prints are checked (the nightly makes no extra Massive.com read; the factor is the list's confirmed
ratio) — the provenance says so. Any failure refuses: the price leg then writes NONE of the company's pre-split
bars tonight (neither its own rescale nor the vendor's re-base), still appends the post-split bars, and names
the company with the reason and the repair command. The operator's ``pipeline.repair_split_basis`` decides it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date

from domain.splits import ListedSplit
from ingest.prices.split_normalize import (
    BOUNDARY_MIN_FACTOR,
    STORE_RAW,
    Guard,
    _clean_run,
    _log,
    _num,
    boundary,
)
from pipeline import split_repair as sr

NO_RAW_PRINTS = "no raw prints checked (the factor is the list's confirmed ratio)"


def _bars(tape: Mapping[date, Mapping]) -> list[sr.Bar]:
    return [
        sr.Bar(
            d,
            _num(r.get("open")),
            _num(r.get("high")),
            _num(r.get("low")),
            _num(r.get("close")),
            _num(r.get("volume")),
        )
        for d, r in sorted(tape.items())
    ]


def _readable(s: ListedSplit) -> bool:
    return abs(_log(float(s.factor))) >= _log(BOUNDARY_MIN_FACTOR)


def must_judge(guard: Sequence[Guard], *, writes_pre: bool) -> bool:
    """Run the gate: a guarded split and a pre-split write, or a first night whose store reads RAW."""
    if not guard:
        return False
    return writes_pre or any(g.first_night and g.state == STORE_RAW for g in guard)


def judge(
    before: Mapping[date, Mapping],
    after: Mapping[date, Mapping],
    in_force: Sequence[ListedSplit],
    guard: Sequence[Guard],
    *,
    asof: date,
    writes_pre: bool,
) -> list[str]:
    """The reasons the pass's pre-split writes may NOT land (empty = they may). ``before`` / ``after`` — the
    newest stored bar per date before the pass and as it would stand after it (``open`` .. ``volume``).
    """
    reasons: list[str] = []
    for g in guard:
        s = g.split
        what = f"{s.label} {s.effective_date.isoformat()}"
        if _readable(s) and boundary(after, (), s)[0] == STORE_RAW:
            reasons.append(
                f"{what}: the stored history before the first session would still lack the split "
                "(a split-sized step on the inverse volume at it)"
            )
        if writes_pre and _readable(s):
            pre = [
                (d, c)
                for d in sorted(after)
                if d < s.effective_date
                if (c := _num(after[d].get("close")))
            ]
            if pre and not _clean_run([c for _, c in pre], float(s.factor)):
                at = next(
                    b
                    for (a, ca), (b, cb) in zip(pre, pre[1:])
                    if not _clean_run([ca, cb], float(s.factor))
                )
                reasons.append(
                    f"{what}: a step the size of the split would be left inside the stored history before "
                    f"it (at {at.isoformat()}): two scales"
                )
    if writes_pre:
        b0, b1 = _bars(before), _bars(after)
        t4 = sr.t4_labels(b1, asof=asof)
        if t4:
            reasons.append("T4 would flag the tape: " + "; ".join(t4))
        ks = sr.k_sized_steps(b0, b1, in_force)
        if ks:
            reasons.append("a step the size of a split would be left: " + "; ".join(ks))
    return reasons
