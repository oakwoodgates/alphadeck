"""End-to-end API tests for Build Studio (`/build/*`):
- Blueprint generation with live EFTS probing & workspace overlap check
- Commit blueprint (single_card & playbook modes, workspace caps, non-counting draft catalysts)
- Consolidated Build Studio read (batched DATA enrichment, confirmed vs ~est purity, overlap, readiness)
- Scoped terms CRUD & EFTS pre-flight probing (uncounted, max 30 terms)
- Durable Postgres-backed multi-net discovery jobs (inline execution, zero master writes for plain users)
- Atomic candidate transitions (voting/silent/excluded/retired syncing basket_member + basket_snapshot)
- Bulk transitions, mark-seen, manual add (auto-routing ETFs)
- Atomic link mutations (add, rename cascade, reorder, remove recall-safe)
- Link spin-out to sibling card + Playbook
- Ephemeral ~est purity extraction (never writes fact_revenue_mix!)
- Quiet Gardener check (cache-first, zero LLM)
- Cross-workspace 404 isolation
"""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import allowance, auth
from app.deps import (
    get_conn,
    get_decompose_client,
    get_edgar_client,
    get_purity_client,
    get_research_client,
)
from app.main import app
from app.routers import build_studio as bs_router
from app.routers import workbench as wb_router
from domain.extraction import ExtractedFact, ExtractionResult, LocatedPassage, Tier
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from ingest.prices.eod_loader import ingest_prices
from ingest.revenue_mix import ingest_revenue_mix
from llm.purity_estimate import PurityProposal
from pipeline import onboarding
from repositories import corpus_repo, thesis_repo
from tests.auth_fixtures import sign_out

PASSWORD = "correct horse battery"


def _workspace(
    db, label: str, *, cap_live_cards: int | None = None, cap_terms: int | None = None
) -> uuid.UUID:
    wid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, name, kind, cap_live_cards, cap_terms_per_card) "
            "VALUES (%s, %s, 'workspace', %s, %s)",
            (wid, label, cap_live_cards, cap_terms),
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
    sector: str | None = "Biotechnology",
    exchange: str | None = "Nasdaq",
) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master "
            "(id, tenant_id, ticker, name, cik, instrument_kind, sector, exchange, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, '2025-01-01')",
            (sid, DATA_TENANT_ID, ticker, name or f"{ticker} Corp", cik, kind, sector, exchange),
        )
    db.commit()
    return sid


def _synthetic_bars(asof: date, n: int, *, base: float = 20.0, vol: int = 250_000) -> list[dict]:
    days: list[date] = []
    d = asof
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    return [
        {
            "d": day,
            "open": base + 0.1 * i,
            "high": base + 0.1 * i + 0.5,
            "low": base + 0.1 * i - 0.5,
            "close": base + 0.1 * i,
            "volume": vol,
        }
        for i, day in enumerate(days)
    ]


class _FakeEfts:
    allow_live = False

    def __init__(self, pages: dict[str, dict[str, Any]] | None = None) -> None:
        self._pages = pages or {}

    def get_json(self, url: str, cache_key: str, **kw: Any) -> dict[str, Any]:
        if cache_key in self._pages:
            return self._pages[cache_key]
        return {"hits": {"total": {"value": 0, "relation": "eq"}, "hits": []}}


class _FakeBlueprintLLM:
    def __init__(
        self, structured: dict[str, Any] | None = None, research_text: str | None = None
    ) -> None:
        self._structured = structured
        self._research_text = research_text

    def research(self, **kw: Any) -> str | None:
        return self._research_text

    def draft_structured(self, **kw: Any) -> dict[str, Any] | None:
        return self._structured


def _efts_page(*hits: tuple[str, str, str, str]) -> dict[str, Any]:
    """Build an EFTS page from tuples of ``(cik10, display_name, form, file_date)``."""
    return {
        "hits": {
            "total": {"value": len(hits), "relation": "eq"},
            "hits": [
                {
                    "_source": {
                        "ciks": [cik],
                        "display_names": [disp],
                        "form": form,
                        "file_date": fdate,
                        "adsh": f"{cik}-26-{idx:06d}",
                    }
                }
                for idx, (cik, disp, form, fdate) in enumerate(hits, start=1)
            ],
        }
    }


@pytest.fixture
def env(db, pinned_today, monkeypatch):
    """Two isolated workspaces A & B, seeded DATA securities, inline discovery executor, stubbed ingest kicks."""
    sign_out(app)
    app.dependency_overrides[get_conn] = lambda: db
    with db.cursor() as cur:
        cur.execute("TRUNCATE app_user CASCADE")
    auth.reset_throttle()
    monkeypatch.delenv("ALPHADECK_SYSTEM_TOKEN", raising=False)
    monkeypatch.delenv("ALPHADECK_COOKIE_SECURE", raising=False)
    get_settings.cache_clear()

    w_a = _workspace(db, "build A")
    w_b = _workspace(db, "build B")
    auth.create_user(db, email="a@bs.test", display_name="A", password=PASSWORD, workspace_id=w_a)
    auth.create_user(db, email="b@bs.test", display_name="B", password=PASSWORD, workspace_id=w_b)
    db.commit()

    # Stub fast-lane ingest so tests never spawn background price/SEC threads.
    kicked: list[set[uuid.UUID]] = []

    class _FakeJob:
        def __init__(self, jid: str) -> None:
            self.job_id = jid

    monkeypatch.setattr(
        wb_router,
        "_plan_lane",
        lambda conn, tid, tenant, ids: onboarding.PromotePlan(frozenset(ids), True),
    )

    def _kick(tid, ids, tenant_id=None):
        kicked.append(set(ids))
        return _FakeJob(f"ing-{len(kicked)}")

    monkeypatch.setattr(wb_router, "_kick_member_ingest", _kick)
    # Run discovery background jobs inline on the test thread.
    monkeypatch.setattr(bs_router, "_DISCOVERY_EXECUTOR", lambda fn: fn())

    s_core = _security(db, "CMPS", cik="0001816590", name="Compass Pathways plc")
    s_peer = _security(db, "MNMD", cik="0001813814", name="MindMed Inc")
    s_noise = _security(db, "NOIS", cik="0001999111", name="Noise Bank Trust")
    s_etf = _security(
        db, "PSIL", cik="0001850001", name="AdvisorShares Psychedelics ETF", kind="etf"
    )

    asof = pinned_today
    ingest_prices(db, s_core, _synthetic_bars(asof, 30, base=10.0, vol=100_000))
    ingest_prices(db, s_peer, _synthetic_bars(asof, 30, base=15.0, vol=200_000))
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO fact_shares_outstanding (tenant_id, security_id, shares, source, source_ref, valid_from) "
            "VALUES (%s, %s, %s, '10-k', 'https://www.sec.gov/Archives/edgar/data/1816590/000181659026000001/', %s)",
            (DATA_TENANT_ID, s_core, 50_000_000, asof - timedelta(days=10)),
        )
        cur.execute(
            "INSERT INTO fact_cash_burn (tenant_id, security_id, cash_usd, quarterly_burn_usd, source, source_ref, valid_from) "
            "VALUES (%s, %s, %s, %s, '10-q', 'https://www.sec.gov/Archives/edgar/data/1816590/000181659026000002/', %s)",
            (DATA_TENANT_ID, s_core, 120_000_000, 20_000_000, asof - timedelta(days=10)),
        )
    db.commit()

    a = _client("a@bs.test")
    b = _client("b@bs.test")

    yield {
        "db": db,
        "asof": asof,
        "w_a": w_a,
        "w_b": w_b,
        "a": a,
        "b": b,
        "s_core": s_core,
        "s_peer": s_peer,
        "s_noise": s_noise,
        "s_etf": s_etf,
        "kicked": kicked,
    }
    app.dependency_overrides.clear()
    auth.reset_throttle()
    get_settings.cache_clear()


def _commit_sample_card(
    env, client: TestClient | None = None, name: str = "Psychedelics"
) -> uuid.UUID:
    c = client or env["a"]
    r = c.post(
        "/build/commit-blueprint",
        json={
            "mode": "single_card",
            "name": name,
            "narrative": "Psychedelics following the state-by-state cannabis legalization curve.",
            "links": [
                {
                    "label": "Clinical Developers",
                    "descriptor": "FDA drug sponsors",
                    "role": "direct",
                    "terms": [{"term": "psilocybin", "tier": "signal"}],
                },
                {
                    "label": "GMP API Suppliers",
                    "descriptor": "Controlled substance synthesis",
                    "role": "bottleneck",
                    "terms": [{"term": "cGMP psilocybin", "tier": "signal"}],
                },
            ],
            "umbrella_terms": [{"term": "psychedelic therapy", "tier": "broad"}],
            "anchor_tickers": ["CMPS"],
            "anchor_etfs": ["PSIL"],
            "draft_catalysts": [{"label": "FDA advisory panel readout", "when_label": "H2"}],
            "draft_kill_criteria": ["DEA blocks Schedule II rescheduling"],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "single_card"
    assert len(body["cards"]) == 1
    return uuid.UUID(body["cards"][0]["thesis_id"])


def test_blueprint_and_workspace_overlap(env):
    # First commit a card in workspace A and another in workspace B to verify overlap isolation.
    card_a = _commit_sample_card(env, env["a"], name="Existing Psychedelics Card")
    _commit_sample_card(env, env["b"], name="Foreign B Card")

    fake_llm = _FakeBlueprintLLM(
        structured={
            "links": [
                {
                    "label": "Clinical Developers",
                    "descriptor": "Drug sponsors",
                    "role": "direct",
                    "why_capital_rotates": "First wave of liquidity flows to lead trials.",
                    "suggested_terms": [
                        {
                            "term": "psilocybin",
                            "recommended_tier": "signal",
                            "reason": "Core active molecule",
                        },
                    ],
                },
                {
                    "label": "GMP Synthesis",
                    "descriptor": "Picks and shovels API supply",
                    "role": "bottleneck",
                    "why_capital_rotates": "Supply bottlenecks tighten ahead of Phase III.",
                    "suggested_terms": [
                        {
                            "term": "psychedelic API",
                            "recommended_tier": "signal",
                            "reason": "Manufacturing chokepoint",
                        },
                    ],
                },
                {
                    "label": "Clinic Networks",
                    "descriptor": "Care delivery",
                    "role": "ecosystem",
                    "why_capital_rotates": "Reimbursement unlocks clinic scaling.",
                    "suggested_terms": [
                        {
                            "term": "ketamine clinic",
                            "recommended_tier": "broad",
                            "reason": "Delivery channel",
                        },
                    ],
                },
            ],
            "umbrella_terms": [
                {
                    "term": "psychedelic therapy",
                    "recommended_tier": "broad",
                    "reason": "Theme umbrella",
                },
                {
                    "term": "neuroplastogen",
                    "recommended_tier": "signal",
                    "reason": "Next-gen class",
                },
            ],
            "suggested_etfs": [{"ticker": "PSIL", "reason": "Pure-play thematic ETF"}],
            "draft_catalysts": [{"date_hint": "next year", "description": "FDA NDA submission"}],
            "draft_kill_criteria": ["FDA rejects clinical trial design"],
        },
        research_text="Qualitative research notes on psychedelics bottlenecks.",
    )
    fake_efts = _FakeEfts(
        {
            "efts/psilocybin_0.json": _efts_page(
                (
                    "0001816590",
                    "Compass Pathways plc  (CMPS)  (CIK 0001816590)",
                    "10-K",
                    "2026-02-20",
                )
            )
        }
    )
    app.dependency_overrides[get_research_client] = lambda: fake_llm
    app.dependency_overrides[get_decompose_client] = lambda: fake_llm
    app.dependency_overrides[get_edgar_client] = lambda: fake_efts

    r = env["a"].post(
        "/build/blueprint",
        json={
            "name": "New Psychedelics Wave",
            "narrative": "Next-gen psychedelic medicine approvals",
            "anchor_tickers": ["CMPS"],
            "anchor_etfs": ["PSIL"],
            "seed_terms": ["psilocybin"],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["llm_available"] is True
    assert len(body["links"]) == 3
    assert body["draft_catalysts"][0]["counting"] is False
    # Probe telemetry populated for psilocybin
    psi = next(t for t in body["umbrella_terms"] if t["term"] == "psilocybin")
    assert psi["probe"]["total_hits"] == 1
    assert psi["probe"]["sample_tickers"] == ["CMPS"]
    # Workspace overlap finds A's existing card and NEVER B's foreign card!
    overlap_ids = [o["thesis_id"] for o in body["workspace_overlaps"]]
    assert overlap_ids == [str(card_a)]
    assert "CMPS" in body["workspace_overlaps"][0]["matched_tickers"]


def test_commit_blueprint_single_card_playbook_and_caps(env):
    db = env["db"]
    tid = _commit_sample_card(env)

    # Verify draft catalysts wrote ONLY to `catalyst` (counting=False), NEVER to `fact_thesis_catalyst`.
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM catalyst WHERE thesis_id = %s", (tid,))
        assert cur.fetchone()["n"] == 1
        cur.execute("SELECT count(*) AS n FROM fact_thesis_catalyst WHERE thesis_id = %s", (tid,))
        assert cur.fetchone()["n"] == 0
    # Verify start_member_load was kicked for the new anchors (CMPS + PSIL).
    assert (
        env["kicked"] and env["s_core"] in env["kicked"][-1] and env["s_etf"] in env["kicked"][-1]
    )

    # Commit in playbook mode -> creates Playbook + 2 sibling cards.
    r_pb = env["a"].post(
        "/build/commit-blueprint",
        json={
            "mode": "playbook",
            "name": "Nuclear Power",
            "playbook_name": "Nuclear Value Chain",
            "narrative": "Nuclear renaissance across fuel and reactors.",
            "links": [
                {
                    "label": "Uranium Fuel",
                    "descriptor": "Enrichment and HALEU",
                    "role": "bottleneck",
                    "terms": [{"term": "HALEU", "tier": "signal"}],
                },
                {
                    "label": "SMR Developers",
                    "descriptor": "Next-gen reactors",
                    "role": "direct",
                    "terms": [{"term": "small modular reactor", "tier": "signal"}],
                },
            ],
            "umbrella_terms": [{"term": "nuclear power", "tier": "broad"}],
            "anchor_tickers": ["CMPS", "ZZQX"],
            "anchor_etfs": ["ZZQE"],
        },
    )
    assert r_pb.status_code == 200, r_pb.text
    pb_body = r_pb.json()
    assert pb_body["mode"] == "playbook"
    assert pb_body["playbook_id"] is not None
    assert len(pb_body["cards"]) == 2
    # the anchors go on the first card; one with no company in the company list is named, never guessed (#11)
    assert [c["anchors_added"] for c in pb_body["cards"]] == [1, 0]
    assert [c["anchors_not_added"] for c in pb_body["cards"]] == [["ZZQX", "ZZQE"], []]

    # Workspace cap enforcement: cap live cards at 3 (already have 3 live cards -> 4th must 409).
    with db.cursor() as cur:
        cur.execute("UPDATE tenant SET cap_live_cards = 3 WHERE id = %s", (env["w_a"],))
    db.commit()
    r_cap = env["a"].post(
        "/build/commit-blueprint",
        json={
            "mode": "single_card",
            "name": "Over Cap Card",
            "narrative": "Should be refused by workspace cap",
        },
    )
    assert r_cap.status_code == 409, r_cap.text


def test_quick_create_is_a_bare_single_card_commit(env):
    """The wizard's Quick Create: a single-card commit with only a name and narrative. It writes the card
    with the three fixed links and nothing else, kicks no load and spends no allowance."""
    db = env["db"]
    r = env["a"].post(
        "/build/commit-blueprint",
        json={
            "mode": "single_card",
            "name": "Bare Card",
            "narrative": "A hunch with no blueprint yet.",
            "links": [],
            "umbrella_terms": [],
            "anchor_tickers": [],
            "anchor_etfs": [],
            "draft_catalysts": [],
            "draft_kill_criteria": [],
        },
    )
    assert r.status_code == 200, r.text
    card = r.json()["cards"][0]
    assert card["terms_count"] == 0 and card["anchors_added"] == 0
    assert card["ingest"] is None and card["onboarding"] is None
    tid = uuid.UUID(card["thesis_id"])
    stored = thesis_repo.get(db, tid, workspace=env["w_a"])
    assert stored is not None
    assert [s.label for s in stored.segments] == ["Context", "ETFs", "Bench"]
    assert stored.basket == [] and stored.catalysts == [] and stored.kill_criteria == []
    assert env["kicked"] == []
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM thesis_term WHERE thesis_id = %s", (tid,))
        assert cur.fetchone()["n"] == 0
        cur.execute("SELECT count(*) AS n FROM thesis_candidate WHERE thesis_id = %s", (tid,))
        assert cur.fetchone()["n"] == 0
        cur.execute("SELECT term_set FROM thesis WHERE id = %s", (tid,))
        assert cur.fetchone()["term_set"] == []
        cur.execute("SELECT count(*) AS n FROM user_action_count")
        assert cur.fetchone()["n"] == 0


def test_studio_read_enrichment_terms_probe_and_discovery_lifecycle(
    env, monkeypatch, draft_runs_dir
):
    db = env["db"]
    tid = _commit_sample_card(env)
    # Also create a second card holding CMPS to verify cross-card `other_cards` overlap.
    other_tid = _commit_sample_card(env, name="Overlap Card")

    # Ratify confirmed purity for CMPS in workspace A (private to A).
    ingest_revenue_mix(
        db,
        env["s_core"],
        segment_label="COMP360 Psilocybin",
        mix_pct=95.0,
        tenant_id=env["w_a"],
        source="10-k-segment",
        source_ref="https://www.sec.gov/Archives/edgar/data/1816590/000181659026000001/",
        event_date=env["asof"] - timedelta(days=5),
        ratified_by="a@bs.test",
    )
    db.commit()

    # 1. Terms GET / PUT & EFTS probe (uncounted)
    r_terms = env["a"].get(f"/build/theses/{tid}/terms")
    assert r_terms.status_code == 200
    assert len(r_terms.json()) == 3

    r_put = env["a"].put(
        f"/build/theses/{tid}/terms",
        json={
            "terms": [
                {"term": "psilocybin", "tier": "signal", "scope_segment": "Clinical Developers"},
                {"term": "psychedelic therapy", "tier": "broad", "scope_segment": None},
            ]
        },
    )
    assert r_put.status_code == 200, r_put.text
    assert len(r_put.json()) == 2

    fake_efts = _FakeEfts(
        {
            "efts/psilocybin_0.json": _efts_page(
                (
                    "0001816590",
                    "Compass Pathways plc  (CMPS)  (CIK 0001816590)",
                    "10-K",
                    env["asof"].isoformat(),
                ),
                (
                    "0001813814",
                    "MindMed Inc  (MNMD)  (CIK 0001813814)",
                    "10-K",
                    env["asof"].isoformat(),
                ),
                (
                    "0001813814",
                    "MindMed Inc  (MNMD)  (CIK 0001813814)",
                    "10-Q",
                    env["asof"].isoformat(),
                ),
                (
                    "0001999111",
                    "Noise Bank Trust  (NOIS)  (CIK 0001999111)",
                    "424B2",
                    env["asof"].isoformat(),
                ),
            )
        }
    )
    app.dependency_overrides[get_edgar_client] = lambda: fake_efts
    app.dependency_overrides[get_research_client] = lambda: _FakeBlueprintLLM()
    app.dependency_overrides[get_decompose_client] = lambda: _FakeBlueprintLLM()

    with db.cursor() as cur:
        cur.execute("DELETE FROM user_action_count")
    db.commit()

    r_probe = env["a"].post(
        f"/build/theses/{tid}/terms/probe",
        json={"terms": ["psilocybin"], "persist": True},
    )
    assert r_probe.status_code == 200, r_probe.text
    assert r_probe.json()["results"][0]["probe"]["total_hits"] == 4
    assert r_probe.json()["updated_terms"] == 1
    # Probing is uncounted (zero allowance spent).
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM user_action_count")
        assert cur.fetchone()["n"] == 0

    # 2. Multi-net discovery job (runs inline; plain user writes ZERO security_master rows).
    # Patch connect_job to reuse the test db connection (wrapping close as no-op so fixture stays open).
    class _ConnProxy:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

        def close(self) -> None:
            pass

    monkeypatch.setattr(bs_router, "connect_job", lambda: _ConnProxy(db))

    with db.cursor() as cur:
        cur.execute("SELECT * FROM security_master ORDER BY id")
        master_before = cur.fetchall()

    r_disc = env["a"].post(
        f"/build/theses/{tid}/discover",
        json={"include_tail_sweep": False},
    )
    assert r_disc.status_code == 202, r_disc.text
    job_id = r_disc.json()["job_id"]
    assert r_disc.json()["status"] == "done"

    r_job = env["a"].get(f"/build/theses/{tid}/jobs/{job_id}")
    assert r_job.status_code == 200 and r_job.json()["status"] == "done"
    assert env["a"].get(f"/build/theses/{tid}/jobs/active").json() is None

    # The run's saved artifact holds every row it found, the card's own voting member included, each with
    # its CIK: what the recall re-score scores (invariant #9).
    saved = list((draft_runs_dir / str(tid)).glob(f"*-{job_id}.json"))
    assert len(saved) == 1
    run_cands = json.loads(saved[0].read_text(encoding="utf-8"))["candidates"]
    cik_by_ticker = {c["ticker"]: c["cik"] for c in run_cands if c["security_id"]}
    assert cik_by_ticker == {
        "CMPS": "0001816590",
        "MNMD": "0001813814",
        "NOIS": "0001999111",
    }

    # Shared security_master untouched by plain user's discovery.
    with db.cursor() as cur:
        cur.execute("SELECT * FROM security_master ORDER BY id")
        assert cur.fetchall() == master_before

    # 3. Inbox counts across workspace
    r_ic = env["a"].get("/build/inbox-counts")
    assert r_ic.status_code == 200
    assert r_ic.json()["counts"][str(tid)] == 2  # MNMD (Tier 1) + NOIS (Tier 3)
    assert r_ic.json()["unseen_counts"][str(tid)] == 2
    assert env["b"].get("/build/inbox-counts").json() == {"counts": {}, "unseen_counts": {}}

    # 4. Consolidated Build Studio read
    r_studio = env["a"].get(f"/build/theses/{tid}/studio", params={"asof": env["asof"].isoformat()})
    assert r_studio.status_code == 200, r_studio.text
    studio = r_studio.json()
    assert studio["counts"]["voting"] == 1
    assert studio["counts"]["silent"] == 1
    assert studio["counts"]["inbox"] == 2
    assert studio["counts"]["tier1"] == 1
    assert studio["counts"]["tier3"] == 1
    assert studio["readiness"]["voting_count"] == 1
    assert studio["readiness"]["etf_count"] == 1
    assert studio["readiness"]["priced_count"] == 1
    assert studio["readiness"]["purity_confirmed_count"] == 1
    assert studio["readiness"]["catalysts_count"] == 1
    assert studio["readiness"]["kill_criteria_count"] == 1

    by_ticker = {c["ticker"]: c for c in studio["candidates"]}
    cmps = by_ticker["CMPS"]
    assert cmps["latest_price"] is not None
    assert cmps["adv_20d_usd"] is not None and cmps["adv_20d_usd"] > 0
    assert cmps["market_cap_usd"] is not None and cmps["cap_tier"] is not None
    assert cmps["runway_months"] == 18.0
    assert cmps["confirmed_purity_pct"] == 95.0
    assert [o["thesis_id"] for o in cmps["other_cards"]] == [str(other_tid)]

    # 5. Mark seen clears unseen badge
    r_seen = env["a"].post(f"/build/theses/{tid}/candidates/mark-seen", json={})
    assert r_seen.status_code == 200 and r_seen.json()["updated_count"] == 2
    assert env["a"].get("/build/inbox-counts").json()["unseen_counts"] == {}

    # 6. Atomic transitions: MNMD inbox -> voting -> retired (preserving basket_snapshot!)
    mnmd_id = by_ticker["MNMD"]["id"]
    nois_id = by_ticker["NOIS"]["id"]

    r_accept = env["a"].post(
        f"/build/theses/{tid}/candidates/{mnmd_id}/transition",
        json={
            "target_state": "voting",
            "segments": ["Clinical Developers"],
            "conviction": 4,
            "thesis_fit": "Lead LSD clinical sponsor",
            "signed_off": True,
        },
    )
    assert r_accept.status_code == 200, r_accept.text
    assert r_accept.json()["candidate"]["state"] == "voting"
    assert r_accept.json()["candidate"]["conviction"] == 4
    assert r_accept.json()["ingest"] is not None

    # Verify basket_member AND basket_snapshot updated.
    reloaded = thesis_repo.get(db, tid, workspace=env["w_a"])
    assert any(m.security_id == env["s_peer"] for m in reloaded.basket)
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM basket_snapshot WHERE thesis_id = %s", (tid,))
        snap_before_retire = cur.fetchone()["n"]
        assert snap_before_retire >= 2

    # Retire MNMD -> removes from basket_member while preserving all prior basket_snapshot rows!
    r_retire = env["a"].post(
        f"/build/theses/{tid}/candidates/{mnmd_id}/transition",
        json={
            "target_state": "retired",
            "reason": "acquired",
            "retired_source_ref": "https://www.sec.gov/Archives/edgar/data/1813814/000181381426000099/",
        },
    )
    assert r_retire.status_code == 200, r_retire.text
    assert r_retire.json()["candidate"]["state"] == "retired"
    assert r_retire.json()["candidate"]["decision_reason"] == "acquired"
    reloaded_after = thesis_repo.get(db, tid, workspace=env["w_a"])
    assert not any(m.security_id == env["s_peer"] for m in reloaded_after.basket)
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM basket_snapshot WHERE thesis_id = %s", (tid,))
        assert cur.fetchone()["n"] >= snap_before_retire

    # 7. Bulk transition: exclude NOIS
    r_bulk = env["a"].post(
        f"/build/theses/{tid}/candidates/bulk-transition",
        json={"candidate_ids": [nois_id], "target_state": "excluded", "reason": "structured notes"},
    )
    assert r_bulk.status_code == 200, r_bulk.text
    assert len(r_bulk.json()["updated"]) == 1
    assert r_bulk.json()["updated"][0]["state"] == "excluded"


def test_manual_add_links_spin_out_extract_purity_and_gardener(env, monkeypatch, ops_issue_sink):
    db = env["db"]
    tid = _commit_sample_card(env)

    # 1. Add-manual equity + ETF auto-routing
    s_new_etf = _security(db, "BION", cik="0001850099", name="Bio Theme ETF", kind="etf")
    r_add_eq = env["a"].post(
        f"/build/theses/{tid}/candidates/add-manual",
        json={
            "security_id": str(env["s_peer"]),
            "target_state": "voting",
            "segments": ["GMP API Suppliers"],
            "conviction": 5,
        },
    )
    assert r_add_eq.status_code == 200, r_add_eq.text
    mnmd_cand_id = r_add_eq.json()["candidate"]["id"]
    assert r_add_eq.json()["candidate"]["state"] == "voting"
    assert r_add_eq.json()["candidate"]["segments"] == ["GMP API Suppliers"]
    assert r_add_eq.json()["candidate"]["conviction"] == 5

    # Explicit null clears conviction & context_role (WB#1 reversibility); omitted fields preserve them.
    r_ctx = env["a"].post(
        f"/build/theses/{tid}/candidates/{mnmd_cand_id}/transition",
        json={"target_state": "voting", "context_role": "direct_read"},
    )
    assert r_ctx.status_code == 200, r_ctx.text
    assert r_ctx.json()["candidate"]["conviction"] == 5
    assert r_ctx.json()["candidate"]["context_role"] == "direct_read"

    r_clr = env["a"].post(
        f"/build/theses/{tid}/candidates/{mnmd_cand_id}/transition",
        json={"target_state": "voting", "conviction": None, "context_role": None},
    )
    assert r_clr.status_code == 200, r_clr.text
    assert r_clr.json()["candidate"]["conviction"] is None
    assert r_clr.json()["candidate"]["context_role"] is None

    r_add_etf = env["a"].post(
        f"/build/theses/{tid}/candidates/add-manual",
        json={"security_id": str(s_new_etf), "target_state": "voting"},
    )
    assert r_add_etf.status_code == 200, r_add_etf.text
    # Master ETF auto-routed to silent ETFs rail!
    assert r_add_etf.json()["candidate"]["state"] == "silent"
    assert r_add_etf.json()["candidate"]["segments"] == ["ETFs"]

    # 2. Link mutations: add -> rename (cascading!) -> reorder -> remove
    r_add_lk = env["a"].post(
        f"/build/theses/{tid}/links",
        json={"action": "add", "label": "Care Clinics", "descriptor": "Treatment centers"},
    )
    assert r_add_lk.status_code == 200
    assert any(s["label"] == "Care Clinics" for s in r_add_lk.json()["segments"])

    r_ren = env["a"].post(
        f"/build/theses/{tid}/links",
        json={"action": "rename", "label": "GMP API Suppliers", "new_label": "API Manufacturing"},
    )
    assert r_ren.status_code == 200, r_ren.text
    assert any(
        m["segment"] == "API Manufacturing" and m["ticker"] == "MNMD"
        for m in r_ren.json()["basket"]
    )
    terms_after = env["a"].get(f"/build/theses/{tid}/terms").json()
    assert any(t["scope_segment"] == "API Manufacturing" for t in terms_after)

    r_reord = env["a"].post(
        f"/build/theses/{tid}/links",
        json={
            "action": "reorder",
            "order": ["Care Clinics", "API Manufacturing", "Clinical Developers"],
        },
    )
    assert r_reord.status_code == 200
    non_silent = [
        s["label"]
        for s in r_reord.json()["segments"]
        if s["label"] not in ("Context", "ETFs", "Bench")
    ]
    assert non_silent == ["Care Clinics", "API Manufacturing", "Clinical Developers"]

    r_rem = env["a"].post(
        f"/build/theses/{tid}/links", json={"action": "remove", "label": "Care Clinics"}
    )
    assert r_rem.status_code == 200
    assert all(s["label"] != "Care Clinics" for s in r_rem.json()["segments"])

    # 3. Extract purity: writes ephemeral ~est ONLY onto thesis_candidate, NEVER fact_revenue_mix!
    def _fake_extract(client, cik, *, include_annual=False, dropped):
        assert include_annual is True
        dropped.append("RuntimeError")
        return ExtractionResult(
            facts=[
                ExtractedFact(
                    fact_type="revenue_mix",
                    tier=Tier.HUMAN,
                    value=None,
                    source="20-f-segment",
                    source_ref="https://www.sec.gov/Archives/edgar/data/1813814/000181381426000010/",
                    event_date=env["asof"] - timedelta(days=15),
                    located_passages=[
                        LocatedPassage(
                            kind="segment",
                            source_ref="https://www.sec.gov/Archives/edgar/data/1813814/000181381426000010/",
                            anchor="segment",
                            excerpt="Therapeutics revenue $84M of $100M total revenue.",
                        )
                    ],
                )
            ]
        )

    monkeypatch.setattr(bs_router, "extract_purity_for_security", _fake_extract)
    monkeypatch.setattr(
        bs_router,
        "propose_purity",
        lambda llm, narrative, fact: PurityProposal(
            pct=84.0, reason="Therapeutics $84M / $100M", segment="Therapeutics"
        ),
    )
    app.dependency_overrides[get_edgar_client] = lambda: _FakeEfts()
    app.dependency_overrides[get_purity_client] = lambda: object()

    with db.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM fact_revenue_mix WHERE security_id = %s", (env["s_peer"],)
        )
        assert cur.fetchone()["n"] == 0

    r_ext = env["a"].post(f"/build/theses/{tid}/candidates/{mnmd_cand_id}/extract-purity")
    assert r_ext.status_code == 200, r_ext.text
    ext_body = r_ext.json()
    assert ext_body["candidate"]["est_purity_pct"] == 84.0
    assert ext_body["candidate"]["est_purity_segment"] == "Therapeutics"
    # An exhibit it could not read is counted for the steward, with no user and no company.
    (lost,) = [r for r in ops_issue_sink.reports if r.kind == "purity_exhibit_unread"]
    assert (lost.message, lost.user_id, lost.security_id) == ("RuntimeError", None, None)
    assert ext_body["candidate"]["confirmed_purity_pct"] is None
    # Structural Invariant #3 proof: ZERO rows written to fact_revenue_mix!
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM fact_revenue_mix WHERE security_id = %s", (env["s_peer"],)
        )
        assert cur.fetchone()["n"] == 0

    # 4. Spin out "API Manufacturing" into sibling card + Playbook!
    r_spin = env["a"].post(
        f"/build/theses/{tid}/spin-out",
        json={
            "segment_label": "API Manufacturing",
            "new_card_name": "Psychedelic API Bottleneck",
            "playbook_name": "Psychedelics Umbrella",
        },
    )
    assert r_spin.status_code == 200, r_spin.text
    spin_body = r_spin.json()
    assert spin_body["moved_security_ids"] == [str(env["s_peer"])]
    assert spin_body["moved_terms"] == 1
    assert spin_body["playbook_name"] == "Psychedelics Umbrella"

    # 5. Gardener check (cache-first, zero LLM): detects a new entrant from security_business_profile!
    s_entrant = _security(db, "ATAI", cik="0001840904", name="atai Life Sciences")
    corpus_repo.upsert_profile(
        db,
        security_id=s_entrant,
        cik="0001840904",
        form="10-K",
        filing_accession="0001840904-26-000001",
        filing_date=env["asof"] - timedelta(days=2),
        source_url="https://www.sec.gov/Archives/edgar/data/1840904/000184090426000001/",
        item1_text="We develop clinical psilocybin therapies for treatment-resistant depression.",
    )
    db.commit()

    r_gard = env["a"].post(f"/build/theses/{tid}/gardener-check")
    assert r_gard.status_code == 200, r_gard.text
    g_body = r_gard.json()
    assert g_body["theses_scanned"] == 1
    assert g_body["entrants_detected"] >= 1
    assert g_body["entrants_written"] >= 1
    studio_after = env["a"].get(f"/build/theses/{tid}/studio").json()
    assert any(c["ticker"] == "ATAI" and c["state"] == "inbox" for c in studio_after["candidates"])

    # No filing list is stored for the members, so the check says it did not finish and names them.
    assert g_body["finished"] is False
    assert any("filing list is not stored yet" in s for s in g_body["not_checked"])
    assert not [r for r in ops_issue_sink.reports if r.kind == "gardener_unfinished"]

    # A failed read is said on the reply in plain words and counted for the steward.
    def _broken(*_a, **_k):
        raise RuntimeError("raw detail")

    monkeypatch.setattr("pipeline.gardener._load_recent_profiles", _broken)
    r_fail = env["a"].post(f"/build/theses/{tid}/gardener-check")
    assert r_fail.status_code == 200 and "raw detail" not in r_fail.text
    assert "new entrants were not checked" in r_fail.json()["not_checked"][0]
    (rep,) = [r for r in ops_issue_sink.reports if r.kind == "gardener_unfinished"]
    assert rep.message == "failed in: entrants"

    # 6. Cross-workspace isolation: B gets 404 on A's card everywhere.
    assert env["b"].get(f"/build/theses/{tid}/studio").status_code == 404
    assert env["b"].get(f"/build/theses/{tid}/terms").status_code == 404
    assert env["b"].post(f"/build/theses/{tid}/gardener-check").status_code == 404
    assert (
        env["b"].post(f"/build/theses/{tid}/candidates/{mnmd_cand_id}/extract-purity").status_code
        == 404
    )
    # B spent zero extract allowance on the 404!
    with db.cursor() as cur:
        cur.execute("SELECT id FROM app_user WHERE lower(email) = 'b@bs.test'")
        b_uid = cur.fetchone()["id"]
    assert allowance.used(db, b_uid, "extract") == 0


def test_sub_one_percent_purity_not_multiplied_and_stale_job_reaped(env, monkeypatch):
    from repositories import draft_job_repo

    db = env["db"]
    tid = _commit_sample_card(env)

    # 1. Sub-1.0% purity proposal (0.8%) stays 0.8%, never multiplied to 80.0%.
    studio = env["a"].get(f"/build/theses/{tid}/studio").json()
    cmps_cand_id = next(c["id"] for c in studio["candidates"] if c["ticker"] == "CMPS")

    def _fake_extract(client, cik, *, include_annual=False, **_):
        return ExtractionResult(
            facts=[
                ExtractedFact(
                    fact_type="revenue_mix",
                    tier=Tier.HUMAN,
                    value=None,
                    source="10-k-segment",
                    source_ref="https://www.sec.gov/Archives/edgar/data/1816590/000181659026000010/",
                    event_date=env["asof"] - timedelta(days=5),
                    located_passages=[
                        LocatedPassage(
                            kind="segment",
                            source_ref="https://www.sec.gov/Archives/edgar/data/1816590/000181659026000010/",
                            anchor="segment",
                            excerpt="Small pilot segment $0.8M of $100M total revenue.",
                        )
                    ],
                )
            ]
        )

    monkeypatch.setattr(bs_router, "extract_purity_for_security", _fake_extract)
    monkeypatch.setattr(
        bs_router,
        "propose_purity",
        lambda llm, narrative, fact: PurityProposal(
            pct=0.8, reason="Pilot $0.8M / $100M", segment="Pilot"
        ),
    )
    app.dependency_overrides[get_edgar_client] = lambda: _FakeEfts()
    app.dependency_overrides[get_purity_client] = lambda: object()

    r_ext = env["a"].post(f"/build/theses/{tid}/candidates/{cmps_cand_id}/extract-purity")
    assert r_ext.status_code == 200, r_ext.text
    assert r_ext.json()["candidate"]["est_purity_pct"] == 0.8

    # 2. Stale running discovery job is reaped on start_discovery instead of returning 409.
    stale = draft_job_repo.create_job(db, thesis_id=tid, workspace=env["w_a"], job_kind="discovery")
    with db.cursor() as cur:
        cur.execute(
            "UPDATE draft_job SET updated_at = now() - interval '3600 seconds' WHERE job_id = %s",
            (stale.job_id,),
        )
    db.commit()

    assert env["a"].get(f"/build/theses/{tid}/jobs/active").json() is None
    app.dependency_overrides[get_research_client] = lambda: _FakeBlueprintLLM()
    app.dependency_overrides[get_decompose_client] = lambda: _FakeBlueprintLLM()
    r_disc = env["a"].post(f"/build/theses/{tid}/discover", json={"include_tail_sweep": False})
    assert r_disc.status_code == 202, r_disc.text
    reaped = draft_job_repo.get_job(db, stale.job_id, workspace=env["w_a"])
    assert reaped is not None and reaped.status == "failed"


def test_spac_da_badge_retroactively_applied_on_read_for_existing_rows(env):
    """Existing DB candidate rows in Blank Checks with Form 425/S-4 immediately get `SPAC DA` badge
    and stay in sub_tier `2a` on read without re-running discovery."""
    from repositories import candidate_repo

    db = env["db"]
    tid = _commit_sample_card(env)
    s_spac = _security(
        db,
        "SPAC",
        cik="0001999222",
        name="Apex Blank Check Acquisition Corp",
        sector="Blank Checks",
    )
    candidate_repo.upsert_candidates(
        db,
        tid,
        env["w_a"],
        [
            candidate_repo.CandidateUpsert(
                security_id=s_spac,
                ticker="SPAC",
                company_name="Apex Blank Check Acquisition Corp",
                state="inbox",
                triage_tier=1,
                discovery_sources=["efts"],
                matched_terms=["psilocybin"],
                filing_hit_count=5,
                operating_hits=4,
                latest_filing_date=env["asof"],
                latest_form="425",
                evidence_json={
                    "badges": [],
                    "matched_signal_terms": ["psilocybin"],
                    "matched_broad_terms": [],
                    "sample_filings": [
                        {
                            "form": "425",
                            "filed": env["asof"].isoformat(),
                            "accession": "0001999222-26-000001",
                        }
                    ],
                },
            )
        ],
    )
    db.commit()

    studio = env["a"].get(f"/build/theses/{tid}/studio").json()
    spac = next(c for c in studio["candidates"] if c["ticker"] == "SPAC")
    assert "SPAC DA" in spac["badges"]
    assert spac["sub_tier"] == "2a"


def test_a_saved_run_written_by_the_real_writer_reads_back_whole(env, draft_runs_dir):
    """The run detail route reads the file ``write_build_discovery_run_log`` writes, in the shape discovery hands
    it (``CandidateUpsert`` dumps plus ``cik``, a ``MultiNetRunReport``), so the reader cannot drift from the
    writer."""
    from repositories.candidate_repo import CandidateUpsert
    from workbench import discovery_v2, draft_run_log

    tid = _commit_sample_card(env)
    thesis = thesis_repo.get(env["db"], tid, workspace=env["w_a"])
    bound = CandidateUpsert(
        security_id=env["s_core"],
        ticker="CMPS",
        company_name="Compass Pathways plc",
        triage_tier=1,
        proposed_segments=["Clinical Developers"],
        discovery_sources=["corpus_fts", "efts"],
        matched_terms=["psilocybin", "psychedelic therapy"],
        operating_hits=3,
        evidence_json={
            "badges": [],
            "sub_tier": "1a",
            "matched_signal_terms": ["psilocybin"],
            "matched_broad_terms": ["psychedelic therapy"],
            "grounded": True,
            "sample_filings": [
                {"form": "10-K", "filed": "2026-03-01", "accession": "0001816590-26-000010"}
            ],
            "quote": "A clinical psilocybin program.",
        },
        fit_summary="Runs a psilocybin trial.",
        est_purity_source_ref="0001816590-26-000010",
    )
    unbound = CandidateUpsert(
        company_name="Private Psychedelic Co",
        state="unresolved",
        discovery_sources=["tail_sweep"],
        evidence_json={
            "tail_sweep_role": "private developer",
            "tail_sweep_listing": "no ticker",
            "tail_sweep_line": "- Private Psychedelic Co, private developer",
        },
    )
    report = discovery_v2.MultiNetRunReport(
        tier1_count=1,
        unresolved_count=1,
        capped_terms=["psychedelic therapy"],
        efts_unbound_count=2,
        failed_nets=["the fund radar search failed"],
        tail_sweep_status="ran",
    )
    path = draft_run_log.write_build_discovery_run_log(
        thesis,
        job_id="writer01",
        terms=thesis.term_set,
        candidates=[
            {**bound.model_dump(mode="json"), "cik": "0001816590"},
            {**unbound.model_dump(mode="json"), "cik": None},
        ],
        report=report,
        base_dir=draft_runs_dir,
    )
    assert path is not None
    r = env["a"].get(f"/build/theses/{tid}/runs/{path.stem}")
    assert r.status_code == 200, r.text
    detail = r.json()
    assert detail["report"] == report.model_dump(mode="json")
    assert {t["term"] for t in detail["term_set"]} == {e.term for e in thesis.term_set}
    assert detail["signal_hit_cap"] == get_settings().discovery_hit_cap
    got, unres = detail["candidates"]
    assert got["company_name"] == "Compass Pathways plc" and got["cik"] == "0001816590"
    assert got["sub_tier"] == "1a" and got["grounded"] is True
    assert got["matched_signal_terms"] == ["psilocybin"]
    assert got["matched_broad_terms"] == ["psychedelic therapy"]
    assert got["quote"] == "A clinical psilocybin program."
    assert got["sample_filings"][0]["url"] and got["est_purity_source_url"]
    assert got["off_thesis_reason"] is None  # stored as "": no empty text on the wire
    assert unres["company_name"] == "Private Psychedelic Co" and unres["state"] == "unresolved"
    assert unres["sub_tier"] is None and unres["cik"] is None
    assert unres["tail_sweep_role"] == "private developer"
    assert unres["tail_sweep_listing"] == "no ticker"
    assert unres["tail_sweep_line"] == "- Private Psychedelic Co, private developer"
    assert env["b"].get(f"/build/theses/{tid}/runs/{path.stem}").status_code == 404
    # a damaged file beside it is listed only on request, as one that could not be read
    (path.parent / "20200101T000000Z-bad.json").write_text("{not json", encoding="utf-8")
    listed = env["a"].get(f"/build/theses/{tid}/runs").json()
    assert [r["run_id"] for r in listed] == [path.stem]
    every = env["a"].get(f"/build/theses/{tid}/runs?include_unreadable=true").json()
    assert every[0] == listed[0] and every[1]["run_id"] == "20200101T000000Z-bad"
    assert every[1]["format"] == "unreadable"


def test_saved_runs_history_and_load_v1_and_v2_preserves_decided_rows(
    env, draft_runs_dir, monkeypatch
):
    """Discovery writes a v2 run artifact; GET /runs lists both v2 and legacy v1; POST /runs/{id}/load
    supports replace_inbox vs merge, adapts v1 placements, skips missing security_ids, and never touches
    human-decided states (voting/silent/excluded/retired)."""
    import json

    from repositories import candidate_repo

    db = env["db"]
    tid = _commit_sample_card(env)
    # Seed a third equity so we can test v1 load + replace_inbox vs merge cleanly.
    s_v1_sig = _security(db, "ATAI", cik="0001840904", name="atai Life Sciences")
    s_v1_brd = _security(db, "CYBN", cik="0001833141", name="Cybin Inc")

    # 1. Run Build Studio discovery inline -> writes a v2 artifact to draft_runs_dir
    class _ConnProxy:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

        def close(self) -> None:
            pass

    monkeypatch.setattr(bs_router, "connect_job", lambda: _ConnProxy(db))
    fake_efts = _FakeEfts(
        {
            "efts/psilocybin_0.json": _efts_page(
                (
                    "0001813814",
                    "MindMed Inc  (MNMD)  (CIK 0001813814)",
                    "10-K",
                    env["asof"].isoformat(),
                ),
                (
                    "0001813814",
                    "MindMed Inc  (MNMD)  (CIK 0001813814)",
                    "10-Q",
                    env["asof"].isoformat(),
                ),
                (
                    "0001999111",
                    "Noise Bank Trust  (NOIS)  (CIK 0001999111)",
                    "424B2",
                    env["asof"].isoformat(),
                ),
            )
        }
    )
    app.dependency_overrides[get_edgar_client] = lambda: fake_efts
    app.dependency_overrides[get_research_client] = lambda: _FakeBlueprintLLM()
    app.dependency_overrides[get_decompose_client] = lambda: _FakeBlueprintLLM()

    r_disc = env["a"].post(f"/build/theses/{tid}/discover", json={"include_tail_sweep": False})
    assert r_disc.status_code == 202, r_disc.text
    assert r_disc.json()["status"] == "done"

    # 2. Seed a legacy v1 draft_runs artifact in the same thesis dir
    run_dir = draft_runs_dir / str(tid)
    run_dir.mkdir(parents=True, exist_ok=True)
    v1_run_id = "20260101T120000Z-legacy01"
    missing_sid = str(uuid.uuid4())
    v1_payload = {
        "written_at": "2026-01-01T12:00:00+00:00",
        "job_id": "legacy01",
        "thesis": {"id": str(tid), "name": "Psychedelics", "narrative": "Legacy run"},
        "term_set": [
            {"term": "psilocybin", "tier": "signal", "authored_by": "operator_set"},
            {"term": "psychedelic therapy", "tier": "broad", "authored_by": "system_drafted"},
        ],
        "draft": {
            "thesis_id": str(tid),
            "segments": [{"label": "Clinical Developers", "descriptor": None}],
            "placements": [
                {
                    "security_id": str(env["s_core"]),  # Already voting (decided) -> skipped!
                    "ticker": "CMPS",
                    "name": "Compass Pathways plc",
                    "segment": "Clinical Developers",
                    "matched_terms": ["psilocybin"],
                    "discovery_source": "edgar",
                    "prose": "Already in voting basket.",
                    "off_thesis": False,
                },
                {
                    "security_id": str(s_v1_sig),
                    "ticker": "ATAI",
                    "name": "atai Life Sciences",
                    "segment": "Clinical Developers",
                    "matched_terms": ["psilocybin"],
                    "discovery_source": "edgar",
                    "prose": "Clinical psilocybin developer.",
                    "off_thesis": False,
                },
                {
                    "security_id": str(s_v1_brd),
                    "ticker": "CYBN",
                    "name": "Cybin Inc",
                    "segment": "Discovered",
                    "matched_terms": ["psychedelic therapy"],
                    "discovery_source": "both",
                    "prose": "Broad psychedelic therapy exposure.",
                    "off_thesis": False,
                },
                {
                    "security_id": missing_sid,  # Non-existent in security_master -> ignored safely!
                    "ticker": "GHOST",
                    "name": "Deleted Security",
                    "segment": "Clinical Developers",
                    "matched_terms": ["psilocybin"],
                    "discovery_source": "edgar",
                    "prose": "Gone.",
                    "off_thesis": False,
                },
                {
                    "security_id": None,  # Unresolved placement -> ignored safely!
                    "ticker": "PRIV",
                    "name": "Private Co",
                    "segment": "Clinical Developers",
                    "matched_terms": [],
                    "discovery_source": "web",
                    "prose": "Private.",
                    "off_thesis": False,
                },
            ],
        },
    }
    (run_dir / f"{v1_run_id}.json").write_text(json.dumps(v1_payload), encoding="utf-8")

    # 3. GET /build/theses/{tid}/runs lists both v2 (newest) and v1 (older), always-on!
    r_runs = env["a"].get(f"/build/theses/{tid}/runs")
    assert r_runs.status_code == 200, r_runs.text
    runs = r_runs.json()
    assert len(runs) == 2
    assert runs[0]["format"] == "v2"
    assert runs[0]["candidate_count"] == 2
    assert runs[1]["run_id"] == v1_run_id
    assert runs[1]["format"] == "v1"
    assert runs[1]["candidate_count"] == 5
    assert runs[1]["term_count"] == 2
    v2_run_id = runs[0]["run_id"]

    # 3b. GET /build/theses/{tid}/runs/{run_id} reads the v2 run in full; a v1 run, an unknown id, a traversal and
    #     another workspace are 404
    r_run = env["a"].get(f"/build/theses/{tid}/runs/{v2_run_id}")
    assert r_run.status_code == 200, r_run.text
    detail = r_run.json()
    assert detail["run_id"] == v2_run_id and detail["scope_segment"] is None
    assert {t["term"] for t in detail["term_set"]} >= {"psilocybin"}
    assert detail["signal_hit_cap"] is not None and detail["broad_hit_cap"] is not None
    rows = {c["ticker"]: c for c in detail["candidates"]}
    assert set(rows) == {"MNMD", "NOIS"} and len(detail["candidates"]) == runs[0]["candidate_count"]
    assert rows["MNMD"]["cik"] == "0001813814" and rows["MNMD"]["state"] == "inbox"
    assert all(c["company_name"] for c in detail["candidates"])
    assert rows["MNMD"]["sub_tier"] in ("1a", "1b", "2a", "2b", "3a", "3b", "3c")
    assert rows["MNMD"]["matched_terms"] == ["psilocybin"]
    report = detail["report"]
    assert report["tier1_count"] + report["tier2_count"] + report["tier3_count"] == 2
    assert report["unresolved_count"] == 0 and report["tail_sweep_status"] == "skipped"
    assert env["a"].get(f"/build/theses/{tid}/runs/{v1_run_id}").status_code == 404
    assert env["a"].get(f"/build/theses/{tid}/runs/nonexistent").status_code == 404
    assert env["a"].get(f"/build/theses/{tid}/runs/..%2Fsecret").status_code == 404
    assert env["b"].get(f"/build/theses/{tid}/runs/{v2_run_id}").status_code == 404

    # Exclude NOIS so we verify excluded (human-decided) rows are NEVER touched by replace_inbox.
    studio_before = env["a"].get(f"/build/theses/{tid}/studio").json()
    nois_id = next(c["id"] for c in studio_before["candidates"] if c["ticker"] == "NOIS")
    assert (
        env["a"]
        .post(
            f"/build/theses/{tid}/candidates/{nois_id}/transition",
            json={"target_state": "excluded", "reason": "structured notes"},
        )
        .status_code
        == 200
    )

    # 4. Load v1 run with mode="replace_inbox": clears MNMD (inbox), keeps CMPS (voting), PSIL (silent),
    #    NOIS (excluded), skips CMPS (decided), loads ATAI (1a) & CYBN (2a -> proposed_segments=[]).
    r_load_v1 = env["a"].post(
        f"/build/theses/{tid}/runs/{v1_run_id}/load",
        json={"mode": "replace_inbox"},
    )
    assert r_load_v1.status_code == 200, r_load_v1.text
    lv1 = r_load_v1.json()
    assert lv1["run_id"] == v1_run_id
    assert lv1["format"] == "v1"
    assert lv1["mode"] == "replace_inbox"
    assert lv1["cleared_inbox_count"] == 1  # MNMD cleared
    assert lv1["loaded_count"] == 2  # ATAI + CYBN
    assert lv1["skipped_decided_count"] == 1  # CMPS skipped
    assert lv1["row_count"] == 5  # what the runs list says the file holds
    assert lv1["left_out"] == {"damaged": 0, "unresolved": 1, "not_listed": 1, "repeated": 0}

    studio_v1 = env["a"].get(f"/build/theses/{tid}/studio").json()
    by_tkr = {c["ticker"]: c for c in studio_v1["candidates"]}
    assert "MNMD" not in by_tkr  # cleared from inbox
    assert by_tkr["CMPS"]["state"] == "voting"
    assert by_tkr["PSIL"]["state"] == "silent"
    assert by_tkr["NOIS"]["state"] == "excluded"
    assert by_tkr["ATAI"]["state"] == "inbox"
    assert by_tkr["ATAI"]["sub_tier"] == "1a"
    assert by_tkr["ATAI"]["proposed_segments"] == ["Clinical Developers"]
    assert by_tkr["ATAI"]["matched_signal_terms"] == ["psilocybin"]
    assert by_tkr["CYBN"]["state"] == "inbox"
    assert by_tkr["CYBN"]["proposed_segments"] == []  # "Discovered" stripped
    assert by_tkr["CYBN"]["discovery_sources"] == ["efts", "tail_sweep"]

    # 5. Load v2 run with mode="merge": keeps ATAI & CYBN in inbox, adds MNMD back, skips NOIS (excluded)!
    r_load_v2 = env["a"].post(
        f"/build/theses/{tid}/runs/{v2_run_id}/load",
        json={"mode": "merge"},
    )
    assert r_load_v2.status_code == 200, r_load_v2.text
    lv2 = r_load_v2.json()
    assert lv2["format"] == "v2"
    assert lv2["mode"] == "merge"
    assert lv2["cleared_inbox_count"] == 0
    assert lv2["loaded_count"] == 1  # MNMD
    assert lv2["skipped_decided_count"] == 1  # NOIS (excluded)

    studio_v2 = env["a"].get(f"/build/theses/{tid}/studio").json()
    by_tkr2 = {c["ticker"]: c for c in studio_v2["candidates"]}
    assert set(t for t, c in by_tkr2.items() if c["state"] == "inbox") == {"ATAI", "CYBN", "MNMD"}
    assert by_tkr2["NOIS"]["state"] == "excluded"

    # 6. Traversal & unknown run_id -> 404; workspace B -> 404
    assert env["a"].post(f"/build/theses/{tid}/runs/nonexistent/load", json={}).status_code == 404
    assert env["a"].post(f"/build/theses/{tid}/runs/..%2Fsecret/load", json={}).status_code == 404
    assert env["b"].get(f"/build/theses/{tid}/runs").status_code == 404
    assert env["b"].post(f"/build/theses/{tid}/runs/{v2_run_id}/load", json={}).status_code == 404

    # Direct repo test: delete_inbox_candidates touches ONLY state='inbox'
    deleted = candidate_repo.delete_inbox_candidates(db, tid, env["w_a"])
    assert deleted == 3
    remaining = candidate_repo.list_candidates(db, tid, env["w_a"])
    assert all(c.state != "inbox" for c in remaining)
    assert {c.ticker for c in remaining} == {"CMPS", "PSIL", "NOIS"}


def test_a_basket_write_places_only_exact_master_rows(env):
    """Invariant 11 on Build Studio's two basket writes: an anchor ticker with no master row is dropped, never
    guessed, and a manual add of an id the master does not hold is a 404 that writes nothing."""
    db = env["db"]
    r = env["a"].post(
        "/build/commit-blueprint",
        json={"name": "Exact card", "narrative": "n", "anchor_tickers": ["CMPS", "ZZZNOPE"]},
    )
    assert r.status_code == 200, r.text
    tid = uuid.UUID(r.json()["cards"][0]["thesis_id"])
    stored = thesis_repo.get(db, tid, workspace=env["w_a"])
    assert stored is not None
    assert [m.security_id for m in stored.basket] == [env["s_core"]]

    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM thesis_candidate WHERE thesis_id = %s", (tid,))
        before = cur.fetchone()["n"]
    r = env["a"].post(
        f"/build/theses/{tid}/candidates/add-manual",
        json={"security_id": str(uuid.uuid4()), "target_state": "voting"},
    )
    assert r.status_code == 404, r.text
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM thesis_candidate WHERE thesis_id = %s", (tid,))
        assert cur.fetchone()["n"] == before


@pytest.mark.parametrize("fmt", ["v1", "v2"])
def test_a_saved_run_load_counts_every_row_it_leaves_out(env, draft_runs_dir, fmt):
    """Each reason a row does not load has its count, the first reason wins, and the counts add up to the
    file's rows. The rows that load are the first of each listed, undecided company."""
    db = env["db"]
    tid = _commit_sample_card(env)
    loads = _security(db, "ZZQA", cik="0009990001", name="Example Loads Inc")

    def row(security_id: Any, name: str, **extra: Any) -> dict[str, Any]:
        named = {"company_name": name} if fmt == "v2" else {"name": name}
        return {"security_id": security_id, "ticker": None, **named, **extra}

    rows: list[Any] = [
        row(str(loads), "Example Loads Inc", fit_summary="first", prose="first"),
        row(str(loads), "Example Loads Inc", fit_summary="second", prose="second"),  # repeated
        row(str(env["s_core"]), "Example Decided Inc"),  # voting: kept
        row(str(env["s_core"]), "Example Decided Inc"),  # repeated, not a second decided name
        row(str(uuid.uuid4()), "Example Unlisted Inc"),  # not_listed
        row(None, "Example Private Co"),  # unresolved
        row("  ", "Example Blank Co"),  # unresolved
        row("not-an-id", "Example Damaged Inc"),  # damaged
        row(12345, "Example Damaged Inc"),  # damaged
        "not a row",  # damaged
    ]
    unresolved = 2
    if fmt == "v2":
        rows.append(row(None, "Example Holding Co", state="unresolved"))
        unresolved += 1
    payload = (
        {"format": "build_studio_v2", "term_set": [], "candidates": rows}
        if fmt == "v2"
        else {"term_set": [], "draft": {"placements": rows}}
    )
    run_dir = draft_runs_dir / str(tid)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "20260101T120000Z-counts.json").write_text(json.dumps(payload), encoding="utf-8")

    listed = env["a"].get(f"/build/theses/{tid}/runs").json()
    r = env["a"].post(f"/build/theses/{tid}/runs/20260101T120000Z-counts/load", json={})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["format"] == fmt
    assert out["row_count"] == len(rows) == listed[0]["candidate_count"]
    assert out["loaded_count"] == 1 and out["skipped_decided_count"] == 1
    assert out["left_out"] == {
        "damaged": 3,
        "unresolved": unresolved,
        "not_listed": 1,
        "repeated": 2,
    }
    assert out["row_count"] == (
        out["loaded_count"] + out["skipped_decided_count"] + sum(out["left_out"].values())
    )

    studio = env["a"].get(f"/build/theses/{tid}/studio").json()
    inbox = [c for c in studio["candidates"] if c["state"] == "inbox"]
    assert [(c["security_id"], c["fit_summary"]) for c in inbox] == [(str(loads), "first")]
    assert not [c for c in studio["candidates"] if c["state"] == "unresolved"]


def test_a_v1_row_the_model_never_judged_loads_as_unscreened(env, draft_runs_dir):
    db = env["db"]
    tid = _commit_sample_card(env)
    judged = {"ZZQB": ("Makes widgets.", False), "ZZQC": ("", True), "ZZQD": ("  ", False)}
    rows = [
        {
            "security_id": str(_security(db, t, cik=f"000999001{i}", name=f"Example {t} Inc")),
            "ticker": t,
            "name": f"Example {t} Inc",
            "matched_terms": ["psilocybin"],
            "discovery_source": "edgar",
            "prose": prose,
            "off_thesis": off,
        }
        for i, (t, (prose, off)) in enumerate(judged.items())
    ]
    run_dir = draft_runs_dir / str(tid)
    run_dir.mkdir(parents=True, exist_ok=True)
    payload = {"term_set": [], "draft": {"placements": rows}}
    (run_dir / "20260101T120000Z-v1.json").write_text(json.dumps(payload), encoding="utf-8")
    r = env["a"].post(f"/build/theses/{tid}/runs/20260101T120000Z-v1/load", json={})
    assert r.status_code == 200 and r.json()["loaded_count"] == 3, r.text
    studio = env["a"].get(f"/build/theses/{tid}/studio").json()
    loaded = {c["ticker"]: c["grounded"] for c in studio["candidates"] if c["ticker"] in judged}
    assert loaded == {"ZZQB": True, "ZZQC": True, "ZZQD": False}


@pytest.mark.parametrize("mode", ["single_card", "playbook"])
def test_a_link_named_for_a_built_in_one_is_left_out_and_counted(env, ops_issue_sink, mode):
    """The steward's log gets the counts, never the workspace, the label or the terms; a blank label is silent."""

    def save(name: str, *labels: str) -> dict:
        terms = [{"term": "zirconium cladding"}, {"term": "fuel pellets"}]
        r = env["a"].post(
            "/build/commit-blueprint",
            json={
                "mode": mode,
                "name": name,
                "narrative": "Fuel is scarce.",
                "links": [{"label": lbl, "terms": terms} for lbl in labels],
            },
        )
        assert r.status_code == 200, r.text
        return r.json()

    def counted() -> list:
        return [r for r in ops_issue_sink.reports if r.kind == "blueprint_link_not_saved"]

    save("Plain", "Fuel", "  ")
    assert counted() == []
    body = save("Named", "Fuel", " context ", "BENCH")
    assert [c["terms_count"] for c in body["cards"]] == [2]
    (rep,) = counted()
    assert rep.message == "links left out: 2, with search terms: 4"
    assert rep.user_id is None and rep.subject is None
