"""Relative volume (RVOL) — is the name's as-of move backed by volume? Two windows, one fetch.

The as-of bar's volume over the mean volume of the N bars before it. Display-only. ``rvol`` (8 bars)
mirrors the breakout detector's base window and volume multiple, hand-kept equal and drift-tested,
but is computed at the as-of bar rather than the breakout bar. ``rvol20`` is a 20-bar convention
with its own dials. Each window states its own gap.
"""

from __future__ import annotations

from datetime import date
from statistics import fmean
from typing import Any
from uuid import UUID

from signals.display.base import (
    DisplayBasis,
    DisplayMember,
    DisplayMetric,
    DisplayPointInTimeData,
    DisplaySignal,
)
from signals.display.registry import register_display_member

MEMBER_NAME = "rvol"
LABEL = "Relative volume"
# The 8-bar read MIRRORS the call's dials (breakout_base_window=8, breakout_volume_mult=1.5) as
# DISPLAY module constants — the seam cannot import CallConfig, so they are hand-kept equal
# (test_rvol drift-guard).
BASELINE_BARS = 8
LOUD_MULT = 1.5
# The 20-bar read is a display-only trader convention, DECOUPLED from the call (20 is not the call's
# window): standalone display dials, deliberately NOT mirrored from CallConfig and NOT drift-guarded.
BASELINE_BARS_20 = 20
LOUD_MULT_20 = 1.5
# calendar — ONE fetch covering BOTH windows: the 20-bar needs 21 trading bars (20 base + the
# anchor); ~55 calendar days comfortably covers that with weekend/holiday slack (the 8-bar needs 9).
LOOKBACK_DAYS = 55

_KEY = "rvol"
_MLABEL = "RVOL"
_KEY_20 = "rvol20"
_MLABEL_20 = "RVOL20"


def _gap(key: str, label: str, note: str) -> DisplayMetric:
    """An HONEST gap (value=None + the reason), never a fabricated or zero-filled ratio (#6/#9)."""
    return DisplayMetric(key=key, label=label, unit="ratio", note=note)


def _window(
    priced: list[dict[str, Any]], anchor_vol: float | None, baseline: int, key: str, label: str
) -> tuple[DisplayMetric, int]:
    """One window's RVOL = the anchor (as-of) bar's volume ÷ the mean volume of the ``baseline`` bars
    immediately before it, plus the count of volumeless base bars dropped. A gap (no as-of volume,
    too few base bars, or zero base volume) carries its reason and reports 0 dropped.
    """
    base_slice = priced[-(baseline + 1) : -1]  # up to `baseline` bars immediately before the anchor
    base_vols = [float(b["volume"]) for b in base_slice if b.get("volume") is not None]
    if anchor_vol is None:
        return _gap(key, label, "n/a: no volume on the as-of bar"), 0
    if len(base_slice) < baseline:
        return _gap(key, label, f"n/a: {len(base_slice)}/{baseline} base bars"), 0
    if not base_vols or fmean(base_vols) <= 0.0:
        return _gap(key, label, "n/a: zero base volume"), 0
    ratio = round(float(anchor_vol) / fmean(base_vols), 2)
    metric = DisplayMetric(key=key, label=label, value=ratio, unit="ratio")
    return metric, len(base_slice) - len(base_vols)


def compute(bars: list[dict[str, Any]], asof: date) -> DisplaySignal | None:
    """Pure RVOL over ascending EOD bars, the 8-bar and 20-bar windows. Volumeless base bars are
    dropped per window and counted in the basis note."""
    priced = [b for b in bars if b.get("close") is not None]
    if not priced:
        return None
    anchor_vol = priced[-1].get("volume")
    metric8, dropped8 = _window(priced, anchor_vol, BASELINE_BARS, _KEY, _MLABEL)
    metric20, dropped20 = _window(priced, anchor_vol, BASELINE_BARS_20, _KEY_20, _MLABEL_20)

    # Show-the-work per window (#6): each names its OWN volumeless exclusions. The 8-bar clause is
    # unlabeled; the 20-bar clause is window-labeled so the two never blur.
    drop_notes: list[str] = []
    if dropped8:
        drop_notes.append(f"{dropped8} base bars without volume excluded")
    if dropped20:
        drop_notes.append(f"{_MLABEL_20}: {dropped20} base bars without volume excluded")

    basis = DisplayBasis(
        source="fact_price_eod",
        params={
            "baseline_bars": BASELINE_BARS,
            "loud_mult": LOUD_MULT,
            "baseline_bars_20": BASELINE_BARS_20,
            "loud_mult_20": LOUD_MULT_20,
            "lookback_days": LOOKBACK_DAYS,
        },
        bars_used=len(priced),
        window_start=priced[0]["d"],
        window_end=priced[-1]["d"],
        note="; ".join(drop_notes) or None,
    )
    return DisplaySignal(kind=MEMBER_NAME, label=LABEL, metrics=[metric8, metric20], basis=basis)


def display(pit: DisplayPointInTimeData, security_id: UUID, asof: date) -> DisplaySignal | None:
    """Read EOD bars via the point-in-time view; all arithmetic happens in the pure ``compute``."""
    return compute(pit.price_history(security_id, lookback_days=LOOKBACK_DAYS), asof)


# The READ-HORIZON declaration (``signals/horizons.py``): exactly the lookback ``display`` passes to
# ``price_history`` — the display PIT's price bound is derived from the max over every member.
HORIZONS: dict[str, int | None] = {"fact_price_eod": LOOKBACK_DAYS}


MEMBER = register_display_member(
    DisplayMember(name=MEMBER_NAME, compute=display, horizons=HORIZONS)
)
