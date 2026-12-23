"""Private WORKSPACE-scope repository for Umbrella Playbooks (``thesis_playbook`` & ``thesis_playbook_card``).

Playbooks are lightweight, display-only many-to-many containers that organize sibling thesis cards
in capital-rotation order without ever feeding ``calls/`` (Invariant #4).

Also provides ``spin_out_link_to_card`` to promote a growing value-chain link into its own focused
sibling card attached to the same Playbook while preserving ``surfaced_terms``, purity, and all
historical ``basket_snapshot`` records.

Callers own the transaction (commit / rollback).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
from pydantic import BaseModel, Field

from app import workspace_caps
from domain.scopes import DATA_TENANT_ID, WorkspaceScope, workspace_filter
from domain.thesis import Segment, Thesis, reserved_label, with_silent_links
from repositories import candidate_repo, term_repo, thesis_repo
from securities import master


class PlaybookCard(BaseModel):
    """One ordered card link inside a ``Playbook``."""

    playbook_id: UUID
    thesis_id: UUID
    tenant_id: UUID
    position: int = 0
    role_note: str | None = None
    added_at: datetime


class PlaybookCardInput(BaseModel):
    """Input entry for ``set_playbook_cards`` / ``create_playbook``."""

    thesis_id: UUID
    position: int | None = None
    role_note: str | None = None


class Playbook(BaseModel):
    """One Umbrella Playbook with its ordered sibling cards."""

    id: UUID
    tenant_id: UUID
    name: str
    narrative: str = ""
    cards: list[PlaybookCard] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None = None


class SpinOutResult(BaseModel):
    """Result of ``spin_out_link_to_card``."""

    source_thesis: Thesis
    new_thesis: Thesis
    playbook: Playbook
    moved_security_ids: list[UUID] = Field(default_factory=list)
    moved_terms: int = 0


def _hydrate_playbooks(
    conn: psycopg.Connection, rows: Sequence[Mapping[str, Any]]
) -> list[Playbook]:
    if not rows:
        return []
    ids = [r["id"] for r in rows]
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT *
            FROM thesis_playbook_card
            WHERE playbook_id = ANY(%s)
            ORDER BY playbook_id, position ASC, added_at ASC
            """,
            (ids,),
        )
        card_rows = cur.fetchall()

    cards_by_pb: dict[UUID, list[PlaybookCard]] = {pid: [] for pid in ids}
    for cr in card_rows:
        cards_by_pb[cr["playbook_id"]].append(PlaybookCard(**cr))

    return [
        Playbook(
            id=r["id"],
            tenant_id=r["tenant_id"],
            name=r["name"],
            narrative=r["narrative"] or "",
            cards=cards_by_pb[r["id"]],
            created_at=r["created_at"],
            updated_at=r["updated_at"],
            archived_at=r["archived_at"],
        )
        for r in rows
    ]


def list_playbooks(
    conn: psycopg.Connection,
    workspace: WorkspaceScope,
    *,
    include_archived: bool = False,
) -> list[Playbook]:
    """List playbooks in ``workspace``, ordered by name."""
    clause, params = workspace_filter(workspace)
    archived_clause = "" if include_archived else " AND archived_at IS NULL"
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT *
            FROM thesis_playbook
            WHERE TRUE{archived_clause}{clause}
            ORDER BY name ASC, created_at ASC
            """,  # noqa: S608 — static clause fragments
            params,
        )
        rows = cur.fetchall()
    return _hydrate_playbooks(conn, rows)


def get_playbook(
    conn: psycopg.Connection,
    playbook_id: UUID,
    workspace: WorkspaceScope,
) -> Playbook | None:
    """Load one playbook by id in ``workspace``, or ``None``."""
    clause, params = workspace_filter(workspace)
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM thesis_playbook WHERE id = %s{clause}",  # noqa: S608
            (playbook_id, *params),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return _hydrate_playbooks(conn, [row])[0]


def create_playbook(
    conn: psycopg.Connection,
    workspace: UUID,
    *,
    name: str,
    narrative: str = "",
    cards: Sequence[PlaybookCardInput | Mapping[str, Any]] | None = None,
    playbook_id: UUID | None = None,
) -> Playbook:
    """Create a new playbook in ``workspace`` and optionally attach initial ordered cards."""
    cleaned_name = name.strip()
    if not cleaned_name:
        raise ValueError("playbook name cannot be blank")
    pid = playbook_id or uuid4()
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO thesis_playbook (id, tenant_id, name, narrative)
            VALUES (%s, %s, %s, %s)
            RETURNING *
            """,
            (pid, workspace, cleaned_name, narrative.strip()),
        )
        row = cur.fetchone()
    if cards:
        return set_playbook_cards(conn, pid, workspace, cards)
    return _hydrate_playbooks(conn, [row])[0]


def update_playbook(
    conn: psycopg.Connection,
    playbook_id: UUID,
    workspace: UUID,
    *,
    name: str | None = None,
    narrative: str | None = None,
) -> Playbook | None:
    """Update a playbook's name and/or narrative in ``workspace``; returns ``None`` if absent."""
    sets: list[str] = []
    params: list[Any] = []
    if name is not None:
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("playbook name cannot be blank")
        sets.append("name = %s")
        params.append(cleaned)
    if narrative is not None:
        sets.append("narrative = %s")
        params.append(narrative.strip())
    if not sets:
        return get_playbook(conn, playbook_id, workspace)
    sets.append("updated_at = now()")
    params.extend([playbook_id, workspace])
    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE thesis_playbook SET {', '.join(sets)} WHERE id = %s AND tenant_id = %s RETURNING *",  # noqa: S608
            tuple(params),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return _hydrate_playbooks(conn, [row])[0]


def archive_playbook(
    conn: psycopg.Connection,
    playbook_id: UUID,
    workspace: UUID,
    *,
    archived: bool = True,
) -> Playbook | None:
    """Archive (or restore when ``archived=False``) a playbook in ``workspace``."""
    stamp = "now()" if archived else "NULL"
    with conn.cursor() as cur:
        cur.execute(
            f"""
            UPDATE thesis_playbook
            SET archived_at = {stamp}, updated_at = now()
            WHERE id = %s AND tenant_id = %s
            RETURNING *
            """,  # noqa: S608 — fixed literal
            (playbook_id, workspace),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return _hydrate_playbooks(conn, [row])[0]


def set_playbook_cards(
    conn: psycopg.Connection,
    playbook_id: UUID,
    workspace: UUID,
    cards: Sequence[PlaybookCardInput | Mapping[str, Any]],
) -> Playbook:
    """Replace the ordered card list of ``playbook_id`` in ``workspace``.

    Verifies that the playbook AND every referenced ``thesis_id`` belong to ``workspace``.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM thesis_playbook WHERE id = %s AND tenant_id = %s FOR UPDATE",
            (playbook_id, workspace),
        )
        pb_row = cur.fetchone()
        if pb_row is None:
            raise LookupError(f"playbook {playbook_id} not found in workspace {workspace}")

        deduped: list[PlaybookCardInput] = []
        seen: set[UUID] = set()
        for raw in cards:
            item = raw if isinstance(raw, PlaybookCardInput) else PlaybookCardInput(**dict(raw))
            if item.thesis_id in seen:
                continue  # quiet: the same card listed twice
            seen.add(item.thesis_id)
            deduped.append(item)

        if deduped:
            tids = [c.thesis_id for c in deduped]
            cur.execute(
                "SELECT id FROM thesis WHERE id = ANY(%s) AND tenant_id = %s",
                (tids, workspace),
            )
            owned = {r["id"] for r in cur.fetchall()}
            missing = [tid for tid in tids if tid not in owned]
            if missing:
                raise LookupError(f"thesis {missing[0]} not found in workspace {workspace}")

        cur.execute("DELETE FROM thesis_playbook_card WHERE playbook_id = %s", (playbook_id,))
        for idx, item in enumerate(deduped):
            pos = item.position if item.position is not None else idx
            role_note = item.role_note.strip() if item.role_note else None
            cur.execute(
                """
                INSERT INTO thesis_playbook_card (playbook_id, thesis_id, tenant_id, position, role_note)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (playbook_id, item.thesis_id, workspace, pos, role_note),
            )
        cur.execute(
            "UPDATE thesis_playbook SET updated_at = now() WHERE id = %s RETURNING *",
            (playbook_id,),
        )
        updated_pb = cur.fetchone()

    return _hydrate_playbooks(conn, [updated_pb])[0]


def playbooks_for_thesis(
    conn: psycopg.Connection,
    thesis_id: UUID,
    workspace: WorkspaceScope,
    *,
    include_archived: bool = False,
) -> list[Playbook]:
    """Return every playbook in ``workspace`` that contains ``thesis_id``."""
    clause, params = workspace_filter(workspace, column="p.tenant_id")
    archived_clause = "" if include_archived else " AND p.archived_at IS NULL"
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT p.*
            FROM thesis_playbook p
            JOIN thesis_playbook_card pc ON pc.playbook_id = p.id
            WHERE pc.thesis_id = %s{archived_clause}{clause}
            ORDER BY p.name ASC, p.created_at ASC
            """,  # noqa: S608 — static clause fragments
            (thesis_id, *params),
        )
        rows = cur.fetchall()
    return _hydrate_playbooks(conn, rows)


def spin_out_link_to_card(
    conn: psycopg.Connection,
    source_thesis_id: UUID,
    workspace: UUID,
    *,
    segment_label: str,
    new_card_name: str,
    new_card_narrative: str = "",
    playbook_id: UUID | None = None,
    playbook_name: str | None = None,
    remove_from_source: bool = True,
) -> SpinOutResult:
    """Spin a growing value-chain link into a focused sibling card attached to a Playbook.

    Preserves ``surfaced_terms``, ``conviction``, ``context_role``, ``signed_off``, ``thesis_fit``,
    workspace purity facts (stored per ``(tenant_id, security_id)``), and every historical
    ``basket_snapshot`` on the source card. Moves/copies link-scoped ``thesis_term`` rows and
    syncs ``thesis.term_set`` on both cards.
    """
    source = thesis_repo.get(conn, source_thesis_id, workspace=workspace)
    if source is None:
        raise LookupError(f"thesis {source_thesis_id} not found in workspace {workspace}")

    cleaned_label = segment_label.strip()
    if not cleaned_label:
        raise ValueError("segment_label cannot be blank")
    if reserved_label(cleaned_label) is not None:
        raise ValueError(f"silent link {cleaned_label!r} cannot be spun out into a card")
    source_seg = next((s for s in source.segments if s.label == cleaned_label), None)
    if source_seg is None:
        raise ValueError(f"segment {cleaned_label!r} not found on thesis {source_thesis_id}")

    cleaned_name = new_card_name.strip()
    if not cleaned_name:
        raise ValueError("new_card_name cannot be blank")

    # Validate target playbook exists in workspace BEFORE mutating any table.
    target_pb: Playbook | None = None
    if playbook_id is not None:
        target_pb = get_playbook(conn, playbook_id, workspace)
        if target_pb is None:
            raise LookupError(f"playbook {playbook_id} not found in workspace {workspace}")

    moved_members = [m.model_copy(deep=True) for m in source.basket if m.segment == cleaned_label]
    moved_sids = list(
        dict.fromkeys(m.security_id for m in moved_members if m.security_id is not None)
    )
    source_terms = term_repo.list_terms(conn, source.id, workspace)
    link_terms = [t for t in source_terms if t.scope_segment == cleaned_label]
    new_id = uuid4()

    # Enforce live-card, company, and per-card term caps before writing anything.
    workspace_caps.check(
        conn,
        workspace,
        thesis_id=new_id,
        adding=workspace_caps.Adding.SAVE,
        live_after=True,
        company_ids_after=moved_sids,
        terms_after=len(link_terms),
    )

    new_thesis = Thesis(
        id=new_id,
        tenant_id=workspace,
        name=cleaned_name,
        narrative=new_card_narrative.strip() or source.narrative,
        segments=with_silent_links(
            [Segment(label=source_seg.label, descriptor=source_seg.descriptor)]
        ),
        basket=moved_members,
    )
    thesis_repo.upsert(conn, new_thesis)

    # Copy/move link-scoped terms from source to the new card as card-wide terms.
    if link_terms:
        term_repo.replace_terms(
            conn,
            new_thesis.id,
            workspace,
            [
                term_repo.TermInput(
                    term=t.term,
                    tier=t.tier,
                    scope_segment=None,
                    authored_by=t.authored_by,
                    source=t.source,
                    last_probe_hits=t.last_probe_hits,
                    last_probe_op_ratio=t.last_probe_op_ratio,
                    last_probe_sample_tickers=list(t.last_probe_sample_tickers),
                    last_probe_at=t.last_probe_at,
                )
                for t in link_terms
            ],
        )

    # Mirror moved members into thesis_candidate on the new card (preserving evidence/fit from source).
    source_candidates_by_sid = {
        c.security_id: c
        for c in candidate_repo.list_candidates(conn, source.id, workspace)
        if c.security_id is not None
    }
    if moved_sids:
        secs_by_sid = master.get_many(conn, moved_sids, tenant_id=DATA_TENANT_ID)
        new_candidate_rows: list[candidate_repo.CandidateUpsert] = []
        member_by_sid = {m.security_id: m for m in moved_members if m.security_id is not None}
        for sid in moved_sids:
            m = member_by_sid[sid]
            src_c = source_candidates_by_sid.get(sid)
            sec = secs_by_sid.get(sid)
            resolved_name = (
                src_c.company_name
                if (src_c and src_c.company_name)
                else ((sec.name if sec and sec.name else m.ticker) or m.role)
            )
            new_candidate_rows.append(
                candidate_repo.CandidateUpsert(
                    security_id=sid,
                    ticker=m.ticker,
                    company_name=resolved_name,
                    state="voting",
                    triage_tier=1,
                    proposed_segments=[cleaned_label],
                    discovery_sources=(
                        list(src_c.discovery_sources)
                        if src_c and src_c.discovery_sources
                        else ["manual"]
                    ),
                    matched_terms=list(m.surfaced_terms)
                    or (list(src_c.matched_terms) if src_c else []),
                    filing_hit_count=src_c.filing_hit_count if src_c else 0,
                    operating_hits=src_c.operating_hits if src_c else 0,
                    non_operating_hits=src_c.non_operating_hits if src_c else 0,
                    latest_filing_date=src_c.latest_filing_date if src_c else None,
                    latest_form=src_c.latest_form if src_c else None,
                    evidence_json=dict(src_c.evidence_json) if src_c else {},
                    fit_summary=m.thesis_fit or (src_c.fit_summary if src_c else ""),
                    est_purity_pct=src_c.est_purity_pct if src_c else None,
                    est_purity_segment=src_c.est_purity_segment if src_c else None,
                    est_purity_source_ref=src_c.est_purity_source_ref if src_c else None,
                    est_purity_basis=src_c.est_purity_basis if src_c else None,
                    seen_by_user=True,
                )
            )
        candidate_repo.upsert_candidates(conn, new_thesis.id, workspace, new_candidate_rows)

    updated_source = source
    if remove_from_source:
        remaining_basket = [m for m in source.basket if m.segment != cleaned_label]
        remaining_segments = [s for s in source.segments if s.label != cleaned_label]
        updated_source = source.model_copy(
            update={
                "basket": remaining_basket,
                "segments": with_silent_links(remaining_segments),
            }
        )
        thesis_repo.upsert(conn, updated_source)

        if link_terms:
            kept_terms = [t for t in source_terms if t.scope_segment != cleaned_label]
            term_repo.replace_terms(
                conn,
                source.id,
                workspace,
                [
                    term_repo.TermInput(
                        term=t.term,
                        tier=t.tier,
                        scope_segment=t.scope_segment,
                        authored_by=t.authored_by,
                        source=t.source,
                        last_probe_hits=t.last_probe_hits,
                        last_probe_op_ratio=t.last_probe_op_ratio,
                        last_probe_sample_tickers=list(t.last_probe_sample_tickers),
                        last_probe_at=t.last_probe_at,
                    )
                    for t in kept_terms
                ],
            )

        remaining_sids = {m.security_id for m in remaining_basket if m.security_id is not None}
        with conn.cursor() as cur:
            for sid in moved_sids:
                src_c = source_candidates_by_sid.get(sid)
                if src_c is None:
                    continue  # quiet: the source card has no candidate row to update
                kept_segs = [s for s in src_c.proposed_segments if s != cleaned_label]
                if sid in remaining_sids:
                    cur.execute(
                        """
                        UPDATE thesis_candidate
                        SET proposed_segments = %s, updated_at = now()
                        WHERE id = %s
                        """,
                        (kept_segs, src_c.id),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE thesis_candidate
                        SET state = 'retired',
                            proposed_segments = %s,
                            decision_reason = %s,
                            updated_at = now()
                        WHERE id = %s
                          AND state IN ('voting', 'silent')
                        """,
                        (kept_segs, f"spun_out:{new_thesis.id}", src_c.id),
                    )

    # Attach both source and new card to the target Playbook.
    if target_pb is not None:
        pb = target_pb
        existing_cards = [
            PlaybookCardInput(thesis_id=c.thesis_id, role_note=c.role_note) for c in pb.cards
        ]
        card_ids = [c.thesis_id for c in existing_cards]
        if source.id not in card_ids:
            existing_cards.append(PlaybookCardInput(thesis_id=source.id))
            card_ids.append(source.id)
        if new_thesis.id not in card_ids:
            insert_at = card_ids.index(source.id) + 1
            existing_cards.insert(
                insert_at,
                PlaybookCardInput(thesis_id=new_thesis.id, role_note=cleaned_label),
            )
        playbook = set_playbook_cards(conn, pb.id, workspace, existing_cards)
    elif playbook_name is not None and playbook_name.strip():
        playbook = create_playbook(
            conn,
            workspace,
            name=playbook_name.strip(),
            narrative=source.narrative,
            cards=[
                PlaybookCardInput(thesis_id=source.id, position=0),
                PlaybookCardInput(thesis_id=new_thesis.id, position=1, role_note=cleaned_label),
            ],
        )
    else:
        existing_pbs = playbooks_for_thesis(conn, source.id, workspace)
        if existing_pbs:
            pb = existing_pbs[0]
            existing_cards = [
                PlaybookCardInput(thesis_id=c.thesis_id, role_note=c.role_note) for c in pb.cards
            ]
            card_ids = [c.thesis_id for c in existing_cards]
            if new_thesis.id not in card_ids:
                insert_at = card_ids.index(source.id) + 1
                existing_cards.insert(
                    insert_at,
                    PlaybookCardInput(thesis_id=new_thesis.id, role_note=cleaned_label),
                )
            playbook = set_playbook_cards(conn, pb.id, workspace, existing_cards)
        else:
            playbook = create_playbook(
                conn,
                workspace,
                name=f"{source.name} Playbook",
                narrative=source.narrative,
                cards=[
                    PlaybookCardInput(thesis_id=source.id, position=0),
                    PlaybookCardInput(thesis_id=new_thesis.id, position=1, role_note=cleaned_label),
                ],
            )

    refreshed_source = thesis_repo.get(conn, source.id, workspace=workspace) or updated_source
    refreshed_new = thesis_repo.get(conn, new_thesis.id, workspace=workspace) or new_thesis
    return SpinOutResult(
        source_thesis=refreshed_source,
        new_thesis=refreshed_new,
        playbook=playbook,
        moved_security_ids=moved_sids,
        moved_terms=len(link_terms),
    )
