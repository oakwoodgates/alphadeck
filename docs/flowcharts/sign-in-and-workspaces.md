# Sign-in and workspaces flowchart

> **Code changed since last check** (verified 2026-12-29). Changed since then: `backend/repositories/thesis_repo.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

How a request is tied to a person and a workspace, traced from the code: sign-in and the session cookie, the gate every router sits behind and its four principals, the OAuth sign-in that connects an AI client to `/mcp`, the user and steward roles, the request's workspace and the two tenant scopes every read names, the workspace caps, the daily allowances and what spends a unit, and the rules that keep one workspace's data out of another's reply. Read this companion beside the interactive chart, [sign-in-and-workspaces.html](./sign-in-and-workspaces.html); the owning docs are `docs/AUTH.md`, `docs/CONNECTORS.md`, `docs/TENANT_SCOPES.md` and `docs/SECURITY.md`.

In one line: one gate turns a cookie or a bearer into a caller with a role, scopes and a workspace; every read then names one tenant, the shared data or the caller's own workspace, and another workspace's card is a 404.

What each screen then reads with that caller is the `views-and-decisions` chart.

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [sign-in-and-workspaces.html](./sign-in-and-workspaces.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

How a request is tied to a person and a workspace. A browser signs in with an email and password and gets a server-side session behind an HttpOnly cookie; a script or an AI client carries a bearer: a personal token, an OAuth access token minted through the connector's consent page, or the operator's system token. One gate on every router (`require_user`) turns the credential into a caller with a role, its scopes and its workspace, refusing anything a read-only bearer may not do. Every read then names one tenant: DATA, the one shared platform tenant, or WORKSPACE, the caller's own. Another workspace's card is a 404, never a 403. Steward routes add the role, the Users tab a browser session too. A route that starts a live fetch spends a unit of the caller's daily allowance, and adding a card, company or term is held to the workspace's caps. Errors, caches and the agent tools' replies each carry one workspace's data only.

- `user_session`, `api_token` and the `oauth_*` rows, each holding only a hash of its secret; the `alphadeck_session` cookie.
- A `CurrentUser` on every request: id, role (capped for a restricted bearer), scopes, workspace and principal kind.
- `user_action_count` (one row per user, action and market day) and the 429 or 409 refusals of the allowances and caps.
- Four principals: A browser session, a personal token (full or read-only), an OAuth access token, the system token; else 401
- Restricted bearer: A read-only personal token or any OAuth token: GET, HEAD and OPTIONS only, never the account routes
- Two scopes: DATA (one shared tenant) and WORKSPACE (one per user); every read names exactly one
- Spends a unit: Extract, holdings, chain draft, term runs, a value flag, and each new name the fast lane loads; never the system principal, nor a steward in a browser or with a full token (a steward's bearer without `steward` is counted)
- Invariants: #4 Deferential on the thesis, #5 Advisory only, #6 Explainability, #9 Recall is sacred, #12 Two tenant scopes, WB#1 Reversibility

## Path

- **1. Signing In** (app/routers/auth.py::login · app/auth.py::begin_attempt · verify_password · create_session)
  - `LOGIN` Email and Password: One of the two open API routes (with `GET /health`); the OAuth server's routes are outside the gate too and check the client themselves.
  - `D_THROTTLE` Address Paused or at Its Limit?: Failed sign-ins are counted per client address (an IPv6 caller by its /64), whatever email is typed.
  - `THROTTLED` Too Many Sign-In Attempts: The pause that a failure starts is reported once to the steward's issue log by the account's id, or as an unknown address; never the typed text.
  - `D_PAIR` Right Pair, Account Enabled?: The email is matched case-insensitively.
  - `BADPAIR` "wrong email or password": The same answer whichever it was; the attempt is counted against the address.
  - `SESSION` user_session and the Cookie: A random 256-bit token; only its sha256 is stored, with an idle expiry (`ALPHADECK_SESSION_IDLE_DAYS`).
- **2. The Gate on Every Request** (app/auth.py::require_user · _session_user · _token_user · _oauth_user · restricted_may · system_may)
  - `REQ` A Request Reaches the API: Every router is mounted behind the gate on the router itself (the steward routers behind `require_super_admin`), so a request with no credential answers 401 before any parameter is read.
  - `D_COOKIE` Live Session Cookie?: The cookie's hash must name a session that is not revoked or expired, of a user who is not disabled.
  - `SLIDE` The Idle Deadline Slides: A used session's `last_seen_at` and expiry move forward; the middleware re-issues the identical cookie with the fresh lifetime on that response (never on a 401).
  - `UNAUTH` Sign In Required: No cookie and no bearer, or a bearer that matches nothing.
  - `D_BEARER` Which Bearer Is It?: In order: a live personal `api_token` (by hash), a live OAuth access token (token, grant, user and client all active), then the operator's system token (constant-time compare).
  - `SYSTEM` The System Principal: A `CurrentUser` like any caller (`SYSTEM_USER`, principal `system`): a fixed nil id with a plain user's role and no workspace of its own.
  - `CALLER` CurrentUser: A session or a full token holds its role's scopes (`read`, plus `steward` for a super admin).
  - `D_RESTRICT` May This Bearer Do This?: Every OAuth token and every read-only personal token (all Settings tokens, the CLI's default) is restricted: never `/account/*` or `/auth/change-password`, and any method but GET, HEAD or OPTIONS needs a `write` scope, which no restricted bearer can hold, so it is refused.
  - `FORBID_R` Not for This Bearer: The bearer is known but the request is outside what it may do; nothing runs.
- **3. OAuth for the MCP Connector** (app/oauth/server.py · provider.py · store.py · app/routers/oauth_consent.py · agent_tools/hosted.py)
  - `AUTHZ` An App Starts a Sign-In: An AI client finds the server from the `/mcp` resource document and the RFC 8414 metadata, then sends the user's browser to `/authorize` with PKCE, a state and the resource.
  - `D_AUTHZ` Well-Formed and Within Limits?: Bounded field lengths; the resource must be this server's `/mcp` (a missing one is bound to it); new sign-in requests per address per hour and in total per hour.
  - `AUTHZ_NO` invalid_request, invalid_target or Try Later: Nothing is stored.
  - `CONSENT` Allow or Deny: Only a signed-in browser can answer, so no bearer and no app approves its own request.
  - `DENY` access_denied: The decision is recorded on the consent row; no grant and no code.
  - `GRANT` One Grant, One Single-Use Code: One live grant per user and app; a later consent replaces its scopes, and a narrower one revokes over-scoped access tokens.
  - `TOKEN` The Code for Tokens: The SDK checks the client and the PKCE verifier; the code is used under a row lock.
  - `ROTATE` Refresh Rotates; Replay Revokes: A refresh token works once and names its successor; one presented again revokes the whole grant.
  - `MCP_EP` Bearer Checked by the API's Own Gate: `/mcp` is mounted outside the routers' gate; its verifier asks that gate in-process, so the endpoint accepts a bearer only when the gate does, and an OAuth token only when it was issued for this `/mcp` (its stored resource).
- **4. Roles: User and Steward** (app/auth.py::require_super_admin · require_steward_session · app/main.py)
  - `ROLE` user or super_admin (the steward): Set on the Users tab or with the operator's CLI, effective on the next request.
  - `D_STEWARD` Steward Route: Is the Caller One?: Asked only on a steward route; any other route goes on to the workspace.
  - `FORBID_S` "stewards only": The frontend only hides what a role cannot use; every refusal is the backend's.
  - `STEWARD_OK` Admin Readouts and Shared-Data Writes: Steward routes read and write the shared data tenant.
  - `D_USERS` Users Tab: A Steward in a Browser?: The account list carries every user's email, so even a steward's full token is refused: only a steward's browser session reads or changes accounts.
  - `FORBID_U` Accounts From a Browser Only: No agent or script manages accounts; another user's password, tokens and the OAuth clients stay with the operator's CLI.
- **5. The Workspace and the Two Tenant Scopes** (app/deps.py · domain/scopes.py · app/workspace_caps.py)
  - `WS` get_workspace: Any user's request reads and writes the caller's `workspace_id`; a workspace header from a user is ignored.
  - `OWN` Thesis in This Workspace?: The one ownership choke point for every `/{thesis_id}` route.
  - `NF` "thesis not found": Another workspace's card reads exactly like one that does not exist.
  - `SCOPE` Every Read Names One Tenant: Every table with `tenant_id` is in `SCOPE_OF`; `tenants_for` returns the data tenant for a DATA table and the workspace for a WORKSPACE table, never both.
  - `DATA` Platform Data: The company master, every ingested fact, splits and ticker history, the platform values (share counts, cash and burn, company catalysts) and their workflow.
  - `WSROWS` One User's Rows: The cards, their baskets and lists, the call of record, decisions, editions, the card's counting catalysts, term mentions and purity (a user's own judgment).
  - `ANY` WORKSPACE_ANY: The nightly's walk, the editions job, the repair and backfill CLIs and the replay harness read every workspace's cards with this sentinel.
  - `CAPS` Add Past a Workspace Cap?: Under a per-workspace lock, a request is refused only when a count would end above its cap and above where it was, so a workspace over a cap can still read, edit and remove.
  - `CAPS_NO` A Sentence Naming the Count and the Limit: The user reads what to archive or remove first.
- **6. Allowances and the Output Rules** (app/allowance.py · app/errors.py · agent_tools/client.py)
  - `FETCH` Spend One Allowance Unit: Extract (a GET route), a Build Studio discovery run (`chain_draft`) and a blueprint draft (`term_run`) carry the charge as a dependency; extract checks ownership first (`require_own_security`: the company is on one of the caller's cards).
  - `D_EXEMPT` Steward or System Principal?: Uses the caller's role after a bearer's cap: a steward signed in through the browser or a full token is not counted; through a bearer without `steward` they are.
  - `FREE` Not Counted: Nothing is written to the counts.
  - `COUNT` user_action_count: One upsert that adds the units only while the total stays within the day's limit, so racing requests cannot pass it.
  - `D_UNITS` Units Left Today?: The check is the upsert itself (`take`): the limit per user, action and market day comes from settings; a limit of 0 takes nothing and passes; a request for more units than a non-zero limit is refused without a write.
  - `OVER` "Daily allowance reached": Nothing is fetched.
  - `ERRORS` A Fixed Sentence and a Reference: An unhandled failure answers a fixed sentence and an 8-character reference; the exception is logged under it.
  - `OUTPUT` What Keeps a Reply to Its Owner: Card reads name the caller's workspace; another workspace's card is a 404; the call cache key carries the card's workspace and the dashboard cache key the caller's; a user's Slack delivery status shows only on their own Settings page.
  - `MCPOUT` Each Reply Rides Its Caller's Bearer: The hosted server serves many callers, but each request carries its own verified bearer and principal, and every tool GETs the API in-process with that bearer, so a reply is that user's workspace only.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Throttle | Failures in the window plus attempts in flight reach the limit for the address | 429 | `D_THROTTLE` |
| Pair | Known email, matching password, account enabled | Session and cookie, else 401 | `D_PAIR` |
| Credential | Live session cookie; else a personal token, an OAuth token, the system token | A caller, else 401 | `D_COOKIE` |
| Restricted bearer | Account route, or any method but GET, HEAD or OPTIONS | 403, else continue | `D_RESTRICT` |
| System token | GET under /dashboards/, /clock or /health | SYSTEM_USER, else 403 | `SYSTEM` |
| Authorize | Bounded fields, this /mcp as resource, under both hourly limits | Pending consent, else an error redirect | `D_AUTHZ` |
| Consent | A browser session; Allow or Deny | Grant and code (scopes capped by role), or access_denied | `CONSENT` |
| Steward route | Capped role is super_admin | Continue, else 403 | `D_STEWARD` |
| Users tab | A steward in a browser session | Continue, else 403 | `D_USERS` |
| Ownership | The thesis is in the request's workspace | Continue, else 404 | `OWN` |
| Caps | A count would end above its cap and above where it was | 409 before any write | `CAPS` |
| Units | Not exempt, and the upsert stays within the day's limit | Counted, else 429 | `D_UNITS` |

## Scenarios

1. A user signs in and opens the Board: `LOGIN -> D_THROTTLE [attempt reserved] -> D_PAIR [yes] -> SESSION [cookie on the next request] -> REQ -> D_COOKIE [yes] -> SLIDE [session user] -> CALLER [workspace_id] -> WS`
2. Repeated wrong passwords from one address: `LOGIN -> D_THROTTLE [attempt reserved] -> D_PAIR [no: counted] -> BADPAIR -> THROTTLED`
3. A user connects an AI client through OAuth: `AUTHZ -> D_AUTHZ [pending consent] -> CONSENT [allow] -> GRANT [code + verifier] -> TOKEN [access token as bearer] -> MCP_EP [same gate] -> D_BEARER [personal or OAuth (a full token passes)] -> D_RESTRICT [yes] -> CALLER`
4. A read-only token tries to write: `REQ -> D_COOKIE [no] -> D_BEARER [personal or OAuth (a full token passes)] -> D_RESTRICT [no] -> FORBID_R`
5. A user opens another workspace's card: `CALLER [workspace_id] -> WS [/{thesis_id}] -> OWN [no] -> NF`
6. The cron warms one workspace's dashboards: `REQ -> D_COOKIE [no] -> D_BEARER [system token] -> SYSTEM [names one in a header] -> WS`
7. A plain user runs out of extracts: `FETCH -> D_EXEMPT [no] -> D_UNITS [no] -> OVER`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Sign-in, sign-out, who am I, change password | `backend/app/routers/auth.py` | `login, logout, me, change_password` | `LOGIN` |
| The gate, sessions, tokens, throttles, roles | `backend/app/auth.py` | `require_user, require_super_admin, require_steward_session, restricted_may, system_may, capped_role, create_session, set_password, confirm_caller, begin_attempt` | `D_BEARER` |
| The sliding cookie | `backend/app/session_cookie.py` | `SlidingSessionCookie` | `SLIDE` |
| The caller's address and the throttles | `backend/app/client_address.py, backend/app/throttle.py` | `client_address, FailureLockout, SlidingWindow` | `D_THROTTLE` |
| Authorization server routes and provider | `backend/app/oauth/server.py, backend/app/oauth/provider.py` | `build_oauth_routes, mount_oauth, AlphaDeckAuthProvider` | `D_AUTHZ` |
| OAuth tables | `backend/app/oauth/store.py` | `grantable, decide_consent, upsert_grant, use_code, issue_tokens, rotate_refresh, revoke_grant, revoke_user_grants, gate_lookup` | `GRANT` |
| The consent page | `backend/app/routers/oauth_consent.py` | `get_consent, decide_consent` | `CONSENT` |
| The hosted endpoint's verifier | `backend/agent_tools/hosted.py` | `MeVerifier, build_hosted` | `MCP_EP` |
| Workspace and ownership | `backend/app/deps.py` | `get_workspace, get_thesis_or_404` | `WS` |
| The two scopes | `backend/domain/scopes.py` | `SCOPE_OF, UNSCOPED_TABLES, tenants_for, require_write_tenant, workspace_filter, WORKSPACE_ANY, assert_data_tenant` | `SCOPE` |
| Workspace caps | `backend/app/workspace_caps.py` | `check, refused` | `CAPS` |
| Daily allowances | `backend/app/allowance.py` | `charge, exempt, take, consume, limit_for` | `D_UNITS` |
| Error contract | `backend/app/errors.py` | `install, fail, note_caller, message` | `ERRORS` |
| Accounts | `backend/app/routers/admin_users.py, backend/pipeline/users.py` | `list_users, create_user, set_role` | `D_USERS` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| `POST /auth/login` | Anyone (open) | the throttle; `login` |
| `GET /health` | Anyone (open) | mounted on the app, outside the routers' gate |
| Every other API router | A signed-in caller | `require_user` on the router (`app/main.py`) |
| `/account/*`, `POST /auth/change-password` | A browser session or a full token | `restricted_may`; the routes' own check |
| `GET`, `POST /oauth/consent/{id}` | A browser session only | `require_session` |
| `/authorize`, `/token`, `/revoke`, `/register` | An OAuth client (self-authenticated) | the SDK handlers; `AlphaDeckAuthProvider` |
| Admin, `/admin/*`, `/backtest/*` | A steward (capped role) | `require_super_admin` |
| The Users tab | A steward's browser session | `require_steward_session` |
| `python -m pipeline.users` | The operator, in the backend container | the shell |

## Settings

| Setting or flag | Owner | Read by |
|---|---|---|
| `ALPHADECK_COOKIE_SECURE`, `ALPHADECK_SESSION_IDLE_DAYS` | Operator, compose env | `session_cookie_header`, `create_session`, `_session_user` |
| `ALPHADECK_LOGIN_MAX_FAILURES`, `_WINDOW_S`, `_LOCKOUT_S` | Operator, compose env | The sign-in and change-password throttles |
| `ALPHADECK_PASSWORD_CHECK_CONCURRENCY`, `_WAIT_S` | Operator, compose env | `password_check_slot` |
| `ALPHADECK_SYSTEM_TOKEN` | Operator, compose env (backend and cron) | `require_user`; the cron warm-up |
| `ALPHADECK_PUBLIC_ORIGIN`, `ALPHADECK_OAUTH_DYNAMIC_REGISTRATION` | Operator, compose env | Whether `/mcp` and the OAuth server mount; `/register` |
| `ALPHADECK_OAUTH_AUTHORIZE_PER_ADDRESS_HOUR`, `_PER_HOUR` | Operator, compose env | `AlphaDeckAuthProvider.authorize` |
| `ALPHADECK_ALLOWANCE_<ACTION>_PER_DAY` | Operator, compose env | `allowance.limit_for` |
| `ALPHADECK_WORKSPACE_CAP_<CAP>_DEFAULT`; `tenant.cap_*` | Operator; the Users tab | `pipeline.users create`; `workspace_caps.check` |

## Known limits

- The sign-in throttle and the password-check slots are in-process: they hold for the one API worker the image runs.
- The allowance exemption uses the bearer-capped role: a steward reading through a token without `steward` is counted like a plain user.
- Isolation is the scope map plus tests, not row-level security.

## Acceptance questions

1. An unknown email and a wrong password: do they answer differently?
2. Can a read-only token from the Settings page log a decision?
3. Can an AI client approve its own OAuth request?
4. A plain user opens another workspace's card by id. What comes back?
5. Which read decides the tenant a table is read under?
6. Does a steward spend allowance units?

## Related

- Interactive flowchart: [sign-in-and-workspaces.html](./sign-in-and-workspaces.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Sibling chart: the `views-and-decisions` chart (what each screen reads with this caller)
- Owning repo docs: `docs/AUTH.md`, `docs/CONNECTORS.md`, `docs/TENANT_SCOPES.md`, `docs/SECURITY.md`, `docs/AGENT_TOOLS.md`
