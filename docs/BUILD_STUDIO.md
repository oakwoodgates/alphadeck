# Build Studio

Build Studio is the unified front half of a thesis card: draft a Thesis Blueprint, tune card-wide and per-link SEC
filing terms, run multi-net discovery into a durable Inbox, triage candidates in bulk across an 8-tier decision
matrix, inspect filing evidence and survival metrics, confirm revenue purity, track long-horizon thesis maintenance
through the Thesis Gardener, and link sibling cards in Umbrella Playbooks. A signed-in user works on cards and
playbooks inside their own workspace (`require_user`); shared platform data (SEC business corpus profiles and
`security_master` enrichment) is written only by the steward (`require_super_admin`) or batch pipelines under
`DATA_TENANT_ID`. Read this alongside [WORKBENCH](WORKBENCH.md) and [DISCOVERY](DISCOVERY.md) before changing
Build Studio routes, tiering rules, or term gates.

## Code

| Piece | Module |
|---|---|
| Schema and lossless backfill | `backend/db/migrations/0220_build_studio.sql` |
| Durable Inbox, terms, jobs, playbooks | `backend/repositories/candidate_repo.py`, `term_repo.py`, `draft_job_repo.py`, `playbook_repo.py` |
| Local SEC business corpus | `backend/corpus/extract_sections.py`, `embedder.py`, `search.py`, `backend/repositories/corpus_repo.py` |
| Blueprint drafting and term gate | `backend/llm/blueprint.py`, `backend/workbench/blueprint.py`, `backend/workbench/term_probe.py` |
| Multi-net discovery and 8-tier matrix | `backend/workbench/discovery_v2.py` (`classify_inbox_sub_tier`, `stratify_tier`, `is_etf_or_etp`, `matches_junk_tell`) |
| Run history & saved run loader | `backend/workbench/draft_run_log.py` (`write_build_discovery_run_log`), `backend/workbench/run_loader.py` (`list_build_runs`, `read_build_run`) |
| 10-year Thesis Gardener | `backend/gardener/detectors.py`, `backend/pipeline/gardener.py`, `backend/pipeline/business_corpus.py` |
| REST routes (Build Studio and Playbooks) | `backend/app/routers/build_studio.py`, `backend/app/routers/playbooks.py` |
| Unified Build Studio and Playbooks UI | `frontend/src/build/BuildStudio.tsx`, `BlueprintWizard.tsx`, `CandidateInspectorRail.tsx`, `ExposureMatrix.tsx`, `PuritySprintModal.tsx`, `PlaybooksPage.tsx` |
| Dedicated routes | `/thesis/:thesisId?tab=build`, `/thesis/new`, `/thesis/:thesisId/upgrade`, `/playbooks`, `/playbooks/:playbookId` (`frontend/src/App.tsx`, `nav.ts`) |
| Read-only MCP tools | `get_build_studio`, `get_playbooks` (`backend/agent_tools/views/research/build_studio.py`, `playbooks.py`; [AGENT_TOOLS](AGENT_TOOLS.md)) |
| Prompts | `backend/llm/prompts/thesis_blueprint.md`, `backend/llm/prompts/filing_ground.md` |

## How it works

### Blueprint term gate

`build_thesis_blueprint` combines web-grounded Blueprint drafting, anchor Item 1 reverse seeding, and a live
page-0 SEC EDGAR Full-Text Search (EFTS) probe before any card is saved. Every LLM-proposed term passes through
`_gate_blueprint_term` in `backend/workbench/blueprint.py` (operator-entered seeds bypass the gate):

- **Boilerplate drop:** Terms in `workbench.term_set._DROP_TERMS` (universal SEC and generic clinical or regulatory
  phrases) are dropped and named in `cut_notes`.
- **Short bare acronym cap:** Bare 2 to 5 character alphanumeric tokens matching `workbench.term_set._SHORT_ABBREV_RE`
  (such as `CMC`, `LSD`, `DMT`) never default to `SIGNAL`; they demote to `BROAD`. Hyphenated chemical or technical
  codes (`5-MeO-DMT`, `5-HT2A`, `COMP360`) remain eligible for `SIGNAL`.
- **Measured SEC hit gate:** When the live EFTS probe succeeds, terms with `1` to `BLUEPRINT_SIGNAL_MAX_HITS`
  (`300`) filings keep `SIGNAL`; terms above `300` filings or hitting cap flags (`will_cap_signal`,
  `will_cap_broad`) auto-demote to `BROAD`.
- **Nothing cut silently:** the tool schema asks for at most six umbrella terms (`maxItems`, as the prompt
  invites), and the parser keeps every link and every umbrella term it is given; a link whose label repeats an earlier one has its terms merged into
  the first. Only the first `MAX_PROBED_TERMS_PER_LINK` (`12`, twice the prompt's upper bound) of one link's terms
  are probed; the rest stay on the link unprobed. A link with no usable name, any unprobed term, a boilerplate
  term the gate dropped and a typed anchor ticker or ETF with no exact `security_master` row (the commit skips it,
  invariant 11) are named in `cut_notes`, which the wizard shows. So are a link, term, ETF or catalyst the model
  sent in a form the parser cannot read, and a failed read of the anchors' stored business text. The commit's reply
  names the anchors it did not add (`anchors_not_added`), and the wizard shows them before it opens the card.
- **Anchor limits:** the draft takes 30 anchor tickers and 20 ETFs, the save 50 and 30 (`BlueprintRequest`,
  `CommitBlueprintRequest`; the wizard's copy is `BLUEPRINT_LIMITS`). The wizard sends the typed ones up to each limit
  and names the rest: added to the card but not read by the draft, or not added. The save's ETFs include the checked
  suggestions, placed after the typed ones. The draft takes 50 seed terms; the wizard names any past them as not used.
- **Links that do not save:** an included link with no name, an earlier link's name or a built-in link's name is not
  saved, nor are its terms. The wizard says so on the row.
- **Cut-off drafts:** a Blueprint draft cut off at the token limit is kept and marked `truncated`, and the wizard
  says links or terms may be missing; a cut-off web research pass reads `web_research_status = "truncated"` and its
  partial text is still used as context.
- **Step 2 defaults:** `BlueprintWizard.tsx` starts `0`-hit probed terms and `will_cap_broad` collision terms
  unchecked (reversible in one click) and persists probe hit counts, operating ratios, and sample tickers onto
  `thesis_term` during `POST /build/commit-blueprint`.
- **Quick Create:** step 1's "Quick Create (skip Blueprint)" drafts nothing: it sends `POST /build/commit-blueprint`
  in `single_card` mode with only the name and narrative, which writes the card with its three fixed links and no
  terms, members, catalysts or kill criteria. It spends no allowance and starts no discovery.

### Multi-net discovery and grounding

`run_multinet_discovery` fuses five recall-preserving nets into `thesis_candidate` (`state='inbox'`, or
`state='unresolved'` for an ETF-holding or tail-sweep name unbound in `security_master`, preserving Invariant #11).

Terms find companies and sort them into links, with the model's agree or disagree (`off_thesis`); the narrative is
not a term, and the model reads it to write why a company matches (`fit_summary`). A term attached to no link
(card-wide) runs in the filing full-text search on a full run, and stands in on a scoped run of a link with no terms
of its own. The business-text search runs one query per link from that link's own label, description and terms, so
a card-wide term never reaches it. Two searches still read the narrative: the business-text search of a card with
no links (the narrative and its first ten terms) and the tail-sweep (below).

The run report counts every name a net found and left out, with its reason (Invariant #9): an EFTS filer, a SPAC
radar match or a fund-radar ticker with no `security_master` row is dropped, never guessed, and counted
(`efts_unbound_count`, `spac_unbound_count`, `fund_unbound_count`), and the companies themselves go to Admin's
Skipped filings card, which lists those with a ticker at SEC ([ADMIN](ADMIN.md) "Skipped filings"; `workbench/discovery_skip_log.py`); a fund launch that matches the terms and has no
symbol yet is counted (`fund_no_symbol_count`); a corpus hit with no security id
(`corpus_no_id_count`) and an unresolved fund holding with no name (`etf_nameless_count`) are counted; an attached
ETF whose holdings were not read is named with its reason (`etf_unread`: no ticker, no fund series, no N-PORT
filing, none usable, a read fault, not in the master), and so is one read from a filing that may not be its
latest, because a listed N-PORT gives no readable date, no accession number or no trust link, could not be read, states
no usable report period or is for another series; an attached ETF whose CUSIP-to-ticker lookup failed is
named in `etf_lookup_failed` with the number of holdings left unanswered (those stay `unresolved`; the holdings
OpenFIGI did answer bind in the same run, and the next run asks only for the rest); and a corpus query or radar read that failed is named in
`failed_nets`, not only logged. So is the half of the business-text search that matches by meaning when the
embedding provider gives no vector for a query: that query then matched on words alone. When the read of the stored
business text fails, the names go to the model without it and are counted (`business_text_unread`). Names that qualified for the model's screen and fell past its limit are counted
too (`grounding_skipped_count`); each keeps its tier. The discovery strip shows the unbound counts and the launches
with no symbol in its quiet line, since most runs have some, and goes loud on the rest. Unresolved fund holdings merge on the Inbox's own key for an unbound row (ticker and
name, case-insensitive) and keep every fund's weight. The five nets:

1. Link-scoped SEC EFTS (`ingest.edgar.fulltext.discover`) splitting operating filings (`10-K`, `10-Q`, `20-F`,
   `40-F`, `8-K`) from non-operating boilerplate (`424B2`, `497`, `N-PORT`, `13F`, `DEF 14A`).
2. Local SEC Business Corpus hybrid search (`corpus.search.hybrid_search` over Postgres FTS and optional float16
   Voyage embeddings; fails open to FTS when `VOYAGE_API_KEY` is unset).
3. Attached thematic ETF N-PORT holdings (`workbench.etf_overlap`), from the fund's newest report period, then the newest
   filing for it (`ingest/edgar/nport.latest_nport_holdings`): a company held only in an older quarter is not found.
4. Persisted SPAC DA and Fund Launch radar matches (`radar.fund_repo`, `radar.matcher`).
5. Bounded SEC submissions enrichment (`_MAX_ENRICH_CIKS`) and cached directed web tail-sweep. The report says how
   many Tier 1 and 2 names were asked for (`enrich_attempted`) and read (`enrich_fetched`), names the ones that did
   not read (`enrich_unread`) and lists the ones never asked for with the reason (`enrich_skipped`: past the limit,
   no SEC number, or read for the same company's other line). Each keeps its place in the run and is tiered on the
   identity already stored.

The tail-sweep prompt states one line format per company (`- Name (TICKER) — role`, or `(NO US TICKER)`), and
`_parse_tail_sweep_lines` reads it tolerantly: exchange-prefixed or -suffixed tickers, hyphenated names, any dash or
colon separator, and the no-ticker markers. Only a bare or US-exchange ticker binds, by exact match; a symbol under
a non-US exchange (`TSX: ABC`) is kept as evidence and the name stays unresolved (Invariant #11). A bullet line that
still does not parse is never skipped: it becomes an `unresolved` row carrying its raw line (shown on the row), and
the run report counts it (`tail_unparsed_count`, up to ten in `tail_unparsed_lines`), which turns the discovery
strip loud.

A line that names several companies, each with its own parenthesis (`A (AAA), B (BBB) and C (CCC) — role`), gives one
row per company with the shared role, in a bullet, on a line of its own or in a table cell. After a role, a semicolon
starts another company only when a full `Name (TICKER) — role` follows; a company named inside a role stays in its text.
On a line with no bullet and no role, the first company binds and the others are `unresolved` rows with the symbol as
evidence.

`_place_tail_sweep` puts the names that bind to nothing on rows told apart by name and ticker, the Inbox's own key:

- Two unlisted US-style tickers of one name are two rows. Two non-US listings are one row that lists both, because a
  listing is not part of the key.
- A line for a name that is already an `unresolved` fund holding adds its role, listing and text to that row; a
  ticker or listing the holding does not have makes its own row.
- When a line with the exact same name binds, in either order, a sweep row that shows no other symbol leaves and its text
  goes on the bound row. A row with another ticker or a non-US listing stays: it may be another company. A row stored
  by an earlier run also stays.

A line that names a company but is no bullet (`Name (TICKER)` on its own, or a table row) becomes a row the same way
(`_parse_unbulleted_lines`), unless the run already has the company. These lines are placed after every bullet.
`Name (TICKER)` binds only when a role follows the parenthesis. When the line ends there it may be a
heading whose abbreviation is some company's ticker, so it never binds (Invariant #11): it is an `unresolved` row with
the symbol kept as evidence, like a non-US listing. An `unresolved` one always carries its raw line, because its shape is a looser match than a bullet, and
is told from the others by name and ticker. A table's `Ticker` or `Symbol` column decides the symbol; in a table with
no such header, a row with two cells that look like symbols is unread and binds to neither (Invariant #11). The report
counts the lines that made a row (`tail_unbulleted_count`, up to ten lines in `tail_unbulleted_lines`) on the strip's quiet line:
nothing is missing, so it is no gap. `tail_left_out_count` and `tail_left_out_lines` are read from older saved runs only,
where such a line made no row. Known limits: a no-ticker marker alone on a line (`Name (NO US TICKER)`) makes no row,
because it cannot be told from a heading such as `Mentioned for completeness (private):`; a company named only inside a
sentence makes none; a table cell with one `Name (TICKER)` and no symbol cell makes none. One parenthesis for several names
is not split: `A and B (AAA, BBB)` is one `unresolved` row whose listing reads `BBB: AAA`, and `A and B (AAA / BBB)` is one
row that binds `AAA` only.

An `unresolved` row can be read but not accepted or excluded: it has no `security_id` to bind.

Obvious Tier 3 boilerplate, shell, stale, and ETF/ETP candidates (including spot crypto/commodity ETFs and 1933 Act
commodity grantor trusts matched by `is_etf_or_etp`) are pre-stratified into Tier 3 before live SEC enrichment and
excluded before LLM grounding so they do not consume grounding slots. A single batched filing-grounded LLM pass
(`llm.blueprint.ground_candidates`, capped at `_MAX_GROUND_CANDIDATES` = `250`, prioritized by `SIGNAL`, corpus, and
ETF provenance) writes a concise `fit_summary`, evaluates `off_thesis`, proposes the single best-fit value-chain link
from the card's existing links when no link-scoped term matched, and stores an unconfirmed `~est` purity (`est_purity_pct`, a column
on the candidate row, never a fact) strictly on `thesis_candidate` when explicit segment and total revenue figures appear in the supplied segment excerpt.
`sanitize_no_numbers` strips all financial figures and standalone numbers (Invariant #3) while preserving alphanumeric
chemical, hardware, and form identifiers such as `5-MeO-DMT`, `5-HT2A`, `COMP360`, and `10-K`.

Nothing enters live `voting` or `fact_revenue_mix` during discovery or Gardener runs.

### Run history and loading past runs

Each completed Build Studio discovery job writes a fail-open `build_studio_v2` JSON record under
`data/draft_runs/<thesis_id>/` via `draft_run_log.write_build_discovery_run_log`, alongside legacy Workbench `v1`
draft artifacts. The record holds the run's report and every row the run found, whatever state the Inbox later gives
it; each row carries its `cik` (`null` on an unresolved row), which `thesis_candidate` does not store. The recall
re-score (invariant 9, the `recall-rescore` skill) scores this file at CIK level, never the Inbox. A run whose file
could not be written says so on the discovery strip and in the steward's issue log (`run_not_saved`). `GET /build/theses/{thesis_id}/runs` lists both `v2` and legacy `v1` runs newest-first via
`run_loader.list_build_runs`, and with `include_unreadable=true` also each file that could not be read, as
`unreadable`: the past-runs picker shows those, and none can be chosen; `GET /build/theses/{thesis_id}/runs/{run_id}` returns one `v2` run in full (its terms,
hit caps, report and every row; 404 for a `v1` run), which the MCP tool `get_discovery` reads; and
`POST /build/theses/{thesis_id}/runs/{run_id}/load` replays a saved run into
`thesis_candidate` (`state='inbox'`) with two modes:

- `replace_inbox` (default): clears existing `state='inbox'` rows via `candidate_repo.delete_inbox_candidates` before
  loading the saved run.
- `merge`: keeps existing `state='inbox'` rows and upserts the saved run alongside them.

Loading a past run leaves human-decided states (`voting`, `silent`, `excluded`, `retired`) and `unresolved` rows
untouched, validates `security_id` against `security_master`, and adapts legacy `v1` `draft.placements` (splitting
matched terms by tier and mapping discovery sources) into the Build Studio Inbox schema. A `v1` row is `grounded`
only when it carries the model's prose or its off-thesis verdict.

The reply accounts for every row of the file: `row_count` is `loaded_count` plus `skipped_decided_count` plus the
`left_out` counts, and the strip above the Inbox shows them. A row is left out as `damaged` (the row or its company
id could not be read), `unresolved` (the run never matched the name to a company), `not_listed` (the company is not
in `security_master`) or `repeated` (an earlier row named the same company).

### Inbox decision matrix

Every `inbox` candidate is classified deterministically by `classify_inbox_sub_tier` in
`backend/workbench/discovery_v2.py` (re-evaluated live with `market_cap_usd` and `listing_status` in
`build_studio._enrich_candidates`). No candidate is silently dropped (Invariant #9); each tier maps to a single
operator decision and carries its own bulk controls.

| Tier | Sub-tier | Name | Deterministic and LLM rule | Default state | Bulk actions |
|---|---|---|---|---|---|
| 0 | — | Active Basket Alerts | Existing `voting` or `silent` members with a recent lifecycle alert (bankruptcy, delisting, deregistration, merger close) or 10-K mention drop. | Open when non-empty | Per-row Retire |
| 1A | `1a` | Core Pure-Plays | Item 1 or Segment corpus match (including Gardener Item 1 entrant), or `>= 2` operating hits on `SIGNAL`, or `>= 2` independent nets corroborating (excluding Blank Checks SPACs with DA); `off_thesis = false`; active ticker; `market_cap_usd < LARGE_CAP_CONTEXT_USD` (`$25B`) or unpriced. A row no model screened (`grounded = false`) stays in `1A` and its count but sits in an open `Not LLM-screened` sub-drawer. | Open | Accept all (auto-places into proposed link; screened rows only) |
| 1B | `1b` | Large-Cap / Context Proxies | Same core evidence as `1a` with `off_thesis = false` and a market cap `>= LARGE_CAP_CONTEXT_USD` (`$25B`). The cap is the owner's (`cap_of`); a withheld cap (a price data flag, a withheld share count, an unread ADS ratio) carries no number, so the row is `1a` and still says withheld and why. An unscreened row sits in an open `Not LLM-screened` sub-drawer, as in `1A`. | Open when non-empty | Accept all, Context all (screened rows only) |
| 2A | `2a` | Verify: Broad & Early-Signal Winners | `BROAD`-only operating hit, single `SIGNAL` operating hit, ETF-only holding (0 filing hits), genuine New IPO (`S-1`/`F-1` with no `10-K`/`20-F`/`10-Q`), Blank Checks SPAC with announced DA (`425`/`S-4`/`DEFM14A`/`PREM14A`, badged `SPAC DA`), or tail-sweep find; `off_thesis = false`. Primary manual verification queue; any unscreened overflow past the grounding cap (`grounded = false`) collapses into a separate `Not LLM-screened` sub-drawer so open `2A` stays LLM-vetted. | Open | Accept all, Context all, Exclude all (plus `Exclude all unscreened` in overflow drawer) |
| 2B | `2b` | Conflict: Signal Hit, LLM Disagrees | Strong evidence (a `SIGNAL` hit with an operating hit or no non-operating hits, corpus, ETF holding, or `>= 2` distinct `BROAD` terms with an operating hit) with `off_thesis = true`, excluding junk-tell collisions. Sorted by operating hits descending for fast stealth-pivot audit. | Collapsed | Context all, Exclude all |
| 3A | `3a` | ETFs & Funds | `is_etf_or_etp`: `instrument_kind == 'etf'`, `fund_radar`-only match, company name matching `\bETF\b`, or sector `Commodity Contracts Brokers & Dealers` with name ending in `Trust` or `Fund` (catches spot crypto/commodity grantor trusts without matching REITs). Excluded prior to LLM grounding. | Collapsed | Move all to ETFs, Exclude all |
| 3B | `3b` | Shells, Stale & Uninvestable | Blank-check SPAC without DA, `listing_status == 'inactive'`, missing ticker, or stale EFTS-only mention (`> 24` months old). | Collapsed | Exclude all |
| 3C | `3c` | Noise & Collisions | `BROAD`-only with `off_thesis = true` (save the `2B` case of `>= 2` distinct `BROAD` terms with an operating hit), non-operating-only forms (`424B2`, `497`, `13F`, `DEF 14A`), or `off_thesis = true` paired with `matches_junk_tell` (sole all-caps acronym match or closed-end trust name-token pair). | Collapsed | Exclude all |

#### Not LLM-screened rows

The tier rules read `off_thesis = false`, and an unscreened name has no verdict, so a strong unscreened name lands
in `1A` or `1B` and a weaker one in `2A`. A name is unscreened when its grounding batch failed or was cut off, a
row of the model's reply was unusable, it was past the grounding cap, or it predates the screen. The Inbox row's
`grounded` flag is `evidence.grounded`, or a stored `fit_summary`, or `off_thesis`. The bulk actions of `1A`, `1B`
and `2A` (Accept all, Context all, Exclude all) take screened rows only; the unscreened rows sit in that tier's
`Not LLM-screened` sub-drawer, each still actionable on its own. (`2B` holds screened rows by its rule; Tier 3 is
never grounded by design.) In `1A` and `1B` the sub-drawer starts open and has
no bulk action; `2A`'s starts collapsed and keeps `Exclude all unscreened`. The discovery strip shows
`M of N LLM-screened` (`grounded_count` of `grounding_attempted`) and goes loud when M is short or when names fell
past the limit (`grounding_skipped_count`). Two semantics:

- `grounded` means "ever screened". A failed re-run keeps the earlier `fit_summary`
  (`candidate_repo.upsert_candidates`), so the name reads as screened with the earlier verdict.
- Rows written before `evidence.grounded` existed, with an empty `fit_summary`, appear in the new `1A` and `1B`
  sub-drawers after this change.

### Thesis Gardener and Retired state

`pipeline.gardener` runs deterministically with zero LLM calls and zero Slack notifications (Invariant #7). It checks
basket members over a 180-day lifecycle lookback (`8-K` Item 1.03 bankruptcy, `8-K` Item 2.01/5.01 merger close,
`Form 25`/`25-NSE` delisting via `form25.delisted_class_is_other`, `Form 15`/`15F` deregistration with active-ticker
suppression), detects 10-K Item 1 mention drops, and routes new corpus entrants and SPAC/Fund radar matches quietly
into Inbox. Retiring a member (`state = 'retired'`) removes it from live `basket_member` while preserving every
historical `basket_snapshot` row.

A check that skipped something says so, on the strip above the Inbox and in the CLI's output: `finished` is false when
a read or a save failed, a member's filing list is not stored, or a listed filing has no readable date or item codes,
and `not_checked` names in plain sentences everything left out (also members with no CIK, members matched to no
company, an uncached Form 25, and a card with no signal terms). The kinds and their words are `backend/gardener/gaps.py`.
A failed read or save is also counted in the steward's issue log (`gardener_unfinished`).

### Umbrella Playbooks

`thesis_playbook` and `thesis_playbook_card` link focused sibling cards many-to-many in capital-rotation order.
`PlaybooksPage.tsx` presents a Cross-Card Rotation Strip with split-adjusted 1W/1M returns and rolled-up Inbox
badges, a deduplicated combined universe, combined ETF sleeves, and a combined catalyst calendar. Any value-chain
link on a card can be spun out into a sibling card and linked into a Playbook via `POST /build/theses/{id}/spin-out`.
A member matched to no company in the company list is in no count, return or list: the page names it (`left_out`) and its
card's tile counts it (`unmatched_count`). A tile also says how many voting members each median return leaves out for
want of a price that far back (`unpriced_1w_count`, `unpriced_1m_count`).

## Guards and tests

- Schema, scopes, and cutover: `backend/tests/db/test_0220_build_studio.py`, `backend/tests/db/test_scopes.py`,
  `backend/tests/pipeline/test_v2_cutover_plan.py`.
- Blueprint term gate, number sanitizer, and 8-tier matrix:
  `backend/tests/workbench/test_blueprint_and_discovery_v2.py`.
- API auth, bounds, URL validation, and tenant isolation: `backend/tests/app/test_build_studio_api.py`,
  `backend/tests/app/test_playbooks_api.py`, `backend/tests/app/test_auth_gate.py`,
  `backend/tests/app/test_request_bounds_guard.py`, `backend/tests/app/test_url_fields_guard.py`,
  `backend/tests/app/test_workspace_isolation.py`, `backend/tests/app/test_shared_master_writes.py`.
- Gardener determinism and zero-LLM/Slack invariant: `backend/tests/gardener/test_gardener.py`.
- Frontend triage, Purity Sprint, Playbooks, and link safety:
  `frontend/src/build/__tests__/BuildStudio.test.tsx`, `frontend/src/build/__tests__/PlaybooksPage.test.tsx`,
  `frontend/src/components/__tests__/externalLinkGuard.test.ts`.

## Known limits

- The unconfirmed `~est` purity requires a stored `security_business_profile` segment excerpt (populated only by running
  `python -m pipeline.business_corpus --backfill --apply`).
- Semantic vector search in `corpus.search` activates only when an embedding provider resolves: the one named in
  `ALPHADECK_EMBEDDING_PROVIDER`, else Voyage when `VOYAGE_API_KEY` is set, else OpenAI when `OPENAI_API_KEY` is
  set; otherwise it falls back cleanly to Postgres full-text search.
