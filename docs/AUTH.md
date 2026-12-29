# Auth

Who may call the API and what each caller may do: the four ways the gate recognizes a caller, the sign-in rules,
the routes a user manages their own account with, the steward-only surface, the per-user daily allowances, the
per-workspace caps, the Admin Users tab, the user CLI and the nightly prune of sign-in rows. Read it before you add a route, a role
check, a setting a user can spend, or a sign-in table. Errors and request limits are in [SECURITY](SECURITY.md);
the OAuth sign-in for AI clients is in [CONNECTORS](CONNECTORS.md); what a workspace is, in
[TENANT_SCOPES](TENANT_SCOPES.md).

## Code

| Piece | Module |
|---|---|
| The gate (`require_user`, `require_super_admin`), sessions, tokens, password checks | `backend/app/auth.py` |
| `/auth` routes | `backend/app/routers/auth.py` |
| `/account` routes (the Settings page) | `backend/app/routers/account.py` |
| OAuth consent routes and the authorization server | `backend/app/routers/oauth_consent.py`, `backend/app/oauth/` |
| Daily allowances | `backend/app/allowance.py` |
| Workspace caps | `backend/app/workspace_caps.py` |
| The user CLI | `backend/pipeline/users.py` |
| The Users tab's routes (`/admin/users`, `/admin/workspaces/{id}/caps`) | `backend/app/routers/admin_users.py` |
| The prune | `backend/db/housekeeping.py` |
| Tables | migrations `0077_auth.sql`, `0079_user_meta.sql`, `0080_oauth.sql`, `0084_user_action_count.sql`; the caps columns in 0203; `api_token.scopes` in 0214; `0223_account_audit.sql` |

`app_user` holds the email (unique case-insensitively), the argon2id password hash, the role (`user` or
`super_admin`, the steward), the workspace and `disabled_at`. `user_session` and `api_token` hold the sha256 of a
`secrets.token_urlsafe(32)` token, never the token, so a read of these tables cannot be replayed as a credential.
`api_token.scopes` NULL is a full token; set, the token can only read, with those scopes.
`user_meta` holds a user's preferences (today the Slack webhook); nothing in it rides into `/auth/me`. The
`oauth_*` tables are described in [CONNECTORS](CONNECTORS.md). `account_audit` holds one append-only row per
account write made on the Users tab ("The Users tab" below).

Request paths never delete a sign-in row: sign-out, revocation and disabling stamp a column, and re-enabling clears
it. The nightly prune deletes expired rows ("Housekeeping" below).

## How it works

### The four principals

`require_user` is mounted on every router in `app/main.py`, on the router itself, so a request with no credential
answers 401 before any parameter is validated. It tries, in order:

| Principal | Credential | What it may do |
|---|---|---|
| `session` | the `alphadeck_session` cookie of a live session | everything the user's role allows; the idle expiry (30 days) slides forward on use, for the server-side row and the browser's cookie alike |
| `token` | `Authorization: Bearer <token>` matching an unrevoked `api_token` | a full token (stored `scopes` NULL; only the CLI's `--write` mints one): the same. A read-only token (stored `scopes`: every Settings token, the CLI's default, every token older than migration 0214) follows the `oauth` rules with its own scopes, 403 "this token can only read". Used by the MCP agent tools, the deploy script's probes and curl |
| `oauth` | a bearer matching a live OAuth access token | read only: any method but `GET`, `HEAD` or `OPTIONS` is 403 (no token carries `write`); the role is `super_admin` only when the user is one and the token carries `steward`; never `/account/*` or `/auth/change-password` (`auth.restricted_may`, shared with a read-only token) |
| `system` | the `ALPHADECK_SYSTEM_TOKEN` secret (constant-time compare) | `GET` under `/dashboards/`, `/clock` and `/health` only, else 403 (`auth.system_may`); with the `X-Alphadeck-Workspace` header it reads ANY workspace's dashboards (`deps.get_workspace`), and the token has no expiry and rotates only by changing the env value; the cron's dashboard warm-up uses it, and with it unset the warm-up prints one line and exits 1 |

Else 401. The gate reads `disabled_at` and the role on every request, so disabling a user, revoking a token and a
role change all take effect on the next request. `last_seen_at` and `last_used_at` are written at most every five
minutes. `require_super_admin` is `require_user` plus the role, else 403. `require_steward_session` is that plus
the `session` principal, else 403 (the Users tab).

Open routes: `GET /health` and `POST /auth/login`. `/docs`, `/redoc` and `/openapi.json` sit behind
`require_user`. When `ALPHADECK_PUBLIC_ORIGIN` is set, `app/main.py` also mounts, outside the gate, the hosted
`/mcp` endpoint with its RFC 9728 document and the OAuth authorization server: its RFC 8414 document, `/authorize`,
`/token` and `/revoke`, plus `/register` only when `ALPHADECK_OAUTH_DYNAMIC_REGISTRATION` is on. Each
authenticates its own way; none reads workspace data without a user's token ([CONNECTORS](CONNECTORS.md)).

### Sign-in protections

- An unknown email, a wrong password and a disabled account get the same 401, and an unknown email still spends one
  argon2 verify, so timing does not reveal who has an account.
- Failed sign-ins are counted per client address, whatever email was typed (`auth.throttle_key`; the address
  comes from `app/client_address.py`, [SECURITY](SECURITY.md) "The caller's address"). Past the limit the address
  gets 429 for a short pause. A success does not reset the count: otherwise an attacker holding one account could
  keep guessing between sign-ins.
- An attempt takes its place under the limit before the password is checked and gives it back unless the check
  fails (`throttle.FailureLockout`), so requests fired at once get no more guesses than the limit. A burst of
  honest sign-ins from one address can see a 429 while the others are still being checked.
- A wrong current password at `POST /auth/change-password` is counted the same way, with the same `login_*`
  settings, per user and client address together (`auth.password_change_key`): past the limit that pair gets 429
  for the same short pause. Per user alone, whoever holds a stolen session could keep the owner from changing
  the password, which is how the owner ends that session. The cost: a thief who can change address gets the
  limit again from each one.
- Only a few argon2 checks run at once (`auth.password_check_slot`, sign-in and change-password alike); a check
  that finds no slot in time answers 503 with `Retry-After`, and a 503 never counts as a failure. The throttles
  and the slots are in-process (one API worker).
- A new password has at least `auth.MIN_PASSWORD_LEN` characters. Changing it signs out every other session and
  ends every API token and connected app of the user in the same transaction (`auth.set_password`, for the route
  and the CLI reset alike); the user makes them again. It holds the user's row lock, under which a new token or a
  consent checks its caller again (`auth.confirm_caller`), so one in progress is ended or refused. After a
  steward's change, mint `ALPHADECK_OPS_TOKEN` again: `scripts/deploy.sh` refuses until then.
  `backend/tests/app/test_password_change_ends_access.py` pins it.
- The steward's issue log counts access events (`app/access_issues.py`): a pause or OAuth limit when it trips, a
  bearer refused at `/mcp` and why, a failed `/token` request by error code, an unanswerable consent, and a
  password reset or account disable or enable. A report names the account's id or "unknown address"; never typed
  text, a token or the client address. It only enqueues, on one path for known and unknown addresses; one row per
  issue an hour bounds the table. A refused `/mcp` bearer queues only its sha256; a worker looks it up (a token
  bucket: 5, then one per 15 s) and reports per reason and user at the 1st, 10th, 100th and the hour's total.
  Lost reports show as a fact.

### The cookie and CSRF

`alphadeck_session` is `HttpOnly; SameSite=Lax; Path=/`, plus `Secure` when `ALPHADECK_COOKIE_SECURE` is true (the
default; the dev overlay sets it false). Current Chrome and Firefox keep a `Secure` cookie on `http://localhost`;
if sign-in succeeds and the next page asks again, the browser dropped the cookie, and on a plain-http host other
than localhost the setting must be false. The frontend keeps no credential in browser storage.

There is no CSRF token. SameSite=Lax keeps the cookie off cross-site POSTs, and the API reads JSON bodies only: a
cross-site form cannot send `application/json` without a preflight the API never grants. One GET route does write:
`GET /workbench/securities/{id}/extract` charges the caller's daily allowance (one `user_action_count` upsert) before
it fetches. A cross-site top-level navigation carries a Lax cookie, so another site can spend a signed-in user's
extract units; it reads and changes nothing else.

## The routes

Every `/account` route acts on the caller's own rows (no user id in a path) and refuses the system token, an
`oauth` principal and a read-only token (403).

| Route | Who | Notes |
|---|---|---|
| `POST /auth/login` | anyone | sets the cookie; the protections above |
| `POST /auth/logout`, `GET /auth/me` | anyone signed in | `/auth/me` adds a `token` object (principal, client id, scopes, an OAuth token's resource) for a bearer, and `account_role`, the account's own role beside the bearer's capped `role`; the hosted `/mcp` endpoint reads it |
| `POST /auth/change-password` | a session or a full personal token | ends the user's other sessions, API tokens and connected apps; 400 on a wrong current password, 429 after too many |
| `PUT /account/profile` | the user | display name and email; an email change, case included, needs `current_password` (else 400; a wrong one counts as at change-password); 409 on another user's email |
| `GET`, `PUT`, `DELETE /account/notifications/slack-webhook`; `POST .../test` | the user | the URL is write-only (a webhook URL is a credential) and must be a Slack hooks URL; the test posts one line through the real path |
| `GET /account/agents` | the user | whether the install is hosted, the connector URL, whether OAuth is mounted |
| `GET`, `POST /account/tokens`; `DELETE /account/tokens/{id}` | the user | a new token is in the create reply only and can only read (the user's role scopes); at most `account.MAX_LIVE_TOKENS` live; another user's id is 404, never 403 |
| `GET /account/connections`; `DELETE /account/connections/{id}` | the user | the apps connected through OAuth; a disconnect stops every token under the grant |
| `GET`, `POST /oauth/consent/{id}` | a browser session only | 403 for any bearer, so no app approves its own request ([CONNECTORS](CONNECTORS.md)) |
| `GET`, `POST /admin/users`; `POST /admin/users/{id}/disable`, `/enable`, `/role`; `POST /admin/workspaces/{id}/caps` | a steward's browser session only | "The Users tab" below |

`backend/tests/app/test_account.py` and `test_account_tokens.py` pin the `/account` rules.

## The Settings page

`/settings/<tab>` holds Profile (name, email, password), Notifications (the user's own Slack webhook) and Agents
(the connector URL when hosted, the user's access tokens, the connected apps). The tabs come from one registry,
`frontend/src/settings/registry.ts`: a new tab is one folder and one entry. It is reached from the user menu. The
OAuth consent page sits inside the signed-in shell; a signed-out visitor goes through `/login?next=...` and comes
back (`frontend/src/auth/next.ts` honors that one path shape only). The webhook receives the pushes for the user's
workspace and the nightly digest, never the ops pages ([FEED_LOOP](FEED_LOOP.md) step 3).

With a webhook set, the Notifications tab says how the last message to it went, from `user_meta`'s
`slack_last_*` columns (migration 0239) carried on `GET /account/notifications/slack-webhook`:

| Last attempt | The line under "Slack webhook set on <date>." | Then |
|---|---|---|
| None yet | "No message has been sent to this webhook yet." (muted) | nothing |
| Delivered | "Last message delivered on <date> (<kind>)." | nothing |
| Not delivered | "Last message not delivered on <date>: <what Slack answered> (<kind>)." (error text) | one muted line of advice |

The kind is "an armed call", "the nightly digest" or "a test message". The advice fits the failure: a 403, 404 or
410 reads "Slack no longer accepts this webhook. Replace it, then send a test message."; another 4xx says Slack
refused the message and to replace the webhook if it happens again; a timeout, a connection failure, a 429 or a
5xx says Slack could not be reached or answered that status and that the next message will try again. Each ends
"The last message that did arrive was on <date>." when one ever did. The words live in
`frontend/src/settings/notifications/delivery.ts`.

Only the newest attempt and the time of the last success are kept, updated in place: operational state, not a
fact. The stored detail is a class only (`http_<status>`, `timeout`, `connection_failed`, `error`; a CHECK refuses
anything else), never the URL, Slack's words or the message. Saving a different URL or removing it clears the
record; saving the same URL keeps it. The test message, each armed-call push and each digest to the user's own
webhook write it ([FEED_LOOP](FEED_LOOP.md), "Notifications").

The page stays quiet: no banners. Its one mark is on the Notifications tab label: a "!" in the error color, named
and titled "last Slack message was not delivered", shown on every Settings tab only while a webhook is set and its
last delivery failed, the transient failures included (the next delivered message clears it). It is an error
mark, never a count. It reads the tab's own status query, and it clears when a later message or a test is
delivered, or the webhook is replaced or removed. The main navigation does not show it. The steward's Issues tab
lists a user whose last delivery failed, and counts every lost message by kind without naming whose
([ADMIN](ADMIN.md), "Issues").
The Agents tab's Access column names each token's scopes: `read`, `read steward`, or `full access` (CLI `--write`).

## Who can do what

The backend enforces every row; the frontend only hides what a role cannot use.

| Surface | Plain user | Steward | Enforced by |
|---|---|---|---|
| Board, Workbench, Scoreboard, dashboards, radar, decisions | own workspace | own workspace | `require_user`, `app.deps.get_workspace` |
| Admin and every `/admin/*` route; `/backtest/*` | 403 (nav hidden) | yes | `require_super_admin` on the router (`app/main.py`) |
| The flag explainer (`facts/explain`) | 403 | yes | `require_super_admin` on the route |
| A fund attach that creates a master row (`POST /radar/funds/attach`) | 403 for a fund not yet in the master | yes | the steward check in `fund_radar._resolve_fund` |
| Share count or cash/burn on `POST /workbench/facts` | 403 | yes, to the data tenant | the route's steward check |
| Purity on `POST /workbench/facts` | own workspace | own workspace | `get_workspace` |
| Extract | own cards only, within the allowance; the purity candidate only | any company, uncounted, all three candidates | `require_own_security`, `allowance.charge` |
| Discovery runs, blueprint drafts | within the allowance | uncounted | `allowance.charge` |
| A flag on a shared value (`/value-flags`) | own cards only, one open flag per value, within the allowance | 403 on raise and withdraw; closes and reopens flags on Admin | `routers/value_flags.py` ([VALUE_FLAGS](VALUE_FLAGS.md)) |
| Add a fund or a SPAC to a card (`/radar/funds/attach`, `/radar/spac/attach`) | a fund must already be in the company list (else 404, nothing written); within the caps | may also add the fund to the company list | the route; `workspace_caps.check` |
| Accounts, roles, caps | own profile, password, webhook, tokens and apps | creates, disables, enables, sets a role and sets caps on the Users tab, from a browser session only | `require_steward_session` on the router; the operator's CLI does the same |
| Another user's password and tokens, OAuth clients | no | no route | the operator's CLI below only |

**No user-authored writes to the shared company master.** Only a steward adds or changes a `security_master` row.
A ticker typed into a fund route passes the `securities/symbols.py` pattern before it reaches the master or an
OpenFIGI request. A plain user's discovery run lays parsed identity over the master for that run only; a
steward's run stores it. `backend/tests/app/test_shared_master_writes.py` pins it with a grep guard that allows a
master writer under `app/routers/` (and one hop into `backend/workbench/`) only at a listed steward-gated site.

`backend/tests/app/test_auth_gate.py` makes an open route a failing test: it walks `app.routes`, sends every
operation without a credential (401, never 422), sends a plain user to every steward route (403), and covers the
system principal, the cookie flags, throttling, expiry and revocation. `test_oauth.py` holds the `oauth` rules,
`test_read_only_tokens.py` the read-only token's.
Every other API test runs as a super admin through an autouse override (`tests/auth_fixtures.py`).

## User-triggered fetches

A plain user's click may still start a live fetch of server-sourced data (SEC, the price vendor, a model), because
Build Studio is unusable without it. Each fetch is bounded:

- **Own cards only.** Extract answers 404 for a company that is not on one of the caller's own cards
  (`workbench.require_own_security`), checked before anything is counted. Every screen that fetches works on a
  saved card's members.
- **A daily allowance per user and action** (`app/allowance.py`): each fetch counts one unit in
  `user_action_count` for the current market day (`domain.market_time.market_today`). Past the day's allowance the
  route answers 429 naming the reset. The count is one upsert, so racing requests never pass the limit; a request
  is counted when admitted, so a fetch that then fails still spent its unit. The one exception: units spent on
  loading new names at once are given back when that load does not start (`allowance.give_back`). `0` means no
  limit. The steward and
  the system principal are never counted; a steward's bearer without the `steward` scope is
  counted. The actions are extract, chain draft (a Build Studio discovery run), term runs (the Build Studio
  blueprint draft), flags (they bound the steward's Slack messages; a refused flag spends
  nothing, a withdrawal never refunds) and new names loaded at once. That last one keeps the key
  `ALPHADECK_ALLOWANCE_PRICE_PULL_PER_DAY` so the variable name does not change, though no user route pulls prices.
- **One load path for a new name.** A Build Studio commit or add, a fund attach or a SPAC attach starts its companies'
  data load through `app.routers.workbench.start_member_load`: the fast lane while today's units last, else the
  onboarding queue for its cold names; any other new name waits for the nightly (the answer says which).
- **No database transaction held across the network.** Request routes end their read before calling SEC, a vendor
  or a model (`backend/tests/app/test_read_then_call.py`).

`backend/tests/app/test_user_fetches.py` pins all of it with a real plain user and a real steward.

## Workspace caps

What a workspace holds is a platform cost, so three caps on its `tenant` row bound it: live cards, distinct
companies over the live cards' basket rows (silent links included, a company on two cards counted once), and
search terms per card. NULL means no cap; zero is a real cap. `pipeline.users create` writes the configured
defaults into a new workspace; attaching a user to an existing workspace leaves its caps alone, and a workspace
older than the caps keeps NULL until the operator sets them.

**The rule (`app/workspace_caps.py`):** a request is refused only when a count would end above its cap and above
the count before the request. Why: a workspace already over a cap must still read, edit, remove, archive and
re-save; only a request that adds past a cap is refused. The refusal is a 409 naming the count and the limit,
raised before any write, so nothing is written and no name is dropped. `workspace_caps.check` takes a
per-workspace advisory transaction lock and the route commits in that transaction, so two racing adds cannot both
take the last slot. Every route that adds calls it: Build Studio's commit (`POST /build/commit-blueprint`), its
candidate adds and transitions, unarchive, the fund and SPAC attaches, and the term write
(`PUT /build/theses/{id}/terms`). Caps belong to the workspace, so the steward is not exempt.

`backend/tests/app/test_workspace_caps.py` pins it, including two racing commits for the last slot.

## The Users tab

`/admin/users` on the Admin page lists every account and workspace and offers four writes, each the
function the CLI runs, so the two cannot disagree: create a user (a generated password, in the create reply
only, `Cache-Control: no-store`), disable and enable, set a role, and set a workspace's caps. Create always
makes a new workspace; attaching to an existing one is CLI-only, so a private workspace stays private.
Reset-password, another user's tokens and the OAuth clients stay CLI-only.

- **A steward's browser session only, the read included** (`auth.require_steward_session` on the router). Why:
  the read carries every user's email, and no agent or script may manage accounts. A steward's full
  token answers 403 on all six.
- **The read writes nothing and carries no hash, token or webhook URL.** `last_seen_at` is the newest of a
  user's sessions' `last_seen_at` and personal tokens' `last_used_at`; a connected app's use is not counted.
- **What else the read carries, names and counts only:** per user, the live personal tokens (name, scopes,
  created, last used) and connected apps (client name, scopes, granted), through the readers the Settings
  Agents tab uses; the allowance use of every market day `user_action_count` still holds (today in the row,
  earlier days folded). Per workspace, how many companies of its live cards wait in onboarding (queued or in
  progress; `onboarding.waiting_by_workspace`, a count only). And `totals`, one quiet line: users and enabled
  users, workspaces, live cards across every workspace, security-master rows, `calls` rows (each an exact
  `count(*)`) and the time of the newest complete backup.
- **Each write is one transaction: the change plus one `account_audit` row** (actor, target user or
  workspace, action, and the role, disabled stamp or caps before and after; never a password or a hash). A
  refusal writes neither: an email that exists is 409, a change that would leave no enabled super admin is
  409, a tenant that is not a workspace is 422. A request that changes nothing appends no row.
- **Every write has its inverse on the tab:** enable undoes disable, the other role undoes a role change,
  the caps can be set back. An account is never deleted: disabling undoes a create.
- **The audit table is append-only** (a `no_update` trigger) and nothing deletes from it: no route, no CLI,
  not the prune. The CLI writes no row there; it runs in the operator's own shell.

- **The panel** (`frontend/src/admin/Users.tsx`) is quiet and mounted only on its tab. Each action
  asks once, naming its way back, before it fires; a disabled account is grayed, never hidden; a refusal shows
  the server's sentence. The one-time password sits in a box that says it will not be shown again, held in
  the panel's state only, so leaving the tab drops it. Edit caps sets the filled fields and leaves the blank
  ones; one cap cannot be removed alone (remove all three, then set the others).

`backend/tests/app/test_admin_users.py` pins the routes with real users, sessions and tokens.

## The CLI (`python -m pipeline.users`)

There is no sign-up page and no email delivery: an account is created on the Users tab or by the operator in
the backend container (`docker exec -it alphadeck-backend-1 python -m pipeline.users ...`). Flags are in
`--help`.

| Subcommand | What it does |
|---|---|
| `create` | a user and, by default, a new workspace with the default caps; `--workspace <uuid>` attaches to an existing one; `--founding` attaches to the founding workspace and is only for the operator who holds the founding cards |
| `disable`, `enable` | refuse or restore sign-in; live sessions and tokens stop at once |
| `set-role` | `user` or `super_admin`, effective on the next request |
| `reset-password` | a new password; ends every session, API token and connected app, and prints how many tokens and apps |
| `list` | users, roles, workspaces, whether a webhook is set, sessions and tokens; never a hash or a URL |
| `token create`, `token revoke` | a personal access token, printed once: read-only with the user's role scopes, or full (it can change things) with `--write` |
| `oauth-client list`, `add`, `disable` | the OAuth clients ([CONNECTORS](CONNECTORS.md)) |
| `caps` | print or set one workspace's caps |

- `create` of an email that exists refuses; nothing is ever overwritten. Generated passwords and tokens are
  printed once and stored only as a hash.
- `set-role` and `disable` refuse to leave no enabled super admin. To swap the steward, promote the new one first,
  then demote the old one.
- The CLI never sets a webhook; each user sets their own on the Settings page. A workspace's pushes go to every
  enabled member who set one; with none, the env `SLACK_WEBHOOK_URL` serves only a super admin's workspace, and
  every other workspace gets the log.

`backend/tests/pipeline/test_users.py` covers the commands.

## Housekeeping (the nightly prune)

`python -m db.housekeeping --prune [--dry-run]` deletes, in one transaction, the sign-in rows nobody needs, each a
number of days past its expiry or revocation (`ALPHADECK_PRUNE_*_DAYS`), and the old rows of the steward's issue
log:

- expired OAuth codes, access tokens and refresh tokens (a reused one after that is simply invalid);
- undecided OAuth sign-in requests past expiry; a decided one is kept, since it records who allowed what;
- self-registered OAuth clients past an age with no grant and no request; a static client is never deleted;
- expired or signed-out browser sessions;
- daily-allowance counts for old market days;
- issue-log rows (`ops_issue`) last seen more than 30 days ago (the constant `DEFAULT_KEEP_DAYS` in
  `backend/db/ops_issue.py`).

It never deletes `oauth_grant`, `api_token`, a user or an `account_audit` row (Settings shows revoked ones
grayed). `--dry-run` runs the
same deletes and rolls them back, so its counts are exact. The cron sidecar runs it in each nightly wake, after the
editions page and before the change-log prune (`prune_expired` in `backend/scripts/daily_cron.sh`, bounded by
`timeout`, fail-open), so it runs only where the cron runs. `backend/tests/db/test_housekeeping.py` pins it.

## Settings

Defaults live in `domain/settings.py`. A Setting reaches a container only through `docker-compose.yml`'s
`environment:` list; `backend/tests/domain/test_settings.py` checks that compose's fallbacks match the defaults.

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_COOKIE_SECURE` | `cookie_secure` | yes (backend; the dev overlay sets false) |
| `ALPHADECK_SESSION_IDLE_DAYS` | `session_idle_days` | yes (backend) |
| `ALPHADECK_SYSTEM_TOKEN` | `system_token` | yes (backend and cron) |
| `ALPHADECK_LOGIN_MAX_FAILURES`, `_WINDOW_S`, `_LOCKOUT_S` | `login_*` | yes (backend) |
| `ALPHADECK_PASSWORD_CHECK_CONCURRENCY`, `_WAIT_S` | `password_check_*` | yes (backend) |
| `ALPHADECK_PUBLIC_ORIGIN` | `public_origin` ([AGENT_TOOLS](AGENT_TOOLS.md) "Hosted endpoint") | yes (backend) |
| `ALPHADECK_OAUTH_DYNAMIC_REGISTRATION` | `oauth_dynamic_registration` | yes (backend) |
| `ALPHADECK_OAUTH_AUTHORIZE_PER_ADDRESS_HOUR`, `_PER_HOUR` | `oauth_authorize_*` | yes (backend) |
| `ALPHADECK_ALLOWANCE_<ACTION>_PER_DAY` (six) | `allowance_*_per_day` | yes (backend) |
| `ALPHADECK_WORKSPACE_CAP_<CAP>_DEFAULT` (three) | `workspace_cap_*_default` | yes (backend) |
| `ALPHADECK_PRUNE_SESSION_DAYS`, `_OAUTH_DAYS`, `_DCR_CLIENT_DAYS`, `_ALLOWANCE_DAYS` | `prune_*_days` | yes (cron) |
| `ALPHADECK_OPS_TOKEN` | `scripts/deploy.sh` (read from `.env` on the host) | not a Setting |

## Known limits

- `GET .../extract` writes an allowance count, so a cross-site navigation can spend a signed-in user's extract
  units ("The cookie and CSRF").
- No route charges the `holdings` allowance any more; its setting and its Users-tab label stay.
- The login throttle and the password-check slots are in-process: they hold for the one API worker the image runs.
- Prod runs as the local compose stack; anything beyond localhost needs TLS first ([SECURITY](SECURITY.md) "TLS").

## Related

[SECURITY](SECURITY.md) (errors, request limits, the caller's address), [CONNECTORS](CONNECTORS.md) (OAuth),
[TENANT_SCOPES](TENANT_SCOPES.md) (workspaces), [AGENT_TOOLS](AGENT_TOOLS.md) (the MCP token),
[VALUE_FLAGS](VALUE_FLAGS.md) (flags on shared values).
