"""Repository tests for ``repositories/candidate_repo.py`` (durable Build Studio candidate pool)."""

from __future__ import annotations

import uuid
from datetime import date

import pytest
from fastapi import HTTPException

from domain.enums import ContextRole
from domain.scopes import DATA_TENANT_ID
from domain.thesis import Segment, Thesis
from repositories import candidate_repo, thesis_repo
from tests.workspaces import new_workspace

W = uuid.UUID("00000000-0000-0000-0000-000000000310")
V = uuid.UUID("00000000-0000-0000-0000-000000000311")


def _sec(db, ticker: str, cik: str, name: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, cik, name, date(2025, 1, 1)),
        )
    return sid


def _card(db, workspace: uuid.UUID, name: str = "Nuclear SMR") -> Thesis:
    t = Thesis(
        id=uuid.uuid4(),
        tenant_id=workspace,
        name=name,
        narrative="SMR power build-out",
        segments=[Segment(label="Reactors"), Segment(label="Fuel")],
    )
    thesis_repo.upsert(db, t)
    reloaded = thesis_repo.get(db, t.id, workspace=workspace)
    assert reloaded is not None
    return reloaded


def test_upsert_preserves_human_decisions_while_refreshing_evidence_and_alerts(db):
    new_workspace(db, "cand W", workspace_id=W)
    thesis = _card(db, W)
    sid = _sec(db, "SMRX", "0002000001", "SMR Systems Inc")

    (created,) = candidate_repo.upsert_candidates(
        db,
        thesis.id,
        W,
        [
            candidate_repo.CandidateUpsert(
                security_id=sid,
                ticker="SMRX",
                company_name="SMR Systems Inc",
                triage_tier=1,
                proposed_segments=["Reactors"],
                discovery_sources=["efts"],
                matched_terms=["HALEU"],
                filing_hit_count=3,
                operating_hits=3,
                latest_filing_date=date(2026, 2, 1),
                latest_form="10-K",
                fit_summary="Initial filing fit",
                est_purity_pct=72.0,
                est_purity_segment="Reactor Systems",
                est_purity_source_ref="https://sec.gov/10k",
                est_purity_basis="segment_footnote",
            )
        ],
    )
    assert created.state == "inbox"
    assert created.seen_by_user is False

    # Human accepts candidate to voting
    res = candidate_repo.transition_candidate(
        db,
        thesis,
        created.id,
        target_state="voting",
        segments=["Reactors"],
        conviction=4,
        context_role=ContextRole.DIRECT_READ,
        signed_off=True,
    )
    assert res.candidate.state == "voting"
    assert res.added_security_ids == [sid]

    # Re-discovery runs and sends state='inbox' + refreshed evidence + lifecycle alert:
    # human 'voting' state MUST NOT be clobbered!
    (refreshed,) = candidate_repo.upsert_candidates(
        db,
        thesis.id,
        W,
        [
            candidate_repo.CandidateUpsert(
                security_id=sid,
                ticker="SMRX",
                company_name="SMR Systems Inc",
                state="inbox",
                triage_tier=2,
                discovery_sources=["corpus_fts"],
                matched_terms=["microreactor"],
                filing_hit_count=6,
                operating_hits=5,
                latest_filing_date=date(2026, 5, 1),
                latest_form="10-Q",
                evidence_json={"quote": "expanded SMR backlog"},
                fit_summary="Updated filing-grounded fit",
                est_purity_pct=81.5,
                est_purity_segment="Reactor Systems",
                lifecycle_alert_json={"event_kind": "merger_close_8k", "accession": "0002-26-01"},
            )
        ],
    )
    assert refreshed.state == "voting"
    assert refreshed.seen_by_user is True
    assert refreshed.triage_tier == 1
    assert refreshed.discovery_sources == ["efts", "corpus_fts"]
    assert refreshed.matched_terms == ["HALEU", "microreactor"]
    assert refreshed.filing_hit_count == 6
    assert refreshed.latest_filing_date == date(2026, 5, 1)
    assert refreshed.fit_summary == "Updated filing-grounded fit"
    assert refreshed.est_purity_pct == 81.5
    assert refreshed.lifecycle_alert_json == {
        "event_kind": "merger_close_8k",
        "accession": "0002-26-01",
    }

    cleared = candidate_repo.clear_lifecycle_alert(db, thesis.id, created.id, W)
    assert cleared is not None
    assert cleared.lifecycle_alert_json is None


def test_transition_syncs_basket_snapshots_exclusions_and_retire(db):
    new_workspace(db, "cand W", workspace_id=W)
    thesis = _card(db, W)
    sid1 = _sec(db, "OKLX", "0002000010", "Oklo Clone")
    sid2 = _sec(db, "PWRX", "0002000011", "Power Giant")

    c1, c2 = candidate_repo.upsert_candidates(
        db,
        thesis.id,
        W,
        [
            candidate_repo.CandidateUpsert(
                security_id=sid1,
                ticker="OKLX",
                company_name="Oklo Clone",
                proposed_segments=["Reactors"],
                matched_terms=["fast reactor"],
                fit_summary="Fast fission developer",
            ),
            candidate_repo.CandidateUpsert(
                security_id=sid2,
                ticker="PWRX",
                company_name="Power Giant",
                fit_summary="Large utility buyer",
            ),
        ],
    )

    # Transition c1 -> voting
    r1 = candidate_repo.transition_candidate(
        db, thesis, c1.id, target_state="voting", segments=["Reactors"]
    )
    assert r1.added_security_ids == [sid1]
    assert [m.ticker for m in r1.thesis.basket] == ["OKLX"]
    assert r1.thesis.basket[0].surfaced_terms == ["fast reactor"]

    # Transition c2 -> silent (Context)
    r2 = candidate_repo.transition_candidate(
        db, r1.thesis, c2.id, target_state="silent", segments=["Context"]
    )
    assert r2.added_security_ids == [sid2]
    assert r2.candidate.state == "silent"
    assert any(m.security_id == sid2 and m.segment == "Context" for m in r2.thesis.basket)

    # Snapshot count before retiring c1
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM basket_snapshot WHERE thesis_id = %s", (thesis.id,))
        snaps_before_retire = cur.fetchone()["n"]
    assert snaps_before_retire >= 2

    # Transition c1 -> excluded (removes from basket_member, dual-writes thesis_exclusion)
    r3 = candidate_repo.transition_candidate(
        db, r2.thesis, c1.id, target_state="excluded", reason="too early"
    )
    assert r3.candidate.state == "excluded"
    assert r3.candidate.decision_reason == "too early"
    reloaded = thesis_repo.get(db, thesis.id, workspace=W)
    assert reloaded is not None
    assert [m.security_id for m in reloaded.basket] == [sid2]
    assert [(e.security_id, e.reason) for e in reloaded.exclusions] == [(sid1, "too early")]

    # Restoring c1 -> voting removes thesis_exclusion and re-adds to basket_member
    r4 = candidate_repo.transition_candidate(
        db, reloaded, c1.id, target_state="voting", segments=["Reactors"]
    )
    assert r4.added_security_ids == [sid1]
    reloaded2 = thesis_repo.get(db, thesis.id, workspace=W)
    assert reloaded2 is not None
    assert reloaded2.exclusions == []
    assert {m.security_id for m in reloaded2.basket} == {sid1, sid2}

    # Retiring c1 removes from live basket_member while preserving historical basket_snapshot rows
    r5 = candidate_repo.transition_candidate(
        db,
        reloaded2,
        c1.id,
        target_state="retired",
        reason="ch11_bankruptcy",
        retired_source_ref="https://www.sec.gov/Archives/edgar/data/2000010/8k.htm",
    )
    assert r5.candidate.state == "retired"
    assert (
        r5.candidate.retired_source_ref == "https://www.sec.gov/Archives/edgar/data/2000010/8k.htm"
    )
    reloaded3 = thesis_repo.get(db, thesis.id, workspace=W)
    assert reloaded3 is not None
    assert [m.security_id for m in reloaded3.basket] == [sid2]
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM basket_snapshot WHERE thesis_id = %s", (thesis.id,))
        snaps_after_retire = cur.fetchone()["n"]
    assert snaps_after_retire > snaps_before_retire


def test_transition_enforces_workspace_caps(db):
    new_workspace(db, "capped W", workspace_id=W)
    with db.cursor() as cur:
        cur.execute("UPDATE tenant SET cap_companies = 1 WHERE id = %s", (W,))
    thesis = _card(db, W)
    sid1 = _sec(db, "CAP1", "0002000020", "Cap One")
    sid2 = _sec(db, "CAP2", "0002000021", "Cap Two")

    c1, c2 = candidate_repo.upsert_candidates(
        db,
        thesis.id,
        W,
        [
            candidate_repo.CandidateUpsert(security_id=sid1, ticker="CAP1", company_name="Cap One"),
            candidate_repo.CandidateUpsert(security_id=sid2, ticker="CAP2", company_name="Cap Two"),
        ],
    )
    r1 = candidate_repo.transition_candidate(
        db, thesis, c1.id, target_state="voting", segments=["Reactors"]
    )
    with pytest.raises(HTTPException) as exc:
        candidate_repo.transition_candidate(
            db, r1.thesis, c2.id, target_state="voting", segments=["Reactors"]
        )
    assert exc.value.status_code == 409

    # c2 remains in inbox and basket still has only sid1
    c2_after = candidate_repo.get_candidate(db, thesis.id, c2.id, W)
    assert c2_after is not None and c2_after.state == "inbox"


def test_unresolved_dedup_mark_seen_inbox_counts_and_isolation(db):
    new_workspace(db, "cand W", workspace_id=W)
    new_workspace(db, "cand V", workspace_id=V)
    thesis = _card(db, W)
    sid = _sec(db, "INBX", "0002000030", "Inbox Co")

    # Unresolved candidate without security_id deduplicates across repeated runs
    (u1,) = candidate_repo.upsert_candidates(
        db,
        thesis.id,
        W,
        [
            candidate_repo.CandidateUpsert(
                security_id=None,
                ticker="FOREIGN.T",
                company_name="Foreign Reactor KK",
                discovery_sources=["tail_sweep"],
            )
        ],
    )
    (u2,) = candidate_repo.upsert_candidates(
        db,
        thesis.id,
        W,
        [
            candidate_repo.CandidateUpsert(
                security_id=None,
                ticker="FOREIGN.T",
                company_name="Foreign Reactor KK",
                discovery_sources=["gardener"],
            )
        ],
    )
    assert u1.id == u2.id
    assert u2.state == "unresolved"
    assert u2.discovery_sources == ["tail_sweep", "gardener"]

    (inb,) = candidate_repo.upsert_candidates(
        db,
        thesis.id,
        W,
        [candidate_repo.CandidateUpsert(security_id=sid, ticker="INBX", company_name="Inbox Co")],
    )
    assert candidate_repo.inbox_counts_for_workspace(db, W) == {thesis.id: 1}
    assert candidate_repo.inbox_counts_for_workspace(db, W, unseen_only=True) == {thesis.id: 1}
    assert candidate_repo.inbox_counts_for_workspace(db, V) == {}

    assert candidate_repo.mark_seen(db, thesis.id, W, candidate_ids=[inb.id]) == 1
    assert candidate_repo.inbox_counts_for_workspace(db, W) == {thesis.id: 1}
    assert candidate_repo.inbox_counts_for_workspace(db, W, unseen_only=True) == {}

    # Cross-workspace isolation
    assert candidate_repo.list_candidates(db, thesis.id, V) == []
    assert candidate_repo.get_candidate(db, thesis.id, inb.id, V) is None


def test_transition_rejects_fund_conflicts(db):
    new_workspace(db, "fund W", workspace_id=W)
    thesis = _card(db, W)
    sid_eq = _sec(db, "EQTY", "0002000090", "Equity Corp")
    sid_etf = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master "
            "(id, tenant_id, ticker, cik, name, instrument_kind, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, 'etf', %s)",
            (sid_etf, DATA_TENANT_ID, "NUKZ", "0002000091", "Nuclear Theme ETF", date(2025, 1, 1)),
        )

    c_eq, c_etf = candidate_repo.upsert_candidates(
        db,
        thesis.id,
        W,
        [
            candidate_repo.CandidateUpsert(
                security_id=sid_eq, ticker="EQTY", company_name="Equity Corp"
            ),
            candidate_repo.CandidateUpsert(
                security_id=sid_etf, ticker="NUKZ", company_name="Nuclear Theme ETF"
            ),
        ],
    )

    # An ETF cannot enter a voting link or a non-ETFs silent link (Context).
    with pytest.raises(candidate_repo.CandidateTransitionError, match="fund"):
        candidate_repo.transition_candidate(
            db, thesis, c_etf.id, target_state="voting", segments=["Reactors"]
        )
    with pytest.raises(candidate_repo.CandidateTransitionError, match="fund"):
        candidate_repo.transition_candidate(
            db, thesis, c_etf.id, target_state="silent", segments=["Context"]
        )

    # A non-ETF equity cannot enter the ETFs rail.
    with pytest.raises(candidate_repo.CandidateTransitionError, match="not a fund"):
        candidate_repo.transition_candidate(
            db, thesis, c_eq.id, target_state="silent", segments=["ETFs"]
        )

    # An ETF transitions cleanly into silent ETFs.
    res = candidate_repo.transition_candidate(
        db, thesis, c_etf.id, target_state="silent", segments=["ETFs"]
    )
    assert res.candidate.state == "silent"
    assert res.candidate.proposed_segments == ["ETFs"]
