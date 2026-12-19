"""A test helper: save a card straight through the repository, for a test that needs a card to exist.

A card is a ``Thesis`` row and its basket, written by ``thesis_repo.upsert`` with the three fixed links appended
(``domain.thesis.with_silent_links``). The body is the plain shape a test writes: ``name``, ``narrative``, an
optional ``id``, ``basket`` rows (``ticker``, ``role``, ``security_id``, ``segment`` and any other
``BasketMember`` field) and ``segments`` (``label``, ``descriptor``). A segment named after a fixed link in any
case is respelled to it. No route runs, so nothing is fetched or checked against the master; a test about a
write path's own checks calls that route instead. Commits unless ``commit=False``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID, uuid4

import psycopg

from domain.thesis import BasketMember, Segment, Thesis, reserved_label, with_silent_links
from repositories import thesis_repo


def save_card(
    conn: psycopg.Connection,
    workspace: UUID,
    body: Mapping[str, Any],
    *,
    commit: bool = True,
) -> UUID:
    """Write ``body`` as a card in ``workspace`` and return its id (``body['id']`` when given, else a new one)."""
    members = []
    for row in body.get("basket") or []:
        m = BasketMember.model_validate(dict(row))
        canon = reserved_label(m.segment)
        if canon is not None and canon != m.segment:
            m = m.model_copy(update={"segment": canon})
        members.append(m)
    segments = with_silent_links(
        [Segment.model_validate(dict(s)) for s in body.get("segments") or []]
    )
    raw_id = body.get("id")
    thesis = Thesis(
        id=UUID(str(raw_id)) if raw_id else uuid4(),
        tenant_id=workspace,
        name=body["name"],
        narrative=body.get("narrative") or f"{body['name']}: a synthetic narrative",
        ticker=body.get("ticker"),
        basket=members,
        segments=segments,
    )
    thesis_repo.upsert(conn, thesis)
    if commit:
        conn.commit()
    return thesis.id


def save_card_for(
    conn: psycopg.Connection,
    client: Any,
    body: Mapping[str, Any],
    *,
    headers: Mapping[str, str] | None = None,
) -> UUID:
    """``save_card`` in the workspace of the caller ``client`` is signed in as (read from ``GET /auth/me``)."""
    r = client.get("/auth/me", headers=dict(headers or {}))
    assert r.status_code == 200, r.text
    return save_card(conn, UUID(r.json()["workspace_id"]), body)
