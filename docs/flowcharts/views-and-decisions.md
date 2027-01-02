# Views and decisions flowchart

> **Code changed since last check** (verified 2026-12-31). Changed since then: `backend/app/routers/dashboards/warm.py`, `backend/dashboards/baskets.py`, `backend/pipeline/warm_dashboards.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

What each screen a user reads is built from and when, traced from the code: the request and its workspace, the Board and a card's live call against the record, the call cache and what moves it, the member panel, display signals and data flags, how a dashboard registers, computes, caches and is warmed, the MCP tools' reads, and what a user writes back from these screens. Read this companion beside the interactive chart, [views-and-decisions.html](./views-and-decisions.html); the owning docs are `docs/BOARD.md`, `docs/DASHBOARDS.md` and `docs/AGENT_TOOLS.md`.

In one line: the Board and the Cockpit show a live call recomputed on read and cached until something it depends on changes; the record, read by `with_call`, the Scoreboard, Playbooks and the dashboards, is only what the nightly wrote; every read names the caller's workspace, and every write lands in it (a value flag is keyed by its user).

Sign-in, scopes and allowances are the `sign-in-and-workspaces` chart; the assembly itself is the `call-assembly` chart; the record and the decision log are [record-and-push.md](./record-and-push.md); the Scoreboard is [scoreboard.md](./scoreboard.md).

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [views-and-decisions.html](./views-and-decisions.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

What each screen a user reads is built from, and when. Every screen (the Board, the Cockpit, the company drawer, each dashboard, Ticker Lookup) and every MCP tool reads the same API behind the same gate, scoped to the caller's workspace. The Board and the Cockpit show the LIVE call: `GET /theses/{id}/call` recomputes the card on every read with `record=False` and writes nothing; a per-process call cache keyed by the card, the as-of, the clock and a workspace token makes a repeat read cheap, and any write that changes the answer moves the token. The record (`calls`, written by the nightly, and by the operator's `pipeline.run` and `pipeline.backfill` CLIs) is what `GET /theses?with_call=true`, the Scoreboard, Playbooks and every cross-card dashboard that shows a card's state read for it. Dashboards register themselves by module, compute from the record and the shared facts, and sit in their own generation-gated cache that the nightly warm-up and an in-process coordinator fill. What a user writes from these screens (a decision, the override, card edits, a flag on a shared value) goes to the workspace's own append-only or replace-only tables (a value flag is keyed by its user) and reaches the next read through the call-cache key or token.

- Read-only replies: the live `CallCardResponse`, the record in effect, the member panel, display signals, data flags, each dashboard's page and Ticker Lookup, each for one workspace.
- Two in-process caches with optional disk copies: the call cache (`app/call_cache.py`) and the dashboard cache (`dashboards/cache.py`); neither writes to the database.
- The user's writes: `operator_decision` rows (take, pass, close, void; the override is a take), card edits (archive, meta index, catalysts and their counting entries, kill criteria, exclusions) and a `value_flag` on a shared value.
- The live call: Recomputed per read with `record=False`; cached until the workspace token or the card itself changes; never the record
- The record: The `calls` row with the greatest (asof, seq) on or before the as-of; read by `with_call`, the Scoreboard, Playbooks and the dashboards
- Cache clears: On events, never a clock. Call cache: a cron run, a data repair, a change stamp, a roster or card change, a decision, a calls row. Dashboard cache: a cron run or data repair (everything); a change stamp, a roster snapshot, a live-card change, new term mentions, a new `calls` row or a new edition page (pages)
- What a screen writes: A decision (the override is a take), card edits, a flag on a shared value; nothing a dashboard route does writes
- Invariants: #1 No lookahead, #4 Deferential on the thesis, #5 Advisory only, #6 Explainability, #12 Two tenant scopes, #13 Pure assembler, WB#1 Reversibility

## Path

- **1. The Request, Its Workspace and the Card's Owner** (app/deps.py::get_workspace · get_thesis_or_404 (the sign-in-and-workspaces chart has the gate))
  - `SCREEN` A Screen Asks the API: Every screen reads the API through `frontend/src/api/hooks.ts` or a dashboard's own hooks; the MCP tools read the same routes.
  - `GATE` Signed-In Caller, Named Workspace: The gate decides who is asking (session, personal token, OAuth token or the system token); `get_workspace` answers the caller's own workspace, and only the system principal names one in a header.
  - `D_OWN` Thesis in the Caller's Workspace?: Every `/theses/{thesis_id}/...` route loads the card from the caller's workspace only.
  - `NOTFOUND` "thesis not found": Another workspace's thesis id answers exactly like an unknown id, so its existence is not revealed.
- **2. The Board and a Card's Call: Live, Cached or Recorded** (app/routers/theses.py::list_theses · get_calls · get_call · read_call · app/call_cache.py)
  - `BOARD` The Board Opens: The Board lists the workspace's cards (archived ones in a collapsed section) and places each in the column of its live call's state at the as-of.
  - `D_WARM` Call Already in the Cache?: One read of the workspace token for the batch, then a cache lookup per live card at the same clock, decisions bound and token the single read would use.
  - `WARMHIT` Warm Cards Paint Together: Each warm card is seeded into the browser's query cache under the same key the single read uses, so it never takes a request slot.
  - `CALL` Read the Card's Live Call: The Board, the Cockpit's call rail and the member panel all come here.
  - `D_VIEW` Live or Past As-Of?: On or after the current night: `(None, "record")`, today's knowledge (the clock is named `record`; it is not the `calls` record).
  - `RECORD` The Record in Effect: The nightly call of record in effect at D for every card: one query, never recomputed, tickers resolved in one batch.
  - `CACHE` The Call Cache: Keyed by kind, thesis id, its workspace, the whole thesis as JSON (so any card edit is a new key), as-of, `known_at`, clock, decisions bound, the function and the workspace token.
  - `ASSEMBLE` Assemble Without Writing: The same pure assembly the nightly uses, on the owned thesis's workspace; the `call-assembly` chart covers it.
- **3. Beside the Call: Member Panel, Display Signals, Data Flags** (theses.py::get_member_panel · get_display_signals · app/routers/data_flags.py)
  - `PANEL` The Member Panel: One name on one card: the card's live call (the same cache), the position as of the market day, the name's scoring meters, display signals and data flags, the shared platform values with the caller's own flag, the decisions on that name, its catalyst facts, the card's catalysts, and every live card in the workspace holding the company.
  - `DISPLAY` Display Signals: Every registered display member read for each resolved basket name off one point-in-time view on the same clock as the call, plus the card's theme breadth and supersector relative strength.
  - `FLAGS` Data Flags on One Card: Which numbers on each row rest on data the platform knows is wrong or cannot vouch for, why, and what clears it, read on the view's clock from the shared facts and the run artifacts.
  - `FLAGS_ALL` Data Flags Across the Workspace: The union over the workspace's live cards' basket rows, each name with a flag, a marker or an unread check, with the cards holding it: the Board's marks and the MCP `get_data_flags` tool.
- **4. Cross-Card Dashboards and Ticker Lookup: Register, Compute, Cache, Warm** (app/routers/dashboards/__init__.py · dashboards/cache.py::cached · warm.py · pipeline/warm_dashboards.py)
  - `REGISTER` One Module, One Router: Every module in `app/routers/dashboards/` that defines a module-level `router` is mounted under `/dashboards`, in sorted name order; a module that fails to import fails the app's start.
  - `DASH` A Dashboard Page: One clock read gives the view and the countdown origin; every card read takes the caller's workspace (`baskets.cards_as_of`).
  - `TICKER` Ticker Lookup: Answers for any company in the master (404 for an unknown id): identity and approximate cap, the caller's cards it sits on with their recorded calls, triggers over the last year, tape, filings, catalysts.
  - `D_GEN` Page Cached for This Generation?: The workspace is required in the key, so one workspace's page is never served to another.
  - `DCACHE` The Dashboard Cache: Pages plus per-company pieces shared across page computes.
  - `COMPUTE` Compute Over the Record: The router reads the counted cards, their `calls` rows in effect, identities and the point-in-time readings, then hands them to the pure compute where every rule lives.
  - `WARM_CRON` Nightly Warm-Up: Reads each heavy page's default view once per workspace at the night just recorded, through HTTP with the system token and the `X-Alphadeck-Workspace` header, so the morning's first visit is a hit.
  - `WARM_IN` Warm Coordinator: A background thread warms the default dashboard views and each live card's call for the current night.
  - `LIVE` Read Live on Every Request: Catalysts, kill criteria, exclusions and the decision log move no dashboard cache event, so Ticker Lookup and the dashboards read them per request; Ticker Lookup also reads the scoring meters and shared values live.
- **5. The MCP Agent Tools' Reads** (agent_tools/hosted.py · agent_tools/server.py · agent_tools/client.py)
  - `MCP_IN` A Tool Call Arrives: Hosted: `/mcp`, mounted only when `ALPHADECK_PUBLIC_ORIGIN` is set, stateless, refusing a foreign Host and a standalone GET stream.
  - `MCP_VERIFY` Bearer Accepted by /auth/me?: A bearer is valid when the API's own gate accepts it.
  - `MCP_REFUSED` Refused, Reported by Hash: The refusal is queued for the steward's issue log by the bearer's sha256 and a reason (not verified, wrong audience), never the bearer.
  - `MCP_SCOPE` Tool Held by the Caller's Scopes?: Each tool and prompt is registered with one scope, `read` or `steward`; a caller lists and calls only what its scopes hold.
  - `MCP_HIDDEN` Steward Tools Hidden: The Admin readout tools and steward recipes are neither listed nor callable without `steward`.
  - `MCP_GET` Read the Same Routes: Each tool GETs the routes the screens read (`/theses` with the record, `/theses/{id}/call`, display signals, data flags, decisions, Ticker Lookup, a dashboard, Workbench, Build Studio and Admin readouts) with the caller's bearer, so every read passes the same gate and workspace.
  - `MCP_REPLY` Compact Reply With Its As-Of and Source: Each view shapes the API's payload and trims lists to a character budget with a cursor to continue.
- **6. What a User Writes From These Screens** (theses.py::post_decision · archive · catalysts · kill-criteria · exclusions · app/routers/value_flags.py)
  - `DECIDE` Log a Take, Pass, Close or Void: Logs a decision the user made elsewhere; nothing routes or blocks.
  - `D_OVERRIDE` A Take on a Card Not Armed?: The server never checks the state; a take is accepted on any card.
  - `OVERRIDE` The Call That Stood: Every decision row (not only an override) stores the state and verdict of the call that stood: the newest recorded call for a decision dated today, else the newest one for a night before its date, as recorded by the end of that date.
  - `POSITION` The Position, Then Managing: The latest non-voided take or close decides the position.
  - `DLOG` operator_decision: One row per decision under the card's workspace; a mistake is undone by a void row, never a delete; a voided row is grayed, never hidden.
  - `EDITS` Card Edits: Archive (never delete) and restore; the meta index switch; the catalyst list (full replace, a counting row cannot be dropped) and its counting switch (append-only versions); kill criteria; exclusions (each id must be an exact master row).
  - `CAPS` Restore Past a Workspace Cap?: Unarchive answers 409 with a sentence, restoring nothing, when it would push live cards or distinct companies past the workspace's cap.
  - `INVALIDATE` The Next Read Sees It: A decision moves the workspace token (`operator_decision`); a card edit changes the thesis JSON in the call-cache key; archive, meta index, name and term set also move the dashboards' soft generation; catalysts, kill criteria, exclusions and decisions are read live by the dashboards.
  - `FLAG` Flag a Shared Value: From the shared-values block: the company must be on one of the caller's cards, the steward cannot raise one, and each flag spends a `flag` allowance unit in the same transaction as the row.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Ownership | The thesis id is in the caller's workspace | Continue, else 404 | `D_OWN` |
| Warm batch | A cache entry exists for the card at the view's key and the current token | Return it, else list it in missing_ids | `D_WARM` |
| View clock | As-of on or after the current night | The clock named `record` (today's knowledge); else the public clock | `D_VIEW` |
| Call cache | Same kind, card (its JSON and workspace), as-of, known_at, clock, decisions bound, function and workspace token | Hit, else assemble with record=False | `CACHE` |
| Page cache | Same workspace, slug, params, as-of and generation | Hit, else compute and store | `D_GEN` |
| Auto warm | Not disabled, no pass running, not debounced, not already warm for the generation | Warm the current night in the background | `WARM_IN` |
| Bearer | /auth/me accepts it; an OAuth token's resource is this /mcp | Verified, else 401 | `MCP_VERIFY` |
| Tool scope | The tool's scope is in the caller's scopes | Listed and callable, else hidden | `MCP_SCOPE` |
| Override | A take on a card that is not Armed | Accepted; the stance rides the row | `D_OVERRIDE` |
| Restore | Unarchive would push a count past its workspace cap | 409, nothing written | `CAPS` |

## Scenarios

1. The Board the morning after a night: `SCREEN -> GATE [list reads: the workspace filter] -> BOARD -> D_WARM [warm] -> WARMHIT -> D_OWN [own card] -> CALL -> D_VIEW [key + token] -> CACHE [miss] -> ASSEMBLE`
2. The user scrubs the dial to a past night: `CALL -> D_VIEW [key + token] -> CACHE [miss] -> ASSEMBLE`
3. A thesis id from another workspace: `SCREEN -> GATE [/{thesis_id}] -> D_OWN [another workspace] -> NOTFOUND`
4. A dashboard after tonight's pass: `WARM_CRON [system token + workspace header] -> DASH -> D_GEN [miss] -> COMPUTE [store] -> DCACHE`
5. Ticker Lookup for a company on no card: `TICKER [heavy read] -> DCACHE -> LIVE`
6. An AI client reads a card's call: `MCP_IN -> MCP_VERIFY [verified] -> MCP_SCOPE [held] -> MCP_GET [same gate, same workspace] -> GATE [/{thesis_id}] -> D_OWN [own card] -> CALL -> MCP_REPLY`
7. The user logs an early entry on a Warming card: `DECIDE -> D_OVERRIDE [yes] -> OVERRIDE [stance] -> DLOG -> INVALIDATE -> POSITION [next live read: Managing] -> CALL`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Workspace and ownership | `backend/app/deps.py` | `get_workspace, get_thesis_or_404` | `D_OWN` |
| Board list, batch, live call, member panel, display signals, decisions, card edits | `backend/app/routers/theses.py` | `list_theses, get_calls, get_call, read_call, get_member_panel, get_display_signals, read_display_signals, post_decision, archive_thesis, unarchive_thesis, put_meta_index, put_catalysts, put_catalyst_counting, put_kill_criteria, put_exclusions` | `CALL` |
| The view clock | `backend/domain/market_time.py` | `serve_view, serve_decisions_asof, market_clock` | `D_VIEW` |
| Call cache and its token | `backend/app/call_cache.py` | `CallCache, workspace_token, code_fingerprint` | `CACHE` |
| Data flags | `backend/app/routers/data_flags.py` | `get_thesis_data_flags, get_data_flags, read_data_flags` | `FLAGS` |
| Dashboard registration | `backend/app/routers/dashboards/__init__.py` | `discover_routers` | `REGISTER` |
| Dashboard cache and generation | `backend/dashboards/cache.py` | `cached, generation_token, DashboardCache, live_cards` | `D_GEN` |
| Warm coordinator and its hook | `backend/app/routers/dashboards/warm.py, backend/app/warm_hook.py` | `request_auto_warm, start_warm, trigger_warm, request_warm` | `WARM_IN` |
| Nightly warm-up | `backend/pipeline/warm_dashboards.py` | `main, http_fetch` | `WARM_CRON` |
| Ticker Lookup | `backend/app/routers/dashboards/ticker_lookup.py` | `ticker_lookup, ticker_lookup_resolve, read_live_entries` | `TICKER` |
| MCP endpoint, verifier, registry, client | `backend/agent_tools/hosted.py, backend/agent_tools/server.py, backend/agent_tools/client.py` | `build_hosted, MeVerifier, register_tool, build_server, ApiClient` | `MCP_VERIFY` |
| Decision log and position | `backend/repositories/decisions_repo.py, backend/app/decision_log.py` | `append, effective_position, lock_card, check, standing_call` | `DLOG` |
| Record reads | `backend/repositories/calls_repo.py` | `in_effect_for, latest_for_thesis` | `RECORD` |
| Caps and flags | `backend/app/workspace_caps.py, backend/app/routers/value_flags.py` | `check, raise_flag` | `CAPS` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| `GET /theses`, `/theses/calls`, `/theses/{id}/call`, member panel, display signals, data flags | The user, own workspace; a restricted bearer may read | `require_user`, `get_workspace`, `get_thesis_or_404` |
| `GET /dashboards/<slug>`, Ticker Lookup | The user, own workspace; the system token with a workspace header | `get_workspace`; `dashboards.cache.cached(workspace=)` |
| `POST /dashboards/warm`, `GET /dashboards/warm/status` | The user, own workspace (not a restricted bearer: a POST) | `get_workspace` |
| `python -m pipeline.warm_dashboards` | Machine (cron sidecar, prod only) | the system token; `auth.system_may` |
| MCP tools (hosted `/mcp` or stdio) | The user's own bearer; steward tools only with `steward` | `MeVerifier`; `register_tool` scopes |
| `POST /theses/{id}/decisions` and the card edits | The card's user, own workspace; never a restricted bearer | `get_thesis_or_404`; `auth.restricted_may` |
| `POST /value-flags` | A plain user, a company on own cards | `routers/value_flags.py` |

## Settings

| Setting or flag | Owner | Read by |
|---|---|---|
| `ALPHADECK_CRON_AT` | Operator, compose env | `market_clock` (the current night, the live boundary) |
| `ALPHADECK_DASHBOARD_DISK_CACHE` | Operator, env | Both caches' disk copies |
| `ALPHADECK_AUTO_WARM`, `ALPHADECK_WARM_DASHBOARDS` | Operator, env | The warm coordinator reads both (the second stops all warming); the cron warm-up reads only the second |
| `ALPHADECK_SYSTEM_TOKEN` | Operator, compose env (backend and cron) | The cron warm-up's bearer |
| `ALPHADECK_PUBLIC_ORIGIN` | Operator, compose env | Whether `/mcp` is mounted |
| `ALPHADECK_MCP_TOKEN`, `ALPHADECK_MCP_BACKEND_BASE` | Each user, the MCP client's env | The stdio server |
| `ALPHADECK_IMAGE_SHA` | Image build | Both caches' code fingerprints |

## Known limits

- The live call is never the record: it can differ from the night's `calls` row in both directions, and a past as-of is today's rules on what was public then.
- The `GET /theses/{id}/call` docstring still names `pipeline.run` as the writer of the `calls` log; the nightly record is written by `pipeline.daily`.
- Both caches live in the one API process; a second worker would hold its own copy.
- The dashboards' soft generation reads every workspace's live cards, so a rename or an archive in one workspace clears every workspace's cached pages (never their data).
- A decision's company is checked against the card only when it is logged; a close keeps its take's company even after that company leaves the card.
- `GET /workbench/securities/{id}/extract` spends an allowance unit on a GET, so the MCP `get_extract` tool spends one too.
- The dashboard generation does not watch `calls`: a row appended outside a cron run (`pipeline.run`, which records by default, or `pipeline.backfill`) reaches the record-reading pages only at the next cron run or `data_repair` row.
- Every MCP dashboard tool labels its reply `source: "live"` (`agent_tools/views/dashboards/common.py`), though most dashboard pages read the `calls` record.

## Acceptance questions

1. Does opening the Board write anything to `calls`?
2. A user logs a take at 9:00 on last night's card. When does the Board show Managing?
3. Which reads show the record rather than the live call?
4. Can a dashboard page computed for one workspace be served to another?
5. What clears the dashboard cache after a night?
6. An AI client reads a call through `/mcp`. Whose workspace does it see?

## Related

- Interactive flowchart: [views-and-decisions.html](./views-and-decisions.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Sibling charts: the `sign-in-and-workspaces` chart, the `call-assembly` chart, [record-and-push.md](./record-and-push.md), [scoreboard.md](./scoreboard.md)
- Owning repo docs: `docs/BOARD.md`, `docs/DASHBOARDS.md`, `docs/DISPLAY_SIGNALS.md`, `docs/AGENT_TOOLS.md`, `docs/TENANT_SCOPES.md`
