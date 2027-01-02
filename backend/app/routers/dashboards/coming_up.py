"""The Coming Up dashboard's API (``docs/dashboards/coming-up.md``): one GET, a "now" view of every catalyst of every
live card. It reads the live cards and the Catalyst Calendar's own latest-call read, and hands both to the pure
compute in ``dashboards/coming_up/`` with ``today = market_today()``. Its wire models live here
(``docs/DASHBOARDS.md`` rule 8)."""

from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict

from app.deps import get_conn, get_workspace
from app.routers.dashboards.catalyst_calendar import read_latest_calls
from dashboards.coming_up import coming_up as compute_coming_up
from domain.market_time import market_today
from repositories import thesis_repo

router = APIRouter(prefix="/coming-up")


class _Wire(BaseModel):
    # read straight off the compute's frozen dataclasses
    model_config = ConfigDict(from_attributes=True)


class ComingUpCardOut(_Wire):
    """One live card. ``state``, ``entry_window_end`` and ``exit_by`` come from its latest recorded call, as
    recorded (a date may have passed); all three are ``null`` when it has none."""

    thesis_id: UUID
    name: str
    short_name: str
    state: str | None
    entry_window_end: date | None
    exit_by: date | None
    catalysts: int


class ComingUpOnCardOut(_Wire):
    """One catalyst behind an entry, with the kind and the timing words as that card holds them."""

    thesis_id: UUID
    catalyst_id: UUID
    kind: str | None
    when_label: str | None


class ComingUpEntryOut(_Wire):
    """One event as worded: the catalysts with the same day or range, the same label and the same kind group.

    ``on`` is set for a date on the card (``dated``, ``passed``). ``start`` and ``end`` are set for a range read from
    timing words, both inclusive: no ``start`` means "by", no ``end`` means "no earlier than". ``unplaced_reason``
    says why timing words gave no range: ``no_year`` (none is written), ``one_day`` (they name one day) or
    ``not_read``."""

    key: str
    place: Literal["dated", "range", "passed", "range_passed", "unplaced", "no_timing"]
    label: str
    kind_group: Literal["law", "earnings", "company", "deals", "other"]
    on: date | None
    start: date | None
    end: date | None
    unplaced_reason: Literal["no_year", "one_day", "not_read"] | None
    on_cards: list[ComingUpOnCardOut]


class ComingUpCountsOut(_Wire):
    """Catalysts per place, one per card; ``all`` is their sum. An entry on several cards counts once per card."""

    all: int
    dated: int
    range: int
    passed: int
    range_passed: int
    unplaced: int
    no_timing: int


class ComingUpOut(_Wire):
    """Every catalyst of every live card, each in exactly one entry. Entries are ordered by place, then day, then
    wording; cards by name."""

    today: date
    live_cards: int
    cards_without_calls: int
    cards_without_catalysts: int
    counts: ComingUpCountsOut
    cards: list[ComingUpCardOut]
    entries: list[ComingUpEntryOut]


@router.get("", response_model=ComingUpOut)
def coming_up(
    conn: psycopg.Connection = Depends(get_conn), workspace: UUID = Depends(get_workspace)
) -> ComingUpOut:
    """Every live card's catalysts, placed by their date or their timing words, with each card's latest entry window
    and exit-by. A "now" view; archived cards are excluded."""
    theses = thesis_repo.list_all(conn, workspace=workspace)
    return ComingUpOut.model_validate(
        compute_coming_up(
            theses, read_latest_calls(conn, [t.id for t in theses]), today=market_today()
        )
    )
