from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from domain.config import CallConfig
from domain.enums import CatalystType, FlipReason, Grade, Kind, Role
from domain.signal import Provenance, SignalEvent
from domain.trading_days import next_scheduled_day, nth_scheduled_day_after


def window_end(fire_date: date, alpha_liveness_days: int, *, sessions: int | None = None) -> date:
    """The last day of a trigger's window, the one place it is computed. With ``sessions`` None:
    ``fire_date + alpha_liveness_days`` calendar days; otherwise the ``sessions``-th market session
    after ``fire_date`` (``domain.trading_days.nth_scheduled_day_after``). Pure: no clock.
    """
    if sessions is None:
        return fire_date + timedelta(days=alpha_liveness_days)
    return nth_scheduled_day_after(fire_date, sessions)


def entry_signal_is_live(fire_date: date, alpha_liveness_days: int, asof: date) -> bool:
    """Is a trigger live on night ``asof``? True while the first session after ``asof`` is on or
    before the window end: the call is recorded after the close, so no one can act before that
    session. Shared by every detector and the call assembler (docs/CALL_LOGIC.md).
    """
    return next_scheduled_day(asof) <= window_end(fire_date, alpha_liveness_days)


@dataclass(frozen=True)
class BarWindow:
    """A bar-driven family's entry window: its calendar days, plus a session count when its unit
    dial says ``"sessions"``. A session window reaches the event as its calendar span from the fire
    date (``span_days``), so downstream readers need not know the unit. The span depends on the fire
    date, so a detector asks ``is_live`` per candidate bar.
    """

    days: int
    sessions: int | None = None

    def end(self, fire_date: date) -> date:
        return window_end(fire_date, self.days, sessions=self.sessions)

    def span_days(self, fire_date: date) -> int:
        """The window as calendar days from ``fire_date`` — what the fired event's ``alpha_liveness_days``
        carries (>= 1 by construction: a session window ends on a session strictly after the fire date).
        """
        return (self.end(fire_date) - fire_date).days

    def is_live(self, fire_date: date, asof: date) -> bool:
        """Live while the first session after ``asof`` is on or before the end."""
        return entry_signal_is_live(fire_date, self.span_days(fire_date), asof)


def _bar_window(days: int, unit: str, sessions: int | None, family: str) -> BarWindow:
    # ``CallConfig._bar_window_units`` already refuses a lone half; this guard is for a config built with
    # ``model_copy(update=...)``, which skips validation — a "sessions" unit with no count must fail loud,
    # never quietly fall back to calendar days.
    if unit == "sessions":
        if sessions is None:
            raise ValueError(f"{family}_alpha_liveness_unit='sessions' with no session count")
        return BarWindow(days, sessions)
    return BarWindow(days)


def breakout_window(cfg: CallConfig) -> BarWindow:
    """The 8-day volume breakout's window. The flip breakdown uses it too: it reads the base of the
    latest live 8-day breakout (``signals/breakdown._recent_flip_base``), whichever confirmation the
    member armed on.
    """
    return _bar_window(
        cfg.breakout_alpha_liveness_days,
        cfg.breakout_alpha_liveness_unit,
        cfg.breakout_alpha_liveness_sessions,
        "breakout",
    )


def breakout_52w_window(cfg: CallConfig) -> BarWindow:
    """The structural 52-week breakout's window."""
    return _bar_window(
        cfg.breakout_52w_alpha_liveness_days,
        cfg.breakout_52w_alpha_liveness_unit,
        cfg.breakout_52w_alpha_liveness_sessions,
        "breakout_52w",
    )


def laggard_window(cfg: CallConfig) -> BarWindow:
    """The laggard rotation's window, anchored on the leader's breakout date."""
    return _bar_window(
        cfg.laggard_alpha_liveness_days,
        cfg.laggard_alpha_liveness_unit,
        cfg.laggard_alpha_liveness_sessions,
        "laggard",
    )


def source_provenance(
    source: str,
    ref: str,
    *,
    detail: dict[str, Any] | None = None,
) -> Provenance:
    """Stamp one source/computation pointer in the common signal provenance shape."""
    return Provenance(source=source, ref=ref, detail={} if detail is None else detail)


def fired_signal(
    *,
    detector: str,
    security_id: UUID,
    role: Role,
    kind: Kind,
    score: float,
    label: str,
    asof: date,
    provenance: Iterable[Provenance],
    grade: Grade | None = None,
    dearm_grade: Grade | None = None,
    flip_reason: FlipReason | None = None,
    catalyst_type: CatalystType | None = None,
    alpha_liveness_days: int | None = None,
) -> SignalEvent:
    """Construct the one output shape used by every current fired signal producer.

    ``dearm_grade`` is the de-arm TARGET a ``breakdown`` risk signal carries (the grade of armed entry it
    de-arms) — left ``None`` by every entry trigger and every other risk (see ``SignalEvent``).
    """
    return SignalEvent(
        detector=detector,
        security_id=security_id,
        role=role,
        kind=kind,
        type=catalyst_type,
        grade=grade,
        dearm_grade=dearm_grade,
        flip_reason=flip_reason,
        score=score,
        fired=True,
        label=label,
        alpha_liveness_days=alpha_liveness_days,
        provenance=list(provenance),
        asof=asof,
    )
