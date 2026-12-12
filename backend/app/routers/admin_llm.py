"""The Admin "Model routing" tab (migration 0237; ``docs/DATA_FLOW.md``, "Switching a seam's provider or model"):
which provider and model each LLM seam runs on, and the steward's switch, each with its inverse (WB#1).

- ``GET    /admin/llm/routes`` — every seam: its env default, the steward's route in force (who, when, why), what
  runs now, whether that provider has a key (a boolean only) and can run the seam; the registered providers; and
  the recent history across seams.
- ``PUT    /admin/llm/routes/{seam}`` — route the seam to a provider and model (and optionally a ceiling): appends a
  row.
- ``DELETE /admin/llm/routes/{seam}`` — use the env default again: appends a clearing row. It deletes nothing.

Each write answers the whole tab. Steward only (mounted with ``require_super_admin`` in ``app/main.py``).
Platform-wide configuration (``llm_seam_route`` is ``platform`` in ``domain.scopes.UNSCOPED_TABLES``), never a
workspace's. No route here calls a model. The resolver every seam client goes through is ``app.llm_routing``.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

import psycopg
from fastapi import APIRouter, Body, Depends, HTTPException, Path
from pydantic import BaseModel, Field

from app.auth import CurrentUser, require_super_admin
from app.deps import get_conn
from app.llm_routing import (
    MAX_TOKENS_MAX,
    MAX_TOKENS_MIN,
    RouteInvalid,
    SeamReadout,
    normalize,
    providers,
    readout,
)
from domain.text_types import Line
from llm.seams import SEAMS
from repositories import llm_route_repo
from repositories.llm_route_repo import SeamRoute

router = APIRouter(prefix="/admin/llm", tags=["admin"])

# How many rows the history shows, newest first, across every seam.
HISTORY_SHOWN = 30

_UNKNOWN_SEAM = "No such model seam."


class LlmRouteRowOut(BaseModel):
    """One routing row. ``model_setting`` None is a clear (the env default applies again). ``set_by_email`` is
    None when the account is gone."""

    id: UUID
    seam: str
    model_setting: str | None = None
    max_tokens: int | None = None
    set_by: UUID
    set_by_email: str | None = None
    note: str | None = None
    recorded_at: datetime


class LlmSeamOut(BaseModel):
    """One seam. ``env_*``: the default from the env dials. ``override``: the steward's route in force (None = the
    default applies); ``override_valid`` False when it names a provider nothing registers (it is then ignored).
    ``provider`` / ``model`` / ``max_tokens``: what a client built now runs on. ``key_present``: whether that
    provider has an API key set (never the key). ``supports_seam``: whether that provider can run this seam (the
    research seam needs web search). ``changes_recall``: a switch here changes what discovery finds.
    """

    seam: str
    uses: str
    env_provider: str
    env_model: str
    env_max_tokens: int
    override: LlmRouteRowOut | None = None
    override_valid: bool
    provider: str
    model: str
    max_tokens: int
    key_present: bool
    supports_seam: bool
    changes_recall: bool


class LlmProviderOut(BaseModel):
    name: str
    supports_research: bool


class LlmRoutesOut(BaseModel):
    """The tab: every seam in the seam table's order, the registered providers and the newest routing rows."""

    seams: list[LlmSeamOut] = Field(default_factory=list)
    providers: list[LlmProviderOut] = Field(default_factory=list)
    history: list[LlmRouteRowOut] = Field(default_factory=list)
    max_tokens_min: int = MAX_TOKENS_MIN
    max_tokens_max: int = MAX_TOKENS_MAX


class LlmRouteIn(BaseModel):
    """``model_setting``: ``provider:model``, or a bare model id on the default provider. ``max_tokens``: the
    ceiling, or None for the seam's env dial. ``note``: why (optional, one line)."""

    model_setting: Line
    max_tokens: int | None = Field(default=None, ge=MAX_TOKENS_MIN, le=MAX_TOKENS_MAX)
    note: Line | None = None


def _row(r: SeamRoute) -> LlmRouteRowOut:
    return LlmRouteRowOut(**r.model_dump())


def _seam(r: SeamReadout) -> LlmSeamOut:
    return LlmSeamOut(
        seam=r.seam,
        uses=r.uses,
        env_provider=r.env_provider,
        env_model=r.env_model,
        env_max_tokens=r.env_max_tokens,
        override=_row(r.override) if r.override is not None else None,
        override_valid=r.override_valid,
        provider=r.provider,
        model=r.model,
        max_tokens=r.max_tokens,
        key_present=r.key_present,
        supports_seam=r.supports_seam,
        changes_recall=r.changes_recall,
    )


def _tab(conn: psycopg.Connection) -> LlmRoutesOut:
    try:
        return LlmRoutesOut(
            seams=[_seam(r) for r in readout(conn)],
            providers=[LlmProviderOut(**p) for p in providers()],
            history=[_row(r) for r in llm_route_repo.history(conn, HISTORY_SHOWN)],
        )
    finally:
        conn.rollback()  # a read: end the transaction, hold no snapshot


SeamPath = Path(..., min_length=1, max_length=40, description="A seam name (llm/seams.py SEAMS).")


@router.get("/routes", response_model=LlmRoutesOut)
def list_llm_routes(conn: psycopg.Connection = Depends(get_conn)) -> LlmRoutesOut:
    """THE MODEL ROUTING TAB: per seam, the env default, the steward's route in force (who set it, when and why),
    what a client built now runs on, whether that provider has an API key set (a boolean, never the key) and can run
    the seam; the registered providers; and the newest routing rows across every seam. Read-only; calls no model.
    """
    return _tab(conn)


@router.put("/routes/{seam}", response_model=LlmRoutesOut)
def set_llm_route(
    seam: str = SeamPath,
    body: LlmRouteIn = Body(...),
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> LlmRoutesOut:
    """ROUTE a seam to a provider and model: appends one row (``provider:model``, stored with the provider named),
    and the next client the seam builds runs on it; a draft already running keeps its client. Answers the whole
    tab. **404** no such seam; **422** a model setting that cannot run (no model id, a ceiling out of range, or the
    research seam on a provider with no web search). Calls no model."""
    conn.rollback()
    try:
        setting = normalize(seam, body.model_setting, body.max_tokens)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=_UNKNOWN_SEAM) from e
    except RouteInvalid as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    llm_route_repo.append(
        conn,
        seam=seam,
        model_setting=setting,
        max_tokens=body.max_tokens,
        set_by=user.id,
        note=body.note.strip() if body.note and body.note.strip() else None,
    )
    conn.commit()
    return _tab(conn)


@router.delete("/routes/{seam}", response_model=LlmRoutesOut)
def clear_llm_route(
    seam: str = SeamPath,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> LlmRoutesOut:
    """USE THE DEFAULT again: appends a clearing row, so the seam's env dials apply to the next client it builds. It
    deletes nothing. With no route in force it appends nothing and answers the tab unchanged. **404** no such
    seam."""
    conn.rollback()
    if seam not in SEAMS:
        raise HTTPException(status_code=404, detail=_UNKNOWN_SEAM)
    current = llm_route_repo.latest(conn, seam)
    if current is not None and current.model_setting is not None:
        llm_route_repo.append(
            conn, seam=seam, model_setting=None, max_tokens=None, set_by=user.id, note=None
        )
        conn.commit()
    return _tab(conn)
