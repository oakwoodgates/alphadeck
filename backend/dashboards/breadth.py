"""The per-card theme breadth the dashboards share (``docs/DASHBOARDS.md`` rule 7): one
``signals.display.theme_breadth`` reading per card over the names the caller hands in, each
company's closes read once however many cards hold it (``baskets.per_company``, a cached piece
``CLOSES_PIECE``). A card's reading is ``theme_breadth.compute`` over its names'
``theme_breadth.member_closes``; a card with no names has none (``None``).

Display only: this module reads the point-in-time view and writes nothing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Literal
from uuid import UUID

import psycopg

from dashboards.baskets import per_company, seed_page_piece
from signals.display import theme_breadth
from signals.display.base import DisplayPointInTimeData, DisplaySignal

# The per-company piece: one company's breadth closes, named by the lookback VALUE (the closes pieces'
# convention, ``closes.420d``). It carries the breadth's own prefix because the stored value is the breadth's own
# series (the closes in bar order, as ``theme_breadth.member_closes`` reads them), not the ``{day: close}`` map
# the ``closes.<N>d`` pieces hold: a page that reads ``closes.<N>d`` must never be handed this shape.
CLOSES_PIECE = f"theme-breadth.closes.{theme_breadth.LOOKBACK_DAYS}d"


def warm_member_closes(pit: DisplayPointInTimeData, security_id: UUID) -> None:
    """Seed ``CLOSES_PIECE`` for ``security_id`` from an active ``per_company`` callback's ``pit`` (whose price
    bars are already in the PIT memo), so ``read_breadths`` in the same compute is a piece-cache hit with no
    second ``PointInTimeData`` price read."""
    seed_page_piece(
        CLOSES_PIECE,
        pit,
        security_id,
        lambda: tuple(theme_breadth.member_closes(pit, security_id)),
    )


def read_breadths(
    conn: psycopg.Connection,
    asof: date,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    card_names: Mapping[UUID, Sequence[UUID]],
    *,
    workspace: UUID,
) -> dict[UUID, DisplaySignal | None]:
    """``{thesis_id: its theme-breadth reading}`` for each card in ``card_names`` (a card's names in the order
    its reading counts them): ``theme_breadth.compute`` over each name's ``theme_breadth.member_closes``, the
    reading ``theme_breadth.breadth_for`` returns over a view of just those names. A card with no names has no
    reading (``None``). Every company in any card is read once (``baskets.per_company``, a kept piece).
    """
    sids = list(dict.fromkeys(sid for names in card_names.values() for sid in names))
    closes: dict[UUID, tuple[float, ...]] = (
        per_company(
            conn,
            sids,
            asof,
            known_at,
            clock,
            # a tuple: the stored series is shared between cards, pages and recomputes
            lambda pit, sid: tuple(theme_breadth.member_closes(pit, sid)),
            workspace=workspace,
            piece=CLOSES_PIECE,
        )
        if sids
        else {}
    )
    return {
        thesis_id: theme_breadth.compute([list(closes[sid]) for sid in names]) if names else None
        for thesis_id, names in card_names.items()
    }
