"""The split-night hold's pure rules (``docs/CALL_LOGIC.md``): a vendor's first post-split bar can
arrive on a new price scale before stored history, so a split reads as a breakout or a crash.

1. A split-shaped step: consecutive stored bars whose close moves at least ``STEP_MIN`` either way,
   the volume moving the other way (``0 < beta <= BETA_MAX``).
2. Held within ``HOLD_SESSIONS`` of the asof, unless a split in force covers it.
3. Then an unlisted step goes to the operator.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from domain.splits import (
    SESSION_TOLERANCE,
    SET_ASIDE,
    STATUS_ANNOUNCED,
    STATUS_NEEDS_REVIEW,
    is_applicable,
    listed_from_row,
    ratio_label,
    session_distance,
)

# --- the dials (each pinned by ``tests/domain/test_split_hold.py``) -----------------------------
# STEP_MIN — the price step a hold needs: x3 up or to 1/3 down.
STEP_MIN = 3.0
# BETA_MAX — ``domain.splits.TAPE_BETA_MAX``: a volume move wildly out of scale with the price step
# (a flash crash on a x100 volume spike) is not a split's inverse volume.
BETA_MAX = 3.0
# HOLD_SESSIONS — how long a step holds: its first new-scale bar is on the asof's session or one of
# the two before it (market sessions, ``domain.splits.session_distance``). Several sessions, not the
# newest bar: a vendor can serve the re-scaled bar a session late or early. Sessions, not bar
# positions: a missing bar or a stopped feed never stretches a hold. After it, an unlisted step goes
# to the operator.
HOLD_SESSIONS = 3
# MIN_CLOSE — the tick floor (``pipeline.split_basis.MIN_CLOSE``, T4's; pinned equal by test): below two cents
# one quote increment is itself a x1.5..x2 move. Compared with T4's float32 allowance.
MIN_CLOSE = 0.02
# COVER_SESSIONS — how far a listed split's first session may sit outside the step's (prior bar,
# step bar] window and still be the split that caused it (``SESSION_TOLERANCE``: a vendor can
# re-scale a session or two early or late).
COVER_SESSIONS = SESSION_TOLERANCE


@dataclass(frozen=True)
class SplitStep:
    """One split-shaped step between two consecutive stored bars: ``prior_d`` (the last bar on the old scale)
    and ``d`` (the first on the new). ``step`` = close / prior close (x16 for an unadjusted 1-for-16 reverse
    split, about x0.33 for a 3-for-1 forward one)."""

    prior_d: date
    d: date
    prior_close: float
    close: float
    prior_volume: float
    volume: float

    @property
    def step(self) -> float:
        return self.close / self.prior_close

    @property
    def up(self) -> bool:
        return self.step > 1

    @property
    def beta(self) -> float:
        return -math.log(self.volume / self.prior_volume) / math.log(self.step)

    def describe(self) -> str:
        """ "stepped x15.8 on 10-15" / "stepped down to 1/3.1 on 09-29" — the operator's words."""
        how = f"x{_fmt(self.step)}" if self.up else f"down to 1/{_fmt(1 / self.step)}"
        return f"stepped {how} on {_md(self.d)}"


def _fmt(x: float) -> str:
    return f"{x:.0f}" if x >= 10 else f"{x:.1f}"


def _md(d: date) -> str:
    return d.strftime("%m-%d")


def _day(v: Any) -> date:
    return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])


def _num(v: Any) -> float | None:
    return None if v is None else float(v)


def _above_floor(close: float) -> bool:
    return close >= MIN_CLOSE * (1 - 1e-6)


def step_between(a: Mapping[str, Any], b: Mapping[str, Any]) -> SplitStep | None:
    """The split-shaped step between consecutive bars ``a`` -> ``b`` (rule 1), or None."""
    ca, cb = _num(a.get("close")), _num(b.get("close"))
    va, vb = _num(a.get("volume")), _num(b.get("volume"))
    if not (ca and cb and va and vb) or min(ca, cb, va, vb) <= 0:
        return None  # no inverse-volume evidence without both closes and both volumes
    if not (_above_floor(ca) and _above_floor(cb)):
        return None
    log_step = math.log(cb / ca)
    if abs(log_step) < math.log(STEP_MIN):
        return None
    beta = -math.log(vb / va) / log_step
    if not 0 < beta <= BETA_MAX:
        return None  # the volume moved WITH the price (a genuine move), or out of physical scale
    return SplitStep(_day(a["d"]), _day(b["d"]), ca, cb, va, vb)


def find_steps(bars: Sequence[Mapping[str, Any]]) -> list[SplitStep]:
    """Every split-shaped step on a tape (ascending by ``d``; bars without a positive close are skipped, so a
    step is always between two PRICED bars). Pure."""
    priced = [b for b in bars if (c := _num(b.get("close"))) is not None and c > 0]
    out: list[SplitStep] = []
    for a, b in zip(priced, priced[1:]):
        s = step_between(a, b)
        if s is not None:
            out.append(s)
    return out


def sessions_since(step: SplitStep, asof: date) -> int:
    """Sessions from the step's first new-scale bar to ``asof``: 0 on the step day itself."""
    return session_distance(step.d, asof)


def in_hold_window(step: SplitStep, asof: date) -> bool:
    """Is the step inside its hold (rule 2's window): on the asof's session or one of the two before it?"""
    return 0 <= sessions_since(step, asof) < HOLD_SESSIONS


def _near(step: SplitStep, effective: date) -> bool:
    """Is a listed split with first session ``effective`` the split that caused ``step``? Its first session
    falls between the two bars (``prior_d < effective <= d``), or within ``COVER_SESSIONS`` of the step bar.
    """
    if step.prior_d < effective <= step.d:
        return True
    return abs(session_distance(effective, step.d)) <= COVER_SESSIONS


def nearby(step: SplitStep, split_rows: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The split-list rows (newest versions, any status) whose first session is near the step."""
    return [r for r in split_rows if _near(step, _day(r["effective_date"]))]


def covers(step: SplitStep, split_rows: Iterable[Mapping[str, Any]], *, on: date) -> bool:
    """Is the step explained by a split in force on ``on`` (``domain.splits.is_applicable``)? Then
    it is not held."""
    for r in nearby(step, split_rows):
        s = listed_from_row(r)
        if is_applicable(s.status, s.effective_date, on=on):
            return True
    return False


@dataclass(frozen=True)
class Hold:
    """One company's split-night hold: the step its price-path triggers are held at (``cut`` = the first
    new-scale bar — the held view reads only the bars BEFORE it) and the reason, in the operator's words.
    """

    step: SplitStep
    reason: str

    @property
    def cut(self) -> date:
        return self.step.d


def hold_for(
    bars: Sequence[Mapping[str, Any]],
    split_rows: Sequence[Mapping[str, Any]],
    *,
    asof: date,
) -> Hold | None:
    """Rule 2 for one company: the oldest split-shaped step inside the hold window that no split in
    force on ``asof`` covers, with its reason, or None. The oldest, so a step and its reversal are
    cut before both. ``split_rows`` = the split list as the view knows it."""
    for step in find_steps(bars):
        if in_hold_window(step, asof) and not covers(step, split_rows, on=asof):
            return Hold(step=step, reason=reason(step, split_rows))
    return None


def reason(step: SplitStep, split_rows: Sequence[Mapping[str, Any]]) -> str:
    """Why the triggers are held: names the list's own row near the step (a needs-review or a
    not-yet-in-force announced split, else a set-aside one), else the step itself."""
    rows = nearby(step, split_rows)
    live = [r for r in rows if r.get("status") in (STATUS_NEEDS_REVIEW, STATUS_ANNOUNCED)]
    aside = [r for r in rows if r.get("status") in SET_ASIDE]
    if live:
        r = min(live, key=lambda r: abs(session_distance(_day(r["effective_date"]), step.d)))
        if r.get("status") == STATUS_ANNOUNCED:
            # two sources agreed, but its first session is still ahead of the step: not in force yet
            return (
                f"the {_label(r)} is announced for {_md(_day(r['effective_date']))}, but the price "
                f"{step.describe()}, before its first session"
            )
        return f"possible unconfirmed {_label(r)} ({_sources(r)})"
    if aside:
        r = aside[0]
        return (
            f"possible unconfirmed split (the price {step.describe()} against the volume; the "
            f"{_label(r)} listed for {_md(_day(r['effective_date']))} was {r['status']})"
        )
    return (
        f"possible unconfirmed split (the price {step.describe()} against the volume; no split filing "
        "found yet)"
    )


def _label(r: Mapping[str, Any]) -> str:
    s = listed_from_row(r)
    return ratio_label(s.ratio_from, s.ratio_to)


def _sources(r: Mapping[str, Any]) -> str:
    """Describe the evidence behind a needs-review row for the recorded CallCard's ``missing[]``."""
    sec = None
    if r.get("sec_accession") or r.get("sec_filed"):
        form = r.get("sec_form") or "filing"
        filed = r.get("sec_filed")
        sec = f"SEC {form}" + (f" filed {_md(_day(filed))}" if filed else "")
    poly = bool(r.get("polygon_id"))
    if sec and poly:
        return f"{sec} and Massive.com disagree; waiting for your review"
    if sec:
        return f"{sec}; waiting for a second source"
    if poly:
        return "listed by Massive.com; waiting for a second source"
    return "waiting for a second source"


def join(names: Sequence[str]) -> str:
    """ "A", "A and B", "A, B and C" — de-duplicated, first-seen order."""
    names = list(dict.fromkeys(names))
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def note(triggers: Sequence[str], ticker: str, why: str) -> str:
    """The ``missing[]`` line: "Breakout on <ticker> held: possible unconfirmed 1-for-16 reverse
    split"."""
    return f"{join(triggers)} on {ticker} held: {why}"


def unlisted(step: SplitStep, split_rows: Iterable[Mapping[str, Any]], *, asof: date) -> bool:
    """The escalation test (rule 3): the hold has ended (``HOLD_SESSIONS`` sessions passed) and NO list row
    of any status sits near the step — no source ever named a split there. A row the operator rejected or
    revoked is a decision already taken, and a needs-review row is already on the operator's list.
    """
    return sessions_since(step, asof) >= HOLD_SESSIONS and not nearby(step, split_rows)
