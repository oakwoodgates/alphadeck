"""The Slack push policy: pure, no database, no I/O.

``classify`` sorts a move: one not into Armed is ``record_only`` (logged, never pushed); into Armed
from another state is ``armed`` (loud). An armed -> armed move compares the grade (``grade_rank``)
and the armed-name count: up with nothing down is ``upgrade`` (loud); down with nothing up is
``downgrade``, one of each ``mixed``, neither ``changed`` (all quiet). Loudness is reserved for a
real arm (invariant #7)."""

from __future__ import annotations

from typing import Literal

PushKind = Literal["armed", "upgrade", "downgrade", "mixed", "changed", "record_only"]

# The two kinds that earn the loud header. Everything else armed -> armed is quiet; record_only never pushes.
LOUD_KINDS: frozenset[str] = frozenset({"armed", "upgrade"})

_ARMED = "armed"
_GRADE_RANK = {"flip": 1, "core": 2}


def grade_rank(grade: str | None) -> int:
    """``flip`` = 1 < ``core`` = 2; an absent or unknown grade ranks 0 (an armed card always carries one)."""
    return _GRADE_RANK.get(grade or "", 0)


def _sign(x: int) -> int:
    return (x > 0) - (x < 0)


def grade_direction(from_grade: str | None, to_grade: str | None) -> int:
    """+1 the grade rose, -1 it fell, 0 it held."""
    return _sign(grade_rank(to_grade) - grade_rank(from_grade))


def names_direction(from_armed: int | None, to_armed: int | None) -> int:
    """+1 more armed names, -1 fewer, 0 the same — or unknown (a count the event does not carry never moves)."""
    if from_armed is None or to_armed is None:
        return 0
    return _sign(to_armed - from_armed)


def classify(
    *,
    from_state: str,
    to_state: str,
    from_grade: str | None = None,
    to_grade: str | None = None,
    from_armed: int | None = None,
    to_armed: int | None = None,
) -> PushKind:
    """The push class of one state/verdict move (the module docstring is the rule, in words)."""
    if to_state != _ARMED:
        return "record_only"
    if from_state != _ARMED:
        return "armed"
    g = grade_direction(from_grade, to_grade)
    n = names_direction(from_armed, to_armed)
    up = g > 0 or n > 0
    down = g < 0 or n < 0
    if up and down:
        return "mixed"
    if up:
        return "upgrade"
    if down:
        return "downgrade"
    return "changed"
