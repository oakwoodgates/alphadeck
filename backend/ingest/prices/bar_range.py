"""Blank a new bar's open, high or low that cannot be right. Pure.

The close and the volume are never touched, and nothing is guessed: a field that cannot be trusted is
left empty, which every reader treats as not known.
"""

from __future__ import annotations

import math
from typing import NamedTuple, TypeVar

T = TypeVar("T")

# why a range was refused
NOT_A_PRICE = "not_a_price"  # an open, high or low of zero or less, or not a number
INVERTED = "inverted"  # the high is below the low
CLOSE_OUTSIDE = "close_outside"  # the close is outside the high-low range

# how far outside its range a close may round to: the larger of a cent and this share of the close
_CENT = 0.01
_CLOSE_SHARE = 0.005


class CheckedRange(NamedTuple):
    """The three fields to store and why any was blanked (``None``: the bar stands as served)."""

    open: object
    high: object
    low: object
    why: str | None = None


def _is_price(v: object) -> bool:
    if isinstance(v, bool):
        return False
    try:
        x = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):  # quiet: not a number, so the caller blanks and reports it
        return False
    return math.isfinite(x) and x > 0


def checked_range(open_: T, high: T, low: T, close: object) -> CheckedRange:
    """``open_`` / ``high`` / ``low`` as they may be stored beside ``close`` (a real price). A field that is no
    price is blanked alone; a range that contradicts itself or the close is blanked whole. A field the
    vendor left empty is not a contradiction."""
    fields = [v if v is None or _is_price(v) else None for v in (open_, high, low)]
    lost = any(v is not None and f is None for v, f in zip((open_, high, low), fields))
    hi, lo = (None if v is None else float(v) for v in fields[1:])  # type: ignore[arg-type]
    c = float(close)  # type: ignore[arg-type]
    slack = max(_CENT, _CLOSE_SHARE * c)
    if hi is not None and lo is not None and hi < lo:
        return CheckedRange(None, None, None, INVERTED)
    if (hi is not None and c > hi + slack) or (lo is not None and c < lo - slack):
        return CheckedRange(None, None, None, CLOSE_OUTSIDE)
    return CheckedRange(*fields, NOT_A_PRICE if lost else None)
