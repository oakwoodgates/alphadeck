"""The price leg's all-or-nothing gate for a split's pre-split writes. Pure: no I/O, no clock.

A partial move is worse than none. For a guarded split (``split_normalize.Guard``), ``judge``
checks the tape as it would stand: the split reads applied, and when pre-split bars are written,
no split-sized step remains before it or at an edge the pass drew, and the T4 monitor is clean.
Any failure writes none of the pre-split bars and names the reason.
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
