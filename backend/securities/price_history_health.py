"""Thin price-history detection: a data-health indicator, out of the call path.

A name whose stored EOD tape is too shallow starves the longest-window signals.
``THIN_HISTORY_BARS`` is the longest lookback an active reader needs: the 200-bar slow SMA
(``signals/display/sma.py``). Pure and derive-on-read from a bar count; never persisted, never a
call input."""

from __future__ import annotations

# The longest active price-history lookback (SMA slow window, 200 bars > the breakout's ~82) — the
# starvation threshold. A shared constant so the backfill candidate pre-gate (Slice D) and the visibility
# flag (Slice F) agree on one number.
THIN_HISTORY_BARS = 200


def is_thin_history(bar_count: int) -> bool:
    """True when a name's stored bar-dates fall below the starvation threshold (the longest active
    lookback). Derive-on-read from a bar count — never persisted, never a call input (#6/#7)."""
    return bar_count < THIN_HISTORY_BARS
