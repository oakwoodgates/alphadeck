"""The card count: how many live cards hold each company, and whether only in a Discovered pen.

The one platform-value read that crosses workspaces, so it returns ``(security_id, cards, pen_only)`` and nothing
else: no thesis, workspace, user or link label, and it logs nothing. Any basket row on a non-archived card counts,
whatever its link. Steward-side only; its callers are pinned by ``tests/app/test_card_count_guard.py``. Read-only.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple
from uuid import UUID

import psycopg

# The Discovered pen's link label, as the chain draft writes it (``workbench/chain_draft.py``).
DISCOVERED = "Discovered"


class CardCount(NamedTuple):
    """``cards``: distinct live cards holding the company; ``pen_only``: every one of its rows is in the
    Discovered link."""

    cards: int
    pen_only: bool


_COUNT_SQL = (
    "SELECT bm.security_id, count(DISTINCT bm.thesis_id) AS cards, "
    "bool_and(bm.segment IS NOT DISTINCT FROM %(pen)s) AS pen_only "
    "FROM basket_member bm JOIN thesis t ON t.id = bm.thesis_id "
    "WHERE t.archived_at IS NULL AND bm.security_id IS NOT NULL"
)


def _counts(rows: list[dict]) -> dict[UUID, CardCount]:
    return {
        r["security_id"]: CardCount(cards=int(r["cards"]), pen_only=bool(r["pen_only"]))
        for r in rows
    }


def card_counts(conn: psycopg.Connection, security_ids: Iterable[UUID]) -> dict[UUID, CardCount]:
    """``{security_id: CardCount}`` for every id on at least one live card, across every workspace, in one query.
    An id on no live card is absent."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            _COUNT_SQL + " AND bm.security_id = ANY(%(ids)s) GROUP BY bm.security_id",
            {"pen": DISCOVERED, "ids": ids},
        )
        return _counts(cur.fetchall())


def live_card_counts(conn: psycopg.Connection) -> dict[UUID, CardCount]:
    """``card_counts`` for every company on at least one live card."""
    with conn.cursor() as cur:
        cur.execute(_COUNT_SQL + " GROUP BY bm.security_id", {"pen": DISCOVERED})
        return _counts(cur.fetchall())


__all__ = ["DISCOVERED", "CardCount", "card_counts", "live_card_counts"]
