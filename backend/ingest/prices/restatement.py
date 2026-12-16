"""Which restated bars a price pass writes. Pure: no I/O, no clock.

A bar in the trailing ``RECENT_SESSIONS`` dates keeps the exact compare; an older bar re-versions
only past ``CLOSE_TOL`` / ``VOLUME_TOL`` of the stored value. The older set is a revert when every
bar matches a superseded stored version; a revert set is held, whole, until a pull on a later
market date agrees. "Every", not "any", so a genuine split re-base is never delayed.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

# The trailing window that keeps the exact compare: the fresh pull's newest N session dates.
RECENT_SESSIONS = 3
# The old-bar tolerance, relative to the stored value.
CLOSE_TOL = 0.005
VOLUME_TOL = 0.05

# The classification of a pass's OLDER restated set (``classify``).
FIRST_TIME = "first_time"
REVERT = "revert"


def _num(x: object) -> float | None:
    return None if x is None else float(x)  # numeric columns arrive as Decimal; fresh bars as float


def trailing_window_start(rows: Sequence[Mapping], sessions: int = RECENT_SESSIONS) -> date | None:
    """The first of the newest ``sessions`` dates in ``rows`` (the fresh, settled pull); bars on or
    after it keep the exact compare. ``None`` when ``rows`` is empty or ``sessions <= 0``. Counts
    the vendor's own dates, so weekends and holidays need no calendar."""
    if sessions <= 0:
        return None
    dates = sorted({r["d"] for r in rows})[-sessions:]
    return dates[0] if dates else None


def moved_beyond(fresh: Mapping, stored: Mapping, field: str, tol: float) -> bool:
    """Did ONE field move by at least ``tol`` relative to the STORED value? Absent / zero keep the exact
    rule ``_moved`` uses (a stored zero has no relative scale): both absent = unchanged, one absent =
    moved, a stored zero is moved only by a nonzero value."""
    a, b = _num(fresh.get(field)), _num(stored.get(field))
    if a is None and b is None:
        return False
    if a is None or b is None:
        return True
    if math.isclose(b, 0.0, abs_tol=1e-9):
        return not math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    return abs(a - b) >= tol * abs(b)


def restated_old(fresh: Mapping, stored: Mapping) -> bool:
    """Does an OLDER overlap bar re-version? The close moved by >= ``CLOSE_TOL`` or the volume by >=
    ``VOLUME_TOL`` relative to the stored value (the two fields the detectors read; OHL cannot re-base
    without the close moving)."""
    return moved_beyond(fresh, stored, "close", CLOSE_TOL) or moved_beyond(
        fresh, stored, "volume", VOLUME_TOL
    )


def matches(fresh: Mapping, version: Mapping) -> bool:
    """Is ``fresh`` the same bar as a stored ``version``, within the old-bar tolerance?"""
    return not restated_old(fresh, version)


def is_revert(fresh: Mapping, superseded: Sequence[Mapping]) -> bool:
    """Does an older restated bar go BACK to a value the store held and replaced (a superseded version)?"""
    return any(matches(fresh, v) for v in superseded)


def classify(
    old: Sequence[Mapping], superseded: Mapping[date, Sequence[Mapping]]
) -> tuple[str | None, int]:
    """``(kind, reverts)`` for one pass's OLDER restated bars: ``kind`` is ``None`` for an empty set,
    ``REVERT`` when every bar matches a superseded version of itself, else ``FIRST_TIME``; ``reverts``
    counts the bars that matched (what a log line reports)."""
    if not old:
        return None, 0
    reverts = sum(1 for r in old if is_revert(r, superseded.get(r["d"], ())))
    return (REVERT if reverts == len(old) else FIRST_TIME), reverts


@dataclass(frozen=True)
class HeldRevert:
    """The pending state of ONE held revert: the market date of the pull that saw it and the fresh close /
    volume it carried per bar date. Operational state (``price_restatement_hold``), never a fact."""

    pull_date: date
    bars: Mapping[date, Mapping]


def agrees(held: HeldRevert, old: Sequence[Mapping], *, covered: Collection[date]) -> bool:
    """Does this pass's revert set match the held pull: the same bar dates, each within tolerance?
    Only dates this pull ``covered`` count, since the vendor's fixed window drops its oldest bar
    nightly. A bar restated by one pull and not the other is a disagreement."""
    if not old:
        return False
    expected = {d for d in held.bars if d in covered}
    if {r["d"] for r in old} != expected:
        return False
    return all(matches(r, held.bars[r["d"]]) for r in old)


@dataclass(frozen=True)
class Decision:
    """What one pass does with one security's OLDER restated bars (the trailing-window ones always apply).
    ``apply`` = write the whole older set now; else the whole set is held (``held`` counts it) — never part
    of it. ``state`` = the pending revert to keep after this pass (``None`` = clear it)."""

    apply: bool
    held: int
    state: HeldRevert | None


def decide(
    kind: str | None,
    *,
    old: Sequence[Mapping],
    pending: HeldRevert | None,
    covered: Collection[date],
    pull_date: date,
    refreshed: bool,
) -> Decision:
    """The revert hold for one (security, pass). A first-time or empty set applies now. A revert set
    applies only when it agrees with ``pending`` from an earlier market date on a ``refreshed``
    pull; otherwise it is held, and a refreshed pull records what it saw. A pull that did not
    re-fetch never changes the state (``state is pending``)."""
    if kind != REVERT:
        return Decision(apply=True, held=0, state=None if refreshed else pending)
    if pending is not None and agrees(pending, old, covered=covered):
        if refreshed and pending.pull_date < pull_date:
            return Decision(apply=True, held=0, state=None)
        return Decision(apply=False, held=len(old), state=pending)
    if not refreshed:
        return Decision(apply=False, held=len(old), state=pending)
    seen = HeldRevert(
        pull_date, {r["d"]: {"close": r["close"], "volume": r["volume"]} for r in old}
    )
    return Decision(apply=False, held=len(old), state=seen)
