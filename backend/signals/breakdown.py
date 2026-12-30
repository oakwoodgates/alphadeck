"""The grade-aware structural de-arm: two RISK detectors emitting ``Kind.BREAKDOWN``.

Core: a close below the 200-day SMA, reached by a downward cross, de-arms a CORE hold (a chronic
downtrend never above the line does not fire). Flip: a close back below the 8-day base a recent
``volume_breakout``-style breakout cleared de-arms a FLIP entry. Each states the grade it de-arms on
``SignalEvent.dearm_grade``, which the assembler reads (invariant #14). A de-arm is never a sell
instruction.
"""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import Grade, Kind, Role
from domain.signal import SignalEvent
from signals.base import Detector, SignalPointInTimeData
from signals.common import breakout_window, fired_signal, source_provenance
from signals.registry import register_detector

DETECTOR_CORE_NAME = "breakdown_core"
DETECTOR_FLIP_NAME = "breakdown_flip"


def _sma_series(closes: list[float], window: int) -> list[float | None]:
    """Rolling mean: out[i] = mean(closes[i-window+1 .. i]) once ``window`` bars exist, else None (the
    ``sma_position`` idiom)."""
    out: list[float | None] = [None] * len(closes)
    total = 0.0
    for i, close in enumerate(closes):
        total += close
        if i >= window:
            total -= closes[i - window]
        if i >= window - 1:
            out[i] = total / window
    return out


def _last_downcross_date(
    dates: list[date], closes: list[float], sma: list[float | None]
) -> date | None:
    """The date of the most recent price-vs-SMA cross if it was DOWNWARD, else None (never crossed,
    or the last cross was upward). None-SMA bars and exact touches are skipped. The date anchors the
    de-arm to when the base broke: the assembler cancels only the confirmations dated before it.
    """
    prev = 0
    last: tuple[date, int] | None = None  # (cross date, sign after the cross)
    for d, close, level in zip(dates, closes, sma):
        if level is None:
            continue  # quiet: before the average has enough bars there is no line to cross
        diff = close - level
        if diff == 0.0:
            continue  # quiet: a close on the line is not a cross
        sign = 1 if diff > 0.0 else -1
        if prev and sign != prev:
            last = (d, sign)
        prev = sign
    if last is None or last[1] > 0:  # never crossed, or the last cross reclaimed the line
        return None
    return last[0]


def core_score(
    bars: list[dict[str, Any]],
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Pure CORE breakdown over ascending EOD bars, or None: the latest close is below the SMA and
    got there by a downward cross. Dated at the cross bar, not ``asof``. Returns None with fewer
    than ``cfg.breakdown_core_min_bars`` bars rather than fabricate an SMA.
    """
    bars = [b for b in bars if b.get("close") is not None]
    if len(bars) < cfg.breakdown_core_min_bars:  # can't honestly compute a 200d SMA (#9)
        return None
    closes = [float(b["close"]) for b in bars]
    dates = [b["d"] for b in bars]
    sma = _sma_series(closes, cfg.breakdown_core_sma_window)
    last_sma = sma[-1]
    if last_sma is None:
        return None
    last_close = closes[-1]
    if last_close >= last_sma:  # holding the 200d — NOT a break (never the first pullback, R10)
        return None
    event_date = _last_downcross_date(dates, closes, sma)  # the break's own date (post-date anchor)
    if (
        event_date is None
    ):  # chronic downtrend / no live downward cross — not a structural break (#7)
        return None
    return fired_signal(
        detector=DETECTOR_CORE_NAME,
        security_id=security_id,
        role=Role.RISK_SIGNAL,
        kind=Kind.BREAKDOWN,
        dearm_grade=Grade.CORE,
        score=cfg.breakdown_severity,
        label=(
            f"Structural break: close {last_close:.2f} closed below the "
            f"{cfg.breakdown_core_sma_window}-day base {last_sma:.2f} — the core hold's entry signal is "
            f"no longer valid (a de-arm, not a sell)"
        ),
        provenance=[
            source_provenance(
                "price",
                f"price:{security_id}:{event_date.isoformat()}",
                detail={
                    "close": round(last_close, 4),
                    "sma": round(last_sma, 4),
                    "sma_window": cfg.breakdown_core_sma_window,
                },
            )
        ],
        asof=event_date,
    )


def _recent_flip_base(
    bars: list[dict[str, Any]], closes: list[float], asof: date, cfg: CallConfig
) -> tuple[float, date] | None:
    """``(base_high, breakout_date)`` for the most recent breakout still inside the flip liveness
    window, or None. Uses the breakout's own dials and ``breakout_window`` so the breakdown counts
    on the same clock as the breakout it watches."""
    earliest = max(cfg.breakout_base_window, cfg.breakout_return_days)
    window = breakout_window(cfg)
    for i in range(len(bars) - 1, earliest - 1, -1):
        if not window.is_live(bars[i]["d"], asof):
            break  # bars are ascending; everything earlier is past the freshness window too
        base_high = max(closes[i - cfg.breakout_base_window : i])
        ref = closes[i - cfg.breakout_return_days]
        if base_high <= 0.0 or ref <= 0.0:
            continue  # quiet: no positive base to measure a return from
        ret = closes[i] / ref - 1.0
        if closes[i] > base_high and ret >= cfg.breakout_min_return:
            return base_high, bars[i]["d"]
    return None


def flip_score(
    bars: list[dict[str, Any]],
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Pure FLIP breakdown over ascending EOD bars, or None: a recent breakout still inside its
    liveness window has been given back (the latest close is below the base high it cleared).
    """
    bars = [b for b in bars if b.get("close") is not None]
    need = max(cfg.breakout_base_window, cfg.breakout_return_days, cfg.breakout_min_base_bars) + 1
    if len(bars) < need:
        return None
    closes = [float(b["close"]) for b in bars]
    found = _recent_flip_base(bars, closes, asof, cfg)
    if found is None:
        return None
    base_high, breakout_date = found
    last_close = closes[-1]
    if last_close >= base_high:  # still holding the base it cleared — not a breakdown
        return None
    event_date = bars[-1]["d"]
    return fired_signal(
        detector=DETECTOR_FLIP_NAME,
        security_id=security_id,
        role=Role.RISK_SIGNAL,
        kind=Kind.BREAKDOWN,
        dearm_grade=Grade.FLIP,
        score=cfg.breakdown_severity,
        label=(
            f"Fast breakdown: close {last_close:.2f} fell back below the "
            f"{cfg.breakout_base_window}-day breakout base {base_high:.2f} — the flip entry signal is no "
            f"longer valid (a de-arm, not a sell)"
        ),
        provenance=[
            source_provenance(
                "price",
                f"price:{security_id}:{event_date.isoformat()}",
                detail={
                    "close": round(last_close, 4),
                    "base_high": round(base_high, 4),
                    "breakout_date": breakout_date.isoformat(),
                },
            )
        ],
        asof=event_date,
    )


def detect_core(
    pit: SignalPointInTimeData,
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Core structural de-arm from the point-in-time view. No-ops when
    ``cfg.breakdown_dearm_enabled`` is False; ``core_score`` is ungated."""
    if not cfg.breakdown_dearm_enabled:
        return None
    bars = pit.price_history(security_id, lookback_days=cfg.breakdown_core_lookback_days)
    return core_score(bars, security_id, asof, cfg)


def detect_flip(
    pit: SignalPointInTimeData,
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Fast flip de-arm from the point-in-time view. No-ops when ``cfg.breakdown_dearm_enabled`` is
    False or ``cfg.breakdown_dearm_scope`` is ``"core_only"``; gating here keeps a suppressed
    breakdown out of the event stream, so it leaves no counter-case either. ``flip_score`` is
    ungated."""
    if not cfg.breakdown_dearm_enabled or cfg.breakdown_dearm_scope == "core_only":
        return None
    bars = pit.price_history(security_id, lookback_days=cfg.breakout_lookback_days)
    return flip_score(bars, security_id, asof, cfg)


def horizons_core(cfg: CallConfig) -> dict[str, int | None]:
    """The READ-HORIZON declaration: exactly the lookback ``detect_core`` passes to ``price_history``."""
    return {"fact_price_eod": cfg.breakdown_core_lookback_days}


def horizons_flip(cfg: CallConfig) -> dict[str, int | None]:
    """The READ-HORIZON declaration: the flip breakdown reads the SAME 8-day-breakout lookback dial
    ``detect_flip`` passes to ``price_history`` (the mirror of ``volume_breakout``)."""
    return {"fact_price_eod": cfg.breakout_lookback_days}


# Both are price-path triggers, held on split night (an unadjusted forward split reads as a crash)
DETECTOR_CORE = register_detector(
    Detector(
        name=DETECTOR_CORE_NAME,
        detect=detect_core,
        horizons=horizons_core,
        price_trigger="Structural breakdown",
    )
)
DETECTOR_FLIP = register_detector(
    Detector(
        name=DETECTOR_FLIP_NAME,
        detect=detect_flip,
        horizons=horizons_flip,
        price_trigger="Fast breakdown",
    )
)
