"""``get_discovery``: a card's saved Build Studio discovery run (``GET /build/theses/{id}/runs``, then
``/runs/{run_id}``; undated).

Reads ``v2`` runs only; a legacy ``v1`` run is counted in ``legacy_runs``, never read. The default reply keeps the
report whole (failed, capped and empty terms, failed nets, names a net could not bind: invariant #9), counts the
rows by sub-tier, source and proposed link, and pages the rows in the run's order. Tiers and off-thesis are
recommendations, never deletions.
"""

from __future__ import annotations

from typing import Any

from ...budget import TrimRule, fit
from .build_studio import SUB_TIERS
from .common import BUDGET, ResearchRequest, ViewError, header, pick, put_cut

SECTIONS = (("candidate", "t"), ("unresolved", None), ("report", None), ("terms", None))

NO_RUN_NOTE = "no saved Build Studio discovery run for this card"
LEGACY_ONLY_NOTE = (
    "this card has only legacy Workbench draft runs, which get_discovery does not read; "
    "a discovery run in Build Studio writes one it reads"
)
NO_SEGMENT = "(no link)"

# the fields the views copy (a drift guard in the tests checks each against the API's wire model)
RUN_KEYS = ("run_id", "written_at", "format", "candidate_count", "term_count", "scope_segment")
DETAIL_KEYS = (
    "run_id",
    "written_at",
    "scope_segment",
    "signal_hit_cap",
    "broad_hit_cap",
    "term_set",
    "report",
    "candidates",
)
CANDIDATE_KEYS = (
    "security_id",
    "cik",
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
    "badges",
    "filing_hit_count",
    "operating_hits",
    "non_operating_hits",
    "latest_filing_date",
    "latest_form",
    "sample_filings",
    "quote",
    "fit_summary",
    "off_thesis",
    "off_thesis_reason",
    "est_purity_pct",
    "est_purity_segment",
    "est_purity_source_url",
    "est_purity_basis",
    "tail_sweep_role",
    "tail_sweep_listing",
    "tail_sweep_line",
)
# the tail sweep's role and listing for the name; the raw line only when it was unread or had no bullet
UNRESOLVED_KEYS = (
    "company_name",
    "ticker",
    "discovery_sources",
    "tail_sweep_role",
    "tail_sweep_listing",
    "tail_sweep_line",
)
# the report as the default reply carries it: every count and list but the tail-sweep's own lines
# and the names whose company details were not read or not asked for (section=report)
REPORT_KEYS = (
    "tier1_count",
    "tier2_count",
    "tier3_count",
    "unresolved_count",
    "efts_pages_ok",
    "efts_pages_attempted",
    "efts_failed_terms",
    "capped_terms",
    "empty_terms",
    "failed_nets",
    "etf_unread",
    "etf_lookup_failed",
    "efts_unbound_count",
    "spac_unbound_count",
    "fund_unbound_count",
    "fund_no_symbol_count",
    "corpus_no_id_count",
    "etf_nameless_count",
    "corpus_hits",
    "etf_hits",
    "spac_hits",
    "fund_hits",
    "tail_sweep_status",
    "tail_unparsed_count",
    "tail_unbulleted_count",
    "tail_left_out_count",
    "grounding_attempted",
    "grounding_skipped_count",
    "grounded_count",
    "business_text_unread",
    "enriched_count",
    "enrich_attempted",
    "enrich_fetched",
    "enrich_skipped_count",
)
FULL_REPORT_KEYS = REPORT_KEYS + (
    "tail_unparsed_lines",
    "tail_unbulleted_lines",
    "tail_left_out_lines",
    "enrich_unread",
    "enrich_skipped",
)
TERM_KEYS = ("term", "tier", "scope_segment", "authored_by", "source")

RUNS_SHOWN = 5
NAME_CUT = 30
TERMS_SHOWN = 3
FULL_TEXT_CUT = 500


def unknown_run_message(run: str, runs: list[dict[str, Any]]) -> str:
    """The refusal for a run id the card's list does not hold as a Build Studio run."""
    legacy = next((r for r in runs if r.get("run_id") == run and r.get("format") == "v1"), None)
    if legacy is not None:
        return f"Run {run} is a legacy Workbench draft; get_discovery reads Build Studio runs only."
    known = [str(r.get("run_id")) for r in build_runs(runs)[:RUNS_SHOWN]]
    if not known:
        return f"Unknown run {run}; this card has no Build Studio run."
    return f"Unknown run {run}; this card's Build Studio runs are: {', '.join(known)}."


def build_runs(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The card's Build Studio (``v2``) runs, in the API's newest-first order."""
    return [r for r in runs if r.get("format") == "v2"]


def _report(run: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    report = run.get("report") or {}
    return {k: list(v) if isinstance(v, list) else v for k, v in pick(report, keys).items()}


def _segments_of(c: dict[str, Any]) -> list[str]:
    return list(c.get("proposed_segments") or []) or [NO_SEGMENT]


def _counts(rows: list[dict[str, Any]]) -> dict[str, Any]:
    inbox = [c for c in rows if c.get("state") != "unresolved"]
    sources: dict[str, int] = {}
    for c in rows:
        for s in c.get("discovery_sources") or []:
            sources[s] = sources.get(s, 0) + 1
    return {
        "candidates_total": len(rows),
        "by_sub_tier": {s: sum(1 for c in inbox if c.get("sub_tier") == s) for s in SUB_TIERS},
        "unresolved": len(rows) - len(inbox),
        "by_source": sources,
        "off_thesis": sum(1 for c in rows if c.get("off_thesis")),
        "ungrounded": sum(1 for c in inbox if not c.get("grounded")),
        "no_cik": sum(1 for c in inbox if not c.get("cik")),
    }


def _segments(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per proposed link in the order the run first names it: its rows and how many are off-thesis. A row with two
    proposed links counts under each; a row with none counts under ``NO_SEGMENT``."""
    labels: list[str] = []
    for c in rows:
        for label in _segments_of(c):
            if label not in labels:
                labels.append(label)
    out = []
    for label in labels:
        members = [c for c in rows if label in _segments_of(c)]
        out.append(
            {
                "label": label,
                "candidates_total": len(members),
                "off_thesis": sum(1 for c in members if c.get("off_thesis")),
            }
        )
    return out


def _terms_cut(out: dict[str, Any], key: str, terms: list[str]) -> None:
    out[key] = terms[:TERMS_SHOWN]
    if len(terms) > TERMS_SHOWN:
        out[f"{key}_total"] = len(terms)


def _row(c: dict[str, Any]) -> dict[str, Any]:
    name = c.get("company_name")
    out: dict[str, Any] = {
        "ticker": c.get("ticker"),
        "company_name": name[:NAME_CUT] if isinstance(name, str) else name,
        "cik": c.get("cik"),
        "state": c.get("state"),
        "sub_tier": c.get("sub_tier"),
        "proposed_segments": list(c.get("proposed_segments") or []),
        "discovery_sources": list(c.get("discovery_sources") or []),
    }
    _terms_cut(out, "matched_signal_terms", list(c.get("matched_signal_terms") or []))
    _terms_cut(out, "matched_broad_terms", list(c.get("matched_broad_terms") or []))
    out["operating_hits"] = c.get("operating_hits")
    out["non_operating_hits"] = c.get("non_operating_hits")
    if c.get("off_thesis"):
        out["off_thesis"] = True
    if c.get("state") != "unresolved" and not c.get("grounded"):
        out["grounded"] = False
    return out


def _full(c: dict[str, Any]) -> dict[str, Any]:
    out = pick(c, CANDIDATE_KEYS)
    for key in (
        "proposed_segments",
        "discovery_sources",
        "matched_terms",
        "matched_signal_terms",
        "matched_broad_terms",
        "badges",
    ):
        out[key] = list(c.get(key) or [])
    out["sample_filings"] = [dict(f) for f in c.get("sample_filings") or []]
    for key in ("quote", "fit_summary", "off_thesis_reason", "est_purity_basis", "tail_sweep_line"):
        if isinstance(out.get(key), str):
            put_cut(out, key, out[key], FULL_TEXT_CUT)
    return out


def _unresolved(c: dict[str, Any]) -> dict[str, Any]:
    out = pick(c, UNRESOLVED_KEYS)
    out["discovery_sources"] = list(c.get("discovery_sources") or [])
    if isinstance(out.get("tail_sweep_line"), str):
        put_cut(out, "tail_sweep_line", out["tail_sweep_line"], FULL_TEXT_CUT)
    return out


def _matches(c: dict[str, Any], wanted: str) -> bool:
    """``wanted`` (casefolded) is the row's ticker or name, or its CIK with or without the leading zeros."""
    if wanted in ((c.get("ticker") or "").casefold(), (c.get("company_name") or "").casefold()):
        return True
    cik = (c.get("cik") or "").lstrip("0")
    return wanted.isdigit() and cik != "" and cik == wanted.lstrip("0")


def _term_hits(rows: list[dict[str, Any]], term: str | None) -> int:
    return sum(1 for c in rows if term in (c.get("matched_terms") or []))


def _narrowed(rows: list[dict[str, Any]], req: ResearchRequest) -> list[dict[str, Any]]:
    if req.sub_tier is not None:
        rows = [
            c for c in rows if c.get("state") != "unresolved" and c.get("sub_tier") == req.sub_tier
        ]
    if req.segment is not None:
        labels: list[str] = []
        for c in rows:
            labels += [x for x in _segments_of(c) if x not in labels]
        label = next((x for x in labels if x == req.segment), None)
        if label is None:
            folded = req.segment.strip().casefold()
            label = next((x for x in labels if x.casefold() == folded), None)
        if label is None:
            raise ViewError(
                f"No proposed link {req.segment!r} in this run's rows; the labels are: "
                + (", ".join(labels) or "none")
                + "."
            )
        rows = [c for c in rows if label in _segments_of(c)]
    return rows


def _no_run(reply: dict[str, Any], runs: list[dict[str, Any]]) -> dict[str, Any]:
    legacy = len(runs) - len(build_runs(runs))
    reply["runs"] = []
    if legacy:
        reply["legacy_runs"] = legacy
    reply["note"] = LEGACY_ONLY_NOTE if legacy else NO_RUN_NOTE
    reply["sections"] = dict(SECTIONS)
    return fit(reply, BUDGET, [])


def view(
    runs: list[dict[str, Any]],
    run: dict[str, Any] | None,
    req: ResearchRequest,
) -> dict[str, Any]:
    """Shape the card's run list (``list[BuildSavedRunOut]``) and one ``BuildSavedRunDetailOut`` within ``BUDGET``."""
    reply = header(req)
    v2 = build_runs(runs)
    if not v2 or run is None:
        return _no_run(reply, runs)
    run_id = run.get("run_id")
    candidates = run.get("candidates") or []
    if req.section is None:
        rows = _narrowed(candidates, req)
        narrowed = {k: v for k, v in (("sub_tier", req.sub_tier), ("segment", req.segment)) if v}
        if req.cursor == 0:
            reply["runs_total"] = len(v2)
            reply["runs"] = [pick(r, RUN_KEYS) for r in v2[:RUNS_SHOWN]]
            legacy = len(runs) - len(v2)
            if legacy:
                reply["legacy_runs"] = legacy
            if narrowed:
                # a slice read: the run's identity and the slice's own counts, not the whole report (section=report)
                reply["run"] = {"run_id": run_id, "written_at": run.get("written_at")}
                reply["counts"] = _counts(rows)
                reply["more"] = (
                    "section=report for the run's report; no sub_tier or segment for the whole run"
                )
            else:
                reply["run"] = {
                    **pick(
                        run,
                        (
                            "run_id",
                            "written_at",
                            "scope_segment",
                            "signal_hit_cap",
                            "broad_hit_cap",
                        ),
                    ),
                    "report": _report(run, REPORT_KEYS),
                }
                reply["counts"] = _counts(candidates)
                reply["segments"] = _segments(candidates)
        else:
            reply["run"] = {"run_id": run_id}
        if narrowed:
            reply["narrowed"] = narrowed
        reply["candidates_total"] = len(rows)
        reply["candidates"] = [_row(c) for c in rows[req.cursor :]]
        reply["sections"] = dict(SECTIONS)
        return fit(
            reply, BUDGET, [TrimRule(("candidates",), min_keep=1, start=req.cursor, hint="cursor")]
        )
    reply["run"] = {"run_id": run_id}
    reply["section"] = req.section
    reply["sections"] = dict(SECTIONS)
    if req.section == "candidate":
        wanted = (req.t or "").strip().casefold()
        found = [c for c in candidates if wanted and _matches(c, wanted)]
        if not found:
            raise ViewError(f"No row with ticker, name or CIK {req.t!r} in this run.")
        reply["candidates_total"] = len(found)
        reply["candidates"] = [_full(c) for c in found[req.cursor :]]
        key = "candidates"
    elif req.section == "unresolved":
        rows = [c for c in candidates if c.get("state") == "unresolved"]
        reply["unresolved_total"] = len(rows)
        reply["unresolved"] = [_unresolved(c) for c in rows[req.cursor :]]
        key = "unresolved"
    elif req.section == "report":
        report = _report(run, FULL_REPORT_KEYS)
        report["enrich_skipped"] = (report.get("enrich_skipped") or [])[req.cursor :]
        reply["report"] = report
        reply["term_hits"] = {
            kind: [
                {"term": t, "candidates": _term_hits(candidates, t)}
                for t in report.get(field) or []
            ]
            for kind, field in (
                ("capped", "capped_terms"),
                ("empty", "empty_terms"),
                ("failed", "efts_failed_terms"),
            )
        }
        key = None
    elif req.section == "terms":
        report = run.get("report") or {}
        capped, empty, failed = (
            set(report.get(k) or []) for k in ("capped_terms", "empty_terms", "efts_failed_terms")
        )
        term_set = run.get("term_set") or []
        rows = []
        for entry in term_set[req.cursor :]:
            row = pick(entry, TERM_KEYS)
            row["candidates"] = _term_hits(candidates, entry.get("term"))
            for flag, members in (("capped", capped), ("empty", empty), ("failed", failed)):
                if entry.get("term") in members:
                    row[flag] = True
            rows.append(row)
        reply["terms_total"] = len(term_set)
        reply["terms"] = rows
        key = "terms"
    else:
        raise ViewError(f"Unknown section {req.section!r}.")
    if key is None:  # one line per name past the enrichment limit: long only on a wide run
        return fit(reply, BUDGET, [TrimRule(("report", "enrich_skipped"), start=req.cursor)])
    return fit(reply, BUDGET, [TrimRule((key,), min_keep=1, start=req.cursor, hint="cursor")])
