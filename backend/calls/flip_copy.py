"""The card's words for a flip-grade confirmation, by the reason its trigger carries.

``FLIP_COPY`` is the one home of these strings. Each row must be true of its reason and must not
contradict the trigger's own label on the same card. The words never affect the call.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from domain.enums import FlipReason
from domain.signal import SignalEvent


@dataclass(frozen=True)
class FlipCopy:
    """One reason's text: the Confirmation key's ``detail``, the Armed ``caveat`` in the counter-case and
    the Armed ``expression`` on a core conviction."""

    detail: str
    caveat: str
    expression: str


# In tie order, nearest to core first (``flip_copy``). ``None`` is a trigger that gives no reason.
FLIP_COPY: dict[FlipReason | None, FlipCopy] = {
    FlipReason.WEAK_CLOSE: FlipCopy(
        detail="Volume-backed, but the breakout closed weak.",
        caveat=(
            "Confirmation is volume-backed, but the breakout closed weak — the price did not hold "
            "near the day's high."
        ),
        expression=(
            "Core (structural) thesis, but the volume-backed breakout closed weak. It completes into "
            "a confirmed core setup only when a volume-backed breakout that closes strong, or a "
            "52-week breakout, lands."
        ),
    ),
    FlipReason.LIGHT_VOLUME: FlipCopy(
        detail="Momentum-only — not yet volume-confirmed.",
        caveat=(
            "Confirmation is momentum-only, not volume-backed — the market hasn't put real "
            "participation behind this yet."
        ),
        expression=(
            "Core (structural) thesis, but the breakout is momentum-only — volume hasn't "
            "confirmed. It completes into a confirmed core setup only when a real volume "
            "breakout lands."
        ),
    ),
    FlipReason.NO_BREAKOUT: FlipCopy(
        detail="Laggard — it trails the basket and has no live breakout of its own.",
        caveat=(
            "Confirmation is a laggard signal, not a breakout — this name trails the basket and has "
            "no live breakout of its own."
        ),
        expression=(
            "Core (structural) thesis, but the confirmation is a laggard signal — the name has no "
            "live breakout of its own. It completes into a confirmed core setup only when a "
            "core-grade breakout of its own lands."
        ),
    ),
    None: FlipCopy(
        detail="Confirmed at flip grade, not core.",
        caveat="Confirmation is flip grade, not core.",
        expression=(
            "Core (structural) thesis, but the confirmation is flip grade. It completes into a "
            "confirmed core setup only when a core-grade confirmation lands."
        ),
    ),
}


def flip_copy(confirmations: Iterable[SignalEvent]) -> FlipCopy:
    """The text for a non-empty set of confirmations that grades flip. With several reasons the one
    nearest to core speaks, as the strongest confirmation sets the grade, so the text never says volume is
    missing when one of ``confirmations`` is volume-backed. The card can still list another member's
    volume-backed trigger that is not among them."""
    reasons = {e.flip_reason for e in confirmations}
    return next(copy for reason, copy in FLIP_COPY.items() if reason in reasons)
