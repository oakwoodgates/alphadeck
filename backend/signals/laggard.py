"""Laggard rotation: a cross-member sympathy confirmation at the thesis level.

While a basket member has a live breakout, each other member lagging the basket median return but
above its trend SMA gets a flip-grade ``Kind.LAGGARD`` confirmation. It never arms on its own: the
assembler arms a laggard that also carries its own conviction. Runs after the per-member loop
because it reads the assembled member events. A member too thin to assess is not fired on
(invariant 9).
"""

from __future__ import annotations

from datetime import date
from statistics import median
from uuid import UUID

from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import Grade, Kind, Role
from domain.signal import SignalEvent
from domain.thesis import Thesis
from signals.base import SignalPointInTimeData
from signals.common import fired_signal, laggard_window, source_provenance

DETECTOR_NAME = "laggard"


def HORIZONS(
    cfg: CallConfig,
) -> dict[str, int | None]:  # noqa: N802 — the registry's module-level name
    """The READ-HORIZON declaration (``signals/horizons.py``) for this THESIS-LEVEL reader (not a
    registered per-security detector, so it declares here): exactly the lookback ``detect`` passes to
    ``price_history`` for every basket member."""
    return {"fact_price_eod": cfg.laggard_lookback_days}


def _return(closes: list[float], days: int) -> float | None:
    """Close-to-close return over ``days`` TRADING bars (``close_now / close_{days back} − 1``) — the
    same window convention as ``signals.display.trailing_returns``. ``None`` (an honest gap, never a
    fabricated 0) when the tape is shorter than ``days + 1`` bars or the base close is non-positive.
    """
    if len(closes) < days + 1:
        return None
    base = closes[-(days + 1)]
    if base <= 0.0:
        return None
    return closes[-1] / base - 1.0


def _sma(closes: list[float], window: int) -> float | None:
    """Simple mean of the last ``window`` closes (the SAME arithmetic as ``signals.display.sma``), or
    ``None`` when fewer than ``window`` bars exist."""
    if len(closes) < window:
        return None
    return sum(closes[-window:]) / window


def _score(ret: float, med: float, cfg: CallConfig) -> float:
    """A modest flip-confirmation score scaled by the catch-up GAP to the basket (``median − ret``),
    floored so a qualifying laggard reads as a real confirmation and capped BELOW a volume-backed
    breakout. STARTING calibration, never precision; the entry grade is flip anyway (capped at
    starter), so the exact number is not load-bearing."""
    gap = max(med - ret, 0.0)
    return round(min(0.45 + gap, 0.7), 4)


def detect(
    pit: SignalPointInTimeData,
    thesis: Thesis,
    member_events: list[SignalEvent],
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> list[SignalEvent]:
    """Emit a flip ``Kind.LAGGARD`` confirmation for each lagging-but-uptrend basket member while a
    DIFFERENT member has a live breakout. Pure over the point-in-time view + the assembled member
    stream."""
    # Leaders = members with a live volume_breakout in the stream. A present, fired breakout event is
    # already live: ``volume_breakout`` only reports a breakout still inside its alpha-liveness window,
    # so presence == live (the same discipline ``theme_conviction.broadcast`` relies on). The freshest
    # leader breakout bar anchors the laggard's fire date (fire-date-anchored, so its clock never slides).
    breakouts = [e for e in member_events if e.fired and e.kind is Kind.TECHNICAL_BREAKOUT]
    if not breakouts:
        return []
    leader_secs = {e.security_id for e in breakouts}
    leader_date = max(e.asof for e in breakouts)

    # One price read per resolved member -> its trailing return (for the basket median) + its trend SMA.
    per_member: dict[UUID, dict[str, float | None]] = {}
    for member in thesis.basket:
        sid = member.security_id
        if sid is None or sid in per_member:
            continue  # quiet: an unmatched row has no price to read, and a repeat is already read (#9)
        bars = pit.price_history(sid, lookback_days=cfg.laggard_lookback_days)
        closes = [float(b["close"]) for b in bars if b.get("close") is not None]
        per_member[sid] = {
            "ret": _return(closes, cfg.laggard_return_days),
            "sma": _sma(closes, cfg.laggard_trend_sma_window),
            "close": closes[-1] if closes else None,
        }

    rets = [m["ret"] for m in per_member.values() if m["ret"] is not None]
    if not rets:
        return []
    med = median(rets)
    threshold = med - cfg.laggard_lag_pts  # lag the basket median by >= laggard_lag_pts to qualify

    events: list[SignalEvent] = []
    for sid, m in per_member.items():
        if sid in leader_secs:
            continue  # quiet: this name has run (its own breakout), so it is a leader, not a laggard
        ret, sma, close = m["ret"], m["sma"], m["close"]
        if ret is None or ret >= threshold:
            continue  # can't assess the lag, or not lagging the basket enough
        if sma is None or close is None or close < sma:
            continue  # quiet: below its trend line; a tape too short to have one gets the short-history note (#4/#9)
        events.append(_event(sid, ret, med, threshold, sma, close, leader_date, cfg))
    return events


def _event(
    sid: UUID,
    ret: float,
    med: float,
    threshold: float,
    sma: float,
    close: float,
    leader_date: date,
    cfg: CallConfig,
) -> SignalEvent:
    return fired_signal(
        detector=DETECTOR_NAME,
        security_id=sid,
        role=Role.ENTRY_TRIGGER,
        kind=Kind.LAGGARD,
        grade=Grade.FLIP,  # a fast sympathy confirmation — never a core
        score=_score(ret, med, cfg),
        label=(
            f"Laggard rotation: {ret * 100:.0f}% over {cfg.laggard_return_days}d trails the basket "
            f"median {med * 100:.0f}% by ≥{cfg.laggard_lag_pts * 100:.0f}pts, uptrend intact "
            f"(≥{cfg.laggard_trend_sma_window}d SMA) — a co-basket leader's breakout is the cue"
        ),
        # the window's calendar span from the leader's breakout date (``signals.common.BarWindow``)
        alpha_liveness_days=laggard_window(cfg).span_days(leader_date),
        provenance=[
            source_provenance(
                "price",
                f"price:{sid}:{leader_date.isoformat()}",
                detail={
                    "ret": round(ret, 4),
                    "median": round(med, 4),
                    "threshold": round(threshold, 4),
                    "sma": round(sma, 4),
                    "close": round(close, 4),
                    "return_days": cfg.laggard_return_days,
                    "trend_sma_window": cfg.laggard_trend_sma_window,
                    "lag_pts": cfg.laggard_lag_pts,
                    "leader_breakout_date": leader_date.isoformat(),
                },
            )
        ],
        asof=leader_date,
    )
