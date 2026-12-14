"""The narrative→chain DECOMPOSE drafter — the SECOND LLM seam (Slice 5b), on the proven `backend/llm`
plumbing the flag drafter (#59) established.

Given an operator's narrative, draft a value chain: 2-6 **segments** (links in the chain, each with a label +
descriptor) and the **names** that sit in each. The organize output is STRUCTURE + ASSIGNMENT only — no
per-name prose: every placed/verify name's thesis-fit sentence is authored by the batched ``narrate_placements``
step below (the prose reroute — per-name prose in the organize call scaled its OUTPUT with the universe and
truncated the tool JSON past ``llm_decompose_max_tokens``, collapsing large drafts to 0 segments; narration is
batched and structurally immune). It is a drafting aid the operator ratifies, never a decision.

EDGAR-FIRST DISCOVERY (Slice 4): the names no longer come from the model's recall. The deterministic EDGAR
full-text enumerator finds the US-listed universe (``workbench.discovery``); the directed ``research_tail_sweep``
below adds the foreign / brand-new tail EFTS can't see. Their combined synthesis is threaded into
``decompose_narrative`` as ``research_context`` so the model only ORGANIZES a stable, deterministic name set into
value-chain segments — never enumerates it. Research is CONTEXT only — INVARIANT #3 stays structural (the tool
schema below has no number field). Fail-open throughout: with no context the decompose runs recall-only, never an
empty draft; the reconciler (``workbench.chain_draft.resolve_discovered_chain``) then guarantees per-CIK that no
deterministically-found name is dropped by the organizer's layout.

THE BOUNDS (carried from the gate-1 plan):
- **Never a number** (INVARIANT #3). The prompt + tool schema forbid any price / %% / share count / cash /
  runway / market cap / catalyst value; the response carries no value field. This half of the bound rests on
  the PROMPT — Sonnet is the adherence lever, and the gate-2 MANUAL no-number-in-the-prose check is its real
  test (a fake-client unit test cannot exercise a prompt).
- **A name is a discovery suggestion, never a decision** (INVARIANT #11). This module proposes
  ``{name, ticker?}``; exact master membership DECIDES, downstream in ``workbench.chain_draft`` — the
  model's ticker is a best-guess key, never trusted as the id.
- **Fail-open.** Every failure path (no key, live disabled, timeout, SDK error, no tool call, blank
  narrative) returns ``None`` — the draft endpoint then returns an empty draft and hand-authoring is
  untouched.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Literal

from domain.settings import get_settings
from llm.client import LLMUnavailable
from llm.issues import note_failure
from llm.prompt_loader import load_prompt
from llm.providers.base import LLMTruncated, ToolSpec, error_summary

# Scoped to the LLM seams; WARNINGs propagate to uvicorn's root handler so a narration failure is VISIBLE in
# `docker compose logs` (the #9 discipline — fail open, but never silently).
_log = logging.getLogger("alphadeck.llm")

# The structured-output contract — the model MUST call this tool; we read back its input (asked for this schema; parsed defensively, not validated). STRUCTURE
# + ASSIGNMENT ONLY: no per-name prose field (the prose reroute — per-name sentences made the organize output
# scale with the universe and truncate; ``narrate_placements`` authors ALL prose, batched) and no
# value/score/number field anywhere in the schema (INVARIANT #3).
DECOMPOSE_TOOL = ToolSpec(
    name="draft_value_chain",
    description=(
        "Return a value-chain decomposition of an investment narrative: 2-6 segments (links in the chain) and "
        "the publicly-listed US companies in each. Structure and names ONLY — no per-company sentences (a "
        "separate step authors those), and never a number."
    ),
    schema={
        "type": "object",
        "properties": {
            "segments": {
                "type": "array",
                "minItems": 2,
                "maxItems": 6,
                "items": {
                    "type": "object",
                    "properties": {
                        "label": {
                            "type": "string",
                            "description": "Short segment name, e.g. 'Enrichment & fuel'.",
                        },
                        "descriptor": {
                            "type": "string",
                            "description": "Optional one-phrase tag for the link's role in the chain (no numbers).",
                        },
                        "placements": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "name": {
                                        "type": "string",
                                        "description": "The company's common name.",
                                    },
                                    "ticker": {
                                        "type": "string",
                                        "description": (
                                            "Your best-guess US exchange ticker (we verify it against our own "
                                            "master; omit ONLY if you truly have none — never fabricate one)."
                                        ),
                                    },
                                },
                                "required": ["name"],
                            },
                        },
                    },
                    "required": ["label", "placements"],
                },
            }
        },
        "required": ["segments"],
    },
)


# The key ``decompose_narrative`` adds to a CUT-OFF organize's partial output (never a tool-schema field: the
# parser reads ``segments`` only). The draft report reads it (``DraftReportOut.organize_truncated``).
DECOMPOSE_TRUNCATED = "_truncated"


def decompose_narrative(
    client: Any, narrative: str, *, research_context: str | None = None
) -> dict[str, Any] | None:
    """Draft a value-chain decomposition from a narrative. Returns the model's tool input
    (``{"segments": [...]}``) or ``None`` on ANY failure — fail-open: no key / live disabled / timeout / SDK
    error / no tool call / blank narrative → ``None`` (the draft endpoint then returns an empty draft, and
    hand-authoring is untouched).

    When ``research_context`` is given (the Slice-1 research pass's synthesis of currently-listed companies),
    it is appended to the user message so the model decomposes using RESEARCHED current names instead of
    training recall — fixing the run-to-run instability + off-thesis drift. It is CONTEXT only: the tool schema
    carries no number field and the prompt forbids numbers, so the chain stays value-free regardless of what the
    research text contains (INVARIANT #3 is structural here, not trust). ``research_context=None`` is exactly
    today's recall-only behavior.

    ``client`` only needs a ``draft_structured(system, user, tool)`` method (the real ``LLMClient`` or a test
    fake). It sources NO number; the no-number bound rests on the schema + prompt — the gate-2 manual check is
    its real test. Parsing/validation of the shape happens downstream
    (``workbench.chain_draft.proposed_from_decomposition``), also fail-open.
    """
    if not narrative or not narrative.strip():
        return None
    # fail-loud: a missing prompt file is a deploy bug, raised HERE (outside the fail-open try below) so it
    # surfaces instead of being swallowed into an empty draft.
    system = load_prompt("chain_decompose")
    user = f"Narrative:\n{narrative.strip()}"
    if research_context and research_context.strip():
        user += (
            "\n\nCurrent research — publicly-listed companies in this space (prefer these CURRENT identities; "
            "this is CONTEXT for name selection, never facts and never numbers):\n"
            + research_context.strip()
        )
    try:
        out = client.draft_structured(system=system, user=user, tool=DECOMPOSE_TOOL)
    except LLMTruncated as exc:
        note_failure("decompose", exc)
        # KEEP the partial (the reconciler still owns completeness: a name the cut-off layout misses goes to
        # 'Discovered'), and MARK it so the draft report says the organize was cut off (#9).
        _log.warning(
            "decompose was CUT OFF at the token limit — keeping the partial layout; names it misses go to "
            "'Discovered'. Raise llm_decompose_max_tokens if this recurs."
        )
        partial = exc.partial if isinstance(exc.partial, dict) else {}
        return {**partial, DECOMPOSE_TRUNCATED: True}
    except (
        Exception
    ) as exc:  # noqa: BLE001 — no key / live disabled / timeout / SDK error -> fail-open
        note_failure("decompose", exc)
        # LOUD (#9): a swallowed failure here yields an EMPTY chain — every discovered name falls to the
        # 'Discovered' catch-all with no visible cause (a timeout on a broad organize looked exactly like "the
        # narrative has no chain"). Log it so the operator/dev can see WHY, never a silent all-Discovered.
        _log.warning(
            "decompose FAILED (%s) — the draft chain will be EMPTY (all discovered names → 'Discovered'); "
            "if this is a timeout on a broad thesis, raise llm_decompose_timeout_s / max_tokens.",
            error_summary(exc),
        )
        return None
    if not isinstance(out, dict):
        return None
    if not out.get("segments"):
        # A dict with no segments (e.g. a max_tokens-truncated tool call → {}) is the OTHER silent all-Discovered
        # path — the client already WARNs on max_tokens, but log here too so the empty-chain outcome is explicit.
        _log.warning(
            "decompose returned NO segments — the draft chain will be EMPTY (all discovered names → 'Discovered')."
        )
    return out


# BATCH the narration: the discovered universe can be 100+ names, but ONE tool call must fit the model's output
# ceiling (the decompose client's ``max_tokens`` — ``llm_decompose_max_tokens``, 8000). Narrating ALL names at
# once TRUNCATES the tool JSON mid-array (``stop_reason=max_tokens``) so NOTHING parses -> every prose silently
# empty (the #9 silent-degradation the live gate-2 caught; the fake-client tests passed because they used 1
# name). A small batch (~15 names x a <=25-word sentence ~= 750 tokens) sits far under the ceiling, so each call
# completes — the structural immunity the prose reroute leans on (the organize call, by contrast, is ONE call,
# which is why its schema carries no per-name prose).
_NARRATE_BATCH = 15
# Cap on concurrent narration calls — a broad universe is many batches (380 names -> 26); run them in parallel
# (bounded) so narration is ~one wave, not ~26x a single call. Bounded so a huge draft can't burst the rate limit.
_NARRATE_MAX_WORKERS = 6


# The narration tool — one reasoning sentence per company, NO number (same #3 bound as the decompose prose).
NARRATE_TOOL = ToolSpec(
    name="narrate_placements",
    description=(
        "For each given US-listed company, return one short reasoning sentence (<=25 words, NO numbers) on why "
        "it fits the investment narrative and its value-chain segment. Reasoning only — never a number."
    ),
    schema={
        "type": "object",
        "properties": {
            "placements": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "ref": {
                            "type": "integer",
                            "description": "The company's NUMBER in the list (1, 2, 3, …) — the join key.",
                        },
                        "prose": {
                            "type": "string",
                            "description": (
                                "At most 25 words: why this company fits the narrative / its segment. NO "
                                "numbers, prices, %, share counts, cash, or valuations."
                            ),
                        },
                        "off_thesis": {
                            "type": "boolean",
                            "description": (
                                "TRUE only if this company has NO discernible connection to the thesis — an "
                                "incidental / boilerplate term-collision, not a real fit. When true, the prose "
                                "MUST state why it's off-thesis. Default false (a genuine fit)."
                            ),
                        },
                    },
                    "required": ["ref", "prose"],
                },
            }
        },
        "required": ["placements"],
    },
)


def narrate_placements(
    client: Any, narrative: str, items: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Draft a per-name thesis-fit sentence for each placement in ``items`` (``{name, ticker?, segment?}``),
    returning ``{name: {"prose": str, "off_thesis": bool}}``. This step is the SOLE prose author (the prose
    reroute): the organizer emits structure + assignment only (its schema has no prose field), and the
    deterministic EDGAR reconciler appends dropped CIKs the same way — so EVERY placed/verify name arrives with
    ``prose=""`` and gets its reasoning here (the reconciler stays deterministic + completeness-owning; this only
    adds DISPLAY prose + the narrator's on/off-thesis OPINION).

    ``off_thesis`` surfaces the model's already-made "this doesn't fit" judgment as a bit (the prose is the why) —
    a display recommendation, never a decision (#10): a flagged name STAYS placed (membership is deterministic,
    #11) with a ``remove`` the operator clicks. Fail-open: an absent ``off_thesis`` defaults ``False`` — never flag
    on missing data. COVERAGE = every empty-prose PLACED/VERIFY name — organizer-placed and reconciler-appended
    alike are narrated here, so ANY of them can be flagged (the old organizer-placements-exempt scope ended with
    the prose reroute; the boilerplate-collision flood is still mostly the reconciler-appended population).

    BATCHED (``_NARRATE_BATCH``) so a large universe can't truncate the tool output to nothing (the live failure
    mode). FAIL-OPEN PER BATCH + #9-safe: a batch that errors / returns no tool call is LOGGED (with the reason)
    and skipped — its names keep ``prose=""`` (never a 5xx, never a dropped name, only missing prose), while the
    other batches still fill; "prose empty because narration BROKE" is then distinguishable in the logs from
    "nothing needed it". Sources NO number (#3 — schema + prompt forbid figures). ``client`` needs a
    ``draft_structured(system, user, tool)`` method (the decompose client; the real ``LLMClient`` or a fake).
    """
    if not narrative or not narrative.strip() or not items:
        return {}
    system = load_prompt(
        "chain_narrate"
    )  # fail-loud on a missing prompt, outside the fail-open try
    clean = [it for it in items if (it.get("name") or "").strip()]
    if not clean:
        return {}

    batches = [clean[s : s + _NARRATE_BATCH] for s in range(0, len(clean), _NARRATE_BATCH)]
    result: dict[str, dict[str, Any]] = {}
    if len(batches) == 1:
        result.update(_narrate_one_batch(client, system, narrative, batches[0], 0, len(clean)))
    else:
        # A broad universe is MANY batches (e.g. 380 names -> 26); run them concurrently (bounded) so narration
        # isn't ~26x a single call. Each batch is an independent Sonnet call; the merge is sequential after.
        workers = min(_NARRATE_MAX_WORKERS, len(batches))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for partial in ex.map(
                lambda sb: _narrate_one_batch(
                    client, system, narrative, sb[1], sb[0] * _NARRATE_BATCH, len(clean)
                ),
                list(enumerate(batches)),
            ):
                result.update(partial)

    if len(result) < len(clean):  # VISIBLE partial/total miss — never a silent empty (#9)
        _log.warning(
            "narrate: filled prose for %d of %d names (the rest keep empty prose — see batch warnings)",
            len(result),
            len(clean),
        )
    return result


def _narrate_one_batch(
    client: Any,
    system: str,
    narrative: str,
    batch: list[dict[str, Any]],
    start: int,
    total: int,
) -> dict[str, dict[str, Any]]:
    """Narrate ONE batch -> ``{name: {"prose": str, "off_thesis": bool}}`` (a partial of the whole). FAIL-OPEN +
    #9-LOUD: a batch that errors / returns no tool call is LOGGED and yields ``{}`` (its names keep empty prose +
    default off_thesis False), never raising."""
    # NUMBER each line and join the model's reply by that ref — NOT by a re-typed name. (Live gate-2 showed the
    # model copies "Name (TICKER)" into a name field, so name-keying lost the join; a ref can't drift.)
    lines = [
        f"{i}. {it['name'].strip()}"
        + (f" ({it['ticker']})" if it.get("ticker") else "")
        + (f" — segment: {it['segment']}" if it.get("segment") else "")
        for i, it in enumerate(batch, start=1)
    ]
    user = (
        f"Narrative:\n{narrative.strip()}\n\n"
        "Companies to narrate (return each company's number `ref` + one sentence, NO numbers in the prose):\n"
        + "\n".join(lines)
    )
    try:
        out = client.draft_structured(system=system, user=user, tool=NARRATE_TOOL)
    except LLMTruncated as exc:
        note_failure("decompose", exc)
        # a cut-off batch is a FAILED batch, as before (its names keep empty prose; the M-of-N fill shows it)
        _log.warning(
            "narrate: batch %d-%d of %d was CUT OFF at the token limit — those names keep empty prose",
            start,
            start + len(batch),
            total,
        )
        return {}
    except (
        Exception
    ) as exc:  # noqa: BLE001 — no key / timeout / SDK error -> fail open, but LOUD (#9)
        note_failure("decompose", exc)
        _log.warning(
            "narrate: batch %d-%d of %d FAILED (%s) — those names keep empty prose",
            start,
            start + len(batch),
            total,
            error_summary(exc),
        )
        return {}
    if not isinstance(out, dict):
        _log.warning(
            "narrate: batch %d-%d of %d returned NO tool call — those names keep empty prose",
            start,
            start + len(batch),
            total,
        )
        return {}
    res: dict[str, dict[str, Any]] = {}
    for p in out.get("placements", []) or []:
        ref = p.get("ref") if isinstance(p, dict) else None
        prose = p.get("prose") if isinstance(p, dict) else None
        # off_thesis defaults False (non-bool / absent → False): never flag on missing / malformed data.
        off_thesis = bool(p.get("off_thesis")) if isinstance(p, dict) else False
        if isinstance(ref, int) and 1 <= ref <= len(batch) and isinstance(prose, str):
            # ref -> the batch item's exact name (stable key); carries prose + the on/off-thesis opinion
            res[batch[ref - 1]["name"]] = {"prose": prose, "off_thesis": off_thesis}
    return res


def _research_max_searches() -> int:
    """The tail-sweep's web-search budget per draft (``llm_research_max_searches``), passed through as given. The
    provider builds its own search tool from it (on Anthropic, the server-side web_search tool's ``max_uses``).
    """
    return get_settings().llm_research_max_searches


TailSweepStatus = Literal["ran", "truncated", "failed", "busy", "skipped"]


@dataclass(frozen=True)
class TailSweep:
    """The tail-sweep's result WITH its outcome named — so the caller (and the draft report) can tell "ran and
    found nothing" from "failed" from "deliberately off". A bare ``None`` conflated all three (#9 rule 2: the
    foreign/ADR tail losing its sweep SILENTLY was indistinguishable from the tail not existing).

    - ``ran`` — the research call completed; ``synthesis`` is its text, or ``None`` when it found nothing (an
      honest empty, not a failure).
    - ``truncated`` — the reply was CUT OFF at the token limit: ``synthesis`` is the text that arrived (still
      parsed and used), but names may be missing; rendered loud, and never cached.
    - ``failed`` — a transient fault (timeout / SDK / transport) lost the sweep; still fail-open, but ON THE
      RECORD (the draft report renders it loud).
    - ``busy`` — another discovery for the same card was sweeping at that moment (``ResearchInFlight``), so this
      run has no sweep; not the user's configuration, so rendered loud with "run again".
    - ``skipped`` — the operator's own configuration (no key / live disabled / a blank narrative): deliberate,
      shown quietly, never alarmed.
    """

    synthesis: str | None
    status: TailSweepStatus


def research_tail_sweep(client: Any, narrative: str, found_names: list[str]) -> TailSweep:
    """The DIRECTED tail-sweep (discovery Slice 3) — the LLM's SECOND bounded job in the EDGAR-first
    architecture. Given the names the EDGAR full-text enumerator already found, web-search the corners EFTS
    STRUCTURALLY can't see — foreign-with-US-listing (ADR/dual) / brand-new IPOs / DBA-or-very-recent-rebrand /
    no-US-filing — for on-thesis, US-tradeable names NOT in the found list. Returns a ``TailSweep``: the
    plain-text synthesis (the NEW names + tickers + roles) plus the run's status — every failure path stays
    FAIL-OPEN (the draft proceeds on the EDGAR context alone) but is now NAMED, never a silent ``None``.

    Framed as a directed sweep, NOT a bare "ignore these" (a bare exclusion makes the model re-list the core and
    stop early). The found list is threaded into the user message. ``client`` only needs a
    ``research(system, user, max_searches)`` method. It sources NO number (#3); discovery only PROPOSES (#11 — the
    resolver + the secondary name/ticker bridges decide membership, never auto-place).
    """
    if not narrative or not narrative.strip():
        return TailSweep(None, "skipped")
    system = load_prompt("tail_sweep")  # fail-loud on a missing prompt, outside the fail-open try
    found = ", ".join(n for n in found_names if n and n.strip()) or "(none yet)"
    user = (
        f"Narrative:\n{narrative.strip()}\n\n"
        f"Already-found names (do NOT re-list these — find what's MISSING):\n{found}"
    )
    try:
        return TailSweep(
            client.research(system=system, user=user, max_searches=_research_max_searches()), "ran"
        )
    except LLMUnavailable:  # no key / live disabled — the deliberate off switch, not a fault
        return TailSweep(None, "skipped")
    except (
        LLMTruncated
    ) as exc:  # cut off: keep what arrived (the parser reads it), but on the record (#9)
        note_failure("research", exc)
        _log.warning(
            "tail-sweep was CUT OFF at the token limit (keeping the partial text; names may be missing)"
        )
        text = exc.partial if isinstance(exc.partial, str) and exc.partial.strip() else None
        return TailSweep(text, "truncated")
    except (
        Exception
    ) as exc:  # noqa: BLE001 — timeout / SDK / transport -> fail-open, but ON THE RECORD
        note_failure("research", exc)
        _log.warning("tail-sweep failed (fail-open; the draft proceeds on EDGAR context alone)")
        return TailSweep(None, "failed")
