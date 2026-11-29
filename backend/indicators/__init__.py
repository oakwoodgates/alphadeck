"""The indicator kernel: technical indicators over stored daily bars, stdlib only.

A LEAF package. It imports nothing from the call path, the database or the app, and nothing on the call
path imports it (``tests/indicators/test_imports.py`` pins both directions). Display members, the Ticker
Lookup read and the MCP tools read it; no indicator value ever reaches a call, a detector or the ``calls``
log (invariants 3 and 5).

- ``kernel``: the math (SMA, EMA, Wilder, RSI, ATR, ATR%, MACD, Bollinger bands and width) under the
  warm-up rule: a value at bar t is a pure function of exactly the L bars ending at t, so the same bar
  reads the same on every surface, chart span and as-of.
- ``catalog``: the indicator specs and ``parse_spec("rsi(14)")``.
- ``resample``: daily bars to weekly bars.
- ``serve``: one pure entry point, bars and specs in; lines, events, states, notes and basis out.

Every string here states the tape literally: no verdict, no instruction, no tone.
"""

from indicators.catalog import CATALOG, BoundSpec, Indicator, SpecError, parse_spec
from indicators.kernel import SEED_EFOLDS
from indicators.serve import serve

__all__ = [
    "CATALOG",
    "SEED_EFOLDS",
    "BoundSpec",
    "Indicator",
    "SpecError",
    "parse_spec",
    "serve",
]
