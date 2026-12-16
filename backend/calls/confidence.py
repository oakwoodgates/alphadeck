from __future__ import annotations

from domain.config import CallConfig
from domain.enums import Kind
from domain.signal import SignalEvent


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _max_score_by_kind(events: list[SignalEvent]) -> dict[Kind, float]:
    """The strongest clamped score per ``kind``. Correlated reads of one move share a kind, so one
    score per kind stops the noisy-OR from counting them as independent evidence."""
    by_kind: dict[Kind, float] = {}
    for e in events:
        s = _clamp(e.score)
        if e.kind not in by_kind or s > by_kind[e.kind]:
            by_kind[e.kind] = s
    return by_kind


def confidence(
    fired_entry_triggers: list[SignalEvent],
    active_risk_signals: list[SignalEvent],
    cfg: CallConfig,
    is_starter: bool = False,
) -> float:
    """Calibrated, not loud (CALL_LOGIC §7): a noisy-OR of entry scores, one per kind, in [0, 1].

    Capped at ``cfg.single_detector_cap`` when at most one kind fired, and at
    ``cfg.starter_confidence_cap`` for a starter (entry grade flip), so one strong key cannot make
    an enter-small call loud. Minus ``cfg.risk_penalty_per_signal`` times each active risk kind's
    strongest score.
    """
    by_kind = _max_score_by_kind(fired_entry_triggers)
    if not by_kind:
        base = 0.0
    else:
        prod = 1.0
        for s in by_kind.values():
            prod *= 1.0 - s
        base = 1.0 - prod

    if len(by_kind) <= 1:
        base = min(base, cfg.single_detector_cap)
    if is_starter:
        base = min(base, cfg.starter_confidence_cap)

    # One haircut per risk kind, at its strongest score: correlated lenses on one risk share a kind
    # and must not cost two haircuts.
    penalty = sum(
        cfg.risk_penalty_per_signal * s for s in _max_score_by_kind(active_risk_signals).values()
    )
    return round(_clamp(base - penalty), 4)
