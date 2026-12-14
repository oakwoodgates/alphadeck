"""Qualify one model on one LLM seam with live calls, before that seam's model dial moves.

``python -m llm.qualify --seam <name> --model <provider:model or bare id> --input <file.json> [--repeat N]``

Fake-client tests prove the wiring only. This sends the seam's REAL system prompt and REAL tool, built by the
feature module's own function (``generate_keywords``, ``explain_flag`` and the rest), through a client on that
seam's dials with only the model overridden. The client is wrapped so each model call is timed and its raw
arguments kept; what the feature then does with them is not judged here. Per call it prints the provider, model,
latency, whether a tool call came back, whether its arguments validate against the tool's JSON Schema, and
whether the truncation warning fired.

The ``research`` seam returns free text, not a tool call: it runs the tail-sweep
(``chain_decomposition.research_tail_sweep``, the seam's discovery caller) with the input's narrative and names,
and per run prints the provider, model, latency, whether text came back and its length.

It opens no database connection and writes nothing. Each run is a live, paid call (more than one for a feature
that batches; a research run also pays for its web searches). With no key for the provider it exits 2 before any
call.

Exit codes: 0 every call of every run returned valid arguments with no truncation (research: every run returned
non-empty text); 1 otherwise; 2 a usage or configuration error (bad arguments, an input the feature does not send
to the model, no key).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from domain.settings import get_settings
from llm.client import LLMClient
from llm.providers.base import LLMConfigError, LLMTruncated, ToolSpec
from llm.providers.openai_common import API_KEY_ENV as _OPENAI_KEY_ENV
from llm.seams import SEAMS

QUALIFIABLE = ("flag", "decompose", "keyword", "tier_rec", "purity", "research")

# The key variable each provider reads, for the no-key message.
_KEY_ENV = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": _OPENAI_KEY_ENV,
    "openai-responses": _OPENAI_KEY_ENV,
}

_INPUT_HELP = """\
The --input file is one JSON object: the feature's own inputs for that seam, supplied by the person running it
(a real case, never an invented one). Shapes:

  keyword    {"narrative": "..."}
  tier_rec   {"narrative": "...", "terms": ["...", "..."]}
  flag       {"candidate": <an ExtractedFact (domain/extraction.py) with tier "flag" and located_passages>}
  purity     {"narrative": "...", "candidate": <an ExtractedFact with fact_type "revenue_mix" and located_passages>}
  decompose  one of, by "call":
             {"call": "organize", "narrative": "...", "research_context": "..." (optional)}
             {"call": "narrate", "narrative": "...", "items": [{"name": "...", "ticker": "...", "segment": "..."}]}
             {"call": "blueprint", "narrative": "...", "anchor_tickers": [], "anchor_etfs": [], "seed_terms": []}
                (the draft step only: no web research runs)
             {"call": "filing_ground", "narrative": "...", "items": [<GroundingInput (llm/blueprint.py)>],
              "available_segments": []}
  research   {"narrative": "...", "names": ["...", "..."] (optional: the names already found)}
             runs the tail-sweep web-search pass; it returns free text, so there is no schema check:
             a run passes when non-empty text came back

Every run is a live, paid model call; narrate and filing_ground send one call per batch, and a research run
also pays for each web search it makes.
Exit 0: every call returned valid arguments, none truncated (research: every run returned text). 1: otherwise.
2: usage or configuration error.
"""


class UsageError(Exception):
    """A bad argument, input file or configuration: exit 2."""


# --- the feature call each seam makes --------------------------------------------------------------------------


def _req_str(data: dict[str, Any], key: str) -> str:
    v = data.get(key)
    if not isinstance(v, str) or not v.strip():
        raise UsageError(f"input needs a non-empty string {key!r}")
    return v


def _req_list(data: dict[str, Any], key: str, *, required: bool = True) -> list[Any]:
    v = data.get(key, None if required else [])
    if not isinstance(v, list) or (required and not v):
        raise UsageError(f"input needs a non-empty list {key!r}")
    return v


def _candidate(data: dict[str, Any]) -> Any:
    from domain.extraction import ExtractedFact

    raw = data.get("candidate")
    if not isinstance(raw, dict):
        raise UsageError("input needs a 'candidate' object (an ExtractedFact)")
    try:
        return ExtractedFact.model_validate(raw)
    except ValueError as exc:
        raise UsageError(f"'candidate' is not a valid ExtractedFact: {exc}") from exc


def build_call(seam: str, data: dict[str, Any]) -> Callable[[Any], Any]:
    """The feature function for ``seam``, bound to the input, as ``call(client)``. Raises ``UsageError`` on an
    input the feature cannot take. Each branch calls the feature module's own entry point, so the system prompt,
    user message and tool are the ones the app sends."""
    if seam == "keyword":
        from llm.keyword_gen import generate_keywords

        narrative = _req_str(data, "narrative")
        return lambda c: generate_keywords(c, narrative)
    if seam == "tier_rec":
        from llm.tier_recommendation import recommend_tiers

        narrative = _req_str(data, "narrative")
        terms = [str(t) for t in _req_list(data, "terms")]
        return lambda c: recommend_tiers(c, narrative, terms)
    if seam == "flag":
        from llm.flag_explanation import explain_flag

        cand = _candidate(data)
        return lambda c: explain_flag(c, cand)
    if seam == "purity":
        from llm.purity_estimate import propose_purity

        narrative = _req_str(data, "narrative")
        cand = _candidate(data)
        return lambda c: propose_purity(c, narrative, cand)
    if seam == "decompose":
        return _decompose_call(data)
    if seam == "research":
        from llm.chain_decomposition import research_tail_sweep

        narrative = _req_str(data, "narrative")
        names = [str(n) for n in _req_list(data, "names", required=False)]
        return lambda c: research_tail_sweep(c, narrative, names)
    raise UsageError(
        f"seam {seam!r} cannot be qualified here; choose one of {', '.join(QUALIFIABLE)}"
    )


def _decompose_call(data: dict[str, Any]) -> Callable[[Any], Any]:
    which = data.get("call")
    narrative = _req_str(data, "narrative")
    if which == "organize":
        from llm.chain_decomposition import decompose_narrative

        ctx = data.get("research_context")
        if ctx is not None and not isinstance(ctx, str):
            raise UsageError("'research_context' must be a string")
        return lambda c: decompose_narrative(c, narrative, research_context=ctx)
    if which == "narrate":
        from llm.chain_decomposition import narrate_placements

        items = _req_list(data, "items")
        if not all(isinstance(i, dict) and isinstance(i.get("name"), str) for i in items):
            raise UsageError("each 'items' entry needs a string 'name'")
        return lambda c: narrate_placements(c, narrative, items)
    if which == "blueprint":
        from llm.blueprint import draft_blueprint

        lists = {
            k: [str(x) for x in _req_list(data, k, required=False)]
            for k in ("anchor_tickers", "anchor_etfs", "seed_terms")
        }
        # research_llm=None: the web-search step is skipped (the research seam is checked with --seam research).
        return lambda c: draft_blueprint(None, c, narrative, web_search=False, **lists)
    if which == "filing_ground":
        from llm.blueprint import GroundingInput, ground_candidates

        try:
            items = [GroundingInput.model_validate(i) for i in _req_list(data, "items")]
        except ValueError as exc:
            raise UsageError(f"'items' are not valid GroundingInput rows: {exc}") from exc
        segs = [str(s) for s in _req_list(data, "available_segments", required=False)]
        return lambda c: ground_candidates(c, narrative, items, available_segments=segs)
    raise UsageError("decompose input needs 'call': organize, narrate, blueprint or filing_ground")


# --- schema check ----------------------------------------------------------------------------------------------


def _validator_name() -> str:
    try:
        import jsonschema  # noqa: F401
    except ImportError:
        return "required keys and top-level types (jsonschema is not installed)"
    return "jsonschema"


_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
}


def schema_errors(schema: dict[str, Any], args: Any) -> list[str]:
    """The ways ``args`` breaks ``schema``: full JSON Schema when ``jsonschema`` is installed, else only the
    required keys and the top-level property types."""
    try:
        import jsonschema
    except ImportError:
        return _minimal_errors(schema, args)
    validator = jsonschema.validators.validator_for(schema)(schema)
    return [
        f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}"
        for e in validator.iter_errors(args)
    ]


def _minimal_errors(schema: dict[str, Any], args: Any) -> list[str]:
    if not isinstance(args, dict):
        return ["<root>: not an object"]
    errors = [
        f"<root>: missing required {k!r}" for k in schema.get("required", []) if k not in args
    ]
    for key, prop in (schema.get("properties") or {}).items():
        want = _JSON_TYPES.get(prop.get("type", ""))
        if key in args and want:
            v = args[key]
            bad = not isinstance(v, want) or (isinstance(v, bool) and bool not in want)
            if bad:
                errors.append(f"{key}: not of type {prop['type']!r}")
    return errors


# --- the recording wrapper -------------------------------------------------------------------------------------


@dataclass
class ResearchRecord:
    latency_s: float
    text: str | None = None
    error: str | None = None
    truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.error is None and bool(self.text and self.text.strip())


@dataclass
class CallRecord:
    tool: str
    latency_s: float
    args: Any = None
    error: str | None = None
    truncated: bool = False
    schema_errors: list[str] = field(default_factory=list)

    @property
    def tool_call(self) -> bool:
        return isinstance(self.args, dict)

    @property
    def ok(self) -> bool:
        return (
            self.tool_call and not self.schema_errors and not self.truncated and self.error is None
        )


class _LogCapture(logging.Handler):
    """Keeps each ``alphadeck.llm`` record on the thread that emitted it, so a call made on a worker thread (the
    batched features) is matched with its own truncation warning; every record is also kept for printing.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.local = threading.local()
        self._buf_lock = threading.Lock()
        self.all: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        with self._buf_lock:
            self.all.append(msg)
        if not hasattr(self.local, "seen"):
            self.local.seen = []
        self.local.seen.append(msg)

    def mark(self) -> int:
        if not hasattr(self.local, "seen"):
            self.local.seen = []
        return len(self.local.seen)

    def since(self, mark: int) -> list[str]:
        return list(self.local.seen[mark:])


class RecordingClient:
    """Stands in for the seam client inside the feature call: forwards each ``draft_structured`` to the real
    client and keeps its timing, raw arguments, schema check and truncation warning, and each ``research`` with
    its timing and text. Exceptions are recorded and re-raised, so the feature's own fail-open path still runs.
    """

    def __init__(self, inner: LLMClient, capture: _LogCapture) -> None:
        self._inner = inner
        self._capture = capture
        self._lock = threading.Lock()
        self.calls: list[CallRecord] = []
        self.research_calls: list[ResearchRecord] = []

    def draft_structured(self, *, system: str, user: str, tool: ToolSpec) -> dict[str, Any] | None:
        mark = self._capture.mark()
        t0 = time.perf_counter()
        rec = CallRecord(tool=tool.name, latency_s=0.0)
        try:
            out = self._inner.draft_structured(system=system, user=user, tool=tool)
            rec.args = out
            return out
        except (
            LLMTruncated
        ) as exc:  # keep the partial so its schema check still prints, then re-raise
            rec.args = exc.partial
            rec.truncated = True
            rec.error = f"{type(exc).__name__}: {exc}"
            raise
        except Exception as exc:
            rec.error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            rec.latency_s = time.perf_counter() - t0
            rec.truncated = rec.truncated or any(
                "hit max_tokens" in m for m in self._capture.since(mark)
            )
            if rec.tool_call:
                rec.schema_errors = schema_errors(tool.schema, rec.args)
            with self._lock:
                self.calls.append(rec)

    def research(self, *, system: str, user: str, max_searches: int) -> str | None:
        t0 = time.perf_counter()
        rec = ResearchRecord(latency_s=0.0)
        try:
            out = self._inner.research(system=system, user=user, max_searches=max_searches)
            rec.text = out
            return out
        except LLMTruncated as exc:  # keep the partial text, marked, then re-raise
            rec.text = exc.partial if isinstance(exc.partial, str) else None
            rec.truncated = True
            rec.error = f"{type(exc).__name__}: {exc}"
            raise
        except Exception as exc:
            rec.error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            rec.latency_s = time.perf_counter() - t0
            with self._lock:
                self.research_calls.append(rec)


# --- the CLI ---------------------------------------------------------------------------------------------------


def build_client(seam: str, model: str) -> LLMClient:
    """The client for ``seam`` on its own dials, with only the model overridden."""
    spec = SEAMS[seam]
    s = get_settings()
    return LLMClient(
        allow_live=True,
        model=model,
        max_tokens=getattr(s, spec.max_tokens),
        timeout_s=getattr(s, spec.timeout_s),
        max_retries=spec.max_retries,
    )


def _yn(flag: bool) -> str:
    return "yes" if flag else "no"


def run(seam: str, model: str, data: dict[str, Any], repeat: int, out: Any = None) -> int:
    """Qualify ``model`` on ``seam`` with ``repeat`` runs of the feature call; return the exit code."""
    out = out if out is not None else sys.stdout
    if seam not in QUALIFIABLE:
        raise UsageError(f"unknown seam {seam!r}; choose one of {', '.join(QUALIFIABLE)}")
    call = build_call(seam, data)
    try:
        client = build_client(seam, model)
    except LLMConfigError as exc:
        raise UsageError(str(exc)) from exc
    if not client.api_key:
        env = _KEY_ENV.get(client.provider, f"ANTHROPIC_API_KEY or {_OPENAI_KEY_ENV}")
        raise UsageError(f"no API key for provider {client.provider!r} ({env}); nothing was sent")

    print(
        f"seam={seam} provider={client.provider} model={client.model} max_tokens={client.max_tokens} "
        f"timeout_s={client.timeout_s} validator={_validator_name()}",
        file=out,
    )
    capture = _LogCapture()
    logger = logging.getLogger("alphadeck.llm")
    logger.addHandler(capture)
    try:
        run_all = _run_research if seam == "research" else _run_structured
        all_ok = run_all(client, call, capture, repeat, out)
    finally:
        logger.removeHandler(capture)
    print("RESULT: PASS" if all_ok else "RESULT: FAIL", file=out)
    return 0 if all_ok else 1


def _run_structured(
    client: LLMClient, call: Callable[[Any], Any], capture: _LogCapture, repeat: int, out: Any
) -> bool:
    """A structured seam's runs: every forced tool call of each, checked against the tool's schema."""
    all_ok = True
    for n in range(1, repeat + 1):
        rec_client = RecordingClient(client, capture)
        seen = len(capture.all)
        call(rec_client)
        if not rec_client.calls:
            raise UsageError(
                "the feature sent nothing to the model for this input (see the input shapes in --help)"
            )
        for i, c in enumerate(rec_client.calls, start=1):
            valid = (
                "yes"
                if c.tool_call and not c.schema_errors
                else ("n/a" if not c.tool_call else "no")
            )
            line = (
                f"run {n} call {i}: provider={client.provider} model={client.model} tool={c.tool} "
                f"latency={c.latency_s:.2f}s tool_call={_yn(c.tool_call)} valid={valid} "
                f"truncated={_yn(c.truncated)} -> {'OK' if c.ok else 'FAIL'}"
            )
            print(line, file=out)
            if c.error:
                print(f"  error: {c.error}", file=out)
            for e in c.schema_errors[:10]:
                print(f"  schema: {e}", file=out)
            all_ok = all_ok and c.ok
        for msg in capture.all[seen:]:
            print(f"  log: {msg}", file=out)
    return all_ok


def _run_research(
    client: LLMClient, call: Callable[[Any], Any], capture: _LogCapture, repeat: int, out: Any
) -> bool:
    """The research seam's runs: one tail-sweep each, reported by whether text came back."""
    all_ok = True
    for n in range(1, repeat + 1):
        rec_client = RecordingClient(client, capture)
        seen = len(capture.all)
        sweep = call(rec_client)
        if not rec_client.research_calls:
            raise UsageError(
                "the feature sent nothing to the model for this input (see the input shapes in --help)"
            )
        for c in rec_client.research_calls:
            length = len(c.text.strip()) if c.text else 0
            print(
                f"run {n}: provider={client.provider} model={client.model} latency={c.latency_s:.2f}s "
                f"text={_yn(length > 0)} length={length} sweep={sweep.status} -> {'OK' if c.ok else 'FAIL'}",
                file=out,
            )
            if c.error:
                print(f"  error: {c.error}", file=out)
            all_ok = all_ok and c.ok
        for msg in capture.all[seen:]:
            print(f"  log: {msg}", file=out)
    return all_ok


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m llm.qualify",
        description=(
            "Live-check one model on one LLM seam: send the seam's real prompt and tool (research: the real "
            "tail-sweep) and check what comes back. Opens no database connection and writes nothing; every run "
            "spends API money."
        ),
        epilog=_INPUT_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--seam", required=True, help=f"one of: {', '.join(QUALIFIABLE)}")
    p.add_argument(
        "--model",
        required=True,
        help="provider:model (e.g. openai:<id>) or a bare id, which runs on anthropic",
    )
    p.add_argument("--input", required=True, type=Path, help="the JSON input file (shapes below)")
    p.add_argument("--repeat", type=int, default=1, help="runs to make (default 1)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)  # a usage error exits 2 here
    # a trial of a model is no platform issue, and this CLI opens no database connection (llm/issues.py)
    from llm.issues import suppressed

    with suppressed():
        return _main(args)


def _main(args: argparse.Namespace) -> int:
    try:
        if args.repeat < 1:
            raise UsageError("--repeat must be at least 1")
        try:
            data = json.loads(args.input.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise UsageError(f"cannot read the input file: {exc}") from exc
        if not isinstance(data, dict):
            raise UsageError("the input file must hold one JSON object")
        return run(args.seam, args.model, data, args.repeat)
    except UsageError as exc:
        print(f"qualify: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
