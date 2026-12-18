# Workbench

The Workbench screen is retired: `/workbench` in the app redirects to Build Studio, where a user now creates a card,
cuts its candidates to a basket and arranges its links ([BUILD_STUDIO](BUILD_STUDIO.md)). What remains is the
`/workbench` route family on the backend, and the card rules it enforces: the save that replaces a basket, the fixed
links, context roles, purity, sign-off and authorship. Some of those routes still serve a live screen or the agent
tools; the rest serve no screen and are listed under "Routes no screen calls". How a member is scored is
[WORKBENCH_SCORING](WORKBENCH_SCORING.md); the legacy draft's discovery is [DISCOVERY](DISCOVERY.md). Read this
before you change the save route, the fixed links, roles, purity or authorship.

## Code

| Piece | Module |
|---|---|
| The routes | `backend/app/routers/workbench.py` (`promote`, `start_member_load`, `read_scored`, `ratify_fact`) |
| Fixed links and roles | `backend/domain/thesis.py` (`with_silent_links`, `silent_conflicts`, `fund_conflicts`, `context_role_conflicts`) |
| The shared link labels and role labels in the app | `frontend/src/workbench/useChainDraft.ts`, `frontend/src/workbench/format.ts` |
| The shared values block (Build Studio's candidate rail) | `frontend/src/workbench/SharedValues.tsx` |
| Exclusions | `backend/app/routers/theses.py` (`put_exclusions`) |
| Autosaved session store | `backend/workbench/triage_store.py` |

## How it works

### Who calls what

| Route | Caller |
|---|---|
| `GET /workbench/theses/{id}/scored` | the Cockpit |
| `GET /workbench/securities` (master search) | Ticker Lookup, Build Studio, the steward's Admin fact search |
| `POST /workbench/facts` | Build Studio's candidate rail and purity sprint |
| `POST /workbench/facts/explain` | the steward's Admin company page |
| `GET /workbench/securities/{id}/extract` | the MCP `get_extract` tool |

### Routes no screen calls

The save (`POST /workbench/theses`; Build Studio's Quick Create commits through `POST /build/commit-blueprint`),
the draft (`draft-chain` and its job poll), the term routes (`terms`, `terms/edit`, `recommend-tiers`), the saved-run
loader (`runs`), the autosaved session (`triage-session`), the member-load polls (`ingest/jobs/{job_id}`,
`onboarding`), the fund holdings (`etf-holdings`), the price pull (`ingest-prices`), the business-type re-tag
(`business-type`) and resolve-ETF (`resolve-etf`) answer requests but serve no screen since the Workbench screen was
retired. Their rules stay in force while they exist: [DISCOVERY](DISCOVERY.md) for the draft and terms, "Who can do
what" below for the rest.

### Value-chain links

A company in N links is N `basket_member` rows sharing a `security_id`. A name with no real link (cleared, its last
link removed, or an orphan label) shows under Discovered, never nowhere; the save payload heals orphans to
Discovered. A real link is structure only and never changes the call.

### Context, ETFs and Bench

- Every card ends with three fixed links, Context, ETFs and Bench, in that order. They cannot be renamed, deleted or
  reordered, and no other link may take their names. A name there is on the card but never counts toward the call
  ([CALL_LOGIC](CALL_LOGIC.md) section 1). The labels and descriptors live in `useChainDraft.ts` and `domain/thesis.py`.
- A company is in a silent link or in the chain, never both, and holds one row there.
- ETFs holds funds (`instrument_kind = 'etf'`) and only funds, and every fund goes there. Why: a fund's own breakout
  once voted from the Discovered floor and armed a card.
- Only a person places a name in a silent link; a model never does.
- Never call any of them "watch": `CallCard.watch_members` means something else.
- The Board side is [BOARD](BOARD.md).

### Context roles

- A context role says what part a company plays on this card. The six values are `ContextRole` in
  `domain/enums.py` (`payer`, `counter_case`, `direct_read`, `participant`, `benchmark`, `financier`); labels and
  hovers are in `format.ts`. It is not `BasketMember.role` (free prose) and not `SignalEvent.role`.
- It is per company per card: it rides every row of the company, NULL means unset, and it is allowed in any link.
  The save refuses two different roles on one company with a 422 and writes nothing; a NULL row beside a set role
  inherits it; clearing is NULL on every row.
- It shows as a quiet lowercase tag only when set.
- It is never a call input and never written by a model: a golden test assembles one card with and without roles
  and gets identical cards (`tests/pipeline/test_context_roles_seam.py`). A roster snapshot carries the role only
  when set, so a role-less roster's hash is unchanged.

### Purity and shared values

- Purity is the user's own judgment. `POST /workbench/facts` writes `revenue_mix` in the user's own workspace with
  `ratified_by` set to their email and `vouched` recording confirm or override.
- `GET /workbench/securities/{id}/extract` returns the located filing passage and, when the model can ground it, an
  estimate. A plain user's extract is purity only (`extract_purity_for_security`); an annual-report filer answers
  "purity not covered". How the extractor reads a filing is [EXTRACTOR](EXTRACTOR.md).
- An estimate or candidate is never stored as a `fact_*` row
  ([invariant 3](INVARIANTS.md#3-the-model-augments-it-never-sources-a-number-or-a-firing)). Why: the as-of read has
  no ratifier filter and feeds the call detectors, so a stored estimate would reach calls without an error.
- The share count and cash/burn show read-only in the shared values block ([PLATFORM_VALUES](PLATFORM_VALUES.md)
  "The user's read"), with a Flag ([VALUE_FLAGS](VALUE_FLAGS.md)). A plain user's `POST /workbench/facts` for either is
  a 403; a `catalyst` fact is a 409 (the form is retired).
- A meter shows "—" until its facts exist, which is not zero.

### Sign-off and authorship

- Sign-off (`BasketMember.signed_off`) endorses the company. It never sets authorship, never gates a save, and never
  feeds the call or a score ([invariant 4](INVARIANTS.md#4-opinionated-on-timing-deferential-on-the-thesis)).
- Authorship (`authored_by`) records who wrote the member's description, `thesis_fit`: `system_drafted` ("model
  draft") until the user edits the text, then `operator_edited` ("your words"). Nothing else changes it, and editing
  does not sign off.
- `operator_set` is retired for members. The save translates a stray one to `signed_off = true` and `system_drafted`
  (`test_promote_translates_the_legacy_operator_set`). In the term set it still marks a seed.
- `thesis_fit` is distinct from `detail` (the Board's met cell) and from a segment's descriptor.
- `BasketMember.conviction` (1 to 5; NULL is unset, never zero) is stored and carried by every save, but no control
  sets it, and it never reaches the call. It is not the signal conviction computed in `calls/`.

### The save contract

The save is a full replace: a caller resends the stored basket and segments, and the save never carries the term set,
catalysts, kill criteria, exclusions or the meta-index switch (each has its own writer). `promote` runs these checks in
order; a refusal writes nothing.

1. Normalize the fixed links: drop any payload segment named Context, ETFs or Bench and append the three; respell a
   member's label to the exact one.
2. Validate the thesis (segment consistency): 422.
3. Translate a legacy `operator_set` member.
4. Membership: every `security_id` must be an exact row of the shared master, else 404
   ([invariant 11](INVARIANTS.md#11-entity-resolution-is-an-exact-allowlist);
   `test_promote_rejects_a_security_not_in_this_tenants_master`).
5. Move a non-primary sibling to its CIK's primary instrument (`master.canonicalize_ids`), logged.
6. Identity coherence (`securities/coherence.classify_members`): a sibling or renamed label aligns to the bound row; a
   cross-company or drifted label is a 422 naming both identities, unless the member's id is listed in
   `identity_overrides` (logged).
7. Silent or voting, funds in ETFs only, one role per company: 422 naming each offender; then NULL roles inherit.
8. Keep the stored `surfaced_terms` for existing members ([DISCOVERY](DISCOVERY.md) "Re-scope and `surfaced_terms`").
9. Workspace caps on live cards and companies: 409 under the workspace's caps lock.
10. Upsert and commit (another workspace's card id is a 404), then `start_member_load` for the new companies.

`id: null` takes the create branch: the card starts Incubating. Scores are never sent and never stored; they derive
on read.

The companies a save adds load through `start_member_load`, the same lane Build Studio's adds and a fund or SPAC
attach from the Radar use. Cold names queue for the staged onboarding job ([INGEST](INGEST.md) "Cold names
(onboarding)"); a few, outside the nightly window, take the fast lane as a background ingest
(`onboard_fast_lane_max`). Past the global ingest cap, or when a plain user's `price_pull` allowance cannot cover them
all, they wait for onboarding and the nightly. A save that adds nothing starts nothing, and the load never fails the
save (`tests/app/test_workbench_ingest_kick.py`; `tests/app/test_user_fetches.py`).

## Contracts

- `POST /workbench/theses` replaces the whole basket. It writes `basket_member` alongside Build Studio's transitions,
  adds and commit ([BUILD_STUDIO](BUILD_STUDIO.md)).
- The draft, the autosaved session and the run loader write no `basket_member` or `fact_*` row.
- `PromoteOut.ingest` or `PromoteOut.onboarding` names the member load, never both.

## Who can do what

Every route sits behind `require_user` on its router; a card route uses `get_thesis_or_404`, so another workspace's
card is a 404. The steward-only routes below are swept by
`tests/app/test_auth_gate.py::test_a_plain_user_gets_403_on_every_steward_route`.

| Route | Who | Enforced by |
|---|---|---|
| Save (`POST /workbench/theses`) | any signed-in user, own workspace; workspace caps | `get_workspace`, `workspace_caps.check`; `tests/app/test_workspace_caps.py` |
| Exclusions, session autosave, member-load polls | any signed-in user, own card | `get_thesis_or_404` |
| Term set, drafts, saved runs | see [DISCOVERY](DISCOVERY.md) "Who can do what" | |
| Master search (`GET /workbench/securities`) | anyone signed in; read only | `require_user` |
| Purity extract | any signed-in user, a company on their own card; `extract` allowance; a steward gets the full extract | `require_own_security`, `allowance.charge("extract")`; `test_a_plain_users_extract_is_purity_only_and_never_reads_the_values_filing` |
| Ratify purity (`POST /workbench/facts`) | any signed-in user, own workspace | `get_workspace` |
| Set a share count or cash/burn by hand | steward | in-route check; `test_a_plain_users_share_count_or_cash_confirm_is_refused` |
| ETF holdings | any signed-in user, a fund on their own card; `holdings` allowance | `require_own_security`, `allowance.charge("holdings")` |
| Price pull (`POST .../ingest-prices`) | steward | `require_super_admin`; `test_the_price_pull_is_steward_only` |
| Flag explainer (`POST /workbench/facts/explain`) | steward | `require_super_admin`; `test_the_flag_explainer_is_steward_only` |
| Business-type re-tag (`POST .../business-type`) | steward | `require_super_admin` |
| Surface an ETF (`POST /workbench/securities/resolve-etf`) | steward | `require_super_admin`; `test_a_plain_users_resolve_etf_is_403_and_writes_nothing` |

## Cost and limits

Platform data (prices, filings, share counts, cash/burn) loads in the background for every company on a live card. A
user's own spend is bounded twice, and [AUTH](AUTH.md) owns both: the daily allowances on user-triggered fetches
(`term_run`, `chain_draft`, `extract`, `holdings`, `price_pull`; 429 naming the reset; a steward is never counted;
AUTH "User-triggered fetches") and the workspace caps on live cards, companies and terms per card (409, nothing
written; a save that keeps or shrinks a count always passes; AUTH "Workspace caps"). Global caps bound the drafts and
ingests running at once.

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `onboard_fast_lane_max` | `domain/settings.py` | no |
| `ingest_jobs_max_running` | `domain/settings.py` | yes |
| `allowance_*_per_day`, `workspace_cap_*_default` | `domain/settings.py` ([AUTH](AUTH.md)) | yes |

## Known limits

- No control sets `BasketMember.conviction`; it is stored and shown, and stays unset on new members.
- The routes under "Routes no screen calls" still answer, spend allowances and write what they wrote before.
- `GET .../extract` and `GET .../etf-holdings` spend an allowance on a GET request; see [AUTH](AUTH.md).

## Related

- [BUILD_STUDIO](BUILD_STUDIO.md): where a user builds a card now.
- [DISCOVERY](DISCOVERY.md): term sets, the legacy draft pipeline, identity.
- [WORKBENCH_SCORING](WORKBENCH_SCORING.md): the meters.
- [PLATFORM_VALUES](PLATFORM_VALUES.md), [EXTRACTOR](EXTRACTOR.md), [VALUE_FLAGS](VALUE_FLAGS.md).
- [CALL_LOGIC](CALL_LOGIC.md) section 1 and [BOARD](BOARD.md): what the silent links and roles mean downstream.
- [AUTH](AUTH.md): allowances and caps. The interaction principles WB#1-3: `frontend/AGENTS.md`.
