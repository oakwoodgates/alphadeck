from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

import psycopg

from db.public_clock import Clock
from domain.call import CallCard
from domain.config import DEFAULT_CONFIG, CallConfig, config_hash
from domain.scopes import DATA_TENANT_ID, WORKSPACE_ANY, WorkspaceScope
from domain.settings import get_settings
from domain.thesis import Position, Thesis
from pipeline.core import assemble_from_pit
from repositories import calls_repo, decisions_repo, thesis_repo
from signals.base import PointInTimeData
from signals.horizons import call_bounds


def call_for_thesis(
    conn: psycopg.Connection,
    thesis_id: UUID,
    asof: date,
    *,
    known_at: datetime | None = None,
    cfg: CallConfig = DEFAULT_CONFIG,
    record: bool = True,
    run_kind: str = "manual",
    clock: Clock = "record",
    decisions_asof: date | None = None,
    workspace: WorkspaceScope = WORKSPACE_ANY,
    loaded_thesis: Thesis | None = None,
) -> CallCard:
    """The thesis's CallCard as of ``asof``: ``assemble_from_pit`` over ``load_call_inputs``.

    The signal stream is re-derived from the facts on every call. With ``record`` the card is
    appended to the ``calls`` log, stamped with ``run_kind`` and the ``config_hash`` of this
    ``cfg``; the caller owns the transaction. ``clock="public"`` judges facts on their public
    instant. A thesis outside ``workspace`` raises ``LookupError``.
    """
    thesis, pit = load_call_inputs(
        conn,
        thesis_id,
        asof,
        known_at=known_at,
        cfg=cfg,
        clock=clock,
        decisions_asof=decisions_asof,
        workspace=workspace,
        loaded_thesis=loaded_thesis,
    )
    card = assemble_from_pit(pit, thesis, asof, cfg)
    if record:
        calls_repo.append(
            conn,
            card,
            thesis.tenant_id,
            config_hash=config_hash(cfg),
            code_sha=get_settings().image_sha,
            run_kind=run_kind,
        )
    return card


def load_call_inputs(
    conn: psycopg.Connection,
    thesis_id: UUID,
    asof: date,
    *,
    known_at: datetime | None = None,
    cfg: CallConfig = DEFAULT_CONFIG,
    clock: Clock = "record",
    decisions_asof: date | None = None,
    workspace: WorkspaceScope = WORKSPACE_ANY,
    loaded_thesis: Thesis | None = None,
) -> tuple[Thesis, PointInTimeData]:
    """The input half of ``call_for_thesis``: ``(thesis, pit)``, the thesis with its roster and
    position as of ``known_at`` and the point-in-time view over its basket under
    ``call_bounds(cfg)``.

    ``clock`` reaches only the fact view; roster and position are read as of ``known_at`` on either.
    ``decisions_asof`` moves only the position's bound (``None`` means ``asof``). Raises
    ``LookupError`` for an unknown thesis.
    """
    # The roster as known at ``known_at`` (basket_snapshot): ``basket_member`` is non-temporal, so a
    # past-asof call would otherwise run on today's roster (invariant #1). A thesis with no
    # qualifying snapshot falls back to the live roster.
    if loaded_thesis is not None:
        thesis = thesis_repo.get_asof(
            conn, thesis_id, known_at, workspace=workspace, loaded_thesis=loaded_thesis
        )
    else:
        thesis = thesis_repo.get_asof(conn, thesis_id, known_at, workspace=workspace)
    if thesis is None:
        raise LookupError(f"thesis not found: {thesis_id}")

    # The position comes from the decisions log, read as of both time axes, so a past-asof call
    # never sees a later-logged fill (invariant #1). Read here so the assembler stays pure.
    thesis.position = _position(conn, thesis, asof, known_at, decisions_asof)

    # Two tenant scopes (docs/TENANT_SCOPES.md): facts from the DATA tenant, workspace tables from
    # the thesis's workspace. Pass the workspace explicitly, never `or DEFAULT`, so a None surfaces
    # as a bug. The basket is the pit's prefetch scope; ``call_bounds(cfg)`` uses the same cfg the
    # assembler runs with, so a widened dial widens the bound.
    basket = {m.security_id for m in thesis.basket if m.security_id is not None}
    pit = PointInTimeData(
        conn,
        asof=asof,
        known_at=known_at,
        data_tenant=DATA_TENANT_ID,
        workspace=thesis.tenant_id,
        basket=basket,
        bounds=call_bounds(cfg),
        clock=clock,
    )
    return thesis, pit


def _position(
    conn: psycopg.Connection,
    thesis: Thesis,
    asof: date,
    known_at: datetime | None,
    decisions_asof: date | None,
) -> Position | None:
    """The position the call sees: the decisions log as of ``decisions_asof`` (default ``asof``) on
    the transaction axis ``known_at``.

    A position opened after ``asof`` but on or before ``decisions_asof`` is handed over with
    ``opened_on = asof``, so the assembler's ``opened_on <= asof`` gate does not hide a same-day
    fill on the live view. The stored row keeps its real date.
    """
    horizon = asof if decisions_asof is None or decisions_asof < asof else decisions_asof
    pos = decisions_repo.effective_position(conn, thesis, asof=horizon, known_at=known_at)
    if (
        horizon > asof
        and pos is not None
        and pos.opened_on is not None
        and asof < pos.opened_on <= horizon
    ):
        pos = pos.model_copy(update={"opened_on": asof})
    return pos
