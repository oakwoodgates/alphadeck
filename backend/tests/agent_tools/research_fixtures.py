"""Synthetic API payloads for the research-stage tools at the MEASURED production sizes (2026-11-06, mcp-phase5 spec
section 7): the scored view of a 79-member card, the saved discovery runs, the extract of one name and the onboarding queue.

Every name is synthetic (``Thesis 01``, ``TK01``, ``Segment 01``, ``term-01``); no card, company, segment or ticker from a
live card. Each payload is built as a dict, VALIDATED through the API's own wire model (so a fixture cannot drift from the
contract) and dumped to JSON exactly as FastAPI serves it.
"""

from __future__ import annotations

import random
from typing import Any

from app.routers.build_studio import BuildSavedRunDetailOut, BuildSavedRunOut, BuildStudioOut
from app.routers.platform_values import UserThesisValuesOut
from app.routers.playbooks import PlaybookDetailOut, PlaybookListItemOut
from app.schemas_api import (
    OnboardingReadoutOut,
    ThesisDetail,
    WorkbenchScored,
)
from domain.extraction import ExtractionResult
from domain.thesis import BENCH_LABEL, CONTEXT_LABEL, ETFS_LABEL, Segment, with_silent_links
from tests.agent_tools import fixtures as fx
from tests.agent_tools.fixtures import text, uid

ASOF = fx.ASOF
THESIS_ID = uid("thesis", 0)
SECOND_THESIS_ID = uid("thesis", 1)  # a card with no saved run
SECURITY_ID = uid("sec", "lookup")  # the id the fake ticker resolver answers for TK01


def _dump(model: Any, payload: Any) -> Any:
    return model.model_validate(payload).model_dump(mode="json")


# --- GET /workbench/theses/{id}/scored?asof= -----------------------------------------------------------------------------

REAL_LABELS = ["Segment 01", "Segment 02", "Segment 03", "Segment 04"]
# members per segment: the four real links, then Context, ETFs, Bench (the three silent ones, last, in that order)
MEMBER_COUNTS = (14, 5, 8, 22, 6, 0, 24)
CONFIRMED = {0, 10, 20, 30, 40, 48}  # six voting members whose purity the operator ratified
NO_PURITY = {3, 16, 29, 42, 55}  # no purity yet: the operator's own to set
BUSINESS_TYPES = (
    "software_it",
    "semiconductors",
    "biotech_pharma",
    "industrials_machinery",
    "miner",
)
SUPERSECTOR = {
    "software_it": "technology",
    "semiconductors": "technology",
    "biotech_pharma": "healthcare",
    "industrials_machinery": "industrials",
    "miner": "materials",
}


def _provenance(
    source: str, i: int, note_chars: int = 20, *, filing: bool = True
) -> dict[str, Any]:
    ref = f"0001{i:06d}-26-0000{i % 90 + 10}"
    url = (
        f"https://www.sec.gov/Archives/edgar/data/{i + 1000}/{ref.replace('-', '')}/{ref}-index.htm"
    )
    return {
        "source": source,
        "ref": ref if filing else f"{source}-{i}",
        "url": url if filing else None,
        "detail": {"note": text(note_chars, i)} if filing else {},
    }


def _figure(
    pips: int | None, value: float | None, provenance: list[dict[str, Any]]
) -> dict[str, Any]:
    return {"pips": pips, "value": value, "provenance": provenance}


def _member(i: int, label: str) -> dict[str, Any]:
    n = i + 1
    kind = BUSINESS_TYPES[i % len(BUSINESS_TYPES)]
    confirmed = i in CONFIRMED
    purity_src = "ratified" if confirmed else "10-k-segment"
    cap_provenance = [_provenance("price", i, 20, filing=False)]
    if i % 3 == 0 and i < 72:  # 24 of the 79 carry the 10-Q cover share count
        cap_provenance.append(_provenance("10-q-cover", i, 20))
    elif i in (5, 31, 52, 77):
        cap_provenance.append(_provenance("computed", i, 30, filing=False))
    return {
        "security_id": uid("sec", "triage", i),
        "ticker": fx.ticker(n),
        "name": f"Company {n:02d} synthetic " + ("holdings" if i % 2 else "corporation"),
        "sector": "Services",
        "exchange": "Nasdaq",
        "category": "Large Filer",
        "origin": None,
        "foreign_filer_form": None,
        "price_symbol": None,
        "business_type": kind,
        "business_supersector": SUPERSECTOR[kind],
        "business_type_override": None,
        "royalty": False,
        "instrument_kind": "equity",
        "segment": label,
        "purity": (
            _figure(None, None, [])
            if i in NO_PURITY
            else _figure(i % 5, round(10.0 + i, 1), [_provenance(purity_src, i)])
        ),
        "runway": _figure(
            None if i % 9 == 0 else (i + 1) % 5,
            None if i % 9 == 0 else round(4.0 + i % 11, 1),
            [] if i % 4 == 0 else [_provenance("10-q", i)],
        ),
        "catalysts": _figure(i % 4, float(i % 4), [_provenance("catalyst", i, 20, filing=False)]),
        "dilution": _figure(
            (i + 2) % 5,
            round(0.5 + i % 7, 1),
            [] if i % 3 == 0 else [_provenance("fact-shares", i, 20, filing=False)],
        ),
        "market_cap": _figure(None, 5.0e8 + i * 1.7e7, cap_provenance),
        "fit": ("strong", "partial", "weak")[i % 3],
        "thin_price_history": i == 33,
        "price_feed_limitation": text(60, 3) if i == 61 else None,
    }


def scored() -> dict[str, Any]:
    """MEASURED: 85.5 KB, 79 members of about 1 KB, 7 segments (three of them silent)."""
    segments = with_silent_links(
        [Segment(label=lbl, descriptor=text(110, k)) for k, lbl in enumerate(REAL_LABELS)]
    )
    labels = [s.label for s in segments]
    assert labels[-3:] == [CONTEXT_LABEL, ETFS_LABEL, BENCH_LABEL]
    members, i = [], 0
    for label, count in zip(labels, MEMBER_COUNTS, strict=True):
        for _ in range(count):
            members.append(_member(i, label))
            i += 1
    return _dump(
        WorkbenchScored,
        {
            "thesis_id": THESIS_ID,
            "asof": ASOF,
            "segments": [s.model_dump() for s in segments],
            "members": members,
        },
    )


# --- GET /platform-values/theses/{id} (current; no asof) ----------------------------------------------------------------

AWAITING_SHARES = {
    i for i in range(79) if i % 6 == 1
}  # a share count awaiting the steward: no value shown
NOT_EXTRACTED_CASH = {i for i in range(79) if i % 5 == 2}  # cash: no value yet (not extracted)
CASH_GENERATIVE = {4, 44}  # cash: "runway does not apply", nothing missing
PENDING_SHARES = {0, 30}  # a share count shown, a newer filing awaiting the steward


def _value(fact_type: str, state: str, reason: str | None, label: str, i: int) -> dict[str, Any]:
    v: dict[str, Any] = {"fact_type": fact_type, "state": state, "reason": reason, "label": label}
    if state == "awaiting_steward":
        v["awaiting"] = {
            "event_date": "2026-09-30",
            "line": "The steward has not checked the share count read from the filing dated Sep 30, 2026. "
            "Market cap is not shown until the steward checks it.",
        }
    elif state in ("from_filing", "verified"):
        v["set_by"] = "machine" if state == "from_filing" else "steward"
        v["value"] = {"source": "10-q-cover", "valid_from": "2026-06-30", "shares": 1.0e7 + i}
        if fact_type == "shares_outstanding" and i in PENDING_SHARES:
            v["pending"] = {
                "event_date": "2026-09-30",
                "line": "A newer filing (dated Sep 30, 2026) is awaiting the steward",
            }
    return v


def thesis_values() -> dict[str, Any]:
    """Both shared values of every member of the 79-member card, in its order (``UserThesisValuesOut``)."""
    out = []
    for i, m in enumerate(scored()["members"]):
        if i in AWAITING_SHARES:
            shares = _value(
                "shares_outstanding", "awaiting_steward", None, "Awaiting the steward", i
            )
        elif i % 2:
            shares = _value("shares_outstanding", "verified", None, "Verified by the steward", i)
        else:
            shares = _value("shares_outstanding", "from_filing", None, "From the filing", i)
        if i in CASH_GENERATIVE:
            cash = _value(
                "cash_burn",
                "no_value",
                "cash-generative",
                "Runway does not apply: the company generated cash",
                i,
            )
        elif i in NOT_EXTRACTED_CASH:
            cash = _value(
                "cash_burn",
                "no_value",
                "not-extracted",
                "No value yet: the platform has not read this company's filings yet",
                i,
            )
        else:
            cash = _value("cash_burn", "from_filing", None, "From the filing", i)
        out.append(
            {
                "security_id": m["security_id"],
                "ticker": m["ticker"],
                "shares": shares,
                "cash_burn": cash,
            }
        )
    return _dump(UserThesisValuesOut, {"thesis_id": THESIS_ID, "members": out})


# --- GET /workbench/theses/{id}/onboarding -----------------------------------------------------------------------------

LEGS = ["price", "form4", "filings"]


def _onboard_name(i: int, status: str, **kw: Any) -> dict[str, Any]:
    return {
        "security_id": uid("sec", "onboard", i),
        "ticker": fx.ticker(i + 1),
        "name": f"Company {i + 1:02d} synthetic onboarding name",
        "status": status,
        "legs_done": kw.pop("legs_done", LEGS[:2]),
        "attempts": kw.pop("attempts", 1),
        "last_error": kw.pop("last_error", None),
        "source": "promote",
        "in_live_basket": True,
        "parked": False,
        "enqueued_at": f"{ASOF}T21:00:00Z",
        "last_attempt_at": kw.pop("last_attempt_at", f"{ASOF}T21:30:00Z"),
        "finished_at": kw.pop("finished_at", None),
    }


def onboarding() -> dict[str, Any]:
    """MEASURED: 8.4 KB, 3 pending, 20 recent_done of 431 chars each."""
    pending = [
        _onboard_name(0, "queued", legs_done=[], attempts=0, last_attempt_at=None),
        _onboard_name(1, "in_progress", legs_done=LEGS[:1]),
        _onboard_name(2, "failed", attempts=3, last_error="Synthetic: " + text(210, 4)),
    ]
    recent = [
        _onboard_name(
            10 + k,
            "done",
            legs_done=LEGS,
            finished_at=f"{ASOF}T20:{k:02d}:00Z",
            last_error=text(120, k) if k == 3 else None,
        )
        for k in range(20)
    ]
    return _dump(
        OnboardingReadoutOut,
        {
            "counts": {"queued": 1, "in_progress": 1, "failed": 1, "done": 431, "parked": 0},
            "pending": pending,
            "recent_done": recent,
            "last_run": {
                "started_at": f"{ASOF}T20:00:00Z",
                "finished_at": f"{ASOF}T20:20:00Z",
                "status": "ok",
                "run_kind": "onboarding",
                "stopped": "done",
                "detail": None,
                "counts": {"done": 20, "failed": 1, "requeued": 1},
            },
            "window": "refuses 21:30 to 23:30 ET",
            "stalled": None,
            "paused": None,
            "history_legs": ["form4", "filings", "price"],
        },
    )


# --- GET /build/theses/{id}/runs/{run_id}: saved Build Studio discovery runs ----------------------------------------------

BUILD_RUN_ID = "2026-11-05T18-00-00_v2-01"
BUILD_RUN_SMALL_ID = "2026-11-03T15-00-00_v2-02"
LEGACY_RUN_ID = (
    "2026-11-04T20-00-00_job-01"  # a Workbench v1 draft: listed, never read by get_discovery
)
TERM_COUNT = 31
SIGNAL_COUNT = 8  # term-01..term-08 are SIGNAL, the rest BROAD
CAPPED_TERMS = ["term-02", "term-05", "term-09", "term-14"]
EMPTY_TERMS = ["term-27", "term-28"]
FAILED_TERMS = ["term-31"]
# the terms a row can carry: every term except the ones that returned nothing or whose pages failed
HIT_POOL = [
    f"term-{k:02d}"
    for k in range(1, TERM_COUNT + 1)
    if f"term-{k:02d}" not in EMPTY_TERMS + FAILED_TERMS
]
RUN_SUB_TIERS = {"1a": 40, "1b": 12, "2a": 180, "2b": 60, "3a": 30, "3b": 18, "3c": 245}
RUN_UNRESOLVED = 15
RUN_OFF_THESIS = 260
SOURCE_CYCLE = (["efts"], ["efts", "etf_holdings"], ["corpus_fts"], ["efts", "tail_sweep"])
SIGNAL_TERMS = {f"term-{k:02d}" for k in range(1, SIGNAL_COUNT + 1)}


def _coarse(sub_tier: str) -> int:
    return {"1": 1, "2": 2, "3": 3}[sub_tier[0]]


def _run_rows(sub_tiers: dict[str, int], unresolved: int, off_thesis: int) -> list[dict[str, Any]]:
    """Bound rows in sub-tier order, then the unresolved ones (the run's own order), with ``off_thesis`` flagged."""
    tiers = [st for st, n in sub_tiers.items() for _ in range(n)]
    rng = random.Random(
        len(tiers)
    )  # a fixed seed: the same flags on every run, with every count exact
    flagged = set(rng.sample(range(len(tiers)), off_thesis))
    rows: list[dict[str, Any]] = []
    for j, st in enumerate(tiers):
        k = j + 1
        terms = [HIT_POOL[(j * 3 + m) % len(HIT_POOL)] for m in range(1 + (j % 10 == 0) * 4)]
        segments = (
            []
            if j % 7 == 0
            else REAL_LABELS[j % 4 : j % 4 + (2 if j % 11 == 0 else 1)] or [REAL_LABELS[0]]
        )
        rows.append(
            {
                "security_id": uid("sec", "buildrun", j),
                "cik": None if j % 50 == 49 else f"{3_000_000 + j:010d}",
                "ticker": f"RN{k:04d}",
                "company_name": f"Run Company {k:04d} synthetic holdings",
                "state": "inbox",
                "triage_tier": _coarse(st),
                "sub_tier": st,
                "proposed_segments": segments,
                "discovery_sources": SOURCE_CYCLE[j % len(SOURCE_CYCLE)],
                "matched_terms": terms,
                "matched_signal_terms": [t for t in terms if t in SIGNAL_TERMS],
                "matched_broad_terms": [t for t in terms if t not in SIGNAL_TERMS],
                "grounded": j % 5 != 0,
                "badges": ["New IPO"] if j % 40 == 0 else [],
                "filing_hit_count": 2 + j % 9,
                "operating_hits": j % 6,
                "non_operating_hits": j % 3,
                "latest_filing_date": "2026-10-15",
                "latest_form": "10-Q" if j % 2 else "10-K",
                "sample_filings": [
                    {"form": "10-Q", "filed": "2026-10-15", "accession": None, "url": FILING}
                ],
                # a business-text hit carries its quote; no other net does
                "quote": (
                    ("Synthetic filing quote: " + text(220, j))
                    if "corpus_fts" in SOURCE_CYCLE[j % len(SOURCE_CYCLE)]
                    else None
                ),
                "fit_summary": "Synthetic fit summary: " + text(140, j),
                "off_thesis": j in flagged,
                "off_thesis_reason": (
                    ("Synthetic off-thesis reason: " + text(90, j)) if j in flagged else None
                ),
                "est_purity_pct": round(20.0 + j % 60, 1) if j % 3 == 0 else None,
                "est_purity_segment": REAL_LABELS[j % 4] if j % 3 == 0 else None,
                "est_purity_source_url": FILING if j % 3 == 0 else None,
                "est_purity_basis": (
                    ("Synthetic purity basis: " + text(80, j)) if j % 3 == 0 else None
                ),
            }
        )
    for u in range(unresolved):
        rows.append(
            {
                "security_id": None,
                "cik": None,
                "ticker": f"UN{u:02d}" if u % 3 == 0 else None,
                "company_name": f"Unresolved Synthetic Name {u + 1:02d}",
                "state": "unresolved",
                "triage_tier": 2,
                "sub_tier": None,
                "discovery_sources": ["tail_sweep"],
                "tail_sweep_role": "Synthetic role " + text(40, u),
                "tail_sweep_listing": "no ticker" if u % 5 == 0 else None,
                # the raw line is kept only for a line discovery could not read
                "tail_sweep_line": (
                    (f"- Unresolved Synthetic Name {u + 1:02d}: " + text(120, u)) if u < 2 else None
                ),
            }
        )
    return rows


def _build_run(
    run_id: str,
    sub_tiers: dict[str, int],
    unresolved: int,
    off_thesis: int,
    *,
    terms: int,
    scope_segment: str | None,
) -> dict[str, Any]:
    rows = _run_rows(sub_tiers, unresolved, off_thesis)
    tier_counts = {n: sum(c for st, c in sub_tiers.items() if _coarse(st) == n) for n in (1, 2, 3)}
    grounded = sum(1 for r in rows if r.get("grounded"))
    return _dump(
        BuildSavedRunDetailOut,
        {
            "run_id": run_id,
            "written_at": f"{run_id[:10]}T{run_id[11:13]}:00:00+00:00",
            "job_id": run_id.split("_")[1],
            "scope_segment": scope_segment,
            "signal_hit_cap": 400,
            "broad_hit_cap": 100,
            "term_set": [
                {
                    "term": f"term-{k:02d}",
                    "tier": "signal" if k <= SIGNAL_COUNT else "broad",
                    "scope_segment": scope_segment,
                    "authored_by": "operator_set" if k <= SIGNAL_COUNT else "system_drafted",
                    "source": "operator" if k <= SIGNAL_COUNT else "keyword_gen",
                }
                for k in range(1, terms + 1)
            ],
            "report": {
                "tier1_count": tier_counts[1],
                "tier2_count": tier_counts[2],
                "tier3_count": tier_counts[3],
                "unresolved_count": unresolved,
                "efts_pages_ok": 1_296,
                "efts_pages_attempted": 1_301,
                "efts_failed_terms": FAILED_TERMS,
                "capped_terms": CAPPED_TERMS,
                "empty_terms": EMPTY_TERMS,
                "corpus_hits": 140,
                "etf_hits": 22,
                "spac_hits": 0,
                "fund_hits": 3,
                "efts_unbound_count": 6,
                "spac_unbound_count": 0,
                "fund_unbound_count": 1,
                "fund_no_symbol_count": 2,
                "corpus_no_id_count": 2,
                "etf_nameless_count": 1,
                "etf_unread": ["ETF02: the holdings report could not be read"],
                "failed_nets": ["the fund radar search failed"],
                "tail_sweep_status": "ran",
                "tail_unparsed_count": 2,
                "tail_unparsed_lines": ["- " + text(100, 1), "- " + text(100, 2)],
                "tail_unbulleted_count": 1,
                "tail_unbulleted_lines": [text(100, 3)],
                "tail_left_out_count": 1,
                "tail_left_out_lines": [text(100, 4)],
                "grounding_skipped_count": 5,
                "business_text_unread": 3,
                "enriched_count": len(rows) - unresolved,
                "grounded_count": grounded,
                "grounding_attempted": grounded + 4,
            },
            "candidates": rows,
        },
    )


def build_run() -> dict[str, Any]:
    """The newest saved Build Studio run: 600 rows (585 bound across 1a-3c, 15 unresolved), 260 off-thesis, 31 terms,
    4 capped."""
    return _build_run(
        BUILD_RUN_ID,
        RUN_SUB_TIERS,
        RUN_UNRESOLVED,
        RUN_OFF_THESIS,
        terms=TERM_COUNT,
        scope_segment=None,
    )


def build_run_small() -> dict[str, Any]:
    """An older run scoped to one link: 42 rows, none unresolved."""
    tiers = {"1a": 4, "1b": 0, "2a": 20, "2b": 6, "3a": 2, "3b": 0, "3c": 10}
    return _build_run(BUILD_RUN_SMALL_ID, tiers, 0, 5, terms=10, scope_segment=REAL_LABELS[0])


def thesis_with_terms() -> dict[str, Any]:
    """``GET /theses/{id}`` with a 31-term term set (the first 8 SIGNAL): the rest of the card is the shared fixture."""
    payload = fx.thesis_detail()
    payload["term_set"] = [
        {
            "term": f"term-{k:02d}",
            "tier": "signal" if k <= 8 else "broad",
            "authored_by": "operator_set" if k <= 8 else "system_drafted",
            "source": "operator" if k <= 8 else "keyword_gen",
        }
        for k in range(1, TERM_COUNT + 1)
    ]
    return _dump(ThesisDetail, payload)


# --- GET /workbench/securities/{id}/extract[?thesis_id=] -------------------------------------------------------------------

FILING = "https://www.sec.gov/Archives/edgar/data/1000001/000100000126000012/synthetic-10q.htm"


def extract(thesis_scoped: bool = False, purity_only: bool = False) -> dict[str, Any]:
    """MEASURED: 12.8 KB (12.9 KB thesis-scoped): revenue_mix HUMAN with 3 passages (3,004 / 800 / 400 characters),
    shares_outstanding FLAG with 1 flag and 1 passage, cash_burn AUTO with 2 passages (the steward's reply).
    ``purity_only``: a plain user's reply (W7a), revenue_mix alone."""

    def passage(kind: str, chars: int, seed: int) -> dict[str, Any]:
        return {
            "kind": kind,
            "source_ref": FILING,
            "anchor": f"synthetic anchor {seed} " + text(70, seed),
            "excerpt": text(chars, seed),
            "offset": 52_000 + seed,
        }

    revenue: dict[str, Any] = {
        "fact_type": "revenue_mix",
        "tier": "human",
        "source": "10-k-segment",
        "source_ref": FILING,
        "event_date": "2026-09-30",
        "note": "Located only: " + text(260, 3),
        "flags": [],
        "located_passages": [
            passage("segment", 3_004, 1),
            passage("business-description", 800, 2),
            passage("segment", 400, 3),
        ],
    }
    if thesis_scoped:
        revenue["estimate_source"] = "llm_proposed"
    shares = {
        "fact_type": "shares_outstanding",
        "tier": "flag",
        "source": "10-q-cover",
        "source_ref": FILING,
        "event_date": "2026-10-28",
        "note": "Cover count; two share classes: " + text(120, 4),
        "value": 152_000_000.0,
        "flags": ["dual-class"],
        "located_passages": [passage("cover", 600, 4)],
    }
    burn = {
        "fact_type": "cash_burn",
        "tier": "auto",
        "source": "10-q",
        "source_ref": FILING,
        "event_date": "2026-09-30",
        "note": "Derived from the cash-flow statement: " + text(150, 5),
        "cash_usd": 410_000_000.0,
        "quarterly_burn_usd": 38_000_000.0,
        "flags": [],
        "located_passages": [passage("cash-flow", 900, 5), passage("balance-sheet", 700, 6)],
    }
    if purity_only:
        return _dump(ExtractionResult, {"facts": [revenue]})
    return _dump(ExtractionResult, {"facts": [revenue, shares, burn]})


# --- GET /build/theses/{id}/studio and /build/theses/{id}/runs ----------------------------------------------------------

PLAYBOOK_ID = uid("playbook", 0)
PLAYBOOK_SECOND_ID = uid("playbook", 1)
PLAYBOOK_ARCHIVED_ID = uid("playbook", 2)
BUILD_SUB_TIERS = ("1a", "1b", "2a", "2b", "3a", "3b", "3c")


def _triage_tier_for(sub_tier: str | None) -> int:
    if sub_tier in ("1a", "1b"):
        return 1
    if sub_tier in ("2a", "2b"):
        return 2
    return 3


def _build_candidate(
    idx: int,
    *,
    state: str,
    sub_tier: str | None = None,
    ticker: str | None = None,
    company_name: str | None = None,
    lifecycle_alert: dict[str, Any] | None = None,
    mention_drop: dict[str, Any] | None = None,
    off_thesis: bool = False,
) -> dict[str, Any]:
    n = idx + 1
    tk = ticker if ticker is not None else f"BS{n:02d}"
    cname = company_name or (
        f"Build Synthetic Holdings {n:02d} "
        + ("International Corporation Group" if idx % 3 == 0 else "Inc")
    )
    sig_terms = [f"term-0{(idx + k) % 8 + 1}" for k in range(6 if idx % 5 == 0 else 2)]
    broad_terms = [f"term-{10 + (idx + k) % 8}" for k in range(5 if idx % 4 == 0 else 1)]
    return {
        "id": uid("cand", "studio", idx),
        "thesis_id": THESIS_ID,
        "security_id": None if state == "unresolved" else uid("sec", "studio", idx),
        "ticker": None if ticker == "" else tk,
        "company_name": cname,
        "state": state,
        "triage_tier": _triage_tier_for(sub_tier),
        "sub_tier": sub_tier,
        "proposed_segments": [REAL_LABELS[idx % len(REAL_LABELS)]],
        "discovery_sources": ["edgar", "etf_holdings"] if idx % 3 == 0 else ["edgar"],
        "matched_terms": sig_terms + broad_terms,
        "matched_signal_terms": sig_terms,
        "matched_broad_terms": broad_terms,
        "grounded": idx % 2 == 0,
        "filing_hit_count": 4 + (idx % 9),
        "operating_hits": 3 + (idx % 6),
        "non_operating_hits": idx % 3,
        "latest_filing_date": "2026-10-15",
        "latest_form": "10-Q" if idx % 2 == 0 else "10-K",
        "sample_filings": [
            {
                "form": "10-Q",
                "filed": "2026-10-15",
                "accession": f"0001{idx:06d}-26-000012",
                "url": FILING,
            }
        ],
        "quote": f"Synthetic filing quote {n}: " + text(160, idx),
        "badges": ["grounded", "etf"] if idx % 3 == 0 else ["grounded"],
        "etf_weights": (
            [
                {
                    "etf_ticker": "ETF01",
                    "pct_val": 4.25,
                    "report_date": "2026-09-30",
                    "source_ref": FILING,
                }
            ]
            if idx % 3 == 0
            else []
        ),
        "gardener_badge": "new_entrant" if idx == 0 else None,
        "mention_drop": mention_drop,
        "fit_summary": f"Synthetic fit summary {n}: " + text(150 if idx % 4 == 0 else 60, idx),
        "off_thesis": off_thesis,
        "off_thesis_reason": "Synthetic off-thesis reason: " + text(90, idx) if off_thesis else "",
        "est_purity_pct": round(35.0 + (idx % 50), 1) if state == "inbox" else None,
        "est_purity_segment": REAL_LABELS[idx % len(REAL_LABELS)] if state == "inbox" else None,
        "est_purity_source_url": FILING if state == "inbox" else None,
        "est_purity_basis": (
            "Estimated from 10-K segment table " + text(80, idx) if state == "inbox" else None
        ),
        "decision_reason": "Operator note" if state in ("excluded", "retired") else None,
        "retired_source_url": FILING if state == "retired" else None,
        "lifecycle_alert": lifecycle_alert,
        "seen_by_user": idx % 2 == 0,
        "first_seen_at": f"{ASOF}T18:00:00Z",
        "updated_at": f"{ASOF}T19:00:00Z",
        "segments": (
            [REAL_LABELS[idx % len(REAL_LABELS)]]
            if state == "voting"
            else ([CONTEXT_LABEL] if state == "silent" else [])
        ),
        "context_role": "direct_read" if state == "voting" else None,
        "conviction": 4 if state == "voting" else None,
        "signed_off": state == "voting",
        "authored_by": "operator_set" if state in ("voting", "silent") else "system_drafted",
        "cik": f"{2_000_000 + idx:010d}",
        "edgar_url": f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={2_000_000 + idx:010d}",
        "sector": "Technology",
        "exchange": "Nasdaq",
        "origin": None,
        "foreign_filer_form": None,
        "business_type": "software_it",
        "business_supersector": "technology",
        "instrument_kind": "equity",
        "price_symbol": None,
        "listing_status": "active",
        "latest_price": round(12.5 + idx * 0.75, 2),
        "latest_price_date": ASOF,
        "adv_20d_usd": 4_500_000.0,
        "shares_outstanding": 50_000_000.0,
        "market_cap_usd": round(6.25e8 + idx * 1.5e7, 2),
        "cap_tier": "small",
        "cash_usd": 120_000_000.0,
        "quarterly_burn_usd": 8_000_000.0,
        "runway_months": 45.0,
        "runway_pips": 4,
        "cash_generative": idx % 7 == 0,
        "dilution_overhang_pct": 6.5,
        "dilution_pips": 3,
        "confirmed_purity_pct": 72.0 if state == "voting" else None,
        "confirmed_purity_segment": REAL_LABELS[0] if state == "voting" else None,
        "confirmed_purity_pips": 3 if state == "voting" else None,
        "confirmed_purity_source_url": FILING if state == "voting" else None,
        "other_cards": (
            [
                {
                    "thesis_id": SECOND_THESIS_ID,
                    "thesis_name": "Thesis 02 synthetic theme card",
                    "segment": "Segment 01",
                }
            ]
            if idx % 6 == 0
            else []
        ),
    }


def build_studio() -> dict[str, Any]:
    """Synthetic ``BuildStudioOut``: 35 inbox candidates across 1a-3c, 6 voting (3 alerts),
    3 silent (1 alert), 2 excluded, 2 retired, 2 unresolved, 40 scoped/umbrella terms,
    2 playbooks, and 1 active job."""
    candidates: list[dict[str, Any]] = []
    idx = 0
    # 35 inbox candidates: 5 per sub-tier (1a..3c), with one nameless-ticker candidate in 3c
    for st in BUILD_SUB_TIERS:
        for k in range(5):
            nameless = st == "3c" and k == 4
            candidates.append(
                _build_candidate(
                    idx,
                    state="inbox",
                    sub_tier=st,
                    ticker="" if nameless else None,
                    company_name="Private Target Synthetic LLC" if nameless else None,
                    off_thesis=(st == "3c" and k == 0),
                )
            )
            idx += 1
    # 6 voting candidates (2 lifecycle_alert + 1 mention_drop = 3 active basket alerts)
    for k in range(6):
        alert = (
            {
                "event_kind": "delisting_25",
                "form": "25",
                "accession": f"0009{k:06d}-26-000001",
                "filed": "2026-10-20",
                "detail": "Synthetic lifecycle alert detail: " + text(240, k),
                "source_ref": FILING,
            }
            if k < 2
            else None
        )
        drop = (
            {"prior_hits": 12, "current_hits": 1, "window": "90d", "note": "Synthetic mention drop"}
            if k == 2
            else None
        )
        candidates.append(
            _build_candidate(idx, state="voting", lifecycle_alert=alert, mention_drop=drop)
        )
        idx += 1
    # 3 silent candidates (1 lifecycle_alert -> total 4 active basket alerts)
    for k in range(3):
        alert = (
            {
                "event_kind": "bankruptcy_8k",
                "form": "8-K",
                "accession": "0009990001-26-000009",
                "filed": "2026-10-22",
                "detail": "Synthetic silent alert detail",
                "source_ref": FILING,
            }
            if k == 0
            else None
        )
        candidates.append(_build_candidate(idx, state="silent", lifecycle_alert=alert))
        idx += 1
    for st_name in ("excluded", "excluded", "retired", "retired", "unresolved", "unresolved"):
        candidates.append(_build_candidate(idx, state=st_name))
        idx += 1

    terms = [
        {
            "id": uid("term", "studio", k),
            "term": f"studio-term-{k + 1:02d}",
            "tier": "signal" if k < 20 else "broad",
            "scope_segment": REAL_LABELS[k % len(REAL_LABELS)] if k < 30 else None,
            "authored_by": "operator_set" if k < 15 else "system_drafted",
            "source": "operator" if k < 15 else "blueprint",
            "last_probe_hits": 10 + k * 3,
            "last_probe_op_ratio": round(0.45 + (k % 5) * 0.1, 2),
            "last_probe_sample_tickers": [f"PT{k:02d}{m}" for m in range(12 if k == 0 else 3)],
            "last_probe_at": f"{ASOF}T17:00:00Z",
        }
        for k in range(40)
    ]

    inbox_cands = [c for c in candidates if c["state"] == "inbox"]
    counts = {
        "inbox": len(inbox_cands),
        "inbox_unseen": sum(1 for c in inbox_cands if not c["seen_by_user"]),
        "tier1": sum(1 for c in inbox_cands if c["triage_tier"] == 1),
        "tier2": sum(1 for c in inbox_cands if c["triage_tier"] == 2),
        "tier3": sum(1 for c in inbox_cands if c["triage_tier"] == 3),
        "voting": 6,
        "silent": 3,
        "excluded": 2,
        "retired": 2,
        "unresolved": 2,
        "lifecycle_alerts": 3,
    }
    readiness = {
        "voting_count": 6,
        "silent_count": 3,
        "etf_count": 1,
        "priced_count": 6,
        "values_count": 6,
        "purity_confirmed_count": 6,
        "purity_estimated_count": 0,
        "catalysts_count": 3,
        "kill_criteria_count": 2,
        "onboarding_pending_count": 1,
    }
    playbooks = [
        {
            "id": PLAYBOOK_ID,
            "name": "Playbook 01 Synthetic Chain",
            "narrative": "Synthetic playbook narrative: " + text(180, 1),
            "card_count": 3,
            "position": 0,
            "role_note": "Upstream lead card " + text(95, 2),
            "archived": False,
        },
        {
            "id": PLAYBOOK_SECOND_ID,
            "name": "Playbook 02 Synthetic Rotation",
            "narrative": "Secondary umbrella narrative.",
            "card_count": 2,
            "position": 1,
            "role_note": None,
            "archived": False,
        },
    ]
    active_job = {
        "job_id": "build-job-01",
        "thesis_id": THESIS_ID,
        "job_kind": "build_discover",
        "status": "running",
        "stage": "edgar_sweep",
        "progress_json": {"terms_done": 12, "terms_total": 40},
        "result_json": None,
        "error": None,
        "created_at": f"{ASOF}T19:00:00Z",
        "updated_at": f"{ASOF}T19:05:00Z",
        "finished_at": None,
    }
    return _dump(
        BuildStudioOut,
        {
            "asof": ASOF,
            "thesis": thesis_with_terms(),
            "terms": terms,
            "candidates": candidates,
            "counts": counts,
            "readiness": readiness,
            "playbooks": playbooks,
            "active_job": active_job,
        },
    )


def build_runs() -> list[dict[str, Any]]:
    """Synthetic ``list[BuildSavedRunOut]`` mixing v2 and v1 saved discovery runs."""
    items = [
        {
            "run_id": BUILD_RUN_ID,
            "written_at": "2026-11-05T18:00:00+00:00",
            "job_id": "v2-01",
            "format": "v2",
            "candidate_count": 600,
            "term_count": TERM_COUNT,
            "scope_segment": None,
        },
        {
            "run_id": BUILD_RUN_SMALL_ID,
            "written_at": "2026-11-03T15:00:00+00:00",
            "job_id": "v2-02",
            "format": "v2",
            "candidate_count": 42,
            "term_count": 10,
            "scope_segment": "Segment 01",
        },
        {
            "run_id": LEGACY_RUN_ID,
            "written_at": "2026-11-04T20:00:00+00:00",
            "job_id": "job-01",
            "format": "v1",
            "candidate_count": 1_735,
            "term_count": 31,
            "scope_segment": None,
        },
    ]
    return [_dump(BuildSavedRunOut, item) for item in items]


# --- GET /playbooks and GET /playbooks/{id} ----------------------------------------------------------------------------


def _pb_card(i: int, *, position: int, role_note: str | None = None) -> dict[str, Any]:
    states = ("armed", "warming", "incubating")
    verdicts = ("core_entry", "starter_entry", "watching")
    grades = ("core", "flip", None)
    return {
        "thesis_id": uid("thesis", i),
        "name": f"Thesis {i + 1:02d} synthetic theme card",
        "state": states[i % 3],
        "verdict": verdicts[i % 3],
        "grade": grades[i % 3],
        "position": position,
        "role_note": role_note,
        "voting_count": 10 + i * 2,
        "silent_count": 3 + i,
        "etf_count": 1 + (i % 2),
        "inbox_count": 15 + i * 5,
        "inbox_unseen_count": 4 + i,
        "return_1w": round(2.5 - i * 1.1, 2),
        "return_1m": round(11.4 - i * 3.2, 2),
        "armed_count": 4 if i == 0 else 1,
        "archived": False,
    }


def playbooks_list(include_archived: bool = False) -> list[dict[str, Any]]:
    """Synthetic ``list[PlaybookListItemOut]`` (2 active + 1 archived when ``include_archived``)."""
    items = [
        {
            "id": PLAYBOOK_ID,
            "name": "Playbook 01 Synthetic Chain",
            "narrative": "Synthetic umbrella narrative for rotation: " + text(220, 1),
            "archived": False,
            "created_at": "2026-09-01T12:00:00Z",
            "updated_at": f"{ASOF}T18:00:00Z",
            "total_inbox_count": 60,
            "total_unseen_inbox": 15,
            "cards": [
                _pb_card(0, position=0, role_note="Wave 1: upstream producers " + text(110, 1)),
                _pb_card(1, position=1, role_note="Wave 2: midstream converters"),
                _pb_card(2, position=2, role_note="Wave 3: downstream integrators"),
            ],
        },
        {
            "id": PLAYBOOK_SECOND_ID,
            "name": "Playbook 02 Synthetic Rotation",
            "narrative": "Second active synthetic playbook.",
            "archived": False,
            "created_at": "2026-09-10T12:00:00Z",
            "updated_at": f"{ASOF}T18:00:00Z",
            "total_inbox_count": 20,
            "total_unseen_inbox": 5,
            "cards": [_pb_card(1, position=0, role_note="Lead card")],
        },
    ]
    if include_archived:
        items.append(
            {
                "id": PLAYBOOK_ARCHIVED_ID,
                "name": "Playbook 03 Archived",
                "narrative": "Retired synthetic playbook.",
                "archived": True,
                "created_at": "2026-07-01T12:00:00Z",
                "updated_at": "2026-08-15T12:00:00Z",
                "total_inbox_count": 0,
                "total_unseen_inbox": 0,
                "cards": [_pb_card(2, position=0)],
            }
        )
    return [_dump(PlaybookListItemOut, item) for item in items]


def playbook_detail(playbook_id: str = PLAYBOOK_ID) -> dict[str, Any]:
    """Synthetic ``PlaybookDetailOut``: 3 cards, 35 universe companies, 12 ETF sleeves, 20 catalysts."""
    listed = {p["id"]: p for p in playbooks_list(include_archived=True)}
    base = listed.get(playbook_id, listed[PLAYBOOK_ID])
    universe = [
        {
            "security_id": uid("sec", "pb", k),
            "ticker": f"PB{k + 1:02d}",
            "name": f"Playbook Company {k + 1:02d} "
            + ("Synthetic Long Holdings Corp Group" if k % 3 == 0 else "Inc"),
            "sector": "Industrials" if k % 2 == 0 else "Technology",
            "business_type": BUSINESS_TYPES[k % len(BUSINESS_TYPES)],
            "instrument_kind": "etf" if k == 2 else "equity",
            "latest_price": round(20.0 + k * 1.5, 2),
            "return_1w": round(1.8 - (k % 5) * 0.7, 2),
            "return_1m": round(8.5 - (k % 7) * 1.9, 2),
            "confirmed_purity_pct": round(50.0 + (k % 45), 1) if k % 2 == 0 else None,
            "cards": [
                {
                    "thesis_id": uid("thesis", 0),
                    "thesis_name": "Thesis 01 synthetic theme card",
                    "segment": REAL_LABELS[k % len(REAL_LABELS)],
                    "silent": False,
                },
                *(
                    [
                        {
                            "thesis_id": uid("thesis", 1),
                            "thesis_name": "Thesis 02 synthetic theme card",
                            "segment": CONTEXT_LABEL,
                            "silent": True,
                        }
                    ]
                    if k < 5
                    else []
                ),
            ],
        }
        for k in range(35)
    ]
    etf_sleeves = [
        {
            "security_id": uid("sec", "pbetf", k),
            "ticker": f"PE{k + 1:02d}",
            "name": f"Synthetic Playbook ETF {k + 1:02d}",
            "latest_price": round(40.0 + k * 2.0, 2),
            "return_1w": round(0.9 + k * 0.1, 2),
            "return_1m": round(4.2 + k * 0.4, 2),
            "cards": [
                {
                    "thesis_id": uid("thesis", k % 3),
                    "thesis_name": f"Thesis {(k % 3) + 1:02d} synthetic theme card",
                    "segment": ETFS_LABEL,
                    "silent": True,
                }
            ],
        }
        for k in range(12)
    ]
    catalysts = [
        {
            "catalyst_id": uid("cat", "pb", k),
            "thesis_id": uid("thesis", k % 3),
            "thesis_name": f"Thesis {(k % 3) + 1:02d} synthetic theme card",
            "label": f"Synthetic catalyst {k + 1:02d}: " + text(140 if k == 0 else 45, k),
            "kind": "regulatory" if k % 2 == 0 else "macro",
            "when_date": f"2026-12-{(k % 28) + 1:02d}" if k < 18 else None,
            "when_label": None if k < 18 else "Q1 2027",
            "counts": k % 2 == 0,
            "grade": "core" if k % 3 == 0 else ("flip" if k % 3 == 1 else None),
        }
        for k in range(20)
    ]
    return _dump(
        PlaybookDetailOut,
        {
            "id": base["id"],
            "name": base["name"],
            "narrative": base["narrative"],
            "archived": base["archived"],
            "asof": ASOF,
            "created_at": base["created_at"],
            "updated_at": base["updated_at"],
            "total_inbox_count": base["total_inbox_count"],
            "total_unseen_inbox": base["total_unseen_inbox"],
            "cards": base["cards"],
            "universe": universe,
            "etf_sleeves": etf_sleeves,
            "catalysts": catalysts,
        },
    )
