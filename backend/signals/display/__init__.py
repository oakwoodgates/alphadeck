"""Read-only display signals — per-name computed indicators for the panel, OFF the call path.

Importing the package loads the members in their display (render) order; each module registers its
own descriptor. Registration is explicit and deterministic without turning this seam into a dynamic
plugin framework — the same discipline as the detector registry it sits beside, with the opposite
authority: a display member can never arm, veto, or grade. See ``docs/DISPLAY_SIGNALS.md``.
"""

from signals.display.registry import registered_display_members

# Registration order is the panel's render order and must remain behavior-stable.
# isort: off
from signals.display import sma as sma
from signals.display import trailing_returns as trailing_returns
from signals.display import range52w as range52w
from signals.display import volume_regime as volume_regime
from signals.display import rvol as rvol
from signals.display import relative_strength as relative_strength
from signals.display import insider_flow as insider_flow
from signals.display import etf_flow as etf_flow
from signals.display import vcp as vcp
from signals.display import price_path as price_path
from signals.display import rsi as rsi
from signals.display import atr as atr

# isort: on

__all__ = [
    "atr",
    "etf_flow",
    "insider_flow",
    "price_path",
    "range52w",
    "registered_display_members",
    "relative_strength",
    "rsi",
    "rvol",
    "sma",
    "trailing_returns",
    "vcp",
    "volume_regime",
]
