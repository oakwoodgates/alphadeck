"""The 52-week breakout: a structural CONFIRMATION (arms a co-located conviction), grade CORE.

Fires when a close beats the max close of the ``breakout_52w_base_bars`` before it and its RVOL
(volume over the mean of the ``breakout_52w_vol_base_bars`` before it) is at least
``breakout_52w_volume_mult``. Emits ``Kind.TECHNICAL_BREAKOUT`` like ``volume_breakout``, so both
can fire. Too short a tape, or a missing volume, declines rather than fabricate a breakout. Dated at
the breakout bar, so the firing is sticky until it leaves its liveness window.
"""

from __future__ import annotations

from datetime import date
from statistics import fmean
from typing import Any
from uuid import UUID

from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import Grade, Kind, Role
from domain.signal import SignalEvent
from signals.base import Detector, SignalPointInTimeData
from signals.common import breakout_52w_window, fired_signal, source_provenance
from signals.registry import register_detector

DETECTOR_NAME = "breakout_52w"


def _score(price_over_high: float, rvol: float, cfg: CallConfig) -> float:
    """A confirmed structural 52-week breakout is inherently strong (a high base), lifted by how decisively
    price cleared the year-high and how heavy the volume ran beyond the gate. Bounded to a high sub-unity
    ceiling. Grade is fixed CORE — this score feeds the confidence bar, never the grade."""
    price_leg = min(max(price_over_high - 1.0, 0.0) * 10.0, 1.0)  # ~10% above the 52w high -> full
    vol_leg = min(rvol / (cfg.breakout_52w_volume_mult * 2.0), 1.0)  # ~2x the gate (3.0x) -> full
    return round(min(0.6 + 0.25 * price_leg + 0.15 * vol_leg, 0.95), 4)


def _rvol(bars: list[dict[str, Any]], i: int, cfg: CallConfig) -> float | None:
    """RVOL = bar ``i``'s volume / the mean volume over the ~50 bars immediately before it. None (declines
    the volume gate) when the bar has no volume, there is no base volume, or the base sums to zero — never a
    fabricated ratio (#6/#9). Volumeless base bars are dropped from the mean (mirroring ``volume_breakout``).
    """
    base = [
        float(b["volume"])
        for b in bars[max(0, i - cfg.breakout_52w_vol_base_bars) : i]
        if b.get("volume")
    ]
    bar_vol = bars[i].get("volume")
    if not base or not bar_vol:
        return None
    avg = fmean(base)
    if avg <= 0.0:
        return None
    return float(bar_vol) / avg


def score(
    bars: list[dict[str, Any]],
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Pure CORE 52-week breakout over ascending EOD bars, or None: the most recent bar still inside
    the liveness window that makes a fresh 52-week closing high and clears the volume gate, dated at
    that bar.
    """
    bars = [b for b in bars if b.get("close") is not None]
    earliest = cfg.breakout_52w_min_base_bars
    if len(bars) <= earliest:  # not enough prior bars to honestly claim a 52-week high anywhere
        return None
    closes = [float(b["close"]) for b in bars]
    window = breakout_52w_window(cfg)  # calendar days today; sessions under F4's dormant dial

    idx: int | None = None
    hit_rvol = 0.0
    for i in range(len(bars) - 1, earliest - 1, -1):
        if not window.is_live(bars[i]["d"], asof):
            break  # bars are ascending; everything earlier is past the freshness window too
        base_high = max(closes[max(0, i - cfg.breakout_52w_base_bars) : i])
        if base_high <= 0.0 or closes[i] <= base_high:
            continue  # quiet: not above its prior high; an older bar may be
        rvol = _rvol(bars, i, cfg)
        if rvol is None or rvol < cfg.breakout_52w_volume_mult:
            continue  # quiet: volume too low or not measurable; an older bar may pass
        idx, hit_rvol = i, rvol
        break
    if idx is None:
        return None

    bar = bars[idx]
    event_date = bar["d"]
    last_close = closes[idx]
    base_high = max(closes[max(0, idx - cfg.breakout_52w_base_bars) : idx])
    base_bars = min(idx, cfg.breakout_52w_base_bars)
    return fired_signal(
        detector=DETECTOR_NAME,
        security_id=security_id,
        role=Role.ENTRY_TRIGGER,
        kind=Kind.TECHNICAL_BREAKOUT,
        grade=Grade.CORE,
        score=_score(last_close / base_high, hit_rvol, cfg),
        label=(
            f"52-week breakout: close {last_close:.2f} cleared the 52-week high "
            f"{base_high:.2f} on {hit_rvol:.1f}x avg volume"
        ),
        alpha_liveness_days=window.span_days(event_date),
        provenance=[
            source_provenance(
                "price",
                f"price:{security_id}:{event_date.isoformat()}",
                detail={
                    "close": last_close,
                    "high_52w": round(base_high, 4),
                    "rvol": round(hit_rvol, 2),
                    "base_bars": base_bars,
                },
            )
        ],
        asof=event_date,
    )


def detect(
    pit: SignalPointInTimeData,
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Key 2 — the structural 52-week breakout confirmation (arms), fixed CORE. Reads EOD bars via the
    point-in-time view; arming still needs a co-located conviction (a fresh insider/catalyst/revenue key).
    """
    bars = pit.price_history(security_id, lookback_days=cfg.breakout_52w_lookback_days)
    return score(bars, security_id, asof, cfg)


def horizons(cfg: CallConfig) -> dict[str, int | None]:
    """The READ-HORIZON declaration: exactly the lookback ``detect`` passes to ``price_history``."""
    return {"fact_price_eod": cfg.breakout_52w_lookback_days}


DETECTOR = register_detector(
    Detector(
        name=DETECTOR_NAME,
        detect=detect,
        horizons=horizons,
        price_trigger="52-week breakout",  # a price-path trigger: held on split night
    )
)
