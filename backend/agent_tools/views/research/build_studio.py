"""``get_build_studio``: a card's Build Studio state (``GET /build/theses/{id}/studio?asof=`` and
``GET /build/theses/{id}/runs``, dated; live read).

The default reply carries the card readiness strip, candidate funnel counts, 8-tier inbox breakdown
(Active Basket Alerts plus 1a-3c sub-tiers), attached playbooks, active discovery job, saved run count,
and ONE paged candidate list in the API's order (never sorted). ``section="candidate"`` (needs ``t``)
reads one candidate in full; ``alerts`` pages Active Basket Alerts (voting/silent names with a
``lifecycle_alert`` or ``mention_drop``); ``terms`` pages scoped and umbrella terms with probe stats;
``runs`` pages saved ``v1``/``v2`` discovery runs. Every value is copied from the API's JSON; this
module only counts entries, filters on copied fields, and cuts strings.
"""

from __future__ import annotations

from typing import Any

from ...budget import TrimRule, fit
from .common import BUDGET, ResearchRequest, ViewError, header, pick, put_cut

SECTIONS = (
    ("candidate", "t"),
    ("alerts", None),
    ("terms", None),
    ("runs", None),
)
SUB_TIERS = ("1a", "1b", "2a", "2b", "3a", "3b", "3c")
STATES = ("inbox", "voting", "silent", "excluded", "retired", "unresolved")
ACTIVE_BASKET_STATES = ("voting", "silent")

SUB_TIER_RULE = f"sub_tier must be one of: {', '.join(SUB_TIERS)}."
STATE_RULE = f"state must be one of: {', '.join(STATES)}."
SUB_TIER_STATE_RULE = (
    "sub_tier applies to inbox candidates only (omit state or pass state='inbox')."
)
T_RULE = "t goes with section=candidate only."

# Fields copied from the API's wire models (drift-guarded in tests/agent_tools/test_research.py).
BODY_KEYS = (
    "asof",
    "thesis",
    "terms",
    "candidates",
    "counts",
    "readiness",
    "playbooks",
    "active_job",
)
READINESS_KEYS = (
    "voting_count",
    "silent_count",
    "etf_count",
    "priced_count",
    "values_count",
    "purity_confirmed_count",
    "purity_estimated_count",
    "catalysts_count",
    "kill_criteria_count",
    "onboarding_pending_count",
)
COUNTS_KEYS = (
    "inbox",
    "inbox_unseen",
    "tier1",
    "tier2",
    "tier3",
    "voting",
    "silent",
    "excluded",
    "retired",
    "unresolved",
    "lifecycle_alerts",
)
PLAYBOOK_SUMMARY_KEYS = (
    "id",
    "name",
    "narrative",
    "card_count",
    "position",
    "role_note",
    "archived",
)
JOB_KEYS = (
    "job_id",
    "job_kind",
    "status",
    "stage",
    "progress_json",
    "error",
    "created_at",
    "updated_at",
    "finished_at",
)
CANDIDATE_ROW_KEYS = (
    "ticker",
    "company_name",
    "state",
    "sub_tier",
    "proposed_segments",
    "segments",
    "discovery_sources",
    "matched_signal_terms",
    "matched_broad_terms",
    "operating_hits",
    "non_operating_hits",
    "latest_filing_date",
    "latest_form",
    "off_thesis",
    "grounded",
    "badges",
    "gardener_badge",
    "est_purity_pct",
    "confirmed_purity_pct",
    "market_cap_usd",
    "fit_summary",
)
CANDIDATE_FULL_KEYS = (
    "id",
    "thesis_id",
    "security_id",
    "ticker",
    "company_name",
    "state",
    "triage_tier",
    "sub_tier",
    "proposed_segments",
    "discovery_sources",
    "matched_terms",
    "matched_signal_terms",
    "matched_broad_terms",
    "grounded",
    "filing_hit_count",
    "operating_hits",
    "non_operating_hits",
    "latest_filing_date",
    "latest_form",
    "sample_filings",
    "quote",
    "badges",
    "etf_weights",
    "gardener_badge",
    "mention_drop",
    "fit_summary",
    "off_thesis",
    "off_thesis_reason",
    "est_purity_pct",
    "est_purity_segment",
    "est_purity_source_url",
    "est_purity_basis",
    "decision_reason",
    "retired_source_url",
    "lifecycle_alert",
    "seen_by_user",
    "first_seen_at",
    "updated_at",
    "segments",
    "context_role",
    "conviction",
    "signed_off",
    "authored_by",
    "cik",
    "edgar_url",
    "sector",
    "exchange",
    "origin",
    "foreign_filer_form",
    "business_type",
    "business_supersector",
    "instrument_kind",
    "price_symbol",
    "listing_status",
    "latest_price",
    "latest_price_date",
    "adv_20d_usd",
    "shares_outstanding",
    "market_cap_usd",
    "cap_tier",
    "cash_usd",
    "quarterly_burn_usd",
    "runway_months",
    "runway_pips",
    "cash_generative",
    "dilution_overhang_pct",
    "dilution_pips",
    "confirmed_purity_pct",
    "confirmed_purity_segment",
    "confirmed_purity_pips",
    "confirmed_purity_source_url",
    "other_cards",
)
SAMPLE_FILING_KEYS = ("form", "filed", "accession", "url")
ETF_WEIGHT_KEYS = ("etf_ticker", "pct_val", "report_date", "source_ref")
LIFECYCLE_ALERT_KEYS = ("event_kind", "form", "accession", "filed", "detail", "source_ref")
OTHER_CARD_KEYS = ("thesis_id", "thesis_name", "segment")
TERM_KEYS = (
    "term",
    "tier",
    "scope_segment",
    "authored_by",
    "source",
    "last_probe_hits",
    "last_probe_op_ratio",
    "last_probe_sample_tickers",
)
RUN_KEYS = (
    "run_id",
    "written_at",
    "job_id",
    "format",
    "candidate_count",
    "term_count",
    "scope_segment",
)

NAME_CUT = 40
FIT_CUT = 120
NARRATIVE_CUT = 120
ROLE_NOTE_CUT = 80
ALERT_DETAIL_CUT = 200
ERROR_CUT = 200
FULL_TEXT_CUT = 500
TERMS_SHOWN = 4
SAMPLE_TICKERS_SHOWN = 8


def _is_alert(c: dict[str, Any]) -> bool:
    """An active basket member (voting or silent) carrying a lifecycle alert or mention drop."""
    return c.get("state") in ACTIVE_BASKET_STATES and (
        c.get("lifecycle_alert") is not None or c.get("mention_drop") is not None
    )


def _inbox_by_sub_tier(candidates: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {"alerts": sum(1 for c in candidates if _is_alert(c))}
    for st in SUB_TIERS:
        out[st] = sum(
            1 for c in candidates if c.get("state") == "inbox" and c.get("sub_tier") == st
        )
    return out


def _playbook_summary(pb: dict[str, Any]) -> dict[str, Any]:
    out = pick(pb, ("id", "name", "card_count", "position", "archived"))
    put_cut(out, "narrative", pb.get("narrative"), NARRATIVE_CUT)
    if pb.get("role_note") is not None:
        put_cut(out, "role_note", pb.get("role_note"), ROLE_NOTE_CUT)
    else:
        out["role_note"] = None
    return out


def _active_job(job: dict[str, Any] | None) -> dict[str, Any] | None:
    if job is None:
        return None
    out = pick(
        job,
        (
            "job_id",
            "job_kind",
            "status",
            "stage",
            "progress_json",
            "created_at",
            "updated_at",
            "finished_at",
        ),
    )
    put_cut(out, "error", job.get("error"), ERROR_CUT)
    return out


def _lifecycle_alert(alert: dict[str, Any] | None, *, detail_limit: int) -> dict[str, Any] | None:
    if alert is None:
        return None
    out = pick(alert, ("event_kind", "form", "accession", "filed", "source_ref"))
    put_cut(out, "detail", alert.get("detail"), detail_limit)
    return out


def _candidate_row(c: dict[str, Any]) -> dict[str, Any]:
    sig = list(c.get("matched_signal_terms") or [])
    broad = list(c.get("matched_broad_terms") or [])
    out: dict[str, Any] = {"ticker": c.get("ticker")}
    put_cut(out, "company_name", c.get("company_name"), NAME_CUT)
    out.update(
        {
            "state": c.get("state"),
            "sub_tier": c.get("sub_tier"),
            "proposed_segments": list(c.get("proposed_segments") or []),
            "segments": list(c.get("segments") or []),
            "discovery_sources": list(c.get("discovery_sources") or []),
            "matched_signal_terms": sig[:TERMS_SHOWN],
            "matched_broad_terms": broad[:TERMS_SHOWN],
            "operating_hits": c.get("operating_hits"),
            "non_operating_hits": c.get("non_operating_hits"),
            "latest_filing_date": c.get("latest_filing_date"),
            "latest_form": c.get("latest_form"),
            "off_thesis": bool(c.get("off_thesis")),
            "grounded": bool(c.get("grounded")),
            "badges": list(c.get("badges") or []),
            "gardener_badge": c.get("gardener_badge"),
            "est_purity_pct": c.get("est_purity_pct"),
            "confirmed_purity_pct": c.get("confirmed_purity_pct"),
            "market_cap_usd": c.get("market_cap_usd"),
        }
    )
    if len(sig) > TERMS_SHOWN:
        out["matched_signal_terms_total"] = len(sig)
    if len(broad) > TERMS_SHOWN:
        out["matched_broad_terms_total"] = len(broad)
    put_cut(out, "fit_summary", c.get("fit_summary"), FIT_CUT)
    return out


def _alert_row(c: dict[str, Any]) -> dict[str, Any]:
    out = _candidate_row(c)
    out["lifecycle_alert"] = _lifecycle_alert(
        c.get("lifecycle_alert"), detail_limit=ALERT_DETAIL_CUT
    )
    out["mention_drop"] = c.get("mention_drop")
    return out


def _candidate_full(c: dict[str, Any]) -> dict[str, Any]:
    out = pick(c, CANDIDATE_FULL_KEYS)
    out["proposed_segments"] = list(c.get("proposed_segments") or [])
    out["discovery_sources"] = list(c.get("discovery_sources") or [])
    out["matched_terms"] = list(c.get("matched_terms") or [])
    out["matched_signal_terms"] = list(c.get("matched_signal_terms") or [])
    out["matched_broad_terms"] = list(c.get("matched_broad_terms") or [])
    out["badges"] = list(c.get("badges") or [])
    out["segments"] = list(c.get("segments") or [])
    out["sample_filings"] = [pick(f, SAMPLE_FILING_KEYS) for f in c.get("sample_filings") or []]
    out["etf_weights"] = [pick(w, ETF_WEIGHT_KEYS) for w in c.get("etf_weights") or []]
    out["other_cards"] = [pick(o, OTHER_CARD_KEYS) for o in c.get("other_cards") or []]
    out["lifecycle_alert"] = _lifecycle_alert(c.get("lifecycle_alert"), detail_limit=FULL_TEXT_CUT)
    for field in (
        "quote",
        "fit_summary",
        "off_thesis_reason",
        "est_purity_basis",
        "decision_reason",
    ):
        if out.get(field) is not None:
            put_cut(out, field, str(out[field]), FULL_TEXT_CUT)
    return out


def _term_row(t: dict[str, Any]) -> dict[str, Any]:
    out = pick(t, TERM_KEYS)
    samples = list(t.get("last_probe_sample_tickers") or [])
    out["last_probe_sample_tickers"] = samples[:SAMPLE_TICKERS_SHOWN]
    if len(samples) > SAMPLE_TICKERS_SHOWN:
        out["last_probe_sample_tickers_total"] = len(samples)
    return out


def _base_reply(req: ResearchRequest) -> dict[str, Any]:
    reply = header(req)
    if req.thesis is not None:
        reply["thesis_id"] = req.thesis.get("id")
        reply["thesis_name"] = req.thesis.get("name")
    reply["sections"] = dict(SECTIONS)
    return reply


def view(
    studio: dict[str, Any] | None,
    runs: list[dict[str, Any]],
    req: ResearchRequest,
) -> dict[str, Any]:
    """Shape ``GET /build/theses/{id}/studio`` and ``GET /build/theses/{id}/runs`` within ``BUDGET``."""
    reply = _base_reply(req)
    if req.section == "runs":
        reply["section"] = "runs"
        reply["runs_total"] = len(runs)
        reply["runs"] = [pick(r, RUN_KEYS) for r in runs[req.cursor :]]
        return fit(
            reply, BUDGET, [TrimRule(("runs",), min_keep=1, start=req.cursor, hint="cursor")]
        )

    payload = studio or {}
    candidates = payload.get("candidates") or []
    terms = payload.get("terms") or []

    if req.section is None:
        if req.cursor == 0:
            reply["readiness"] = pick(payload.get("readiness") or {}, READINESS_KEYS)
            reply["counts"] = pick(payload.get("counts") or {}, COUNTS_KEYS)
            reply["inbox_by_sub_tier"] = _inbox_by_sub_tier(candidates)
            reply["playbooks"] = [_playbook_summary(p) for p in payload.get("playbooks") or []]
            reply["active_job"] = _active_job(payload.get("active_job"))
            reply["saved_runs_count"] = len(runs)

        if req.sub_tier is not None:
            if req.state is not None and req.state != "inbox":
                raise ViewError(SUB_TIER_STATE_RULE)
            shown = [
                c
                for c in candidates
                if c.get("state") == "inbox" and c.get("sub_tier") == req.sub_tier
            ]
            reply["narrowed"] = {"state": "inbox", "sub_tier": req.sub_tier}
        elif req.state is not None:
            shown = [c for c in candidates if c.get("state") == req.state]
            reply["narrowed"] = {"state": req.state}
        else:
            shown = [c for c in candidates if c.get("state") == "inbox"]

        reply["candidates_total"] = len(shown)
        reply["candidates"] = [_candidate_row(c) for c in shown[req.cursor :]]
        return fit(
            reply, BUDGET, [TrimRule(("candidates",), min_keep=1, start=req.cursor, hint="cursor")]
        )

    reply["section"] = req.section
    if req.section == "candidate":
        wanted = (req.t or "").strip().casefold()
        found = [
            c
            for c in candidates
            if (c.get("ticker") or "").strip().casefold() == wanted
            or (c.get("company_name") or "").strip().casefold() == wanted
        ]
        if not found:
            raise ViewError(
                f"No candidate with ticker or name {req.t!r} in Build Studio for this card.",
                code="unknown_ticker",
            )
        reply["candidates_total"] = len(found)
        reply["candidates"] = [_candidate_full(c) for c in found[req.cursor :]]
        return fit(
            reply, BUDGET, [TrimRule(("candidates",), min_keep=1, start=req.cursor, hint="cursor")]
        )

    if req.section == "alerts":
        rows = [c for c in candidates if _is_alert(c)]
        reply["alerts_total"] = len(rows)
        reply["alerts"] = [_alert_row(c) for c in rows[req.cursor :]]
        return fit(
            reply, BUDGET, [TrimRule(("alerts",), min_keep=1, start=req.cursor, hint="cursor")]
        )

    if req.section == "terms":
        reply["terms_total"] = len(terms)
        reply["terms"] = [_term_row(t) for t in terms[req.cursor :]]
        return fit(
            reply, BUDGET, [TrimRule(("terms",), min_keep=1, start=req.cursor, hint="cursor")]
        )

    raise ViewError(f"Unknown section {req.section!r}.")
