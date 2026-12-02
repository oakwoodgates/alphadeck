"""Synthetic regression tests for Build Studio (`/build/*`) fixes:
1. `_pending_onboarding_count` matches `security_onboarding` statuses (`queued`, `in_progress`).
2. `start_discovery` checks slot/capacity before charging `chain_draft` allowance, serializes per
   thesis, and marks the committed job failed if `_DISCOVERY_EXECUTOR` raises on dispatch.
3. `_batch_confirmed_purity` routes through `db.bitemporal.as_of_many` (no lookahead on past as-of
   views; latest version per `source_ref` wins even when `segment_label` changes).
4. `_commit_single_card` keeps `basket_member`, `thesis_candidate`, and `thesis_exclusion` in sync
   when upgrading an existing thesis with previously excluded/inbox/retired anchors.
5. `add_manual_candidate`, `bulk_transition_candidates`, and `commit_blueprint` roll back partial
   writes when a mid-transaction `HTTPException` (e.g. `workspace_caps.check` 409) is raised.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import allowance, auth
from app.deps import (
    get_conn,
    get_decompose_client,
    get_edgar_client,
    get_research_client,
)
from app.main import app
from app.routers import build_studio as bs_router
from app.routers import workbench as wb_router
from domain.market_time import serve_view
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from ingest.revenue_mix import ingest_revenue_mix
from pipeline import onboarding
from repositories import candidate_repo, draft_job_repo, thesis_repo
from repositories.candidate_repo import CandidateUpsert
from tests.auth_fixtures import sign_out

PASSWORD = "correct horse battery"


def _workspace(
    db,
    label: str,
    *,
    cap_live_cards: int | None = None,
    cap_companies: int | None = None,
    cap_terms: int | None = None,
) -> uuid.UUID:
    wid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, name, kind, cap_live_cards, cap_companies, cap_terms_per_card) "
            "VALUES (%s, %s, 'workspace', %s, %s, %s)",
            (wid, label, cap_live_cards, cap_companies, cap_terms),
        )
    return wid


def _client(email: str) -> TestClient:
    c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    r = c.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


def _security(
    db,
    ticker: str,
    *,
    cik: str | None = None,
    name: str | None = None,
    kind: str = "equity",
) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master "
            "(id, tenant_id, ticker, name, cik, instrument_kind, sector, exchange, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s, 'Industrials', 'Nasdaq', '2025-01-01')",
            (sid, DATA_TENANT_ID, ticker, name or f"{ticker} Synthetic Corp", cik, kind),
        )
    db.commit()
    return sid


class _FakeEfts:
    allow_live = False

    def get_json(self, url: str, cache_key: str, **kw: Any) -> dict[str, Any]:
        return {"hits": {"total": {"value": 0, "relation": "eq"}, "hits": []}}


class _FakeLLM:
    def research(self, **kw: Any) -> str | None:
        return None

    def draft_structured(self, **kw: Any) -> dict[str, Any] | None:
        return None


@pytest.fixture
def fix_env(db, pinned_today, monkeypatch):
    """Isolated workspace with synthetic securities, inline discovery executor, and stubbed ingest."""
    sign_out(app)
    app.dependency_overrides[get_conn] = lambda: db
    app.dependency_overrides[get_edgar_client] = lambda: _FakeEfts()
    app.dependency_overrides[get_research_client] = lambda: _FakeLLM()
    app.dependency_overrides[get_decompose_client] = lambda: _FakeLLM()
    with db.cursor() as cur:
        cur.execute("TRUNCATE app_user CASCADE")
    auth.reset_throttle()
    monkeypatch.delenv("ALPHADECK_SYSTEM_TOKEN", raising=False)
    monkeypatch.delenv("ALPHADECK_COOKIE_SECURE", raising=False)
    get_settings.cache_clear()

    w_main = _workspace(db, "synthetic main")
    user_id = auth.create_user(
        db,
        email="u@syn.test",
        display_name="Synthetic User",
        password=PASSWORD,
        workspace_id=w_main,
    )
    db.commit()

    class _FakeJob:
        def __init__(self, jid: str) -> None:
            self.job_id = jid

    monkeypatch.setattr(
        wb_router,
        "_plan_lane",
        lambda conn, tid, tenant, ids: onboarding.PromotePlan(frozenset(ids), True),
    )
    monkeypatch.setattr(
        wb_router,
        "_kick_member_ingest",
        lambda tid, ids, tenant_id=None: _FakeJob("ing-syn"),
    )
    monkeypatch.setattr(bs_router, "_DISCOVERY_EXECUTOR", lambda fn: fn())

    s_devco = _security(db, "DEVCO", cik="0001000001", name="DevCo Holdings")
    s_tst1 = _security(db, "TST1", cik="0001000002", name="Test One Corp")
    s_tst2 = _security(db, "TST2", cik="0001000003", name="Test Two Corp")
    s_syn1 = _security(db, "SYN1", cik="0001000004", name="Synthetic One Inc")
    s_syn2 = _security(db, "SYN2", cik="0001000005", name="Synthetic Two Inc")
    s_etf = _security(db, "SYNETF", cik="0001000006", name="Synthetic Sector ETF", kind="etf")

    client = _client("u@syn.test")
    with db.cursor() as cur:
        cur.execute("DELETE FROM user_action_count")
    db.commit()

    yield {
        "db": db,
        "asof": pinned_today,
        "workspace": w_main,
        "user_id": user_id,
        "client": client,
        "s_devco": s_devco,
        "s_tst1": s_tst1,
        "s_tst2": s_tst2,
        "s_syn1": s_syn1,
        "s_syn2": s_syn2,
        "s_etf": s_etf,
    }
    app.dependency_overrides.clear()
    auth.reset_throttle()
    get_settings.cache_clear()


def _create_card(
    client: TestClient,
    *,
    name: str = "Synthetic Card",
    anchors: list[str] | None = None,
    links: list[str] | None = None,
) -> uuid.UUID:
    link_labels = links or ["Link Alpha"]
    r = client.post(
        "/build/commit-blueprint",
        json={
            "mode": "single_card",
            "name": name,
            "narrative": "Synthetic supply-chain thesis for regression testing.",
            "links": [
                {
                    "label": lbl,
                    "descriptor": f"{lbl} producers",
                    "role": "direct",
                    "terms": [{"term": f"synthetic widget {idx}", "tier": "signal"}],
                }
                for idx, lbl in enumerate(link_labels, start=1)
            ],
            "anchor_tickers": anchors if anchors is not None else ["DEVCO"],
        },
    )
    assert r.status_code == 200, r.text
    return uuid.UUID(r.json()["cards"][0]["thesis_id"])


# --- 1. _pending_onboarding_count -----------------------------------------------------------------------


def test_pending_onboarding_count_counts_only_queued_and_in_progress(fix_env):
    db = fix_env["db"]
    client = fix_env["client"]
    tid = _create_card(client, anchors=["TST1", "TST2", "SYN1", "SYN2"])

    with db.cursor() as cur:
        cur.execute(
            "DELETE FROM security_onboarding WHERE security_id = ANY(%s)",
            ([fix_env["s_tst1"], fix_env["s_tst2"], fix_env["s_syn1"], fix_env["s_syn2"]],),
        )
        for sid, status in (
            (fix_env["s_tst1"], "queued"),
            (fix_env["s_tst2"], "in_progress"),
            (fix_env["s_syn1"], "done"),
            (fix_env["s_syn2"], "failed"),
        ):
            cur.execute(
                """
                INSERT INTO security_onboarding (tenant_id, security_id, status, source, thesis_id)
                VALUES (%s, %s, %s, 'promote', %s)
                """,
                (DATA_TENANT_ID, sid, status, tid),
            )
    db.commit()

    r = client.get(f"/build/theses/{tid}/studio")
    assert r.status_code == 200, r.text
    assert r.json()["readiness"]["onboarding_pending_count"] == 2


# --- 2. start_discovery allowance order & executor failure cleanup --------------------------------------


def test_start_discovery_does_not_charge_allowance_on_409_or_429(fix_env, monkeypatch):
    db = fix_env["db"]
    client = fix_env["client"]
    ws = fix_env["workspace"]
    uid = fix_env["user_id"]

    monkeypatch.setenv("ALPHADECK_ALLOWANCE_CHAIN_DRAFT_PER_DAY", "5")
    monkeypatch.setenv("ALPHADECK_DRAFT_JOBS_MAX_RUNNING", "1")
    get_settings.cache_clear()

    tid_a = _create_card(client, name="Synthetic Card A", anchors=["TST1"])
    tid_b = _create_card(client, name="Synthetic Card B", anchors=["TST2"])

    # Seed an active discovery job on card A.
    draft_job_repo.create_job(db, thesis_id=tid_a, workspace=ws, job_kind="discovery")
    db.commit()

    # Duplicate discovery on card A -> 409, zero allowance spent.
    r409 = client.post(f"/build/theses/{tid_a}/discover", json={})
    assert r409.status_code == 409, r409.text
    assert allowance.used(db, uid, "chain_draft") == 0

    # Global cap (max_running=1) blocks card B -> 429, zero allowance spent.
    r429 = client.post(f"/build/theses/{tid_b}/discover", json={})
    assert r429.status_code == 429, r429.text
    assert allowance.used(db, uid, "chain_draft") == 0


def test_start_discovery_marks_job_failed_when_executor_raises(fix_env, monkeypatch):
    db = fix_env["db"]
    client = fix_env["client"]
    ws = fix_env["workspace"]
    tid = _create_card(client, name="Synthetic Dispatch Failure", anchors=["TST1"])

    def _boom(_fn):
        raise RuntimeError("executor unavailable")

    monkeypatch.setattr(bs_router, "_DISCOVERY_EXECUTOR", _boom)

    r_fail = client.post(f"/build/theses/{tid}/discover", json={})
    assert r_fail.status_code == 500

    # The committed job row must be failed (never stranded in 'running').
    assert draft_job_repo.active_job_for_thesis(db, tid, workspace=ws, job_kind="discovery") is None
    with db.cursor() as cur:
        cur.execute(
            "SELECT status, stage, error, error_detail FROM draft_job WHERE thesis_id = %s",
            (tid,),
        )
        rows = cur.fetchall()
    assert len(rows) == 1
    assert rows[0]["status"] == "failed"
    assert rows[0]["stage"] == "failed"
    assert rows[0]["error"] == "Discovery could not start. Try again."
    assert "RuntimeError: executor unavailable" in (rows[0]["error_detail"] or "")

    # Subsequent retry with a working executor must succeed (not blocked by 409).
    monkeypatch.setattr(bs_router, "_DISCOVERY_EXECUTOR", lambda fn: fn())
    r_retry = client.post(f"/build/theses/{tid}/discover", json={})
    assert r_retry.status_code == 202, r_retry.text


# --- 3. _batch_confirmed_purity bitemporal & natural-key behavior ---------------------------------------


def test_batch_confirmed_purity_no_lookahead_and_source_ref_superseding(fix_env):
    db = fix_env["db"]
    ws = fix_env["workspace"]
    asof = fix_env["asof"]
    s1 = fix_env["s_tst1"]
    s2 = fix_env["s_tst2"]

    # (a) No lookahead on a past asof view: valid_from <= past_asof, but recorded_at > cutoff.
    past_asof = asof - timedelta(days=30)
    cutoff, _ = serve_view(past_asof)
    assert cutoff is not None

    ingest_revenue_mix(
        db,
        s1,
        segment_label="Widget Core",
        mix_pct=82.0,
        source="10-k-segment",
        source_ref="https://example.invalid/filings/tst1-10k",
        event_date=past_asof - timedelta(days=5),
        tenant_id=ws,
        recorded_at=cutoff + timedelta(days=2),
    )

    # (b) Superseding the same source_ref with a renamed segment_label and lower mix_pct.
    src_ref = "https://example.invalid/filings/tst2-10k"
    t1 = cutoff - timedelta(days=10)
    t2 = cutoff - timedelta(days=5)
    ingest_revenue_mix(
        db,
        s2,
        segment_label="Legacy Segment",
        mix_pct=91.0,
        source="10-k-segment",
        source_ref=src_ref,
        event_date=past_asof - timedelta(days=20),
        tenant_id=ws,
        recorded_at=t1,
    )
    ingest_revenue_mix(
        db,
        s2,
        segment_label="Renamed Segment",
        mix_pct=44.0,
        source="10-k-segment",
        source_ref=src_ref,
        event_date=past_asof - timedelta(days=20),
        tenant_id=ws,
        recorded_at=t2,
    )
    db.commit()

    past_res = bs_router._batch_confirmed_purity(db, ws, [s1, s2], past_asof)
    assert s1 not in past_res, "future-recorded revenue_mix row leaked into past asof view"
    assert past_res[s2] == {
        "mix_pct": 44.0,
        "segment_label": "Renamed Segment",
        "source_ref": src_ref,
    }

    # On live asof (after recorded_at), s1 becomes visible and s2 still keeps only the newer version.
    live_res = bs_router._batch_confirmed_purity(db, ws, [s1, s2], asof)
    assert live_res[s1]["mix_pct"] == 82.0
    assert live_res[s2]["mix_pct"] == 44.0
    assert live_res[s2]["segment_label"] == "Renamed Segment"


# --- 4. _commit_single_card anchor upgrade sync ---------------------------------------------------------


def test_commit_blueprint_upgrade_syncs_excluded_inbox_and_retired_anchors(fix_env):
    db = fix_env["db"]
    client = fix_env["client"]
    ws = fix_env["workspace"]
    tid = _create_card(client, name="Synthetic Upgrade", anchors=["DEVCO"], links=["Link Alpha"])

    # Seed TST1 (to be excluded), TST2 (left in inbox), and SYNETF (to be retired).
    seeded = candidate_repo.upsert_candidates(
        db,
        tid,
        ws,
        [
            CandidateUpsert(
                security_id=fix_env["s_tst1"],
                ticker="TST1",
                company_name="Test One Corp",
                state="inbox",
                proposed_segments=["Old Link"],
                seen_by_user=False,
            ),
            CandidateUpsert(
                security_id=fix_env["s_tst2"],
                ticker="TST2",
                company_name="Test Two Corp",
                state="inbox",
                proposed_segments=["Old Link"],
                seen_by_user=False,
            ),
            CandidateUpsert(
                security_id=fix_env["s_etf"],
                ticker="SYNETF",
                company_name="Synthetic Sector ETF",
                state="inbox",
                seen_by_user=False,
            ),
        ],
    )
    db.commit()
    by_sid = {c.security_id: c for c in seeded}

    r_excl = client.post(
        f"/build/theses/{tid}/candidates/{by_sid[fix_env['s_tst1']].id}/transition",
        json={"target_state": "excluded", "reason": "not ready yet"},
    )
    assert r_excl.status_code == 200, r_excl.text

    r_ret = client.post(
        f"/build/theses/{tid}/candidates/{by_sid[fix_env['s_etf']].id}/transition",
        json={
            "target_state": "retired",
            "reason": "temporarily shelved",
            "retired_source_ref": "https://example.invalid/note",
        },
    )
    assert r_ret.status_code == 200, r_ret.text

    # Confirm exclusion row exists before upgrade.
    pre_thesis = thesis_repo.get(db, tid, workspace=ws)
    assert pre_thesis is not None
    assert any(e.security_id == fix_env["s_tst1"] for e in pre_thesis.exclusions)

    # Upgrade the existing thesis, anchoring TST1, TST2, and SYN_ETF.
    r_up = client.post(
        "/build/commit-blueprint",
        json={
            "mode": "single_card",
            "existing_thesis_id": str(tid),
            "name": "Synthetic Upgrade",
            "narrative": "Updated synthetic narrative.",
            "links": [
                {
                    "label": "Link Alpha",
                    "descriptor": "Primary link",
                    "role": "direct",
                    "terms": [{"term": "synthetic widget 1", "tier": "signal"}],
                }
            ],
            "anchor_tickers": ["TST1", "TST2"],
            "anchor_etfs": ["SYNETF"],
        },
    )
    assert r_up.status_code == 200, r_up.text
    assert r_up.json()["cards"][0]["anchors_added"] == 3

    post_thesis = thesis_repo.get(db, tid, workspace=ws)
    assert post_thesis is not None
    member_by_sid = {m.security_id: m for m in post_thesis.basket}
    assert member_by_sid[fix_env["s_tst1"]].segment == "Link Alpha"
    assert member_by_sid[fix_env["s_tst2"]].segment == "Link Alpha"
    assert member_by_sid[fix_env["s_etf"]].segment == "ETFs"

    # Prior thesis_exclusion row for TST1 must be cleared.
    assert not any(e.security_id == fix_env["s_tst1"] for e in post_thesis.exclusions)
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM thesis_exclusion WHERE thesis_id = %s AND security_id = %s",
            (tid, fix_env["s_tst1"]),
        )
        assert cur.fetchone()["n"] == 0

    # Candidate rows must agree with basket_member placement & clear stale reasons/refs.
    cands = {c.security_id: c for c in candidate_repo.list_candidates(db, tid, ws)}
    for sid in (fix_env["s_tst1"], fix_env["s_tst2"]):
        c = cands[sid]
        assert c.state == "voting"
        assert c.decision_reason is None
        assert c.seen_by_user is True
        assert c.proposed_segments == ["Link Alpha"]

    etf_cand = cands[fix_env["s_etf"]]
    assert etf_cand.state == "silent"
    assert etf_cand.decision_reason is None
    assert etf_cand.retired_source_ref is None
    assert etf_cand.seen_by_user is True
    assert etf_cand.proposed_segments == ["ETFs"]


# --- 5. Rollback hygiene on mid-transaction 409 errors --------------------------------------------------


def test_add_manual_candidate_rolls_back_on_cap_409(fix_env):
    db = fix_env["db"]
    w_cap = _workspace(db, "cap manual", cap_companies=1)
    auth.create_user(
        db, email="cap_m@syn.test", display_name="Cap M", password=PASSWORD, workspace_id=w_cap
    )
    db.commit()
    client = _client("cap_m@syn.test")

    tid = _create_card(client, name="Cap Manual Card", anchors=["DEVCO"])

    # Adding a second distinct company hits cap_companies=1 -> 409.
    r = client.post(
        f"/build/theses/{tid}/candidates/add-manual",
        json={
            "security_id": str(fix_env["s_tst1"]),
            "target_state": "voting",
            "segments": ["Link Alpha"],
        },
    )
    assert r.status_code == 409, r.text

    # A subsequent commit on the shared connection must NOT persist the upserted candidate row.
    db.commit()
    assert candidate_repo.get_candidate_by_security(db, tid, fix_env["s_tst1"], w_cap) is None
    thesis = thesis_repo.get(db, tid, workspace=w_cap)
    assert thesis is not None
    assert {m.security_id for m in thesis.basket} == {fix_env["s_devco"]}


def test_bulk_transition_candidates_rolls_back_on_cap_409(fix_env):
    db = fix_env["db"]
    w_cap = _workspace(db, "cap bulk", cap_companies=2)
    auth.create_user(
        db, email="cap_b@syn.test", display_name="Cap B", password=PASSWORD, workspace_id=w_cap
    )
    db.commit()
    client = _client("cap_b@syn.test")

    tid = _create_card(client, name="Cap Bulk Card", anchors=["DEVCO"])
    cands = candidate_repo.upsert_candidates(
        db,
        tid,
        w_cap,
        [
            CandidateUpsert(
                security_id=fix_env["s_tst1"], ticker="TST1", company_name="Test One Corp"
            ),
            CandidateUpsert(
                security_id=fix_env["s_tst2"], ticker="TST2", company_name="Test Two Corp"
            ),
        ],
    )
    db.commit()

    # Candidate #1 brings total to 2 (ok); candidate #2 exceeds cap_companies=2 -> 409.
    r = client.post(
        f"/build/theses/{tid}/candidates/bulk-transition",
        json={
            "candidate_ids": [str(cands[0].id), str(cands[1].id)],
            "target_state": "voting",
            "segments": ["Link Alpha"],
        },
    )
    assert r.status_code == 409, r.text

    # Neither candidate's transition may survive a subsequent commit on the shared connection.
    db.commit()
    after = {c.security_id: c for c in candidate_repo.list_candidates(db, tid, w_cap)}
    assert after[fix_env["s_tst1"]].state == "inbox"
    assert after[fix_env["s_tst2"]].state == "inbox"
    thesis = thesis_repo.get(db, tid, workspace=w_cap)
    assert thesis is not None
    assert {m.security_id for m in thesis.basket} == {fix_env["s_devco"]}


def test_commit_blueprint_playbook_rolls_back_on_cap_409(fix_env):
    db = fix_env["db"]
    w_cap = _workspace(db, "cap playbook", cap_live_cards=1)
    auth.create_user(
        db, email="cap_p@syn.test", display_name="Cap P", password=PASSWORD, workspace_id=w_cap
    )
    db.commit()
    client = _client("cap_p@syn.test")

    # Card #1 fits cap_live_cards=1; card #2 hits 409 and must roll back card #1 too.
    r = client.post(
        "/build/commit-blueprint",
        json={
            "mode": "playbook",
            "name": "Synthetic Playbook",
            "narrative": "Two-link synthetic playbook exceeding cap_live_cards=1.",
            "links": [
                {
                    "label": "Link Alpha",
                    "descriptor": "First link",
                    "role": "direct",
                    "terms": [{"term": "synthetic alpha", "tier": "signal"}],
                },
                {
                    "label": "Link Beta",
                    "descriptor": "Second link",
                    "role": "direct",
                    "terms": [{"term": "synthetic beta", "tier": "signal"}],
                },
            ],
            "anchor_tickers": ["TST1"],
        },
    )
    assert r.status_code == 409, r.text

    db.commit()
    assert thesis_repo.list_all(db, workspace=w_cap, include_archived=True) == []
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM thesis_candidate WHERE tenant_id = %s", (w_cap,))
        assert cur.fetchone()["n"] == 0
        cur.execute("SELECT count(*) AS n FROM basket_member WHERE tenant_id = %s", (w_cap,))
        assert cur.fetchone()["n"] == 0
        cur.execute("SELECT count(*) AS n FROM thesis_playbook WHERE tenant_id = %s", (w_cap,))
        assert cur.fetchone()["n"] == 0
