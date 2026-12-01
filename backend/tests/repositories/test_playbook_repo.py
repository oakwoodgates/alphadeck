"""Repository tests for ``repositories/playbook_repo.py`` (Umbrella Playbooks + link spin-out)."""

from __future__ import annotations

import uuid
from datetime import date

import pytest
from fastapi import HTTPException

from domain.enums import Authorship, ContextRole, TermTier
from domain.scopes import DATA_TENANT_ID
from domain.thesis import BasketMember, Segment, Thesis
from repositories import candidate_repo, playbook_repo, term_repo, thesis_repo
from tests.workspaces import new_workspace

W = uuid.UUID("00000000-0000-0000-0000-000000000410")
V = uuid.UUID("00000000-0000-0000-0000-000000000411")


@pytest.fixture(autouse=True)
def _clean_playbooks(db):
    with db.cursor() as cur:
        cur.execute("TRUNCATE thesis_playbook CASCADE")
    db.commit()


def _sec(db, ticker: str, cik: str, name: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, cik, name, date(2025, 1, 1)),
        )
    return sid


def _card(db, workspace: uuid.UUID, name: str) -> Thesis:
    t = Thesis(
        id=uuid.uuid4(),
        tenant_id=workspace,
        name=name,
        narrative=f"Narrative for {name}",
        segments=[Segment(label="Core")],
    )
    thesis_repo.upsert(db, t)
    reloaded = thesis_repo.get(db, t.id, workspace=workspace)
    assert reloaded is not None
    return reloaded


def test_playbook_crud_many_to_many_and_workspace_isolation(db):
    new_workspace(db, "pb W", workspace_id=W)
    new_workspace(db, "pb V", workspace_id=V)
    c1 = _card(db, W, "Grid Equipment")
    c2 = _card(db, W, "Nuclear Fuel")
    v_card = _card(db, V, "Other Workspace Card")

    pb1 = playbook_repo.create_playbook(
        db,
        W,
        name="AI Power Buildout",
        narrative="Upstream power to grid bottlenecks",
        cards=[
            playbook_repo.PlaybookCardInput(thesis_id=c2.id, position=0, role_note="Upstream fuel"),
            playbook_repo.PlaybookCardInput(thesis_id=c1.id, position=1, role_note="Bottleneck"),
        ],
    )
    assert [c.thesis_id for c in pb1.cards] == [c2.id, c1.id]
    assert [c.role_note for c in pb1.cards] == ["Upstream fuel", "Bottleneck"]

    # Many-to-many: c1 sits in a second Playbook too
    pb2 = playbook_repo.create_playbook(
        db,
        W,
        name="Electrification",
        cards=[{"thesis_id": c1.id, "role_note": "Core grid"}],
    )
    assert [p.id for p in playbook_repo.playbooks_for_thesis(db, c1.id, W)] == [pb1.id, pb2.id]

    # Update & reorder
    updated = playbook_repo.update_playbook(db, pb1.id, W, name="AI Power Rotation")
    assert updated is not None and updated.name == "AI Power Rotation"

    reordered = playbook_repo.set_playbook_cards(
        db,
        pb1.id,
        W,
        [
            playbook_repo.PlaybookCardInput(thesis_id=c1.id, position=0, role_note="Lead"),
            playbook_repo.PlaybookCardInput(thesis_id=c2.id, position=1, role_note="Follow"),
        ],
    )
    assert [c.thesis_id for c in reordered.cards] == [c1.id, c2.id]

    # Archive & restore
    archived = playbook_repo.archive_playbook(db, pb2.id, W, archived=True)
    assert archived is not None and archived.archived_at is not None
    assert [p.id for p in playbook_repo.list_playbooks(db, W)] == [pb1.id]
    assert len(playbook_repo.list_playbooks(db, W, include_archived=True)) == 2

    restored = playbook_repo.archive_playbook(db, pb2.id, W, archived=False)
    assert restored is not None and restored.archived_at is None

    # Cross-workspace isolation
    assert playbook_repo.get_playbook(db, pb1.id, V) is None
    assert playbook_repo.list_playbooks(db, V) == []
    with pytest.raises(LookupError):
        playbook_repo.set_playbook_cards(
            db, pb1.id, W, [playbook_repo.PlaybookCardInput(thesis_id=v_card.id)]
        )


def test_spin_out_link_to_card_preserves_provenance_snapshots_and_attaches_playbook(db):
    new_workspace(db, "pb W", workspace_id=W)
    sid_keep = _sec(db, "KEEP", "0003000001", "Keep Reactor Co")
    sid_move = _sec(db, "MOVE", "0003000002", "Enrichment Pure Play")

    source = Thesis(
        id=uuid.uuid4(),
        tenant_id=W,
        name="Nuclear Power",
        narrative="Full nuclear value chain",
        segments=[Segment(label="Reactors"), Segment(label="Enrichment", descriptor="bottleneck")],
        basket=[
            BasketMember(
                ticker="KEEP",
                role="reactor",
                security_id=sid_keep,
                segment="Reactors",
                thesis_fit="Builds SMRs",
                surfaced_terms=["SMR"],
                authored_by=Authorship.OPERATOR_EDITED,
            ),
            BasketMember(
                ticker="MOVE",
                role="enricher",
                security_id=sid_move,
                segment="Enrichment",
                thesis_fit="Domestic HALEU enricher",
                conviction=5,
                surfaced_terms=["HALEU", "centrifuge"],
                authored_by=Authorship.OPERATOR_EDITED,
                signed_off=True,
                context_role=ContextRole.DIRECT_READ,
            ),
        ],
    )
    thesis_repo.upsert(db, source)
    term_repo.replace_terms(
        db,
        source.id,
        W,
        [
            term_repo.TermInput(term="SMR", tier=TermTier.SIGNAL, scope_segment="Reactors"),
            term_repo.TermInput(term="HALEU", tier=TermTier.SIGNAL, scope_segment="Enrichment"),
            term_repo.TermInput(
                term="gas centrifuge", tier=TermTier.SIGNAL, scope_segment="Enrichment"
            ),
        ],
    )
    candidate_repo.upsert_candidates(
        db,
        source.id,
        W,
        [
            candidate_repo.CandidateUpsert(
                security_id=sid_move,
                ticker="MOVE",
                company_name="Enrichment Pure Play",
                state="voting",
                triage_tier=1,
                proposed_segments=["Enrichment"],
                matched_terms=["HALEU", "centrifuge"],
                fit_summary="Domestic HALEU enricher",
                est_purity_pct=94.0,
                seen_by_user=True,
            )
        ],
    )

    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM basket_snapshot WHERE thesis_id = %s", (source.id,))
        snaps_before = cur.fetchone()["n"]

    res = playbook_repo.spin_out_link_to_card(
        db,
        source.id,
        W,
        segment_label="Enrichment",
        new_card_name="Nuclear Enrichment",
        new_card_narrative="Dedicated enrichment bottleneck card",
        playbook_name="Nuclear Value Chain",
    )

    assert res.moved_security_ids == [sid_move]
    assert res.moved_terms == 2

    # New sibling card preserves member provenance & fields
    assert [m.ticker for m in res.new_thesis.basket] == ["MOVE"]
    moved = res.new_thesis.basket[0]
    assert moved.surfaced_terms == ["HALEU", "centrifuge"]
    assert moved.conviction == 5
    assert moved.signed_off is True
    assert moved.context_role is ContextRole.DIRECT_READ
    assert moved.thesis_fit == "Domestic HALEU enricher"

    # Link-scoped terms moved cleanly to the new card and synced to term_set on both cards
    assert {t.term for t in term_repo.list_terms(db, res.new_thesis.id, W)} == {
        "HALEU",
        "gas centrifuge",
    }
    assert {e.term for e in res.new_thesis.term_set} == {"HALEU", "gas centrifuge"}
    assert {t.term for t in term_repo.list_terms(db, source.id, W)} == {"SMR"}
    assert {e.term for e in res.source_thesis.term_set} == {"SMR"}

    # Source card removed the spun-out member/segment while preserving prior snapshots
    assert [m.ticker for m in res.source_thesis.basket] == ["KEEP"]
    assert all(s.label != "Enrichment" for s in res.source_thesis.segments)
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM basket_snapshot WHERE thesis_id = %s", (source.id,))
        snaps_after = cur.fetchone()["n"]
    assert snaps_after > snaps_before

    # Both cards attached to the Playbook in order
    assert res.playbook.name == "Nuclear Value Chain"
    assert [c.thesis_id for c in res.playbook.cards] == [source.id, res.new_thesis.id]
    assert res.playbook.cards[1].role_note == "Enrichment"


def test_spin_out_enforces_live_card_cap(db):
    new_workspace(db, "capped pb W", workspace_id=W)
    with db.cursor() as cur:
        cur.execute("UPDATE tenant SET cap_live_cards = 1 WHERE id = %s", (W,))
    source = _card(db, W, "Only Card")

    with pytest.raises(HTTPException) as exc:
        playbook_repo.spin_out_link_to_card(
            db,
            source.id,
            W,
            segment_label="Core",
            new_card_name="Overflow Card",
        )
    assert exc.value.status_code == 409


def test_spin_out_validates_playbook_id_and_term_cap_before_mutating(db):
    new_workspace(db, "pb W", workspace_id=W)
    source = _card(db, W, "Source Card")
    term_repo.replace_terms(
        db,
        source.id,
        W,
        [
            term_repo.TermInput(term="term one", tier=TermTier.SIGNAL, scope_segment="Core"),
            term_repo.TermInput(term="term two", tier=TermTier.SIGNAL, scope_segment="Core"),
        ],
    )

    # Non-existent playbook_id must fail BEFORE creating a new thesis or removing the source segment.
    before_theses = {t.id for t in thesis_repo.list_all(db, workspace=W)}
    with pytest.raises(LookupError, match="playbook"):
        playbook_repo.spin_out_link_to_card(
            db,
            source.id,
            W,
            segment_label="Core",
            new_card_name="Should Not Persist",
            playbook_id=uuid.uuid4(),
        )
    after_theses = {t.id for t in thesis_repo.list_all(db, workspace=W)}
    assert after_theses == before_theses
    reloaded = thesis_repo.get(db, source.id, workspace=W)
    assert reloaded is not None and any(s.label == "Core" for s in reloaded.segments)

    # Term cap enforced against len(link_terms) BEFORE creating the new thesis.
    with db.cursor() as cur:
        cur.execute("UPDATE tenant SET cap_terms_per_card = 1 WHERE id = %s", (W,))
    with pytest.raises(HTTPException) as exc:
        playbook_repo.spin_out_link_to_card(
            db,
            source.id,
            W,
            segment_label="Core",
            new_card_name="Term Cap Overflow",
        )
    assert exc.value.status_code == 409
    assert {t.id for t in thesis_repo.list_all(db, workspace=W)} == before_theses


def test_spin_out_resolves_company_name_from_master_and_preserves_non_active_source_states(db):
    new_workspace(db, "pb W", workspace_id=W)
    sid_named = _sec(db, "TEST1", "0009200001", "Synthetic Turbine Corp")
    sid_unnamed = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, valid_from) "
            "VALUES (%s, %s, %s, %s, NULL, %s)",
            (sid_unnamed, DATA_TENANT_ID, "TEST2", "0009200002", date(2025, 1, 1)),
        )
    sid_excl = _sec(db, "TEST3", "0009200003", "Excluded Synthetic Co")
    sid_voting = _sec(db, "TEST4", "0009200004", "Voting Synthetic Co")

    source = Thesis(
        id=uuid.uuid4(),
        tenant_id=W,
        name="Test Card A",
        narrative="Synthetic narrative",
        segments=[Segment(label="KeepLink"), Segment(label="SpinLink")],
        basket=[
            BasketMember(
                ticker="TEST1",
                role="generic-role-1",
                security_id=sid_named,
                segment="SpinLink",
            ),
            BasketMember(
                ticker="TEST2",
                role="generic-role-2",
                security_id=sid_unnamed,
                segment="SpinLink",
            ),
            BasketMember(
                ticker="TEST3",
                role="generic-role-3",
                security_id=sid_excl,
                segment="SpinLink",
            ),
            BasketMember(
                ticker="TEST4",
                role="generic-role-4",
                security_id=sid_voting,
                segment="SpinLink",
            ),
        ],
    )
    thesis_repo.upsert(db, source)

    # Seed an out-of-sync excluded candidate for TEST3 and a normal voting candidate for TEST4.
    # TEST1 and TEST2 intentionally have NO source thesis_candidate row.
    candidate_repo.upsert_candidates(
        db,
        source.id,
        W,
        [
            candidate_repo.CandidateUpsert(
                security_id=sid_excl,
                ticker="TEST3",
                company_name="Excluded Synthetic Co",
                state="excluded",
                triage_tier=1,
                proposed_segments=["SpinLink"],
                decision_reason="manual_exclusion",
                seen_by_user=True,
            ),
            candidate_repo.CandidateUpsert(
                security_id=sid_voting,
                ticker="TEST4",
                company_name="Voting Synthetic Co",
                state="voting",
                triage_tier=1,
                proposed_segments=["SpinLink"],
                seen_by_user=True,
            ),
        ],
    )

    res = playbook_repo.spin_out_link_to_card(
        db,
        source.id,
        W,
        segment_label="SpinLink",
        new_card_name="Test Card B",
        playbook_name="Test Playbook Alpha",
    )

    new_cands = {c.security_id: c for c in candidate_repo.list_candidates(db, res.new_thesis.id, W)}
    assert new_cands[sid_named].company_name == "Synthetic Turbine Corp"
    assert new_cands[sid_unnamed].company_name == "TEST2"

    src_cands = {c.security_id: c for c in candidate_repo.list_candidates(db, source.id, W)}
    # Out-of-sync excluded row must NOT be silently rewritten to retired.
    assert src_cands[sid_excl].state == "excluded"
    assert src_cands[sid_excl].decision_reason == "manual_exclusion"
    # Active voting row IS retired cleanly.
    assert src_cands[sid_voting].state == "retired"
    assert src_cands[sid_voting].decision_reason == f"spun_out:{res.new_thesis.id}"
