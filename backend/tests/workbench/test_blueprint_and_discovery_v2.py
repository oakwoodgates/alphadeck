"""Pure unit tests (no DB, no network) for EFTS metadata upgrade, 20-F/40-F purity extraction,
term_set boilerplate guard, term_probe, Thesis Blueprint, filing-grounded synthesis, and discovery_v2.
"""

from __future__ import annotations

import contextlib
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from domain.enums import InstrumentKind, TermTier
from domain.extraction import Tier
from domain.market_time import market_today
from domain.scopes import DATA_TENANT_ID
from domain.security import Security
from domain.thesis import Segment, TermSetEntry, Thesis
from ingest.edgar import extract as ex
from ingest.edgar.fulltext import (
    _cache_key,
    discover,
    filing_archive_url,
    is_operating_form,
)
from llm.blueprint import (
    GroundingInput,
    draft_blueprint,
    ground_candidates,
    sanitize_no_numbers,
)
from llm.client import LLMUnavailable
from llm.prompt_loader import load_prompt
from workbench import blueprint as wb_blueprint
from workbench import discovery_v2, term_probe
from workbench.discovery_v2 import CandidateSignals, run_multinet_discovery, stratify_tier
from workbench.research_runner import reset_state as reset_research_state
from workbench.term_set import assign_tier

# ---------------------------------------------------------------------------------------------------------
# 1. EFTS fulltext.py metadata upgrade (zero extra HTTP requests, 100% backward-compatible)
# ---------------------------------------------------------------------------------------------------------


class _FakeEfts:
    def __init__(self, pages: dict[str, dict[str, Any]], *, fail: set[str] | None = None) -> None:
        self.pages = pages
        self.fail = set(fail or ())
        self.calls: list[str] = []
        self.allow_live = False

    def get_json(self, url: str, cache_key: str, *, validate: Any = None) -> dict[str, Any]:
        self.calls.append(cache_key)
        if cache_key in self.fail:
            raise RuntimeError(f"boom {cache_key}")
        return self.pages.get(cache_key, {"hits": {"total": {"value": 0}, "hits": []}})


def test_fulltext_parses_filing_metadata_and_prefers_operating_sample_filings():
    cik = "0001816590"
    dn = "COMPASS Pathways plc  (CMPS)  (CIK 0001816590)"
    pages = {
        _cache_key("psilocybin", 0): {
            "hits": {
                "total": {"value": 4},
                "hits": [
                    {
                        "_source": {
                            "ciks": [cik],
                            "display_names": [dn],
                            "form": "424B2",
                            "file_date": "2026-05-01",
                            "adsh": "0001816590-26-000040",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik],
                            "display_names": [dn],
                            "form": "10-K",
                            "file_date": "2026-03-15",
                            "adsh": "0001816590-26-000010",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik],
                            "display_names": [dn],
                            "form": "10-Q",
                            "file_date": "2026-04-20",
                            "adsh": "0001816590-26-000025",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik],
                            "display_names": [dn],
                            "form": "8-K/A",
                            "file_date": "2026-02-01",
                            "adsh": "0001816590-26-000005",
                        }
                    },
                ],
            }
        }
    }
    run = discover(_FakeEfts(pages), ["psilocybin"])
    f = run.filers[cik]
    assert f.hit_count == 4
    assert f.operating_hits == 3
    assert f.non_operating_hits == 1
    assert f.forms == {"424B2", "10-K", "10-Q", "8-K/A"}
    assert f.latest_filing_date == "2026-05-01"
    assert f.latest_form == "424B2"
    assert len(f.sample_filings) == 3
    # Operating forms sort ahead of 424B2, newest first among operating forms.
    assert [s["form"] for s in f.sample_filings] == ["10-Q", "10-K", "8-K/A"]
    assert f.sample_filings[0]["url"] == filing_archive_url(cik, "0001816590-26-000025")
    assert is_operating_form("10-K/A")
    assert not is_operating_form("424B2")


# ---------------------------------------------------------------------------------------------------------
# 2. 20-F / 40-F annual purity extraction (legacy default preserved + Build Studio opt-in)
# ---------------------------------------------------------------------------------------------------------


class _FakeAnnualEdgar:
    def __init__(self, subs: dict[str, Any], docs: dict[str, str]) -> None:
        self._subs = subs
        self._docs = docs
        self.text_reads: list[str] = []

    def get_json(self, url: str, cache_key: str, *, validate: Any = None) -> dict[str, Any]:
        if cache_key.startswith("submissions/"):
            return self._subs
        raise KeyError(cache_key)

    def get_text(self, url: str, cache_key: str) -> str:
        self.text_reads.append(cache_key)
        for accn, body in self._docs.items():
            if accn in cache_key:
                return body
        raise KeyError(cache_key)


def test_annual_purity_opt_in_locates_20f_segment_and_item4_while_default_stays_not_covered():
    cik = 1816590
    accn = "0001816590-26-000123"
    subs = {
        "cik": str(cik),
        "filings": {
            "recent": {
                "form": ["20-F"],
                "accessionNumber": [accn],
                "primaryDocument": ["cmps-20f.htm"],
                "filingDate": ["2026-03-20"],
                "reportDate": ["2025-12-31"],
            }
        },
    }
    doc = (
        "<html><body>"
        "Item 4. Information on the Company. We are a clinical-stage biotechnology company developing "
        "synthetic psilocybin therapies for treatment-resistant depression. "
        "Note 18 Reportable Segment Information: Psychedelic Therapeutics segment revenue was $125,000 "
        "thousand out of $150,000 thousand total consolidated revenue."
        "</body></html>"
    )
    client = _FakeAnnualEdgar(subs, {accn: doc})

    legacy = ex.extract_purity_for_security(client, cik)
    assert legacy.facts == [] and legacy.empty_reason == "purity-not-covered"
    assert client.text_reads == []

    annual = ex.extract_annual_purity_for_security(client, cik)
    assert annual.empty_reason is None
    assert len(annual.facts) == 1
    pu = annual.facts[0]
    assert pu.fact_type == "revenue_mix"
    assert pu.tier is Tier.HUMAN and pu.value is None
    assert pu.source == "20-f-segment"
    assert any(p.kind == "segment" for p in pu.located_passages)
    assert any(p.kind == "business-description" for p in pu.located_passages)


# ---------------------------------------------------------------------------------------------------------
# 3. term_set universal SEC boilerplate & prompt wording alignment
# ---------------------------------------------------------------------------------------------------------


def test_term_set_drops_universal_sec_boilerplate_and_prompts_drop_two_keyword_rule():
    for noise in (
        "risk factors",
        "forward-looking statements",
        "working capital",
        "operating expenses",
        "material adverse effect",
        "securities and exchange commission",
    ):
        assert assign_tier(noise) is None
    assert assign_tier("psilocybin") is TermTier.BROAD
    assert assign_tier("small modular reactor") is TermTier.BROAD

    kw_prompt = load_prompt("keyword_gen").lower()
    assert "at least 2 keywords" not in kw_prompt
    assert "2-keyword rule" not in kw_prompt


# ---------------------------------------------------------------------------------------------------------
# 4. Pre-flight EFTS term probe (shared cache key, operating ratio, caps, fail-open)
# ---------------------------------------------------------------------------------------------------------


def test_term_probe_uses_fulltext_cache_key_and_computes_metrics_fail_open(monkeypatch):
    sid_a, sid_b = uuid4(), uuid4()
    cik_a, cik_b = "0000000001", "0000000002"
    pages = {
        _cache_key("psilocybin", 0): {
            "hits": {
                "total": {"value": 6200, "relation": "eq"},
                "hits": [
                    {
                        "_source": {
                            "ciks": [cik_a],
                            "display_names": [f"Alpha Co  (ALFA)  (CIK {cik_a})"],
                            "form": "10-K",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik_b],
                            "display_names": [f"Beta Co  (BETA)  (CIK {cik_b})"],
                            "form": "424B2",
                        }
                    },
                ],
            },
            "aggregations": {
                "form_filter": {
                    "buckets": [
                        {"key": "10-K", "doc_count": 30},
                        {"key": "10-Q", "doc_count": 50},
                        {"key": "424B2", "doc_count": 20},
                    ],
                    "sum_other_doc_count": 0,
                }
            },
        }
    }
    monkeypatch.setattr(
        term_probe.master,
        "ids_for_ciks",
        lambda conn, ciks, tenant_id=DATA_TENANT_ID: {
            c: m for c, m in {cik_a: sid_a, cik_b: sid_b}.items() if c in set(ciks)
        },
    )
    monkeypatch.setattr(
        term_probe.master,
        "get_many",
        lambda conn, ids, tenant_id=DATA_TENANT_ID: {
            sid_a: Security(
                id=sid_a, tenant_id=DATA_TENANT_ID, ticker="ALFA", name="Alpha Co", cik=cik_a
            ),
            sid_b: Security(
                id=sid_b, tenant_id=DATA_TENANT_ID, ticker="BETA", name="Beta Co", cik=cik_b
            ),
        },
    )

    fake = _FakeEfts(pages, fail={_cache_key("broken_term", 0)})
    results = term_probe.probe_terms(object(), fake, ["psilocybin", "broken_term"])  # type: ignore[arg-type]
    assert fake.calls == [_cache_key("psilocybin", 0), _cache_key("broken_term", 0)]

    ok, bad = results
    assert ok.error is None
    assert ok.total_hits == 6200
    assert ok.in_master_count == 2
    assert ok.operating_hits == 80 and ok.non_operating_hits == 20
    assert ok.operating_ratio == pytest.approx(0.8)
    assert ok.will_cap_signal is True
    assert ok.will_cap_broad is True
    assert ok.sample_tickers == ["ALFA", "BETA"]

    assert bad.error is not None
    assert bad.total_hits == 0
    assert bad.operating_ratio is None


# ---------------------------------------------------------------------------------------------------------
# 5. llm/blueprint.py: sanitize_no_numbers, draft_blueprint, ground_candidates
# ---------------------------------------------------------------------------------------------------------


def test_sanitize_no_numbers_strips_financial_figures_and_bare_digits():
    raw = "Generates $450M revenue (72.5% margin) trading at 14.5x EBITDA with 18 months runway."
    cleaned = sanitize_no_numbers(raw)
    assert not any(ch.isdigit() for ch in cleaned)
    assert "$" not in cleaned and "%" not in cleaned
    assert "Generates" in cleaned and "EBITDA" in cleaned


class _FakeResearchLlm:
    def __init__(self, reply: str | Exception | None) -> None:
        self.reply = reply
        self.searches_seen: list[int] = []

    def research(self, *, system: str, user: str, max_searches: int) -> str | None:
        self.searches_seen.append(max_searches)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class _FakeStructuredLlm:
    def __init__(self, reply: dict[str, Any] | Exception | None) -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    def draft_structured(
        self, *, system: str, user: str, tool: dict[str, Any]
    ) -> dict[str, Any] | None:
        self.calls.append({"system": system, "user": user, "tool": tool})
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def test_draft_blueprint_enforces_no_numbers_non_counting_and_web_budget():
    research = _FakeResearchLlm("Key bottleneck is synthetic GMP API manufacturing.")
    decompose = _FakeStructuredLlm(
        {
            "links": [
                {
                    "label": "Clinical Developers",
                    "descriptor": "Drug sponsors with $500M TAM",
                    "role": "direct",
                    "why_capital_rotates": "First wave draws 80% of inflows on readout catalysts.",
                    "suggested_terms": [
                        {
                            "term": "5-MeO-DMT",
                            "recommended_tier": "signal",
                            "reason": "Specific compound with 12 filers",
                        }
                    ],
                },
                {
                    "label": "GMP API Synthesis",
                    "descriptor": "Controlled substance contract manufacturers",
                    "role": "bottleneck",
                    "why_capital_rotates": "DEA quota bottleneck drives pricing power.",
                    "suggested_terms": [
                        {
                            "term": "psilocybin synthesis",
                            "recommended_tier": "signal",
                            "reason": "Rare manufacturing disclosure",
                        }
                    ],
                },
                {
                    "label": "Clinic Networks",
                    "descriptor": "Interventional psychiatry clinics",
                    "role": "ecosystem",
                    "why_capital_rotates": "Reimbursement expands outpatient volume.",
                    "suggested_terms": [
                        {
                            "term": "esketamine clinic",
                            "recommended_tier": "broad",
                            "reason": "Adjacent clinic infrastructure",
                        }
                    ],
                },
            ],
            "umbrella_terms": [
                {"term": "psilocybin", "recommended_tier": "signal", "reason": "Core molecule"},
                {
                    "term": "psychedelic therapy",
                    "recommended_tier": "broad",
                    "reason": "Category phrase",
                },
            ],
            "suggested_etfs": [{"ticker": "psil", "reason": "Tracks 20 psychedelic equities"}],
            "draft_catalysts": [
                {
                    "date_hint": "Upcoming review",
                    "description": "FDA advisory committee vote worth $2B",
                }
            ],
            "draft_kill_criteria": ["DEA blocks Schedule III rescheduling by 2028"],
        }
    )

    prop = draft_blueprint(research, decompose, "Psychedelic clinical legalization wave")
    assert prop is not None
    assert prop.web_research_status == "ran"
    assert research.searches_seen[0] <= 3
    assert len(prop.links) == 3
    # Terms keep chemical digits ("5-MeO-DMT"), while all prose is stripped of numbers.
    assert prop.links[0].suggested_terms[0].term == "5-MeO-DMT"
    assert not any(c.isdigit() for c in prop.links[0].descriptor)
    assert not any(c.isdigit() for c in prop.links[0].why_capital_rotates)
    assert not any(c.isdigit() for c in prop.links[0].suggested_terms[0].reason)
    assert prop.suggested_etfs[0].ticker == "PSIL"
    assert not any(c.isdigit() for c in prop.suggested_etfs[0].reason)
    assert prop.draft_catalysts[0].counting is False
    assert not any(c.isdigit() for c in prop.draft_catalysts[0].description)
    assert not any(c.isdigit() for c in prop.draft_kill_criteria[0])


def test_draft_blueprint_fails_open_when_web_search_unavailable():
    research = _FakeResearchLlm(LLMUnavailable("no key"))
    decompose = _FakeStructuredLlm(
        {
            "links": [
                {
                    "label": "Core Link",
                    "descriptor": "Direct operators",
                    "role": "direct",
                    "why_capital_rotates": "Direct leverage to adoption.",
                    "suggested_terms": [],
                }
            ],
            "umbrella_terms": [
                {"term": "psilocybin", "recommended_tier": "signal", "reason": "Core"}
            ],
            "suggested_etfs": [],
            "draft_catalysts": [],
            "draft_kill_criteria": [],
        }
    )
    prop = draft_blueprint(research, decompose, "Psychedelic legalization")
    assert prop is not None
    assert prop.web_research_status == "skipped"


def test_ground_candidates_enforces_no_numbers_word_cap_and_segment_excerpt_gate():
    llm = _FakeStructuredLlm(
        {
            "candidates": [
                {
                    "ref": 1,
                    "fit_summary": (
                        "Clinical developer of psilocybin therapies with $250M cash and 80% pure exposure "
                        "targeting treatment resistant depression across multiple late stage trials worldwide today."
                    ),
                    "off_thesis": False,
                    "purity_grounded": True,
                    "est_purity_pct": 83.33,
                    "est_purity_segment": "Psychedelic Therapeutics",
                    "est_purity_reason": "Psychedelic Therapeutics $125M of $150M total revenue.",
                },
                {
                    "ref": 2,
                    "fit_summary": "Regulated electric utility with $10B rate base mentioning term once.",
                    "off_thesis": True,
                    "off_thesis_reason": "Unrelated utility with 0% theme operations.",
                    # Model tries to supply a purity % WITHOUT any segment_excerpt — MUST be rejected!
                    "purity_grounded": True,
                    "est_purity_pct": 15.0,
                    "est_purity_segment": "Hallucinated Segment",
                    "est_purity_reason": "From memory",
                },
            ]
        }
    )
    items = [
        GroundingInput(
            key="c1",
            name="Compass Pathways",
            ticker="CMPS",
            matched_terms=["psilocybin"],
            operating_hits=4,
            item1_excerpt="We develop synthetic psilocybin therapies.",
            segment_excerpt="Psychedelic Therapeutics $125M; Total consolidated revenue $150M.",
        ),
        GroundingInput(
            key="c2",
            name="Consolidated Utility",
            ticker="UTIL",
            matched_terms=["substance use disorder"],
            operating_hits=1,
            item1_excerpt="Regulated electric distribution utility.",
            segment_excerpt=None,
        ),
    ]
    out = ground_candidates(llm, "Psychedelic clinical legalization", items)
    assert set(out) == {"c1", "c2"}
    assert len(out["c1"].fit_summary.split()) <= 25
    assert not any(ch.isdigit() for ch in out["c1"].fit_summary)
    assert out["c1"].est_purity_pct == pytest.approx(83.33)
    assert out["c1"].est_purity_segment == "Psychedelic Therapeutics"

    # Candidate 2 had no segment_excerpt -> structural gate clears hallucinated purity!
    assert out["c2"].off_thesis is True
    assert out["c2"].off_thesis_reason and not any(
        ch.isdigit() for ch in out["c2"].off_thesis_reason
    )
    assert out["c2"].est_purity_pct is None
    assert out["c2"].est_purity_segment is None


# ---------------------------------------------------------------------------------------------------------
# 6. workbench/blueprint.py orchestration + anchor Item 1 reverse seeding
# ---------------------------------------------------------------------------------------------------------


def test_build_thesis_blueprint_combines_llm_reverse_seed_and_probes(monkeypatch):
    phrases = wb_blueprint.extract_anchor_phrases(
        [
            "We develop synthetic psilocybin and serotonergic agonist compounds. Synthetic psilocybin is core.",
            "Our pipeline targets synthetic psilocybin and serotonergic agonist clinics.",
        ]
    )
    assert "synthetic psilocybin" in phrases

    monkeypatch.setattr(
        wb_blueprint,
        "_load_anchor_item1_texts",
        lambda conn, tickers, tenant_id=DATA_TENANT_ID: [
            "We manufacture deuterated psilocin and deuterated psilocin formulations."
        ],
    )
    monkeypatch.setattr(
        wb_blueprint,
        "probe_terms",
        lambda conn, edgar, terms, tenant_id=DATA_TENANT_ID: [
            term_probe.TermProbeResult(
                term=t,
                total_hits=42,
                in_master_count=12,
                operating_hits=38,
                non_operating_hits=4,
                operating_ratio=0.9048,
                will_cap_signal=False,
                will_cap_broad=False,
                sample_tickers=["CMPS"],
            )
            for t in terms
        ],
    )
    decompose = _FakeStructuredLlm(
        {
            "links": [
                {
                    "label": "Sponsors",
                    "descriptor": "Clinical developers",
                    "role": "direct",
                    "why_capital_rotates": "Readouts drive rotation.",
                    "suggested_terms": [
                        {"term": "psilocybin", "recommended_tier": "signal", "reason": "Core drug"}
                    ],
                }
            ],
            "umbrella_terms": [
                {
                    "term": "psychedelic medicine",
                    "recommended_tier": "broad",
                    "reason": "Theme phrase",
                }
            ],
            "suggested_etfs": [],
            "draft_catalysts": [],
            "draft_kill_criteria": [],
        }
    )
    out = wb_blueprint.build_thesis_blueprint(
        None,
        None,
        decompose,
        object(),
        narrative="Psychedelics legalization wave",
        anchor_tickers=["CMPS"],
        anchor_etfs=["PSIL"],
        seed_terms=["ibogaine"],
        web_search=False,
    )
    assert out.llm_available is True
    assert [t.term for t in out.umbrella_terms] == ["ibogaine", "psychedelic medicine"]
    assert out.umbrella_terms[0].probe is not None and out.umbrella_terms[0].probe.total_hits == 42
    assert any(t.term == "deuterated psilocin" for t in out.reverse_seeded_terms)
    assert out.suggested_etfs[0].ticker == "PSIL"


# ---------------------------------------------------------------------------------------------------------
# 7. discovery_v2.py: stratify_tier + run_multinet_discovery
# ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "signals, expected",
    [
        # Tier 1: corpus item1/segment, >=2 operating hits on SIGNAL, or ETF holdings overlap
        (CandidateSignals(discovery_sources={"corpus_fts"}, corpus_sections={"item1"}), 1),
        (CandidateSignals(discovery_sources={"corpus_semantic"}, corpus_sections={"segment"}), 1),
        (
            CandidateSignals(
                discovery_sources={"efts"},
                matched_signal_terms=["psilocybin"],
                operating_hits=2,
                latest_filing_date=date(2026, 6, 1),
                asof=date(2026, 6, 1),
            ),
            1,
        ),
        (CandidateSignals(discovery_sources={"etf_holdings"}), 1),
        # Tier 2: single operating hit, BROAD operating hit, SPAC DA, tail-sweep, recent IPO
        (
            CandidateSignals(
                discovery_sources={"efts"},
                matched_signal_terms=["psilocybin"],
                operating_hits=1,
                latest_filing_date=date(2026, 6, 1),
                asof=date(2026, 6, 1),
            ),
            2,
        ),
        (
            CandidateSignals(
                discovery_sources={"efts"},
                matched_broad_terms=["psychedelic"],
                operating_hits=1,
                latest_filing_date=date(2026, 6, 1),
                asof=date(2026, 6, 1),
            ),
            2,
        ),
        (
            CandidateSignals(
                discovery_sources={"spac_radar"},
                sector="Blank Checks",
                has_spac_da=True,
            ),
            2,
        ),
        (CandidateSignals(discovery_sources={"tail_sweep"}), 2),
        (CandidateSignals(discovery_sources={"efts"}, forms={"S-1"}, operating_hits=1), 2),
        # Tier 3: non-operating-only, ETF/fund, blank-check without DA, stale (>24 months)
        (
            CandidateSignals(
                discovery_sources={"efts"},
                matched_signal_terms=["psilocybin"],
                operating_hits=0,
                non_operating_hits=4,
                forms={"424B2", "497"},
                latest_filing_date=date(2026, 6, 1),
                asof=date(2026, 6, 1),
            ),
            3,
        ),
        (
            CandidateSignals(
                discovery_sources={"efts", "corpus_fts"},
                matched_signal_terms=["psilocybin"],
                operating_hits=5,
                instrument_kind="etf",
            ),
            3,
        ),
        (
            CandidateSignals(
                discovery_sources={"efts"},
                matched_signal_terms=["psilocybin"],
                operating_hits=3,
                sector="Blank Checks",
                has_spac_da=False,
                latest_filing_date=date(2026, 6, 1),
                asof=date(2026, 6, 1),
            ),
            3,
        ),
        (
            CandidateSignals(
                discovery_sources={"efts"},
                matched_signal_terms=["psilocybin"],
                operating_hits=4,
                latest_filing_date=date(2026, 6, 1) - timedelta(days=800),
                asof=date(2026, 6, 1),
            ),
            3,
        ),
    ],
)
def test_stratify_tier_rules_never_drop(signals: CandidateSignals, expected: int):
    assert stratify_tier(signals) == expected


def test_run_multinet_discovery_end_to_end_with_fakes(monkeypatch):
    reset_research_state()
    sid_t1, sid_t2, sid_t3, sid_tail, sid_loose, sid_heading = (uuid4() for _ in range(6))
    cik_t1, cik_t2, cik_t3 = "0000001001", "0000001002", "0000001003"
    today_str = market_today().isoformat()

    pages = {
        _cache_key("psilocybin", 0): {
            "hits": {
                "total": {"value": 4},
                "hits": [
                    {
                        "_source": {
                            "ciks": [cik_t1],
                            "display_names": [f"CoreBio Inc  (CORE)  (CIK {cik_t1})"],
                            "form": "10-K",
                            "file_date": today_str,
                            "adsh": "0000001001-26-000001",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik_t1],
                            "display_names": [f"CoreBio Inc  (CORE)  (CIK {cik_t1})"],
                            "form": "10-Q",
                            "file_date": today_str,
                            "adsh": "0000001001-26-000002",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik_t2],
                            "display_names": [f"SingleHit Co  (SING)  (CIK {cik_t2})"],
                            "form": "S-1",
                            "file_date": today_str,
                            "adsh": "0000001002-26-000001",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik_t3],
                            "display_names": [f"NoteBank Trust  (NOTE)  (CIK {cik_t3})"],
                            "form": "424B2",
                            "file_date": today_str,
                            "adsh": "0000001003-26-000001",
                        }
                    },
                ],
            }
        }
    }
    secs = {
        sid_t1: Security(
            id=sid_t1, tenant_id=DATA_TENANT_ID, ticker="CORE", name="CoreBio Inc", cik=cik_t1
        ),
        sid_t2: Security(
            id=sid_t2, tenant_id=DATA_TENANT_ID, ticker="SING", name="SingleHit Co", cik=cik_t2
        ),
        sid_t3: Security(
            id=sid_t3,
            tenant_id=DATA_TENANT_ID,
            ticker="NOTE",
            name="NoteBank Trust",
            cik=cik_t3,
            instrument_kind=InstrumentKind.EQUITY,
        ),
        sid_tail: Security(
            id=sid_tail, tenant_id=DATA_TENANT_ID, ticker="ADRC", name="Foreign ADR Co"
        ),
        sid_loose: Security(
            id=sid_loose, tenant_id=DATA_TENANT_ID, ticker="OMGQ", name="Omega Gadgets Inc"
        ),
    }

    monkeypatch.setattr(
        discovery_v2.master,
        "ids_for_ciks",
        lambda conn, ciks, tenant_id=DATA_TENANT_ID: {
            c: m
            for c, m in {cik_t1: sid_t1, cik_t2: sid_t2, cik_t3: sid_t3}.items()
            if c in set(ciks)
        },
    )
    monkeypatch.setattr(
        discovery_v2.master,
        "ids_for_tickers",
        lambda conn, tickers, tenant_id=DATA_TENANT_ID: {
            t: sid
            for t, sid in {
                "ADRC": sid_tail,
                "OMGQ": sid_loose,
                "HDGQ": sid_heading,
            }.items()
            if t in {x.upper() for x in tickers}
        },
    )
    monkeypatch.setattr(
        discovery_v2.master,
        "get_many",
        lambda conn, ids, tenant_id=DATA_TENANT_ID: {i: secs[i] for i in ids if i in secs},
    )
    monkeypatch.setattr(discovery_v2, "identities_for_ciks", lambda edgar, ciks: {})
    monkeypatch.setattr(discovery_v2, "_run_radar_nets", lambda *a, **kw: (0, 0))
    monkeypatch.setattr(
        discovery_v2,
        "_load_corpus_profiles",
        lambda conn, sids, tenant_id=DATA_TENANT_ID: {
            sid_t1: {
                "item1_text": "We develop synthetic psilocybin clinical therapeutics.",
                "segment_text": "Psilocybin segment revenue $90M of $100M total revenue.",
                "source_url": "https://www.sec.gov/Archives/edgar/data/1001/doc.htm",
            }
        },
    )

    research_llm = _FakeResearchLlm(
        "- Foreign ADR Co (ADRC) — European psilocybin clinic operator\n"
        "- Private Unlisted Labs — Swiss GMP API supplier (PRIVATE)\n"
        "- a clinic partner of some group (ticker unclear) — clinics\n"  # off-format: kept, counted
        "Small widget reactors (HDGQ):\n"  # a heading whose abbreviation is a listed ticker: never bound
        "Zeta Gadgets (ZZGQ) — a clinic supplier\n"  # no bullet, not in the master: unresolved
        "Omega Gadgets (OMGQ) — a clinic builder\n"  # no bullet, in the master: bound
        "| Private Unlisted Labs | ZZPU | a namesake |\n"  # a bullet's name, another ticker: its own row
        "| Foreign | ZZX | ZZY |\n"  # two symbols: unread, as a bullet that did not parse
        "Also seen: Core Example (CORE), already found."  # in the run already: not lost
    )
    decompose_llm = _FakeStructuredLlm(
        {
            "candidates": [
                {
                    "ref": 1,
                    "fit_summary": "Clinical developer focused on synthetic psilocybin therapeutics.",
                    "off_thesis": False,
                    "purity_grounded": True,
                    "est_purity_pct": 90.0,
                    "est_purity_segment": "Psilocybin",
                    "est_purity_reason": "Psilocybin $90M of $100M total revenue.",
                },
                {
                    "ref": 2,
                    "fit_summary": "Recent IPO mentioning psilocybin pipeline.",
                    "off_thesis": False,
                    "purity_grounded": False,
                },
                {
                    "ref": 3,
                    "fit_summary": "European ADR operating psilocybin clinics.",
                    "off_thesis": False,
                    "purity_grounded": False,
                },
            ]
        }
    )

    thesis = Thesis(
        id=uuid4(),
        name="Psychedelics",
        narrative="Psychedelics clinical legalization curve",
        tenant_id=DATA_TENANT_ID,
        segments=[Segment(label="Clinical Developers", descriptor="Drug sponsors")],
    )
    terms = [
        {"term": "psilocybin", "tier": TermTier.SIGNAL, "scope_segment": "Clinical Developers"},
        TermSetEntry(term="psychedelic", tier=TermTier.BROAD),
    ]
    stages: list[str] = []

    res = run_multinet_discovery(
        object(),  # type: ignore[arg-type]
        edgar=_FakeEfts(pages),
        research_llm=research_llm,
        decompose_llm=decompose_llm,
        thesis=thesis,
        terms=terms,
        on_progress=lambda stage, detail: stages.append(stage),
    )

    assert stages == ["efts", "corpus", "radars", "enrich_and_sweep", "grounding", "done"]
    assert res.report.tier1_count == 1
    assert res.report.tier2_count == 3  # SING (S-1) + ADRC and OMGQ (tail_sweep)
    assert res.report.tier3_count == 1  # NOTE (424B2 only — collapsed, NEVER dropped!)
    assert res.report.unresolved_count == 6  # two bullets + four lines with no bullet
    assert res.report.tail_unparsed_count == 2
    assert res.report.tail_unparsed_lines == [
        "- a clinic partner of some group (ticker unclear) — clinics",
        "| Foreign | ZZX | ZZY |",
    ]
    assert res.report.tail_unbulleted_count == 5
    assert res.report.tail_unbulleted_lines == [
        "Small widget reactors (HDGQ):",
        "Zeta Gadgets (ZZGQ) — a clinic supplier",
        "Omega Gadgets (OMGQ) — a clinic builder",
        "| Private Unlisted Labs | ZZPU | a namesake |",
        "| Foreign | ZZX | ZZY |",
    ]
    assert res.report.tail_left_out_count == 0  # older saved runs only
    assert res.report.business_text_unread == 0 and res.report.run_not_saved is False
    assert res.report.grounded_count == 3

    by_ticker = {c.ticker: c for c in res.candidates if c.ticker}
    assert by_ticker["CORE"].triage_tier == 1
    assert by_ticker["CORE"].proposed_segments == ["Clinical Developers"]
    assert by_ticker["CORE"].est_purity_pct == pytest.approx(90.0)
    assert by_ticker["SING"].triage_tier == 2
    assert "New IPO" in by_ticker["SING"].evidence_json.get("badges", [])
    assert by_ticker["NOTE"].triage_tier == 3
    assert by_ticker["NOTE"].fit_summary is None  # Tier 3 skipped in initial grounding
    assert by_ticker["ADRC"].discovery_sources == ["tail_sweep"]
    assert by_ticker["OMGQ"].security_id == sid_loose and by_ticker["OMGQ"].state == "inbox"
    assert by_ticker["OMGQ"].discovery_sources == ["tail_sweep"]
    assert by_ticker["OMGQ"].evidence_json["tail_sweep_role"] == "a clinic builder"
    assert by_ticker["ZZGQ"].state == "unresolved"
    assert by_ticker["ZZGQ"].evidence_json["tail_sweep_line"] == (
        "Zeta Gadgets (ZZGQ) — a clinic supplier"
    )
    assert by_ticker["ZZPU"].name == "Private Unlisted Labs"
    rows = [c for c in res.candidates if c.state == "unresolved"]
    assert [c.name for c in rows] == [
        "Private Unlisted Labs",
        "a clinic partner of some group",
        "Small widget reactors",
        "Zeta Gadgets",
        "Private Unlisted Labs",
        "Foreign · ZZX · ZZY",
    ]
    assert sid_heading not in {c.security_id for c in res.candidates}
    assert rows[2].ticker is None and rows[2].evidence_json == {
        "tail_sweep_listing": "HDGQ",
        "tail_sweep_line": "Small widget reactors (HDGQ):",
    }
    unresolved = {c.name: c for c in rows[:2]}
    assert unresolved["Private Unlisted Labs"].evidence_json == {
        "tail_sweep_role": "Swiss GMP API supplier",
        "tail_sweep_listing": "PRIVATE",
    }
    assert unresolved["a clinic partner of some group"].evidence_json["tail_sweep_line"] == (
        "- a clinic partner of some group (ticker unclear) — clinics"
    )
    reset_research_state()


def test_off_thesis_demoted_to_tier3_and_secondary_s1_not_badged_new_ipo(monkeypatch):
    reset_research_state()
    sid_filler, sid_shelf = uuid4(), uuid4()
    cik_filler, cik_shelf = "0000002001", "0000002002"
    today_str = market_today().isoformat()

    pages = {
        _cache_key("psilocybin", 0): {
            "hits": {
                "total": {"value": 3},
                "hits": [
                    {
                        "_source": {
                            "ciks": [cik_filler],
                            "display_names": [f"BigPharma Co (BIGP) (CIK {cik_filler})"],
                            "form": "10-K",
                            "file_date": today_str,
                            "adsh": "0000002001-26-000001",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik_filler],
                            "display_names": [f"BigPharma Co (BIGP) (CIK {cik_filler})"],
                            "form": "10-Q",
                            "file_date": today_str,
                            "adsh": "0000002001-26-000002",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik_shelf],
                            "display_names": [f"ShelfBio Inc (SHLF) (CIK {cik_shelf})"],
                            "form": "F-1",
                            "file_date": today_str,
                            "adsh": "0000002002-26-000001",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik_shelf],
                            "display_names": [f"ShelfBio Inc (SHLF) (CIK {cik_shelf})"],
                            "form": "20-F",
                            "file_date": today_str,
                            "adsh": "0000002002-26-000002",
                        }
                    },
                ],
            }
        }
    }
    secs = {
        sid_filler: Security(
            id=sid_filler,
            tenant_id=DATA_TENANT_ID,
            ticker="BIGP",
            name="BigPharma Co",
            cik=cik_filler,
        ),
        sid_shelf: Security(
            id=sid_shelf,
            tenant_id=DATA_TENANT_ID,
            ticker="SHLF",
            name="ShelfBio Inc",
            cik=cik_shelf,
        ),
    }

    monkeypatch.setattr(
        discovery_v2.master,
        "ids_for_ciks",
        lambda conn, ciks, tenant_id=DATA_TENANT_ID: {
            c: m
            for c, m in {cik_filler: sid_filler, cik_shelf: sid_shelf}.items()
            if c in set(ciks)
        },
    )
    monkeypatch.setattr(
        discovery_v2.master,
        "get_many",
        lambda conn, ids, tenant_id=DATA_TENANT_ID: {i: secs[i] for i in ids if i in secs},
    )
    monkeypatch.setattr(discovery_v2, "identities_for_ciks", lambda edgar, ciks: {})
    monkeypatch.setattr(discovery_v2, "_run_radar_nets", lambda *a, **kw: (0, 0))
    monkeypatch.setattr(
        discovery_v2, "_load_corpus_profiles", lambda conn, sids, tenant_id=DATA_TENANT_ID: {}
    )

    decompose_llm = _FakeStructuredLlm(
        {
            "candidates": [
                {
                    "ref": 1,
                    "fit_summary": "Diversified pharma with no psychedelic pipeline.",
                    "off_thesis": True,
                    "off_thesis_reason": "ETF filler — no psychedelic drug program.",
                    "purity_grounded": False,
                },
                {
                    "ref": 2,
                    "fit_summary": "Clinical psilocybin developer with established 20-F history.",
                    "off_thesis": False,
                    "purity_grounded": False,
                },
            ]
        }
    )

    thesis = Thesis(
        id=uuid4(),
        name="Psychedelics",
        narrative="Psilocybin legalization",
        tenant_id=DATA_TENANT_ID,
    )
    res = run_multinet_discovery(
        object(),  # type: ignore[arg-type]
        edgar=_FakeEfts(pages),
        research_llm=None,
        decompose_llm=decompose_llm,
        thesis=thesis,
        terms=[TermSetEntry(term="psilocybin", tier=TermTier.SIGNAL)],
        include_tail_sweep=False,
    )

    by_ticker = {c.ticker: c for c in res.candidates if c.ticker}
    # Off-thesis strong SIGNAL candidate goes to 2b (Conflict — Signal Hit, LLM Disagrees; coarse Tier 2)
    # so it NEVER pollutes Tier 1 ("Accept all Tier 1") while staying auditable above boilerplate 3c.
    assert by_ticker["BIGP"].off_thesis is True
    assert by_ticker["BIGP"].evidence_json.get("sub_tier") == "2b"
    assert by_ticker["BIGP"].triage_tier == 2
    # Established 20-F filer doing a secondary F-1 shelf is NOT badged "New IPO".
    assert by_ticker["SHLF"].triage_tier == 1
    assert by_ticker["SHLF"].evidence_json.get("sub_tier") == "1a"
    assert "New IPO" not in by_ticker["SHLF"].evidence_json.get("badges", [])
    assert res.report.tier1_count == 1
    assert res.report.tier2_count == 1
    assert res.report.tier3_count == 0
    reset_research_state()


def test_classify_inbox_sub_tier_full_8_tier_matrix():
    today = market_today()
    # 1a: Core Pure-Play (<$25B, >=2 op hits on SIGNAL, LLM agrees)
    assert (
        discovery_v2.classify_inbox_sub_tier(
            CandidateSignals(
                discovery_sources=["efts"],
                matched_signal_terms=["psilocybin"],
                operating_hits=4,
                latest_filing_date=today,
                ticker="CMPS",
                market_cap_usd=1_300_000_000,
                off_thesis=False,
                company_name="COMPASS Pathways plc",
            )
        )
        == "1a"
    )
    # 1b: Large-Cap / Context Proxy (>=$25B, strong match, LLM agrees)
    assert (
        discovery_v2.classify_inbox_sub_tier(
            CandidateSignals(
                discovery_sources=["efts"],
                matched_signal_terms=["esketamine"],
                operating_hits=10,
                latest_filing_date=today,
                ticker="JNJ",
                market_cap_usd=380_000_000_000,
                off_thesis=False,
                company_name="Johnson & Johnson",
            )
        )
        == "1b"
    )
    # 2a: Verify — BROAD-only + LLM agrees
    assert (
        discovery_v2.classify_inbox_sub_tier(
            CandidateSignals(
                discovery_sources=["efts"],
                matched_broad_terms=["psychedelic"],
                operating_hits=2,
                latest_filing_date=today,
                ticker="SMAL",
                market_cap_usd=120_000_000,
                off_thesis=False,
                company_name="Small Biotech Inc",
            )
        )
        == "2a"
    )
    # 2a: Verify — SIGNAL=1 operating hit + LLM agrees
    assert (
        discovery_v2.classify_inbox_sub_tier(
            CandidateSignals(
                discovery_sources=["efts"],
                matched_signal_terms=["ibogaine"],
                operating_hits=1,
                latest_filing_date=today,
                ticker="ERLY",
                off_thesis=False,
                company_name="Early Pivot Corp",
            )
        )
        == "2a"
    )
    # 2b: Conflict — SIGNAL hit + LLM disagrees (not junk tell)
    assert (
        discovery_v2.classify_inbox_sub_tier(
            CandidateSignals(
                discovery_sources=["efts"],
                matched_signal_terms=["psilocybin"],
                operating_hits=3,
                latest_filing_date=today,
                ticker="CONF",
                off_thesis=True,
                company_name="Conflict Pharma Inc",
            )
        )
        == "2b"
    )
    # 3a: ETFs & Funds
    assert (
        discovery_v2.classify_inbox_sub_tier(
            CandidateSignals(
                discovery_sources=["efts"],
                instrument_kind="etf",
                ticker="PSIL",
                company_name="AdvisorShares Psychedelics ETF",
            )
        )
        == "3a"
    )
    # 3b: Inactive listing / no ticker / stale
    assert (
        discovery_v2.classify_inbox_sub_tier(
            CandidateSignals(
                discovery_sources=["efts"],
                matched_signal_terms=["psilocybin"],
                operating_hits=5,
                latest_filing_date=today,
                ticker="DEAD",
                listing_status="inactive",
                company_name="Delisted Bio",
            )
        )
        == "3b"
    )
    assert (
        discovery_v2.classify_inbox_sub_tier(
            CandidateSignals(
                discovery_sources=["efts"],
                matched_signal_terms=["psilocybin"],
                operating_hits=5,
                latest_filing_date=today,
                ticker="",
                company_name="No Ticker Filer",
            )
        )
        == "3b"
    )
    # 3c: BROAD-only + LLM disagrees
    assert (
        discovery_v2.classify_inbox_sub_tier(
            CandidateSignals(
                discovery_sources=["efts"],
                matched_broad_terms=["service center"],
                operating_hits=50,
                latest_filing_date=today,
                ticker="AIT",
                off_thesis=True,
                company_name="Applied Industrial Technologies",
            )
        )
        == "3c"
    )
    # 3c: Off-thesis + sole acronym junk tell (e.g. CMC)
    assert (
        discovery_v2.classify_inbox_sub_tier(
            CandidateSignals(
                discovery_sources=["efts"],
                matched_signal_terms=["CMC"],
                operating_hits=200,
                latest_filing_date=today,
                ticker="CMC",
                off_thesis=True,
                company_name="Commercial Metals Co",
            )
        )
        == "3c"
    )


def test_sanitize_no_numbers_preserves_chemical_codes_and_strips_financials():
    from llm.blueprint import sanitize_no_numbers

    out = sanitize_no_numbers(
        "Develops 5-MeO-DMT, BPL-003, and COMP360 targeting 5-HT2A with $1.2B revenue, 72% margin, 14.5x EBITDA in 2026 (10-K, S-1)."
    )
    assert "5-MeO-DMT" in out
    assert "BPL-003" in out
    assert "COMP360" in out
    assert "5-HT2A" in out
    assert "10-K" in out
    assert "S-1" in out
    assert "1.2" not in out
    assert "72" not in out
    assert "14.5" not in out
    assert "2026" not in out


def test_blueprint_term_gate_enforces_drop_acronym_and_300_hit_cap():
    from workbench.blueprint import TermProbeOut, _gate_blueprint_term

    # Generic boilerplate dropped
    assert _gate_blueprint_term("clinical trial", TermTier.SIGNAL, None) is None
    # Short bare acronym never defaults to SIGNAL
    assert _gate_blueprint_term("CMC", TermTier.SIGNAL, None) is TermTier.BROAD
    # Hyphenated compound code stays SIGNAL when <= 300 hits
    low_probe = TermProbeOut(
        total_hits=45,
        in_master_count=30,
        operating_hits=40,
        non_operating_hits=5,
        operating_ratio=0.9,
    )
    assert _gate_blueprint_term("5-MeO-DMT", TermTier.SIGNAL, low_probe) is TermTier.SIGNAL
    # High-volume term (>300 hits) auto-demotes from SIGNAL to BROAD
    high_probe = TermProbeOut(
        total_hits=850,
        in_master_count=200,
        operating_hits=680,
        non_operating_hits=170,
        operating_ratio=0.8,
    )
    assert _gate_blueprint_term("Drug Master File", TermTier.SIGNAL, high_probe) is TermTier.BROAD
    # Capped term auto-demotes from SIGNAL to BROAD
    cap_probe = TermProbeOut(
        total_hits=200,
        in_master_count=80,
        operating_hits=100,
        non_operating_hits=100,
        will_cap_broad=True,
    )
    assert _gate_blueprint_term("service center", TermTier.SIGNAL, cap_probe) is TermTier.BROAD


def test_is_etf_or_etp_catches_spot_etfs_and_commodity_grantor_trusts_not_reits():
    # 1. Explicit instrument_kind == 'etf'
    assert discovery_v2.is_etf_or_etp(
        instrument_kind=InstrumentKind.ETF,
        company_name="Some Operating Name",
        sector=None,
        discovery_sources=["efts"],
    )
    # 2. Sole fund_radar source
    assert discovery_v2.is_etf_or_etp(
        instrument_kind=InstrumentKind.EQUITY,
        company_name="New Thematic Vehicle",
        sector=None,
        discovery_sources=["fund_radar"],
    )
    # 3. Spot crypto/commodity ETPs carrying \bETF\b in company_name (even if master says equity)
    for name in (
        "Canary Staked TRX ETF",
        "Grayscale Chainlink Trust ETF",
        "iShares Bitcoin Trust ETF",
        "VanEck Solana ETF",
    ):
        assert discovery_v2.is_etf_or_etp(
            instrument_kind=InstrumentKind.EQUITY,
            company_name=name,
            sector="Commodity Contracts Brokers & Dealers",
            discovery_sources=["efts"],
        )
    # 4. 1933 Act commodity grantor trusts in Commodity Contracts Brokers & Dealers ending in Trust/Fund
    for name in (
        "SPDR GOLD TRUST",
        "Franklin Ethereum Trust",
        "Franklin XRP Trust",
        "Teucrium Corn Fund",
    ):
        assert discovery_v2.is_etf_or_etp(
            instrument_kind=InstrumentKind.EQUITY,
            company_name=name,
            sector="Commodity Contracts Brokers & Dealers",
            discovery_sources=["efts"],
        )
    # 5. REITs (Real Estate Investment Trusts) MUST NOT be caught as ETPs!
    for name in (
        "Digital Realty Trust, Inc.",
        "Alpine Income Property Trust, Inc.",
        "Equinix Trust",
    ):
        assert not discovery_v2.is_etf_or_etp(
            instrument_kind=InstrumentKind.EQUITY,
            company_name=name,
            sector="Real Estate Investment Trusts",
            discovery_sources=["efts"],
        )


def test_spot_etp_stratifies_to_tier3_before_grounding_and_reit_stays_tier1(monkeypatch):
    reset_research_state()
    assert discovery_v2._MAX_GROUND_CANDIDATES == 250

    today = market_today()
    # Spot crypto grantor trust with many SIGNAL hits -> stratify_tier=3 AND sub_tier="3a"
    etp_sig = CandidateSignals(
        discovery_sources=["efts"],
        matched_signal_terms=["ethereum staking"],
        operating_hits=10,
        latest_filing_date=today,
        instrument_kind="equity",
        sector="Commodity Contracts Brokers & Dealers",
        ticker="EZET",
        company_name="Franklin Ethereum Trust",
        off_thesis=False,
    )
    assert stratify_tier(etp_sig) == 3
    assert discovery_v2.classify_inbox_sub_tier(etp_sig) == "3a"

    # REIT with Trust in name -> stays Tier 1 / 1a
    reit_sig = CandidateSignals(
        discovery_sources=["efts"],
        matched_signal_terms=["hyperscale data center"],
        operating_hits=5,
        latest_filing_date=today,
        instrument_kind="equity",
        sector="Real Estate Investment Trusts",
        ticker="DLR",
        company_name="Digital Realty Trust, Inc.",
        off_thesis=False,
    )
    assert stratify_tier(reit_sig) == 1
    assert discovery_v2.classify_inbox_sub_tier(reit_sig) == "1a"

    # End-to-end: verify spot ETF is excluded BEFORE LLM grounding (never passed to ground_candidates)
    sid_etp, sid_op = uuid4(), uuid4()
    cik_etp, cik_op = "0000003001", "0000003002"
    today_str = today.isoformat()
    pages = {
        _cache_key("solana staking", 0): {
            "hits": {
                "total": {"value": 4},
                "hits": [
                    {
                        "_source": {
                            "ciks": [cik_etp],
                            "display_names": [f"VanEck Solana ETF (VSOL) (CIK {cik_etp})"],
                            "form": "10-K",
                            "file_date": today_str,
                            "adsh": "0000003001-26-000001",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik_etp],
                            "display_names": [f"VanEck Solana ETF (VSOL) (CIK {cik_etp})"],
                            "form": "10-Q",
                            "file_date": today_str,
                            "adsh": "0000003001-26-000002",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik_op],
                            "display_names": [f"Solana Validator Inc (SOLV) (CIK {cik_op})"],
                            "form": "10-K",
                            "file_date": today_str,
                            "adsh": "0000003002-26-000001",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik_op],
                            "display_names": [f"Solana Validator Inc (SOLV) (CIK {cik_op})"],
                            "form": "10-Q",
                            "file_date": today_str,
                            "adsh": "0000003002-26-000002",
                        }
                    },
                ],
            }
        }
    }
    secs = {
        sid_etp: Security(
            id=sid_etp,
            tenant_id=DATA_TENANT_ID,
            ticker="VSOL",
            name="VanEck Solana ETF",
            cik=cik_etp,
            instrument_kind=InstrumentKind.EQUITY,
            sector="Commodity Contracts Brokers & Dealers",
        ),
        sid_op: Security(
            id=sid_op,
            tenant_id=DATA_TENANT_ID,
            ticker="SOLV",
            name="Solana Validator Inc",
            cik=cik_op,
            instrument_kind=InstrumentKind.EQUITY,
            sector="Services-Prepackaged Software",
        ),
    }
    monkeypatch.setattr(
        discovery_v2.master,
        "ids_for_ciks",
        lambda conn, ciks, tenant_id=DATA_TENANT_ID: {
            c: m for c, m in {cik_etp: sid_etp, cik_op: sid_op}.items() if c in set(ciks)
        },
    )
    monkeypatch.setattr(
        discovery_v2.master,
        "get_many",
        lambda conn, ids, tenant_id=DATA_TENANT_ID: {i: secs[i] for i in ids if i in secs},
    )
    monkeypatch.setattr(discovery_v2, "identities_for_ciks", lambda edgar, ciks: {})
    monkeypatch.setattr(discovery_v2, "_run_radar_nets", lambda *a, **kw: (0, 0))
    monkeypatch.setattr(
        discovery_v2, "_load_corpus_profiles", lambda conn, sids, tenant_id=DATA_TENANT_ID: {}
    )
    grounded_keys: list[str] = []

    def _capture_ground(llm, narrative, inputs, available_segments=()):
        grounded_keys.extend(i.key for i in inputs)
        return {}

    monkeypatch.setattr(discovery_v2, "ground_candidates", _capture_ground)
    thesis = Thesis(
        id=uuid4(),
        name="Crypto Infra",
        narrative="Crypto infrastructure and staking",
        tenant_id=DATA_TENANT_ID,
    )
    res = run_multinet_discovery(
        object(),  # type: ignore[arg-type]
        edgar=_FakeEfts(pages),
        research_llm=None,
        decompose_llm=None,
        thesis=thesis,
        terms=[TermSetEntry(term="solana staking", tier=TermTier.SIGNAL)],
        include_tail_sweep=False,
    )
    # Only SOLV was sent to LLM grounding; VSOL was excluded into Tier 3A BEFORE grounding!
    assert grounded_keys == [str(sid_op)]
    by_tkr = {c.ticker: c for c in res.candidates if c.ticker}
    assert by_tkr["VSOL"].triage_tier == 3
    assert by_tkr["VSOL"].evidence_json.get("sub_tier") == "3a"
    assert by_tkr["SOLV"].triage_tier == 1
    assert by_tkr["SOLV"].evidence_json.get("sub_tier") == "1a"


def test_blank_checks_spac_with_da_stays_2a_and_gets_spac_da_badge(monkeypatch):
    reset_research_state()
    today = market_today()

    # Blank Checks SPAC with 425 / S-4 DA and strong SIGNAL hits stays 2a (never promoted to 1a/1b).
    spac_sig = CandidateSignals(
        discovery_sources=["efts"],
        matched_signal_terms=["stablecoin custody"],
        operating_hits=6,
        forms={"425", "10-K", "10-Q"},
        latest_filing_date=today,
        sector="Blank Checks",
        ticker="SPAC",
        company_name="Apex Blank Check Acquisition Corp",
        off_thesis=False,
    )
    assert discovery_v2.classify_inbox_sub_tier(spac_sig) == "2a"

    # Multi-BROAD operating company (like COIN/HOOD) stays in 2a (no auto-promotion to 1a).
    multi_broad = CandidateSignals(
        discovery_sources=["efts"],
        matched_broad_terms=["digital asset", "crypto custody", "blockchain"],
        operating_hits=12,
        latest_filing_date=today,
        sector="Finance Services",
        ticker="COIN",
        company_name="Coinbase Global, Inc.",
        off_thesis=False,
    )
    assert discovery_v2.classify_inbox_sub_tier(multi_broad) == "2a"

    # End-to-end discovery: Blank Checks filer with Form 425 gets "SPAC DA" badge and sub_tier "2a".
    sid_spac = uuid4()
    cik_spac = "0000004001"
    today_str = today.isoformat()
    pages = {
        _cache_key("stablecoin custody", 0): {
            "hits": {
                "total": {"value": 3},
                "hits": [
                    {
                        "_source": {
                            "ciks": [cik_spac],
                            "display_names": [f"Apex Acquisition Corp (APEX) (CIK {cik_spac})"],
                            "form": "425",
                            "file_date": today_str,
                            "adsh": "0000004001-26-000001",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik_spac],
                            "display_names": [f"Apex Acquisition Corp (APEX) (CIK {cik_spac})"],
                            "form": "10-K",
                            "file_date": today_str,
                            "adsh": "0000004001-26-000002",
                        }
                    },
                    {
                        "_source": {
                            "ciks": [cik_spac],
                            "display_names": [f"Apex Acquisition Corp (APEX) (CIK {cik_spac})"],
                            "form": "10-Q",
                            "file_date": today_str,
                            "adsh": "0000004001-26-000003",
                        }
                    },
                ],
            }
        }
    }
    secs = {
        sid_spac: Security(
            id=sid_spac,
            tenant_id=DATA_TENANT_ID,
            ticker="APEX",
            name="Apex Acquisition Corp",
            cik=cik_spac,
            instrument_kind=InstrumentKind.EQUITY,
            sector="Blank Checks",
        )
    }
    monkeypatch.setattr(
        discovery_v2.master,
        "ids_for_ciks",
        lambda conn, ciks, tenant_id=DATA_TENANT_ID: (
            {cik_spac: sid_spac} if cik_spac in set(ciks) else {}
        ),
    )
    monkeypatch.setattr(
        discovery_v2.master,
        "get_many",
        lambda conn, ids, tenant_id=DATA_TENANT_ID: {i: secs[i] for i in ids if i in secs},
    )
    monkeypatch.setattr(discovery_v2, "identities_for_ciks", lambda edgar, ciks: {})
    monkeypatch.setattr(discovery_v2, "_run_radar_nets", lambda *a, **kw: (0, 0))
    monkeypatch.setattr(
        discovery_v2, "_load_corpus_profiles", lambda conn, sids, tenant_id=DATA_TENANT_ID: {}
    )
    monkeypatch.setattr(discovery_v2, "ground_candidates", lambda *a, **kw: {})

    thesis = Thesis(
        id=uuid4(),
        name="Stablecoins",
        narrative="Stablecoin issuers and custody",
        tenant_id=DATA_TENANT_ID,
    )
    res = run_multinet_discovery(
        object(),  # type: ignore[arg-type]
        edgar=_FakeEfts(pages),
        research_llm=None,
        decompose_llm=None,
        thesis=thesis,
        terms=[TermSetEntry(term="stablecoin custody", tier=TermTier.SIGNAL)],
        include_tail_sweep=False,
    )
    assert len(res.candidates) == 1
    cand = res.candidates[0]
    assert cand.triage_tier == 2
    assert cand.evidence_json.get("sub_tier") == "2a"
    assert "SPAC DA" in cand.evidence_json.get("badges", [])


# ---------------------------------------------------------------------------------------------------------
# 9. Canonical CorpusMatch attribute mapping, latest_profiles_for_securities, & SAVEPOINT isolation
# ---------------------------------------------------------------------------------------------------------


def test_run_corpus_net_reads_canonical_corpus_match_fields(monkeypatch):
    from corpus.search import CorpusMatch

    sid_sem = uuid4()
    sid_hybrid = uuid4()
    matches = [
        CorpusMatch(
            security_id=sid_sem,
            score=0.016,
            fts_rank=None,
            semantic_rank=1,
            matched_section="segment",
            matched_excerpt="  ACME Synthetic Photonics manufactures solid-state waveguides.  ",
            source_url="https://example.invalid/acme-10k.htm",
            filing_date=date(2026, 3, 1),
            form="10-K",
        ),
        CorpusMatch(
            security_id=sid_hybrid,
            score=0.032,
            fts_rank=1,
            semantic_rank=2,
            matched_section="item1",
            matched_excerpt="DEVCO Labs builds cryogenic optical interconnects.",
            source_url="https://example.invalid/devco-10k.htm",
            filing_date=date(2026, 2, 15),
            form="10-K",
        ),
    ]
    fake_mod = SimpleNamespace(hybrid_search=lambda conn, q, tenant_id=None: matches)
    monkeypatch.setattr(
        discovery_v2.importlib,
        "import_module",
        lambda name: fake_mod if name == "corpus.search" else None,
    )

    thesis = Thesis(
        id=uuid4(),
        name="Synthetic Photonics",
        narrative="Synthetic optical waveguides and cryogenic interconnects",
        tenant_id=DATA_TENANT_ID,
        segments=[Segment(label="Optical Core", descriptor="waveguides")],
    )
    accums: dict[Any, discovery_v2._CandidateAccum] = {}
    hits = discovery_v2._run_corpus_net(
        object(),  # type: ignore[arg-type]
        thesis,
        [discovery_v2._NormalizedTerm(term="optical waveguide", tier=TermTier.SIGNAL)],
        scope_segment=None,
        data_tenant_id=DATA_TENANT_ID,
        accums=accums,
    )

    assert hits == 2
    assert accums[sid_sem].discovery_sources == {"corpus_semantic"}
    assert accums[sid_sem].corpus_sections == {"segment"}
    assert (
        accums[sid_sem].corpus_snippet
        == "ACME Synthetic Photonics manufactures solid-state waveguides."
    )

    assert accums[sid_hybrid].discovery_sources == {"corpus_fts", "corpus_semantic"}
    assert accums[sid_hybrid].corpus_sections == {"item1"}
    assert accums[sid_hybrid].corpus_snippet == "DEVCO Labs builds cryogenic optical interconnects."


def test_load_corpus_profiles_prefers_latest_profiles_for_securities(monkeypatch):
    sid = uuid4()
    fake_profile = SimpleNamespace(
        item1_text="TST1 builds modular turbine arrays.",
        segment_text="Turbine Systems segment",
        source_url="https://example.invalid/tst1-10k.htm",
        form="10-K",
    )
    called: list[str] = []

    def _latest(conn, ids, *, tenant_id):
        called.append("latest_profiles_for_securities")
        return {sid: fake_profile}

    fake_repo = SimpleNamespace(
        latest_profiles_for_securities=_latest,
        get_profiles_for_securities=lambda *a, **kw: pytest.fail("should not fall back"),
    )
    monkeypatch.setattr(
        discovery_v2.importlib,
        "import_module",
        lambda name: fake_repo if name == "repositories.corpus_repo" else None,
    )

    out = discovery_v2._load_corpus_profiles(object(), [sid], tenant_id=DATA_TENANT_ID)  # type: ignore[arg-type]
    assert called == ["latest_profiles_for_securities"]
    assert out[sid] == {
        "item1_text": "TST1 builds modular turbine arrays.",
        "segment_text": "Turbine Systems segment",
        "source_url": "https://example.invalid/tst1-10k.htm",
        "form": "10-K",
    }


class _FakeTxConn:
    """Fake psycopg connection tracking SAVEPOINT enter/rollback and simulating InFailedSqlTransaction."""

    def __init__(self, *, fail_on: Any = None) -> None:
        self.aborted = False
        self.fail_on = fail_on or (lambda sql: False)
        self.savepoints_entered = 0
        self.savepoints_rolled_back = 0
        self.savepoints_committed = 0
        self.executed: list[str] = []

    @contextlib.contextmanager
    def transaction(self):
        if self.aborted:
            raise RuntimeError("InFailedSqlTransaction")
        self.savepoints_entered += 1
        try:
            yield self
        except BaseException:
            self.aborted = False
            self.savepoints_rolled_back += 1
            raise
        else:
            self.savepoints_committed += 1

    def cursor(self):
        conn = self

        class _Cur:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, sql: str, params: Any = None) -> None:
                if conn.aborted:
                    raise RuntimeError("InFailedSqlTransaction")
                conn.executed.append(sql)
                if conn.fail_on(sql):
                    conn.aborted = True
                    raise RuntimeError(f"simulated SQL error: {sql[:32]}")

            def fetchone(self):
                return {"tbl": "security_business_profile"}

            def fetchall(self):
                return []

        return _Cur()


def test_fail_open_db_helpers_isolate_errors_in_savepoints(monkeypatch):
    thesis = Thesis(
        id=uuid4(),
        name="Synthetic Grid",
        narrative="Synthetic grid inverters and capacitors",
        tenant_id=DATA_TENANT_ID,
    )
    active_terms = [discovery_v2._NormalizedTerm(term="synthetic inverter", tier=TermTier.SIGNAL)]

    # 1) _run_corpus_net rolls back savepoint when hybrid_search fails mid-SQL.
    conn_corpus = _FakeTxConn(fail_on=lambda sql: "security_business_chunk" in sql)

    def _failing_hybrid(conn, query_text, tenant_id=None):
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM security_business_chunk")
        return []

    monkeypatch.setattr(
        discovery_v2.importlib,
        "import_module",
        lambda name: SimpleNamespace(hybrid_search=_failing_hybrid),
    )
    assert (
        discovery_v2._run_corpus_net(
            conn_corpus,  # type: ignore[arg-type]
            thesis,
            active_terms,
            scope_segment=None,
            data_tenant_id=DATA_TENANT_ID,
            accums={},
        )
        == 0
    )
    assert conn_corpus.savepoints_entered == 1
    assert conn_corpus.savepoints_rolled_back == 1
    assert not conn_corpus.aborted
    with conn_corpus.cursor() as cur:
        cur.execute("SELECT 1")

    # 2) _run_radar_nets isolates SPAC radar SQL failure and Fund radar SQL failure independently.
    conn_radar = _FakeTxConn(fail_on=lambda sql: "fact_spac_match" in sql or "fund_series" in sql)

    def _failing_series_views(conn, *, tenant_id, launches_only=True):
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM fund_series")
        return []

    monkeypatch.setattr(discovery_v2.fund_repo, "series_views", _failing_series_views)
    assert discovery_v2._run_radar_nets(
        conn_radar,  # type: ignore[arg-type]
        thesis,
        active_terms,
        data_tenant_id=DATA_TENANT_ID,
        workspace_tenant_id=DATA_TENANT_ID,
        accums={},
    ) == (0, 0)
    assert conn_radar.savepoints_entered == 2
    assert conn_radar.savepoints_rolled_back == 2
    assert not conn_radar.aborted
    with conn_radar.cursor() as cur:
        cur.execute("SELECT 1")

    # 3) _load_corpus_profiles isolates both corpus_repo failure and direct SQL fallback failure.
    conn_prof = _FakeTxConn(fail_on=lambda sql: "security_business_profile" in sql)

    def _failing_repo(conn, ids, *, tenant_id):
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM security_business_profile")
        return {}

    monkeypatch.setattr(
        discovery_v2.importlib,
        "import_module",
        lambda name: SimpleNamespace(latest_profiles_for_securities=_failing_repo),
    )
    assert (
        discovery_v2._load_corpus_profiles(
            conn_prof, [uuid4()], tenant_id=DATA_TENANT_ID  # type: ignore[arg-type]
        )
        is None  # a failed read, never "no text stored"
    )
    assert conn_prof.savepoints_entered == 2
    assert conn_prof.savepoints_rolled_back == 2
    assert not conn_prof.aborted
    with conn_prof.cursor() as cur:
        cur.execute("SELECT 1")

    # 4) blueprint._load_anchor_item1_texts isolates SQL errors in both master and profile reads.
    conn_bp_master = _FakeTxConn(fail_on=lambda sql: "security_master" in sql)

    def _failing_ids_for_tickers(conn, tickers, *, tenant_id):
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM security_master")
        return {}

    monkeypatch.setattr(wb_blueprint.master, "ids_for_tickers", _failing_ids_for_tickers)
    assert (
        wb_blueprint._load_anchor_item1_texts(
            conn_bp_master, ["TST1"], tenant_id=DATA_TENANT_ID  # type: ignore[arg-type]
        )
        is None
    )
    assert conn_bp_master.savepoints_entered == 1
    assert conn_bp_master.savepoints_rolled_back == 1
    assert not conn_bp_master.aborted
    with conn_bp_master.cursor() as cur:
        cur.execute("SELECT 1")

    sid_anchor = uuid4()
    conn_bp_prof = _FakeTxConn(fail_on=lambda sql: "FROM security_business_profile" in sql)
    monkeypatch.setattr(
        wb_blueprint.master,
        "ids_for_tickers",
        lambda conn, tickers, *, tenant_id: {"EXMP": sid_anchor},
    )
    assert (
        wb_blueprint._load_anchor_item1_texts(
            conn_bp_prof, ["EXMP"], tenant_id=DATA_TENANT_ID  # type: ignore[arg-type]
        )
        is None
    )
    assert conn_bp_prof.savepoints_entered == 2
    assert conn_bp_prof.savepoints_committed == 1
    assert conn_bp_prof.savepoints_rolled_back == 1
    assert not conn_bp_prof.aborted
    with conn_bp_prof.cursor() as cur:
        cur.execute("SELECT 1")


def _one_name_discovery(
    monkeypatch, *, decompose_llm: Any, busy: bool = False, text_unread: bool = False
) -> Any:
    """``run_multinet_discovery`` over one in-master SIGNAL hit (a made-up company), everything else faked."""
    from workbench.research_runner import ResearchInFlight

    reset_research_state()
    sid, cik = uuid4(), "0000002001"
    page = {
        _cache_key("psilocybin", 0): {
            "hits": {
                "total": {"value": 1},
                "hits": [
                    {
                        "_source": {
                            "ciks": [cik],
                            "display_names": [f"Quill Bio Inc  (QBIO)  (CIK {cik})"],
                            "form": "10-K",
                            "file_date": market_today().isoformat(),
                            "adsh": "0000002001-26-000001",
                        }
                    }
                ],
            }
        }
    }
    sec = Security(id=sid, tenant_id=DATA_TENANT_ID, ticker="QBIO", name="Quill Bio Inc", cik=cik)
    monkeypatch.setattr(
        discovery_v2.master,
        "ids_for_ciks",
        lambda conn, ciks, tenant_id=DATA_TENANT_ID: {cik: sid} if cik in set(ciks) else {},
    )
    monkeypatch.setattr(
        discovery_v2.master, "ids_for_tickers", lambda conn, tickers, tenant_id=DATA_TENANT_ID: {}
    )
    monkeypatch.setattr(
        discovery_v2.master,
        "get_many",
        lambda conn, ids, tenant_id=DATA_TENANT_ID: {i: sec for i in ids if i == sid},
    )
    monkeypatch.setattr(discovery_v2, "identities_for_ciks", lambda edgar, ciks: {})
    monkeypatch.setattr(discovery_v2, "_run_radar_nets", lambda *a, **kw: (0, 0))
    monkeypatch.setattr(
        discovery_v2,
        "_load_corpus_profiles",
        lambda conn, sids, tenant_id=DATA_TENANT_ID: None if text_unread else {},
    )
    if busy:

        def _busy(*a: Any, **kw: Any) -> Any:
            raise ResearchInFlight("t")

        monkeypatch.setattr(discovery_v2, "run_research", _busy)
    thesis = Thesis(
        id=uuid4(), name="Psy", narrative="Psychedelics thesis", tenant_id=DATA_TENANT_ID
    )
    res = run_multinet_discovery(
        object(),  # type: ignore[arg-type]
        edgar=_FakeEfts(page),
        research_llm=_FakeResearchLlm(None),
        decompose_llm=decompose_llm,
        thesis=thesis,
        terms=[TermSetEntry(term="psilocybin", tier=TermTier.SIGNAL)],
    )
    reset_research_state()
    return res


def test_a_concurrent_sweep_is_reported_busy_never_quietly_skipped(monkeypatch):
    """#9: when another discovery for the card holds the sweep (``ResearchInFlight``), this run has no sweep. That
    is not the user's configuration ("skipped", quiet), so the report says ``busy`` (loud)."""
    res = _one_name_discovery(monkeypatch, decompose_llm=_FakeStructuredLlm(None), busy=True)
    assert res.report.tail_sweep_status == "busy"
    assert [c.ticker for c in res.candidates] == ["QBIO"]  # the discovered name is unaffected


def test_a_failed_grounding_batch_leaves_its_rows_marked_unscreened(monkeypatch):
    """#9 and the operator ruling: a name whose grounding batch failed is recorded ``grounded: false`` (the Inbox
    puts it under "Not LLM-screened", outside every bulk action), and the report shows M of N screened. Its tier is
    unchanged: a failed screen never re-tiers or drops a name."""
    res = _one_name_discovery(
        monkeypatch, decompose_llm=_FakeStructuredLlm(RuntimeError("model down"))
    )
    (cand,) = res.candidates
    assert cand.evidence_json["grounded"] is False
    assert cand.fit_summary is None and cand.off_thesis is False
    assert res.report.grounding_attempted == 1 and res.report.grounded_count == 0
    ok = _one_name_discovery(
        monkeypatch,
        decompose_llm=_FakeStructuredLlm(
            {"candidates": [{"ref": 1, "fit_summary": "Fits.", "off_thesis": False}]}
        ),
    )
    (good,) = ok.candidates
    assert good.evidence_json["grounded"] is True
    assert good.triage_tier == cand.triage_tier  # same tier either way
    assert ok.report.grounding_attempted == 1 and ok.report.grounded_count == 1


def test_run_radar_nets_matches_fund_launches_and_skips_private_to_public(monkeypatch):
    """Net 4 Fund Radar passes TermSetEntry list to matcher.match_term_set (regression for 3-arg TypeError)
    and leaves private-to-public filings out of matching (docs/FUND_RADAR.md)."""
    from radar.fund_repo import SOURCE_SEC, SeriesView, SymbolRow

    sid_pub = uuid4()
    sid_priv = uuid4()
    thesis = Thesis(
        id=uuid4(), name="Psy", narrative="Psychedelics thesis", tenant_id=DATA_TENANT_ID
    )
    active_terms = [
        discovery_v2._NormalizedTerm(term="psilocybin", tier=TermTier.SIGNAL),
        discovery_v2._NormalizedTerm(term="neuroscience", tier=TermTier.BROAD),
    ]
    views = [
        SeriesView(
            accession="0001234567-26-000101",
            form="485APOS",
            filer_name="Example ETF Trust",
            filer_ciks=["0001234567"],
            public_date=date(2026, 10, 1),
            private_to_public=False,
            effectiveness_date=None,
            series_key="S000011111",
            series_id="S000011111",
            series_name="Example Psilocybin Neuroscience ETF",
            kind="new",
        ),
        SeriesView(
            accession="0001234567-26-000102",
            form="485APOS",
            filer_name="Example ETF Trust",
            filer_ciks=["0001234567"],
            public_date=date(2026, 10, 2),
            private_to_public=True,
            effectiveness_date=None,
            series_key="S000022222",
            series_id="S000022222",
            series_name="Private Psilocybin ETF",
            kind="new",
        ),
    ]
    symbols = [
        SymbolRow("S000011111", "C000011111", "psil", SOURCE_SEC, date(2026, 10, 10)),
        SymbolRow("S000022222", "C000022222", "priv", SOURCE_SEC, date(2026, 10, 10)),
    ]
    conn = _FakeTxConn()
    monkeypatch.setattr(
        discovery_v2.fund_repo, "series_views", lambda c, *, tenant_id, launches_only=True: views
    )
    monkeypatch.setattr(discovery_v2.fund_repo, "symbol_rows", lambda c, *, tenant_id: symbols)
    monkeypatch.setattr(
        discovery_v2.master,
        "ids_for_tickers",
        lambda c, tkrs, *, tenant_id: {
            t: (sid_pub if t == "PSIL" else sid_priv) for t in tkrs if t in {"PSIL", "PRIV"}
        },
    )

    accums: dict[Any, discovery_v2._CandidateAccum] = {}
    spac_hits, fund_hits = discovery_v2._run_radar_nets(
        conn,  # type: ignore[arg-type]
        thesis,
        active_terms,
        data_tenant_id=DATA_TENANT_ID,
        workspace_tenant_id=DATA_TENANT_ID,
        accums=accums,
    )

    assert spac_hits == 0
    assert fund_hits == 1
    assert set(accums) == {sid_pub}
    acc = accums[sid_pub]
    assert acc.ticker == "PSIL"
    assert acc.discovery_sources == {"fund_radar"}
    assert acc.matched_signal_terms == {"psilocybin"}
    assert acc.matched_broad_terms == {"neuroscience"}
    assert acc.fund_source_ref == views[0].source_ref
    assert sid_priv not in accums


def test_a_failed_business_text_read_is_counted_and_changes_no_row(monkeypatch):
    """The names go to the model without their stored text: the report says how many, and every row is the one
    a run with no stored text gives."""

    def row(res: Any) -> Any:
        return [c.model_dump(exclude={"security_id"}) for c in res.candidates]

    llm = _FakeStructuredLlm({"candidates": [{"ref": 1, "fit_summary": "x", "off_thesis": False}]})
    none_stored = _one_name_discovery(monkeypatch, decompose_llm=llm)
    unread = _one_name_discovery(monkeypatch, decompose_llm=llm, text_unread=True)
    assert none_stored.report.business_text_unread == 0
    assert unread.report.business_text_unread == 1
    assert row(unread) == row(none_stored)
