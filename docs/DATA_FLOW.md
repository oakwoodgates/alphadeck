# Data flow: where data lives and how a fact becomes a call

This doc traces a fact from its source to a recorded call: what is a file, what is a database row, and what
is recomputed on each read. Read it before you delete anything under `data/`, add a fact table, or change
which reads recompute and which read stored output. How the nightly pass moves data: [FEED_LOOP](FEED_LOOP.md);
how a call is made: [CALL_LOGIC](CALL_LOGIC.md).

## The path

1. **Source.** SEC EDGAR (filings, the company file, full-text search), Yahoo (end-of-day prices), Massive.com
   (splits, fund share counts), OpenFIGI (identity), USASpending and the Nasdaq Trader lists. Vendors and their
   rules: [DATA_SOURCES](DATA_SOURCES.md).
2. **Cache.** A live pull goes through a raw-response cache under `data/` (`edgar_cache/`, `price_cache/`,
   `figi_cache/` and others). It is a polite, reproducible mirror, never the source of truth, and how long each
   key stays fresh is DATA_SOURCES "Cache freshness".
3. **Fact table.** Ingest writes `fact_*` rows: append-only and bitemporal (a `no_update` trigger), stamped
   with the database clock and dated by when the fact became public (invariant 1). The per-company legs:
   [INGEST](INGEST.md).
4. **Read.** A read for a past as-of judges facts on the public clock (`db/public_clock.py`, `serve_view`): only
   what was public by the end of that night.
5. **Call.** The detectors re-derive the dated signals from those facts and the pure assembler builds the
   `CallCard` (invariant 13). No model touches a number or a signal (invariant 3).
6. **Record.** The nightly pass appends the call of record to `calls` when the card changed
   (`record_if_changed`).
7. **Replay.** Editions and backtests re-run calls on the public clock over a frozen mirror and store their
   output in their own tables ([REPLAY](REPLAY.md), [SCOREBOARD](SCOREBOARD.md)).

## Tenancy

One `tenant_id` column, two scopes, mapped once in `domain/scopes.py` ([TENANT_SCOPES](TENANT_SCOPES.md),
invariant 12):

- **DATA**, one shared tenant: the company master and its ticker, split and CIK history, every ingested fact,
  the platform's share counts, cash and catalysts, the onboarding queue, the feed repairs and decisions, and the
  repair journal. The feed writes it; every workspace reads it.
- **WORKSPACE**, one per user: the thesis and its basket, the calls of record, the editions store, annotations,
  and the workspace's own judgments such as purity. Read and written in that workspace only.

## Read modes

| Read | Route | What it does |
|---|---|---|
| Recompute | `GET /theses/{id}/call?asof=` | Re-derives signals and assembles the card. Writes no call or fact row |
| Record | `GET /theses?with_call=true&asof=` | Returns the call of record in effect at that date (greatest `(asof, seq)` on or before it); `null` means no record. Never reassembles |
| Edition | The Scoreboard | Reads stored re-runs; the newest published edition by default ([EDITIONS](EDITIONS.md)) |
| History | Any past as-of | The public clock, as above |

There is no separate signal-firing store: signals are recomputed on every read, and a recorded card keeps what
the system said with its provenance. Signing in may update session bookkeeping; the no-write rule is about the
call computation. Both routes need any signed-in user and read that user's workspace (`require_user` on the
theses router, `app/main.py`; `tests/app/test_auth_gate.py`).

## Write rules

| Data | Writer | Rule |
|---|---|---|
| `fact_*` | The ingest legs, the seed, steward decisions | Append-only and bitemporal; a correction is a new version, never an overwrite |
| `security_master` | Resolve, the company-list refresh, steward repairs | Mutable identity. A rename updates the row in place and appends to `security_ticker_history` (migration 0066), so every fact stays attached |
| Thesis, basket, term set, evidence | Build Studio's writes, the SPAC and fund radar attach, the seed | Operational; a basket write places only exact master members (invariant 11) |
| `calls` | The nightly pass (`record_if_changed`), `pipeline.backfill` (rows marked `reconstructed`), `pipeline.run` (unconditional) | Immutable; never written by a GET |

The model's uses (`backend/llm/`; the seams are listed under "The model API" below) draft prose, structure or
a recommendation for a person to accept. None writes a fact or a call, and none feeds a detector (invariant 3).

## The model API

Every model call goes through `LLMClient` (`backend/llm/client.py`), the facade the routes and tests use. It
resolves a seam's dials and the offline gate (`allow_live`), then hands the call to a provider. Read this before
you add a seam or a model provider.

| Piece | Module |
|---|---|
| The contract: `LLMProvider`, `ToolSpec`, `LLMUnavailable`, `LLMConfigError` | `backend/llm/providers/base.py` |
| The registry (`PROVIDERS`: `anthropic`, `openai`, `openai-responses`) and the `provider:model` split | `backend/llm/providers/__init__.py` |
| The Anthropic wire format | `backend/llm/providers/anthropic.py` |
| The OpenAI-compatible wire format (Chat Completions) | `backend/llm/providers/openai_compat.py` |
| The OpenAI Responses API wire format | `backend/llm/providers/openai_responses.py` (shared key, URL and POST: `openai_common.py`) |
| The seam table (`SEAMS`, `client_for`) | `backend/llm/seams.py` |
| The steward's route per seam (`seam_client`), its store and its routes | `backend/app/llm_routing.py`, `backend/repositories/llm_route_repo.py`, `backend/app/routers/admin_llm.py` |
| The request pins | `backend/tests/llm/test_provider_payloads.py`, `test_openai_provider.py`, `test_openai_responses_provider.py`, their goldens in `backend/tests/fixtures/llm/` |
| The live check of one seam on one model | `backend/llm/qualify.py` (`python -m llm.qualify`) |

- **Two calls.** `draft_structured` forces one tool call and returns its arguments; `research` lets the model run
  up to `max_searches` web searches and returns text, used only as drafting context. A tool is a `ToolSpec`
  (name, description, plain JSON Schema) and each provider translates it, and the search budget, into its own
  wire format, so a feature module never holds a vendor's tool shape.
- **The Anthropic provider** reads `ANTHROPIC_API_KEY` when the client is built, never from cached Settings: a
  missing key is the off switch and every seam fails open. It imports the SDK lazily so the suite needs neither
  SDK nor key, and streams every request (a long generation sent without streaming is dropped server-side). A reply
  that stops at `max_tokens`, or is paused (`pause_turn`; no continuation loop is built), logs a warning on
  `alphadeck.llm` and raises `LLMTruncated` carrying the partial, from `draft_structured` and `research` alike, so
  no caller reads a cut-off answer as whole; each caller catches it and keeps the partial marked or treats it as a
  failure. Its web-search tool version is coupled to code (see `research_web_search_tool`).
- **The OpenAI-compatible provider** (`openai`) posts to `{ALPHADECK_OPENAI_BASE_URL}/chat/completions` with
  httpx, forcing one function call (strict mode off: our schemas are not written for it). It reads
  `ALPHADECK_LLM_OPENAI_API_KEY` late, like the Anthropic key, logs the same truncation warning and raises the same
  `LLMTruncated` when the answer stops at the ceiling (`finish_reason` `length`; on the Responses provider, status
  `incomplete` for `max_output_tokens`), and sends the ceiling as `ALPHADECK_OPENAI_MAX_TOKENS_FIELD` (`max_completion_tokens` by
  default; `max_tokens` for a server that reads only that). It sends `reasoning_effort` only when
  `ALPHADECK_OPENAI_REASONING_EFFORT` is set (some models refuse function tools unless it is `none`). It does not
  stream and never retries, so a paid call is never re-sent. It has no web search: `research` raises
  `LLMUnavailable`. The key has its own variable because the corpus embedder auto-detects on `OPENAI_API_KEY`.
- **The Responses provider** (`openai-responses`) posts to `{ALPHADECK_OPENAI_BASE_URL}/responses` with the same
  key, base URL, no-stream, no-retry POST and truncation warning (here on `status: incomplete` for
  `max_output_tokens`). The system text goes in `instructions`, the function tool is sent with `strict: false`
  (this API attempts strict mode when `strict` is omitted), the ceiling is `max_output_tokens`, and
  `ALPHADECK_OPENAI_REASONING_EFFORT`, when set, is sent as `reasoning: {"effort": ...}`. Its `research` offers
  the built-in `web_search` tool with `max_tool_calls` set to the search budget, the limit OpenAI documents for
  built-in tool calls, and returns the text of the answer's `output_text` parts.
- **The seam table** names each seam, the Settings fields it reads and its fixed SDK retry count (the research
  seam never retries: a retry re-runs and re-pays the whole search). The `app.deps` factories call `client_for`
  through `seam_client` (the route in force, below), and tests override those factories with fakes.
- **Model settings** may be written `provider:model`. The text before the first colon names a provider only when
  it is registered; anything else is a bare model id (ids can contain colons) and runs on Anthropic. An explicit
  `provider=` that is not registered raises `LLMConfigError`, never `LLMUnavailable`, so a deploy bug fails loud
  instead of failing open.
- **The request pins** record every request the seams send to a fake SDK or transport and compare it with a
  golden file. A change to one is a change to what the app sends to the model API.
- **Before a seam's model dial moves**, run `python -m llm.qualify` on the candidate with a real input for that
  seam: it sends the seam's real prompt and tool and checks each answer against the tool's schema.

### Switching a seam's provider or model

A person switches a seam, for example while one provider's API is down, and switches it back the same way. Nothing
fails over by itself. Precedence: the steward's route in force (the Admin page), then the seam's env dial, then
the Settings default.

**From the Admin page (the first way).** The Model routing tab (`/admin/model-routing`, [ADMIN](ADMIN.md)) shows
each seam's default, its route in force and what runs now. Change… picks a registered provider, a model id and
optionally a ceiling and a note; Use default goes back to the env dials. Only an overridden row is marked; the
keyword, decompose and research rows warn that a change moves discovery recall; a provider with no key set says so
(a boolean, never the key); the history of every switch folds below. Each switch is one append-only row in
`llm_seam_route` (migration 0237). `app/llm_routing.py` (`seam_client`, called by every `app.deps` seam factory)
reads the newest row each time a client is built, with no cache, and passes it to `client_for` as keywords, so
`backend/llm` reads no database. A draft already running keeps its client. A failed lookup, or a row naming a
provider nothing registers, logs a warning on `alphadeck.llm`, counts in the steward's issue log
(`model_choice_not_used`) and runs the env default. The research seam is
refused on a provider without web search (422). No route calls a model; the run logs record the routed provider and
model (`llm/provenance.py`). Qualify the candidate first where there is time.

**The model check.** A save first asks the provider whether it has the model id: one GET of its models listing
(`check_model` in `backend/llm/providers/`), never a model call, so it costs nothing and says nothing about quality.
A model id the provider answers it does not have is refused (422) and nothing is saved. A check that cannot be
completed (no key, a timeout, an auth error, an endpoint with no models route) still saves, because a switch is
often made during an outage, and the row is marked not verified with the reason; migration 0238 stores the outcome
on the row, and a row saved before it shows "not checked". Check, on every row and in the form, tests a model id
at any time and saves nothing. Opening the tab checks nothing, and nothing re-checks by itself.

**From the `.env` (the fallback, and where the defaults live).** `docker-compose.yml` forwards every seam's
dials to the backend (not to the cron, which makes no model call), so the switch is an env change with no rebuild.

1. In the main checkout's `.env`, set the seam's model dial as `provider:model` (`ALPHADECK_LLM_KEYWORD_MODEL`, the
   names are in `backend/llm/seams.py`). Use `openai-responses:<model>` for OpenAI's own API, which its newer
   models need, and `openai:<model>` for a server that speaks only Chat Completions. Raise its max-tokens dial if
   the candidate needs a higher ceiling, and set `ALPHADECK_OPENAI_REASONING_EFFORT` if the model requires one
   (both OpenAI providers read it; a process-wide dial, not on the Admin page).
2. Recreate the backend: `bash scripts/deploy.sh --env-only backend` ([OPERATIONS](OPERATIONS.md), "The deploy
   script"). It keeps the image, restarts the frontend and leaves the cron alone.
3. Confirm inside the container: `docker exec alphadeck-backend-1 python -c "from llm.seams import SEAMS,
   client_for; [print(n, client_for(n).provider, client_for(n).model) for n in SEAMS]"` names each seam's env
   provider and model (a route in force on the Admin page still wins), and `python -m llm.qualify` (run the same
   way) checks the candidate on that seam.
4. Switch back: restore the `.env` lines and run step 2 again.

The `openai` provider has no web search: with the research seam on it through the `.env`, or on Anthropic during
an Anthropic outage, research fails open and drafts run without research context. In an outage the research seam
can move to `openai-responses`, which has web search. A switch on `keyword`, `decompose` or `research` changes
recall (invariant 9): a temporary outage switch is the operator's call, and `recall-rescore` applies before a
lasting one.

Live checks on 2026-12-11 through the `openai` provider, for schema validity only, not quality: `gpt-5.4-mini` and
`gpt-5.4` passed. `gpt-6.3-astra` cannot run on this provider: Chat Completions refuses its function tools with a
reasoning effort, and the model rejects `reasoning_effort: none`, so it needs the Responses API (the
`openai-responses` provider, not yet checked live). `gpt-5.5` on the keyword seam was truncated at the 512-token
ceiling and passed once with the ceiling at 4000, in 17.6 s against the seam's 20 s timeout.

## Where files live

| Class | Location | Recovery boundary |
|---|---|---|
| Committed inputs | `backend/seed_data/` (the demo seed, also read by real-data tests); `backend/tests/fixtures/` (test-only) | In git; never written at runtime. Shipped code never reads `tests/` |
| Generated contracts | `backend/openapi.json`, `frontend/src/api/types.gen.ts` | In git; regenerate both together (`app.openapi_export`, then `npm run gen:api`); CI fails on drift |
| Raw caches | `data/edgar_cache/`, `data/price_cache/`, `data/figi_cache/` | Refetchable only while the upstream still serves it, and a mutable response may differ. Deleting a cache is not a backup policy |
| Retired triage state | `data/triage_sessions/` | Written by the retired Workbench editor; kept on disk, read by nothing |
| Discovery provenance | `data/draft_runs/` (`workbench/draft_run_log.py`) | Best-effort record per completed Build Studio discovery run; the saved-runs list reads it back |
| Discovery's missing companies | `data/discovery_skips/` (`workbench/discovery_skip_log.py`) | One file per finished discovery run: the companies found with no company-list entry, never the card; Admin's Skipped filings card lists those SEC's ticker file shows a ticker for and counts the rest |
| Run artifacts | `data/cron_runs/`, `data/onboard_runs/`, `data/backfills/` and similar | The record of each job; monitors diff against them |
| Database snapshots | `data/backups/` (`pipeline/backup.py`) | Plain-SQL dumps with retention ([CRON_SIDECAR](CRON_SIDECAR.md)). They do not hold saved runs or other files under `data/` |
| Research artifacts | `data/backtest/` (`backtest/store.py`) | Immutable run directories; a re-run is a new run, not a restore |

Container appdata survives an image rebuild, but deleting its volume loses the files on it. A database dump is
not a filesystem backup: check the compose mounts before any cleanup.

## Related

[README](../README.md), [FEED_LOOP](FEED_LOOP.md), [INGEST](INGEST.md), [DATA_SOURCES](DATA_SOURCES.md),
[TENANT_SCOPES](TENANT_SCOPES.md), [INVARIANTS](INVARIANTS.md).
