"""The DISCOVER stage's run-of-record — one WRITE-ONLY JSON artifact per COMPLETED draft job.

The draft is response-only and its result lives only in the in-memory job registry: once the operator prunes
and promotes, what the run actually SURFACED (the universe, the term set as used, the honesty report) is gone —
there is no way to answer "what did the 2026-07-06 draft see, and under which dials?" after the fact. This is
the same accountability gap the back half closes with the immutable ``calls`` log, so the front half gets the
same pattern: an append-only run record, dumped by the JOB layer on every successful draft
(``draft_jobs._run_job`` → the route's ``on_success`` hook → ``write_draft_run_log``).

INVARIANT-GRADE BOUNDS (a file is not a fact):

- **Write-only ON THE SPINE PATH.** This module WRITES; nothing here auto-loads an artifact into a fact or a
  placement. A gated, read-only loader (``workbench/run_loader.py``, behind ``ALPHADECK_RUN_LOADER_ENABLED`` —
  a dev/test cost-saver) MAY read an artifact back to SEED the editable workbench, but that is a NON-SPINE read:
  it sets FE draft state only. The operator's promote stays the ONLY spine writer, and
  ``test_draft_endpoint_writes_nothing`` (zero ``fact_*``, zero ``basket_member``) stays the load-bearing proof
  — the draft endpoint, this writer, and the run-loader read endpoints all touch zero spine rows (this module
  never opens a DB connection at all).
- **Fail-open, logged.** An artifact write that fails (disk full, permissions, a pathological payload) is a
  logged exception and ``None`` — NEVER a failed draft. The record is best-effort by design; the draft the
  operator is waiting on is not.
- **Value-free provenance.** The artifact carries the draft as returned (prose, tiers, matched terms, the
  report) plus the inputs that produced it — it neither adds nor computes a number (#3).

The home mirrors the ingest caches (``ingest/edgar/client.py``): the repo's gitignored ``data/`` locally,
``/data`` in the container — the compose ``appdata:/data`` volume, so the record survives rebuilds.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from domain.settings import get_settings
from domain.thesis import Thesis
from llm.provenance import run_provenance

_log = logging.getLogger("alphadeck.workbench")

# Runtime artifacts live under the repo's gitignored data/ (== the container's volume-mounted /data);
# tests pass an explicit base_dir (unit) or monkeypatch this (the app-suite conftest redirect).
_DEFAULT_RUNS = Path(__file__).resolve().parents[2] / "data" / "draft_runs"


def _serialize_term(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        tier = raw.get("tier")
        tier_val = tier.value if hasattr(tier, "value") else str(tier or "broad")
        authored = raw.get("authored_by")
        authored_val = (
            authored.value
            if hasattr(authored, "value")
            else (str(authored) if authored is not None else None)
        )
        return {
            "term": str(raw.get("term") or ""),
            "tier": tier_val,
            "scope_segment": raw.get("scope_segment"),
            "authored_by": authored_val,
            "source": raw.get("source"),
        }
    tier = getattr(raw, "tier", "broad")
    tier_val = tier.value if hasattr(tier, "value") else str(tier or "broad")
    authored = getattr(raw, "authored_by", None)
    authored_val = (
        authored.value
        if hasattr(authored, "value")
        else (str(authored) if authored is not None else None)
    )
    return {
        "term": str(getattr(raw, "term", "") or ""),
        "tier": tier_val,
        "scope_segment": getattr(raw, "scope_segment", None),
        "authored_by": authored_val,
        "source": getattr(raw, "source", None),
    }


def _llm_dials(
    research_llm: Any,
    decompose_llm: Any,
    *,
    research_prompts: Sequence[str],
    decompose_prompts: Sequence[str],
) -> dict[str, Any]:
    """The additive ``llm`` provenance block for ``dials``: resolved provider, model and system-prompt hashes
    per seam the run uses (a seam with no prompts listed is not recorded). Empty (so no key) on a fault, which
    ``run_provenance`` already warned about."""
    seams: dict[str, tuple[Any, Sequence[str]]] = {}
    if decompose_prompts:
        seams["decompose"] = (decompose_llm, decompose_prompts)
    if research_prompts:
        seams["research"] = (research_llm, research_prompts)
    block = run_provenance(seams)
    return {"llm": block} if block is not None else {}


def write_build_discovery_run_log(
    thesis: Thesis,
    *,
    job_id: str,
    terms: Sequence[Any],
    candidates: Sequence[Any],
    report: Any,
    scope_segment: str | None = None,
    base_dir: Path | None = None,
    research_llm: Any = None,
    decompose_llm: Any = None,
    include_tail_sweep: bool = True,
) -> Path | None:
    """Dump one completed Build Studio v2 discovery run to ``<base>/<thesis_id>/<utc-timestamp>-<job_id>.json``.

    ``dials["llm"]`` records the provider, model and system-prompt hashes of the seams the run used: decompose
    (the filing-grounding prompt) always, research (the tail-sweep prompt) only when the sweep was requested.
    The clients are the ones the run used; absent, the provider and model resolve from the settings.

    FAIL-OPEN: any fault (assembly or I/O) is logged with its traceback and swallowed (``None``) —
    the run record must never fail the discovery job it records.
    """
    try:
        s = get_settings()
        now = datetime.now(timezone.utc)
        payload = {
            "format": "build_studio_v2",
            "written_at": now.isoformat(),
            "job_id": job_id,
            "thesis": {
                "id": str(thesis.id),
                "name": thesis.name,
                "narrative": thesis.narrative,
            },
            "scope_segment": scope_segment,
            "term_set": [_serialize_term(t) for t in terms],
            "dials": {
                "discovery_hit_cap": s.discovery_hit_cap,
                "discovery_broad_hit_cap": s.discovery_broad_hit_cap,
                "research_model": s.llm_research_model,
                "decompose_model": s.llm_decompose_model,
                **_llm_dials(
                    research_llm,
                    decompose_llm,
                    research_prompts=("tail_sweep",) if include_tail_sweep else (),
                    decompose_prompts=("filing_ground",),
                ),
            },
            "report": (
                report.model_dump(mode="json") if hasattr(report, "model_dump") else dict(report)
            ),
            "candidates": [
                c.model_dump(mode="json") if hasattr(c, "model_dump") else dict(c)
                for c in candidates
            ],
        }
        run_dir = (base_dir or _DEFAULT_RUNS) / str(thesis.id)
        run_dir.mkdir(parents=True, exist_ok=True)
        path = run_dir / f"{now.strftime('%Y%m%dT%H%M%SZ')}-{job_id}.json"
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path
    except Exception:  # noqa: BLE001 — fail-open by contract: log, never fail the discovery job
        _log.exception(
            "build discovery run log write failed for thesis %s job %s (fail-open — the run is unaffected)",
            thesis.id,
            job_id,
        )
        return None


def write_draft_run_log(
    thesis: Thesis,
    draft: Any,
    job_id: str,
    *,
    base_dir: Path | None = None,
    scope: str = "full",
    research_llm: Any = None,
    decompose_llm: Any = None,
) -> Path | None:
    """Dump one completed draft run to ``<base>/<thesis_id>/<utc-timestamp>-<job_id>.json``; return the path.

    The payload is the run's full accountability record: the thesis identity + narrative, the term set AS
    STORED (the thesis's full set — term/tier/authored_by/source; under a narrowed ``scope`` the used subset
    stays unambiguous from scope + tiers), the dials in effect (BOTH per-tier hit caps — SIGNAL deep, BROAD
    shallow — + the two draft models — the knobs that make one run's universe differ from another's — plus,
    for a non-default lane, the run's ``scope``; an artifact written before the per-tier split carries only
    ``discovery_hit_cap``, the single-cap era in which that one number bounded every term), and the draft
    itself (segments, every placement with its provenance, the honesty report) via
    ``model_dump(mode="json")``, so the ``draft`` key round-trips ``ChainDraftOut.model_validate``
    byte-honestly. ``dials["llm"]`` adds, per seam the run is configured to call (decompose: organizer and
    narrator; research: the tail-sweep, absent for ``seeds_only``), the resolved provider and model of the client
    the run was given and a SHA-256 per system prompt (``llm/provenance.py``). It records the configuration, not
    observed calls: a step the run skipped is still listed. An artifact written before it lacks the key.
    ``draft`` is typed ``Any`` deliberately — this workbench module never imports the ``app`` wire schema (the
    layering stays one-way); any pydantic model dumps.

    FAIL-OPEN: any fault (assembly or I/O) is logged with its traceback and swallowed (``None``) — the run
    record must never fail the draft it records.
    """
    try:
        s = get_settings()
        now = datetime.now(timezone.utc)
        payload = {
            "written_at": now.isoformat(),
            "job_id": job_id,
            "thesis": {
                "id": str(thesis.id),
                "name": thesis.name,
                "narrative": thesis.narrative,
            },
            "term_set": [e.model_dump(mode="json") for e in thesis.term_set],
            "dials": {
                "discovery_hit_cap": s.discovery_hit_cap,  # the SIGNAL (deep) cap
                "discovery_broad_hit_cap": s.discovery_broad_hit_cap,  # the BROAD (shallow) cap
                "research_model": s.llm_research_model,
                "decompose_model": s.llm_decompose_model,
                # the run's draft SCOPE, recorded ONLY for the non-default lane — a full run's dials keep
                # their historical shape byte-for-byte (absent == "full", exactly like every artifact
                # written before scope existed; the report inside ``draft`` carries scope either way).
                **({"scope": scope} if scope != "full" else {}),
                **_llm_dials(
                    research_llm,
                    decompose_llm,
                    research_prompts=("tail_sweep",) if scope != "seeds_only" else (),
                    decompose_prompts=("chain_decompose", "chain_narrate"),
                ),
            },
            "draft": draft.model_dump(mode="json"),
        }
        run_dir = (base_dir or _DEFAULT_RUNS) / str(thesis.id)
        run_dir.mkdir(parents=True, exist_ok=True)
        # %H%M%S, no colons — the filename must be legal on Windows too; job_id disambiguates same-second runs
        path = run_dir / f"{now.strftime('%Y%m%dT%H%M%SZ')}-{job_id}.json"
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path
    except Exception:  # noqa: BLE001 — fail-open by contract: log, never fail the draft
        _log.exception(
            "draft run log write failed for thesis %s job %s (fail-open — the draft is unaffected)",
            thesis.id,
            job_id,
        )
        return None
