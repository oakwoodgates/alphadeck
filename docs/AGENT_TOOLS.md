# Agent tools

A read-only MCP server that lets an agent (any MCP client) ask Alpha Deck's questions: what is armed and why,
explain this call, what is this company on, what did discovery find, what is left to set on a card. Its tools
return the platform's own objects, shaped from the API's JSON. It runs two ways. Hosted, it is mounted in the API
at `/mcp` when `ALPHADECK_PUBLIC_ORIGIN` is set, and each user signs in with their own token or OAuth: this is how
a client connects. As a local stdio process over the loopback API (`alphadeck-prod`, `alphadeck-dev`) it is a
developer tool. A client that cannot run MCP prompts reads the same guided reads with the `get_recipe` tool. Read
it before you add or change a tool, a prompt or the hosted endpoint, or wire up a client.

## Code

| Piece | Module |
|---|---|
| Server, tool and prompt registration, `VERSION`, `INSTRUCTIONS` | `backend/agent_tools/server.py` |
| The loopback API client (GET only), the 401 message | `backend/agent_tools/client.py` |
| Thesis and ticker resolution | `backend/agent_tools/resolve.py` |
| Pure views over the API's JSON, with their budgets | `backend/agent_tools/views/` (`dashboards/`, `research/`, `admin/`) |
| The size rule | `backend/agent_tools/budget.py` (`fit`) |
| Tool contracts; prompt table | `backend/agent_tools/tool_args.py`; `backend/agent_tools/prompt_args.py` (`PROMPTS`, `bind_values`) |
| Prompt texts | `backend/agent_tools/prompts/*.md` |
| Recipes: the one render, the one scope rule, the tool | `backend/agent_tools/server.py` (`render_prompt`, `prompt_held`, `get_recipe`); `backend/agent_tools/views/recipe.py` |
| Error codes | `backend/agent_tools/errors.py` |
| The caller's scopes | `backend/agent_tools/principal.py` |
| The hosted endpoint; the nightly window | `backend/agent_tools/hosted.py`; `backend/agent_tools/window.py` |
| Skill sync | `backend/agent_tools/skill_sync.py` |

The shape is `client -> resolve -> view -> fit`. Each tool asks `client_for()` for its API client: the stdio
server hands back its one loopback client; the hosted endpoint builds one per call carrying the caller's token. A
tool declares a `Contract` (its sections, what each needs, its narrowings and settings); one `check` turns a bad
call into `invalid_arguments` naming what the tool takes, before any request.

## Rules every reply follows

- **Read-only.** `ApiClient` sends GET only, and every tool is annotated `readOnlyHint`. One exception spends
  something: `get_extract` calls `GET /workbench/securities/{id}/extract`, which charges one unit of a plain user's
  daily extract allowance (the steward is not counted; [AUTH](AUTH.md) "User-triggered fetches"), and may make
  EDGAR requests and, with `thesis`, one model call.
- **No tool computes** a state, grade, date or number: views are pure functions over the API's JSON, and the API's
  row order is the UI's (nothing re-sorts or ranks).
- **Every reply states its `asof` and `source`**: `record` is the nightly call of record, `live` a recompute or a
  live read. An omitted `asof` is the API's `current_night`; the server never derives a date.
- **The platform's wording:** `exit_by` is a signal-validity horizon, not a trade exit; setup strength (wire
  `confidence`) is not a probability; grade is call strength, never a size; display signals never feed the call.
- **Bounded.** Every list goes through the size rule below.

## Tools

`thesis` takes a UUID or an exact name (case-insensitive); `asof` is `YYYY-MM-DD`; `cursor` continues a paged list.
Each tool's description (served at `tools/list`) is its contract; this is the index.

| Tool | Arguments | Reads | Scope |
|---|---|---|---|
| `get_clock` | none | `/clock` | `read` |
| `list_theses` | `asof`, `include_archived`, `state`, `detail` (`queue`, `full`), `limit`, `cursor` | `/theses?with_call=true` | `read` |
| `get_thesis` | `thesis`, `detail` (`summary`, `full`), `cursor` | `/theses/{id}` | `read` |
| `get_call` | `thesis`, `asof`, `section`, `detail` (`brief`, `standard`), `cursor` | `/theses/{id}/call` | `read` |
| `get_data_flags` (`unread`: checks whose input could not be read) | `thesis` (omit for every card), `asof`, `cursor` | `/theses/{id}/data-flags` or `/data-flags` | `read` |
| `get_display_signals` | `thesis`, `tickers` (1 to 8), `asof`, `cursor` | `/theses/{id}/display-signals` | `read` |
| `get_decisions` | `thesis`, `cursor` | `/theses/{id}/decisions` | `read` |
| `lookup_ticker` | `t`, `asof`, `section`, `cursor` | `/dashboards/ticker-lookup/...` | `read` |
| `list_indicators` | none | `/dashboards/ticker-lookup/indicators` | `read` |
| `compute_indicator` | `ticker`, `indicator`, `params` (up to 3 numbers), `timeframe` (`daily`, `weekly`), `asof`, `points` (1 to 120) | `/dashboards/ticker-lookup/{id}/indicators` | `read` |
| `list_dashboards` | none | the registry in code (no I/O) | `read` |
| `read_dashboard` | `dashboard`, `asof`, `section`, `cursor`, `thesis`, `group`, `change`, `since`, `group_by`, `include_silent`, `rows`, `days`, `role` | `/dashboards/<slug>` | `read` |
| `get_triage` | `thesis`, `asof`, `section`, `segment`, `t`, `cursor` | `/workbench/theses/{id}/scored`, `/platform-values/theses/{id}` | `read` |
| `get_discovery` | `thesis`, `run`, `section`, `sub_tier`, `segment`, `t`, `cursor` | `/build/theses/{id}/runs[/{run}]` | `read` |
| `get_extract` | `t`, `thesis`, `section`, `fact`, `cursor` | `/workbench/securities/{id}/extract` | `read` |
| `get_onboarding` | `thesis`, `section`, `cursor` | `/workbench/theses/{id}/onboarding` | `read` |
| `get_build_studio` | `thesis`, `asof`, `section`, `sub_tier`, `state`, `t`, `cursor` | `/build/theses/{id}/studio`, `/build/theses/{id}/runs` | `read` |
| `get_playbooks` | `playbook`, `asof`, `include_archived`, `section`, `t`, `cursor` | `/playbooks[/{id}]` | `read` |
| `get_recipe` | `name`, `arguments`, `cursor` | the package's prompt files (no API request) | `read` |
| `get_splits` | `section`, `t`, `reason`, `cursor` | `/admin/splits`, `/admin/splits/{id}/tape` | `steward` |
| `get_admin_status` | `section`, `cursor` | `/admin/status` | `steward` |
| `get_shared_facts` | `section`, `t`, `fact`, `pen`, `flag`, `cursor` | `/admin/platform-values/queue`, `/admin/platform-values/{id}` | `steward` |
| `get_filing_text` | `accession`, `document`, `find`, `at`, `cursor` | `/admin/filings/{accession}[/{document}]` | `steward` |
| `get_insider_holds` | `section`, `t`, `cursor` | `/admin/insider-holds` | `steward` |
| `get_admin_onboarding` | `section`, `cursor` | `/admin/onboarding` | `steward` |

**Dashboards.** `read_dashboard` reads the eight dashboards that have agent views (`views/dashboards/`), not every
registered dashboard. `list_dashboards` returns, per dashboard, its settings with their allowed values, its
sections as `{section: needs}` (`thesis`, `group` or nothing) and the narrowings it takes, so a first read never
costs a rejection. A setting the dashboard does not take, an unknown section or a section missing its `thesis` or
`group` is `invalid_arguments` listing the accepted values. A cold dashboard is computed on the read and says so
(`cache: computed`); a cache hit carries the cold time as `cold_compute_ms`. Dashboards are display only, never a
call input.

**Indicators.** `list_indicators` is the catalog of the per-name indicator read and `compute_indicator` one spec read for one company, custom numbers included ([INDICATORS](INDICATORS.md)). The view copies the read's values (numbers by name, window, bars used, each line's `[date, value]` pairs and last value, states, the last ten events, notes, flag) and computes none; a cut reply drops the oldest points first. The catalog answers `asof: null`. Both are tape context, never a call input or an instruction.

**Ticker Lookup.** `lookup_ticker` with no `section` shortens, when over budget, `triggers.events`,
`filings.newest`, `card_catalysts`, `cards.archived`, `cards.excluded`, `decisions`, then `cards.rows`, each to
none if it must. Each keeps its total beside it, and `trimmed` maps each shortened list to the section that pages
all of it (`triggers`, `filings`, `catalysts`, `cards`, `decisions`). The identity, card counts, tape (one figure
per `_SPECS` row in `dashboards/ticker_lookup.py` at most) and filing counts never shrink; `test_views.py` holds
that floor under budget on a worst-case page, so a figure that would break the read fails a test first.

**What could not be read.** A view names it only when there is any. `get_admin_status` lists the failed parts in
`unread` and answers a failed section with `read_failed: true` beside `present: false`; damaged rows are counts
(`unreadable` and its variants), and `newer_unreadable`, `runs_unreadable` or `unsaved_at` says a newer run than the one
shown could not be read or saved (`get_onboarding` too). `lookup_ticker` marks a card `recorded_unreadable` and counts `nights_unreadable`, and
What Changed's `coverage` lists `unreadable` and `baseline_unreadable` cards.

**Research reads.** `get_triage`, `get_discovery`, `get_extract` and `get_onboarding` are bounded views over the
`/workbench` and Build Studio GETs; purity, sign-off, include and exclude stay in Build Studio. A share count or cash value is a
shared value set by the platform and the steward: no tool or prompt tells anyone to ratify one, and a user who
thinks one is wrong flags it from the shared values block in Build Studio. For a plain user's token `get_extract` returns the purity candidate
only (a 20-F or 40-F filer answers `purity-not-covered`); a steward's token also gets the share-count and cash
candidates, a fresh parse that is not the shared value. `get_extract` costs EDGAR requests when the filings are not
cached (its description gives the count) and spends the allowance unit above; `get_triage` recomputes the scored
view on every read, so a review reads it once. `get_discovery` reads one saved Build Studio (`v2`) discovery run:
its report, its rows by sub-tier, source and proposed link with each row's CIK, the names it could not bind
(`section=unresolved`) and its own term set; a legacy Workbench (`v1`) run is counted in `legacy_runs` and never
read. `get_discovery`, `get_extract` and `get_onboarding` take no `asof` and answer `asof: null`. `get_build_studio` reads a card's Build Studio state at `asof` (readiness, funnel counts,
8-tier Inbox with Active Basket Alerts and `1a`–`3c` sub-tiers, scoped terms with probe stats, and `v1`/`v2` saved
runs). `get_playbooks` lists Umbrella Playbooks or reads one playbook's rotation strip, combined universe, ETF
sleeves and catalysts (display only), and says which members it leaves out.

The steward's six reads are described in [AGENT_STEWARD](AGENT_STEWARD.md) (Admin reads).

## Scopes

A tool or a prompt carries a scope. Every tool but six needs `read`, which every user holds; the steward reads
(`get_splits`, `get_admin_status`, `get_shared_facts`, `get_filing_text`, `get_insider_holds` and
`get_admin_onboarding`) and the eight steward prompts (`splits-review`, `admin-triage`, `facts-review`,
`share-count-research`, `cash-burn-research`, `insider-review`, `price-feed-review` and `predecessor-research`) need
`steward`. Three layers hold the line:

1. The registry: a tool or prompt whose scope the caller lacks is neither listed nor callable (`forbidden` before
   any request; a prompt is refused as invalid params). `get_recipe` applies the prompt rule through the same helper
   (`prompt_held`): it lists only the recipes the caller holds and answers `forbidden` for a steward recipe named
   without the scope.
2. The gate: an OAuth token or a read-only personal token without `steward` is a plain user at the API even when
   its user is a super admin, and both are refused every write ([CONNECTORS](CONNECTORS.md)).
3. The API: `/admin/*` is `require_super_admin`, and its 403 answers the tool as `forbidden` too.

So a steward's session or a connector granted `read steward` lists 25 tools and 15 prompts; a plain user, or a
steward's app granted `read` only, lists 19 and 7. The stdio server learns its scopes once, from `GET /auth/me`
with its token.

A steward whose token lacks the `steward` scope sees the plain set, and the server says why: see [AGENT_STEWARD](AGENT_STEWARD.md) (A steward on a read-only token).

## Prompts, recipes and the Claude Code skill

Fifteen guided reads, one prompt file each under `backend/agent_tools/prompts/`, registered from `PROMPTS`. Each
file holds the call plan and its call and character budget; the agent's own reading goes under a separate heading
and it says what it did not read.

| Prompt | Arguments | Scope |
|---|---|---|
| `morning-brief` | `asof?` | `read` |
| `board-review` | `asof?`, `max_items?` | `read` |
| `explain-call` | `thesis`, `asof?` | `read` |
| `ticker-check` | `t`, `asof?` | `read` |
| `compare-rotation` | `start`, `end`, `group_by?`, `group?` | `read` |
| `card-data-check` | `thesis`, `asof?` | `read` |
| `discovery-review` | `thesis` | `read` |
| `splits-review` | `t?` | `steward` |
| `admin-triage` | none | `steward` |
| `facts-review` | `t?`, `section?`, `flag?` | `steward` |
| `share-count-research` | `t?` | `steward` |
| `cash-burn-research` | `t?` | `steward` |
| `insider-review` | `t?` | `steward` |
| `price-feed-review` | none | `steward` |
| `predecessor-research` | `t?` | `steward` |

`compare-rotation` refuses a broken argument rule (`prompt_args.check_compare`) before any read, as an
invalid-params error; `facts-review` does the same for `check_facts` (`section` one of the queue's, `flag` a slug,
neither beside `t`, no `flag` with `section=user_flags` or `section=audit_findings`). `test_server.py` caps each prompt file's size.

The eight steward prompts, their modes and what they may propose are in [AGENT_STEWARD](AGENT_STEWARD.md) (The steward's reviews).

**Recipes.** A recipe is a prompt read as a tool result, for a client that cannot run an MCP prompt (a Claude Code
session's model cannot; a hosted client may not offer prompts). `get_recipe()` lists the recipes the caller holds,
in `PROMPTS` order, with each one's arguments (`name`, `required`, `default`). `get_recipe(name, arguments)` returns
the recipe's text with its arguments filled in: the same text `prompts/get` returns, because both call one function
(`render_prompt`), and `test_recipe.py` renders every prompt both ways and compares. `arguments` is a map of at
most 8 string values; a missing required argument, one the recipe does not take or a broken rule (`check_compare`)
is `invalid_arguments` with the rule's sentence. A new prompt joins the index with no edit to the tool. A recipe is
read from the package's files: the tool makes no API request and is undated (`asof` is a recipe argument).

**The `alphadeck-agent` skill.** The skill `.agents/skills/alphadeck-agent/SKILL.md` (mirrored to `.claude/skills/`
by `scripts/sync_agents.py`) holds the generated copy of
the READ recipes: each block between `<!-- recipe:<name> -->` markers is the prompt file verbatim. A steward's
recipes are in no copy, because a file cannot hold a scope: they come from `get_recipe`, which the server gates (the
skill's setup names them).
Edit the prompt file, never the block, then run `python -m agent_tools.skill_sync --write` (from `backend/`) and
`python scripts/sync_agents.py --write` (from the repo root);
`--check` exits 1 with a diff when a block differs, a read prompt has no block, a block names a steward prompt or
a block names no prompt, and `tests/agent_tools/test_skill.py` runs the same check plus the skill's size and
frontmatter bars. The server's `INSTRUCTIONS` name the prompts and `get_recipe`, never a harness.

## The size rule

Every list in a reply is trimmed by one function, `budget.fit`: it measures the compact JSON encoding and keeps the
longest prefix of the named list that fits the tool's budget (a constant in each view module). When it cuts, the
reply carries `next_cursor` (the first index not shown) and `next_cursor_for` (which list); pass
`cursor=<next_cursor>` to continue. With several lists, each keeps its total beside it. A string a view cuts carries
its total length beside it. A reply that cannot fit
at its smallest fails `output_too_large` naming the parameter that would shrink it.
`backend/tests/agent_tools/test_views.py` asserts each budget against synthetic fixtures at production sizes.

## Errors

A failure is an `isError` result whose text is compact JSON `{"code", "message", "retryable"}` (an unknown or
ambiguous thesis adds `candidates`), never exception text, paths or payloads. The codes are `errors.CODES`;
`errors.RETRYABLE` marks the retryable ones.

| Code | Meaning |
|---|---|
| `invalid_arguments` | a malformed argument, an unknown section or run id; the message names what is accepted |
| `unknown_thesis`, `ambiguous_thesis` | no thesis with that id or exact name (with candidates), or several with that name |
| `unknown_ticker` | no company has that ticker (a former ticker resolves) |
| `backend_unavailable`, `api_timeout`, `api_error` | the API is down, slow past `--timeout`, or answered 5xx or non-JSON (retryable) |
| `api_rejected` | another 4xx, with its `detail` cut short; a 401 instead names `ALPHADECK_MCP_TOKEN` and how to mint one |
| `forbidden` | a scope the caller lacks, or the API's own 403 |
| `output_too_large` | the reply exceeds its budget at its smallest |
| `internal_error` | anything else (logged to stderr by class only) |

## Install and register

### Any MCP client

The SDK (`mcp`) is a base dependency (the API image mounts the hosted server); the empty `mcp` extra stays so
`-e ".[dev,replay,mcp]"` keeps working.

- **A client connects to the hosted endpoint.** Give it the connector URL `<origin>/mcp` and, as a header,
  `Authorization: Bearer <token>`, or let it sign in with OAuth ([CONNECTORS](CONNECTORS.md)). Mint one token per
  client in Settings > Agents (or with `python -m pipeline.users token create --email <you> --name <client>`); a
  steward's token also lists the steward's tools and recipes, so a trader and a steward each keep their own entry
  and token. A client's config holds only the URL and the token; the server enforces the rest. The endpoint accepts
  only the origin's own host in `Host`, so a client on one machine uses the origin's host exactly (`localhost`, not
  `127.0.0.1`, when the origin is `http://localhost:<port>`). Any other `Host` answers 421 with a JSON body that
  names the origin and the connector URL (`error: invalid_host`), and the API logs the refused host.
- **The stdio server is a developer tool.** It reads a stack on this machine over the loopback API and needs no
  database URL and no model key, only the API. `.mcp.json` declares `alphadeck-prod` (API on 8000) and
  `alphadeck-dev` (8001). Both launch `${ALPHADECK_MCP_COMMAND}`: set it once, as a user environment variable, to
  the absolute path of the main checkout's `alphadeck-mcp` console script (`backend/.venv/Scripts/alphadeck-mcp.exe`
  on Windows, `backend/.venv/bin/alphadeck-mcp` on Linux), then restart Claude Code. The console script, not
  `python -m agent_tools`, so a session's working directory can never shadow the package.
- **The stdio token.** Every API route needs a credential ([AUTH](AUTH.md)), so the stdio server sends
  `Authorization: Bearer <token>` from `ALPHADECK_MCP_TOKEN` in the environment the client launches it from; it is
  never an argument (an argv is visible to every process) and never logged. Mint one per user on the stack it reads
  with `python -m pipeline.users token create --email <you> --name mcp` (or Settings > Agents): a read-only token
  holding the user's role scopes, which is all the tools need. It ends when the user's password changes. Prod and dev keep separate users, and the two servers
  share the one variable, so set it to the token of the stack you read.
- **The stdio command.** Any client runs `alphadeck-mcp --backend-base http://127.0.0.1:<port>` over stdio, with
  `ALPHADECK_MCP_TOKEN` in its environment. The base must be a loopback origin with an explicit port; `--timeout` and `--trace` are in `--help`.

### Claude Code

`claude mcp add --transport http <name> <url> --header "Authorization: Bearer <token>"` adds the hosted URL.
`.agents/roles/builder.md` sets `mcp: none` (compiled into `.claude/agents/builder.md` as a deny on
`alphadeck-prod`), so a hosted entry for prod takes that name; an entry with another name is not covered by the deny.

### OpenAI Codex CLI and Gemini CLI

Not tested here: the shapes below come from each client's own documentation (read 2026-12-11), and the server's
tool schemas are linted against the OpenAI and Gemini declaration rules (`tests/agent_tools/test_schema_portability.py`),
which is not a run against either client.

Codex, `~/.codex/config.toml` ([MCP docs](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)); the token stays in
the environment variable it names:

```toml
[mcp_servers.alphadeck]
url = "https://<origin>/mcp"
bearer_token_env_var = "ALPHADECK_MCP_TOKEN"
```

Gemini CLI, `~/.gemini/settings.json` or `.gemini/settings.json`
([MCP docs](https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md)); a stdio entry
expands `$VAR` in `env`:

```json
{
  "mcpServers": {
    "alphadeck": {
      "command": "<path to alphadeck-mcp>",
      "args": ["--backend-base", "http://127.0.0.1:<port>"],
      "env": { "ALPHADECK_MCP_TOKEN": "$ALPHADECK_MCP_TOKEN" }
    }
  }
}
```

A client whose config format was not read is not listed (Cursor, for one).

## Hosted endpoint

The same server, mounted in the API at `/mcp` (Streamable HTTP, stateless; `agent_tools/hosted.py`), available
when `ALPHADECK_PUBLIC_ORIGIN` is set. Each user reads only their own workspace.

- **The switch.** `ALPHADECK_PUBLIC_ORIGIN` is the app's public origin: no path, `https`, or `http` on a loopback
  host (`localhost` or a loopback address). Unset, nothing is mounted. Set, the connector URL is `<origin>/mcp` and
  the OAuth sign-in is mounted beside it. A client on another machine needs an `https` origin: a bearer token must
  never cross a network in clear ([SECURITY](SECURITY.md) "TLS"), and a loopback origin is out of its reach.
- **Verification.** The endpoint asks the API's own `GET /auth/me` in-process with the request's bearer and nothing
  else, so a revoked token, a disabled user, a session cookie alone and the system token are all 401. There is no
  cache: a revocation bites on the next request. Every API read a tool makes carries the same bearer.
- **Two kinds of token.** A personal access token (Settings > Agents or the CLI; read-only unless made with the
  CLI's `--write`), sent as a header; or an OAuth access token from the sign-in in [CONNECTORS](CONNECTORS.md).
  A 401 carries `WWW-Authenticate` with
  `resource_metadata` pointing at the RFC 9728 document (`/.well-known/oauth-protected-resource/mcp`), which names
  the connector URL, the authorization server and the two scopes.
- **The nightly window.** A hosted reply from 22:15 to 23:30 market time carries `nightly_window` and
  `nightly_window_reason`, a note and never a refusal (`window.py`). `true`: a pass is running, scheduled or owed, or
  a probe failed. `false`: none of those (a weekend or holiday). Absent outside the hours. Probes:
  `pipeline/nightly_probe.py`. The stdio server leaves the rule to its caller (the skill).
- **nginx.** `location = /mcp` is exact, never a prefix: a redirect to `/mcp/` would strip the Authorization
  header. Buffering is off for event streams. `GET /mcp` answers 405 (there is no server-initiated stream).
- **Transport checks.** The `Host` header must be the origin's host and a browser `Origin`, when sent, must be the
  origin (the SDK's transport security settings).

## Reconnect after a contract change

An MCP client keeps the tool schemas it loaded when it connected. After a tool changes (a new argument, a renamed
field, a new tool), reconnect the server in the client (in Claude Code, `/mcp` then reconnect, or a new session).
The advertised version (`server.VERSION`, pinned in `test_server.py`) changes with the contract: a tool or prompt
added or removed, or a description whose meaning changes, bumps the MINOR. 2.47.0: `get_call` carries `risk_withheld_members`, the companies with both keys that a risk keeps from arming (`ticker` and `effects`: `blocked`, `de_armed`); brief gives `risk_withheld_total`, and `section=members` lists them last with their `reasons`. A `missing` risk line appears only when no company on the card can arm, and names its company. 2.46.0: `get_discovery`'s report carries `business_text_unread`, `grounding_skipped_count` (names past the grounding limit), `fund_no_symbol_count` (matching fund launches with no symbol yet), `tail_unbulleted_count` and `tail_left_out_count`; `section=report` adds their lines (`tail_unbulleted_lines`, `tail_left_out_lines`). 2.45.0: `get_admin_status`'s `price_repairs` carries the last pass's failed automatic adoptions: `auto_adopt_failed` (a count; the rows lead `section=price_repairs`), `auto_adopt_error` and `auto_adopt_unreadable`, each present only when there is one; `price-feed-review` reports them. 2.44.0: `get_admin_status` says what the second read of the previous session's Massive.com file changed: `missing_closes` carries `reread_line`, and a `crosscheck` row carries `first_massive` when that read changed Massive.com's close. 2.43.0: `get_admin_status`'s `missing_closes.crosscheck` judges what Yahoo itself answered: `agree`, `by_quote` (no close, but its last price that day agrees), `one_source`, `no_close`, `massive_unreadable` and `quote_unreadable` join the counts, a row carries `by_quote`, and `filled` is gone. 2.42.0: `get_admin_status` says how many closes the pass stored from Massive.com because Yahoo had none: `missing_closes` carries `filled_line` and `filled_loud`, its `crosscheck` carries `filled` (closes that are Massive.com's own, so not compared), and `nightly_issues` carries `filled_closes`, also a list of `section=nightly_issues`. 2.41.0: `get_playbooks` says what a playbook leaves out: `left_out` (members matched to no company, with `left_out_count` and `left_out_why`) and, on a card, `unmatched_count`, `unpriced_1w_count` and `unpriced_1m_count`, each present only when there is one. 2.40.0: `get_admin_status`'s `nightly_issues` block carries `failed_steps`, the pass's own steps that failed while it carried on, present only when there is one. 2.39.0: `get_admin_status` and `get_onboarding` say when a newer run than the one shown could not be read or saved (`runs_unreadable`, `newer_unreadable`, `unsaved_at`). 2.38.0: `get_admin_status`'s `nightly_issues` block carries `refresh_skipped` (the companies whose fundamentals refresh was skipped because another job held them), also a list of `section=nightly_issues`. 2.37.0: `get_discovery` reads saved Build Studio runs (`GET /build/theses/{id}/runs/{run_id}`), not the Workbench draft: `sub_tier` replaces `status`, `section=candidate` (a ticker, name or CIK) replaces `placement` and `section=unresolved` replaces `ambiguous`; the `card-data-check` prompt reads the Inbox's unresolved names with `get_build_studio`; an argument a tool does not declare is refused as `invalid_arguments` (`asof` alone is let through, and an undated reply says `asof: null`). 2.36.0: `get_extract` and the `card-data-check` prompt send a user to the card's Build tab in Build Studio, not the retired Workbench screen, to ratify purity or flag a shared value. 2.35.0: `get_triage` rows with no dilution pip carry `dilution_read` (`no_data`, `none_live`,
`unmeasured`), and Build Studio candidates carry it too. 2.34.0: the steward prompt `predecessor-research`
([SUCCESSION](SUCCESSION.md)). 2.33.0: `get_shared_facts`'s default
queue read carries `share_audit` (the scheduled share-count audit's header: when it ran and its counts), with
`section=audit_must_see` listing the values that may show a wrong number (the owed first, each with why one is not
owed), and `section_counts.audit_must_see` (owed) and `audit_must_see_listed`
([VALUE_FLAGS](VALUE_FLAGS.md)). 2.32.0: `get_shared_facts` lists audit findings on a value since replaced
(`superseded_findings` on a row and in `section_counts`, `section=superseded_findings`), and `open_findings` counts
only findings on the value shown now ([VALUE_FLAGS](VALUE_FLAGS.md)). 2.31.0: `get_admin_status` carries the
standing `nightly_issues` block and the quiet `fundamentals_no_sec_facts` count, paged in full with
`section=nightly_issues` and `section=no_sec_facts` ([ADMIN](ADMIN.md)). 2.30.0: `get_discovery`'s report carries `organize_truncated` (the organize call was cut off at the
token limit; every name is kept, the missed ones under Discovered), and its `tail_sweep` may read `truncated` or
`busy` ([DISCOVERY](DISCOVERY.md)). 2.29.0: a `get_admin_status`
predecessor row carries `latest_exit_filing` and `reporting_after_exit`; an exit form the company kept reporting
after (under a listed ticker) is not wrong direction ([ADMIN](ADMIN.md)). 2.28.0: `cash-burn-research` counts
unrestricted term deposits and CDs the filed numbers prove, never pledged or restricted ones, and leaves a SPAC
flagged as on the runway-does-not-apply list, not a gap. 2.27.0: `get_shared_facts`' `section_counts` adds `facts`
(each company waiting on anything but cash and burn, once), and a user's flag or audit finding counts under the
value it is about ([ADMIN_FACTS](ADMIN_FACTS.md)). 2.26.0: the steward prompt `cash-burn-research`
([AGENT_STEWARD](AGENT_STEWARD.md)). 2.25.0: a `get_splits` row the steward
decided carries `needs_attention` when newer evidence goes against it ([ADMIN](ADMIN.md), "Splits"). 2.24.0:
`get_admin_status` counts the predecessor-link rows apart (`predecessor` = owed, `predecessor_quiet`, `predecessor_acknowledged`,
`predecessor_wrong_direction`, `predecessor_linked_rows`), and each row carries its relevance fields
([ADMIN](ADMIN.md), "Price feed repairs"). 2.23.0: `get_filing_text`, `share-count-research` and `splits`
([AGENT_STEWARD](AGENT_STEWARD.md)).

## Who can do what

| Action | Who | Enforced by |
|---|---|---|
| The 19 `read` tools (`get_recipe` included) and 7 prompts | anyone signed in (session, token or OAuth app), on their own workspace | the API gate; `server.SCOPES` |
| The 6 steward tools, the 7 steward prompts and their recipes | the steward, or an app the steward granted `steward` | the registry (`SCOPES`, `prompt_held`), the OAuth role cap, `require_super_admin` |
| Mint an MCP token (read-only) | the user (Settings > Agents) or the operator (CLI) | `/account/tokens`; `pipeline.users` |
| Read prod from a builder agent | nobody | `.agents/roles/builder.md` (compiled to `.agents/agents/builder.md` and `.claude/agents/builder.md`) |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_PUBLIC_ORIGIN` | `domain/settings.py` `public_origin` | yes (backend) |
| `ALPHADECK_MCP_COMMAND` | `.mcp.json` (the user's environment) | no |
| `ALPHADECK_MCP_TOKEN` | `agent_tools/client.py` (the user's environment) | no |
| `ALPHADECK_MCP_BACKEND_BASE` | `agent_tools/server.py` (the stdio default base) | no |

## Tests

`backend/tests/agent_tools/`: `test_views.py` (shape and budget per view, every cursor walked), `test_server.py`
(the SDK client in-process against a fake API, one real stdio subprocess, the counts per scope, the version pin),
`test_dashboards.py`, `test_research.py`, `test_admin_views.py`, `test_filing_text.py`, `test_indicator_views.py` (the two indicator tools), `test_recipe.py` (every recipe equals its prompt,
the index per scope, the largest reply), `test_contract.py` (every registered contract),
`test_resolve.py`, `test_client.py`, one test per prompt's call plan through the real stdio client
(`test_card_data_check.py` also guards that no prompt says to ratify a share count or cash), `test_skill.py`,
`test_principal.py` (the scope gate, the stdio principal, the window, and grep guards: no tenant, no `db` or
`repositories` import) and `test_hosted.py` (the endpoint against the real API and database: two users and a
steward, the 401 shapes, the RFC 9728 document, interleaved calls, no redirect). Fixtures are synthetic
(`Thesis 01`, `TK01`).

## Known limits

- `get_extract` spends a plain user's daily extract allowance through a GET route ([AUTH](AUTH.md) "The cookie and
  CSRF").
- One `ALPHADECK_MCP_TOKEN` serves both stdio servers, so it reads one stack at a time.
- A running client keeps stale schemas until it reconnects.

## Related

[CONNECTORS](CONNECTORS.md) (OAuth), [AUTH](AUTH.md) (tokens, the gate), [SECURITY](SECURITY.md) (TLS),
[PLATFORM_VALUES](PLATFORM_VALUES.md) (shared values), `.agents/skills/alphadeck-agent/SKILL.md`.
