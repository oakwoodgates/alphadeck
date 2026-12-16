from __future__ import annotations

from decimal import Decimal


def to_float(value: str | Decimal | float | None) -> float | None:
    """Coerce a DB numeric or a filing/CSV string to ``float``; ``None`` for ``None`` or ""."""
    return float(value) if value not in (None, "") else None
