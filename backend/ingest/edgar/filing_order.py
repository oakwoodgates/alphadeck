"""Which of several companyfacts rows for one figure is read: the one filing-order rule.

A later filing date wins, and on one filing date an amendment wins over what it amends. SEC lists the
two in either order, so the list order decides only between rows this rule cannot tell apart.
"""

from __future__ import annotations

from collections.abc import Sequence


def is_amendment(form: object) -> bool:
    return str(form or "").strip().upper().endswith("/A")


def filing_rank(filed: str | None, form: object) -> tuple[str, bool]:
    """The sort key: the filing date (ISO text), then amendment."""
    return filed or "", is_amendment(form)


def row_rank(row: dict) -> tuple[str, bool]:
    return filing_rank(row.get("filed"), row.get("form"))


def latest(rows: Sequence[dict]) -> dict:
    """The latest filed of ``rows`` (never empty)."""
    return max(rows, key=row_rank)


def earliest(rows: Sequence[dict]) -> dict:
    """The one filed on the earliest date: for a reader that wants the first publication."""
    return _on_day(rows, min(r.get("filed") or "" for r in rows))


def first_listed(rows: Sequence[dict]) -> dict:
    """SEC's first listed row, or the amendment filed the same day: for a reader that never looks at the
    filing date."""
    return _on_day(rows, rows[0].get("filed") or "")


def _on_day(rows: Sequence[dict], day: str) -> dict:
    return latest([r for r in rows if (r.get("filed") or "") == day])
