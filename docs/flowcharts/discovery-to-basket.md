# Discovery to basket flowchart

> **Code changed since last check** (verified 2026-12-29). Changed since then: `backend/domain/thesis.py`, `backend/ingest/edgar/extract.py`, `backend/ingest/edgar/fulltext.py`, `backend/securities/master.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

How a thesis becomes a placed basket in Build Studio, traced from the code: the Blueprint and the commit that create a card and its term set, the discovery job (`run_multinet_discovery`) with its five nets, entity resolution, tiers and the model's screen, how a name lands in the Inbox and in which state, the per-name reads, and triage through every candidate state into the basket. It ends where a basket add starts the member load, which the `onboarding` chart draws. Read this companion beside the interactive chart, [discovery-to-basket.html](./discovery-to-basket.html); the owning docs are `docs/BUILD_STUDIO.md` and `docs/DISCOVERY.md`.

In one line: the nets only find, exact CIK or ticker binds, the matrix tiers every bound name without dropping it, the model may write a fit summary, an off-thesis flag, a proposed link and an unverified purity estimate and nothing else, every result lands `inbox` or `unresolved`, and only a person's action writes the basket (a transition, manual add, commit, link edit, spin-out or radar attach).

Where a name leaves, it is counted (invariant 9), with the few exceptions listed in the limits: an EFTS filer, SPAC match or fund-radar ticker with no `security_master` row, an attached ETF the net cannot read, a nameless holding and a corpus hit with no security id are skipped and counted on the run report; a typed anchor not in the master is named in the Blueprint's `cut_notes` and in the commit's reply. Every other name a net finds is kept as an `inbox` or `unresolved` row. The uncounted gaps left are in the limits below. The SEC sources underneath are [sec-efts.md](./sec-efts.md), [form-nport.md](./form-nport.md) and [daily-index.md](./daily-index.md).

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [discovery-to-basket.html](./discovery-to-basket.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

How a thesis becomes a placed basket in Build Studio. The Blueprint drafts links, terms, catalysts and kill criteria for the user to edit; the commit writes the card, its term set and any typed anchors. A discovery job (`run_multinet_discovery`) then runs five nets in order (SEC full-text search, the local business corpus, the attached ETFs' N-PORT holdings, the radars, SPAC and fund counted as one net, and a web tail-sweep, run beside identity enrichment, which finds nothing itself), binds every company by exact CIK or ticker, stratifies each into a tier, has the model screen the top 250 in batches, and lands every result in `thesis_candidate` as `inbox` (bound) or `unresolved` (unbound). Nothing is placed automatically: a person moves a candidate to `voting`, `silent`, `excluded` or `retired`, and a basket add starts the member load, where the `onboarding` chart takes over.

- `thesis_candidate` rows in the user's workspace: `inbox` with a coarse `triage_tier` (1 to 3) and an `evidence_json.sub_tier` (`1a` to `3c`), or `unresolved` with no `security_id`.
- `basket_member`, `basket_snapshot` and `thesis_exclusion` changes, made only by a person's transition, a manual add, the commit's anchors, a link operation, a spin-out, or a SPAC or fund radar attach.
- The run report on the `draft_job` row, a run log file under `data/draft_runs/`, and one steward issue-log event when the run had a gap.
- Five nets, in run order: EFTS (`efts`), business corpus (`corpus_fts`, `corpus_semantic`), ETF holdings (`etf_holdings`), radars, one net with two sources (`spac_radar`, `fund_radar`), tail-sweep (`tail_sweep`); the Gardener writes `gardener` rows outside the job
- Bounds in the job: `_MAX_ENRICH_CIKS` 200 identity fetches, `_MAX_GROUND_CANDIDATES` 250 names screened, batches of 10 on 4 workers; EFTS caps per term (`discovery_hit_cap`, `discovery_broad_hit_cap`)
- Where a left-out name is counted: The run report: EFTS filers, SPAC matches and fund-radar tickers with no `security_master` row; attached ETFs the net cannot read, with the reason; nameless holdings; corpus hits with no security id; failed nets, a business-text search that got no vector included. The Blueprint's `cut_notes`: typed anchors not in the master, boilerplate model terms and entries of the model's draft that could not be read. The commit's reply: typed anchors not in the master (`anchors_not_added`)
- Candidate states: `inbox`, `unresolved` (machine) · `voting`, `silent`, `excluded`, `retired` (human, never overwritten by a later run)
- Invariants: #2 Every feature attaches to a thesis, #3 The model never sources a number, #9 Recall is sacred, #10 The model recommends; a person decides, #11 Exact allowlist, #12 Two tenant scopes

## Path

- **1. Blueprint and Commit: the Card and Its Term Set** (build_studio.py::generate_blueprint · workbench/blueprint.py · build_studio.py::commit_blueprint · term_repo.replace_terms)
  - `BP_REQ` Narrative, Anchors, Seeds: The user gives a name, a narrative, up to 30 anchor tickers, up to 20 anchor ETFs and up to 50 seed terms, and chooses whether the draft may search the web.
  - `BP_DRAFT` The Blueprint Draft: A web-grounded model pass proposes value-chain links with descriptors, umbrella and per-link terms with a recommended tier, suggested ETFs, draft catalysts and draft kill criteria.
  - `BP_GATE` Keep, Demote or Drop Each Term?: Every term is probed once against EFTS page 0 (hits, operating share, cap flags, sample tickers).
  - `D_ANCHOR` Is Each Anchor in the Master?: The commit resolves every anchor ticker and anchor ETF by exact ticker against the shared `security_master`.
  - `COMMIT` Commit: One Card or a Playbook: The user's edited Blueprint is written in one transaction: the card with its links plus the three fixed silent links, its terms, its anchors, and draft catalysts (never counting toward the call) and kill criteria.
  - `TERM_DROPPED` Boilerplate Model Term Removed: A model-proposed term in the boilerplate list never reaches the user's Blueprint; it is named in `cut_notes`, which the wizard shows.
  - `ANCHOR_DROP` Anchor Not in the Master: An anchor ticker with no master row is skipped: no member, no candidate row.
  - `TERMS` thesis_term, Mirrored to term_set: Terms are stored per card in `thesis_term` (term, tier, link scope, authorship, source, last probe stats) and mirrored one way into the card's `term_set`.
  - `ANCHOR_ADD` Anchors Become Members: Each resolved anchor new to the card becomes a basket member signed off by the user and a `thesis_candidate` row in `voting` (or `silent` for an ETF) with source `manual`.
- **2. Terms and the Discovery Job** (build_studio.py::start_discovery · _require_discovery_slot · workbench.py term routes · discovery_v2._normalize_terms)
  - `TERM_EDIT` Edit and Probe Terms: The user replaces card-wide and per-link terms (term cap checked, 409 on breach) and can re-probe up to 30 terms against EFTS page 0 without spending an allowance; the probe stats are saved on matching rows.
  - `DISC_START` Start a Discovery Job: The slot check runs before the allowance: stale jobs are reaped, a second discovery on the same card is a 409, and a full house of running jobs is a 429.
  - `JOB_FAIL` Refused or Failed Job: A refused start writes nothing and spends nothing.
  - `TERM_SRC` thesis_term Rows, Else term_set; Scoped?: The job reads the card's `thesis_term` rows; only when there are none does it read `term_set`.
- **3. The Five Nets and Entity Resolution** (discovery_v2.py::run_multinet_discovery · _merge_efts_into_accum · _run_corpus_net · _run_etf_net · _run_radar_nets · _parse_tail_sweep_lines)
  - `NET1` EFTS Over Every Term: Every term is searched; SIGNAL terms go to `discovery_hit_cap`, shallow BROAD terms to `discovery_broad_hit_cap`.
  - `NET2` Hybrid Search of Stored Item 1 Text: One query per link of the card (its label, descriptor and that link's own terms), run over the stored `security_business_profile` text with Postgres full-text search and, when configured, embeddings.
  - `NET3` Holdings of the Card's ETFs: For each ETF in the card's ETFs link: resolve its series, read the N-PORT for its newest report period (the newest filing for that period, so a late amendment to an older quarter does not replace it), map CUSIP-only holdings through OpenFIGI, and bind each holding by exact ticker.
  - `D_CIK` Does the Filer's CIK Have a Master Row?: Each EFTS filer binds to its CIK's primary `security_master` row, or to nothing.
  - `NET4` SPAC Matches and Fund Launches: SPAC deal matches already stored for this card bind by exact CIK (source `spac_radar`, with the DA flag and matched terms).
  - `ETF_SKIP` An ETF the Net Cannot Read: An attached ETF not in the master, or with no ticker, no resolvable series, no N-PORT filing, none that can be used or a read fault, is skipped and named with its reason in the run report's `etf_unread`.
  - `CIK_DROP` EFTS Filer With No Master Row: The filer is dropped at the bind, never guessed, and counted in the run report's `efts_unbound_count`, shown on the discovery strip's quiet line; Admin's Skipped filings card (`workbench/discovery_skip_log.py`) lists the company until the company list has it when SEC's ticker file has its CIK, and only counts it otherwise.
  - `RADAR_DROP` Radar Match Not in the Master: A SPAC match whose CIK has no master row, or a fund-launch ticker with no master row, is skipped and counted in `spac_unbound_count` or `fund_unbound_count`, and shown on Admin's Skipped filings card (listed when SEC's ticker file has its CIK, else in one count). `spac_hits` and `fund_hits` count only bound names.
  - `ETF_UNRES` Holding Not in the Master: A named holding with no master match becomes an `unresolved` row carrying its ETF, weight, CUSIP and ISIN.
  - `PRE_TIER` Rank Before Enriching: Every bound name is given a coarse tier from its master identity before any SEC fetch, so obvious Tier 3 rows (funds, shells, stale or boilerplate-only mentions) spend no fetch.
  - `ENRICH` Sector, Exchange, Status from SEC: Each queued CIK's submissions JSON gives sector, exchange, listing status and filer category.
  - `SWEEP` The Tail-Sweep: A web-search model pass gets the narrative and every name found so far and lists what is missing: foreign, ADR and newly listed names.
  - `TAIL_UNRES` Sweep Name Not in the Master: A line with no ticker, a non-US listing, a ticker not in the master, or a line the parser could not read becomes an `unresolved` row with its role, listing and raw line.
  - `D_TAIL` Does the Line's Ticker Bind?: Each bullet is parsed tolerantly into name, ticker and role.
- **4. Tiers, the Model's Screen and the Write** (discovery_v2.stratify_tier · llm/blueprint.py::ground_candidates · classify_inbox_sub_tier · candidate_repo.upsert_candidates)
  - `TIER` Coarse Tier on Enriched Identity: Tier 3: an ETF or fund, a blank-check shell with no deal, a non-operating-only EFTS mention, or a stale (over 24 months) EFTS-only mention.
  - `POOL` Tier 1 or 2, Not Inactive, Top 250?: Only Tier 1 and 2 names whose master status is not inactive are screened, sorted by tier, then SIGNAL, corpus or ETF evidence first, then operating hits.
  - `GROUND` Filing-Grounded Synthesis: Per name, from its identity, matched terms and stored Item 1 and segment excerpts, the model may set: a fit summary (numbers stripped, 25 words), `off_thesis` with a reason, one proposed link from the card's real links, and an unverified purity estimate only when the segment excerpt prints segment and total revenue.
  - `UNSCREENED` No Model Verdict: A name the model did not screen keeps `off_thesis` false and `evidence_json.grounded` false, so a strong one still classifies as core (1a) and a weak one as Verify (2a) or 3c.
  - `SUBTIER` Which Sub-Tier, 1a to 3c?: Checked in order, so the 3a to 3c rules win over `off_thesis`: 3a funds; 3b shells with no deal, inactive listings, no ticker, stale EFTS-only; 3c non-operating-only boilerplate.
  - `PERSIST` Upsert: inbox or unresolved: A new bound name is inserted `inbox`; an unbound one `unresolved`.
  - `RUNLOG` Report, Run Log, Issue Log: The job row stores `MultiNetRunReport` (tier counts, unresolved, EFTS pages, failed, capped and empty terms, per-net hits, names left out with no master row, ETFs not read, nameless holdings, id-less corpus hits, failed nets, sweep status and unread lines, rows made from sweep lines with no bullet, names screened without their stored business text, failed ticker lookups, company details read of attempted and the names left out, grounded of attempted).
- **5. The Inbox and the Per-Name Reads** (build_studio.py::get_build_studio · _enrich_candidates · extract_candidate_purity · pipeline/gardener.py · load_saved_run)
  - `GARDENER` Thesis Gardener: On the user's click (or the CLI), the Gardener checks one card with no model: new corpus entrants and radar matches go into the Inbox with source `gardener`; lifecycle events and 10-K mention drops on members become alerts on their rows.
  - `INBOX` The Inbox Read: Every candidate row is joined to master identity, price and the 20-day average dollar volume (the `volume_regime` member's: none under 20 volume bars, with the reason), shares, cash and burn, confirmed purity, other cards holding it and (for members) the Workbench scores.
  - `SAVED_RUN` Load a Saved Run: A saved run file is loaded back as `inbox` rows. `replace_inbox` first deletes the card's current `inbox` rows; `merge` keeps them.
  - `PURITY` Extract Purity (~est): The filing locator finds the revenue-mix passage in the 10-K or 10-Q (or the annual filing for a 20-F or 40-F filer); a model proposes the on-thesis percentage from that passage only.
  - `BTYPE` Business Type: Business type is derived on read from the master sector, name and ticker by fixed maps, and is passed to the grounding model as context.
  - `CONFIRM` Confirmed Purity: Purity becomes a fact only when the user ratifies a value: `fact_revenue_mix` in their own workspace, stamped with who ratified it and whether they kept or changed the estimate.
- **6. Triage: Every State and Transition** (candidate_repo.transition_candidate · build_studio.py transition, bulk, add-manual, links, spin-out)
  - `UNRES_STUCK` Unresolved Rows Stay Unresolved: An `unresolved` row can only be re-marked `unresolved` (seen).
  - `D_TRANS` Which State?: Any bound row may move to any state: `voting`, `silent`, `excluded`, `retired` or back to `inbox`.
  - `MANUAL` Add a Name by Hand: The user picks an exact master row from the search and sends it to `voting` or `silent` (signed off by default).
  - `OFF_BASKET` The Row Leaves the Basket: `excluded` removes any member rows and adds a `thesis_exclusion` with the reason. `retired` removes the member rows, keeps every basket snapshot, records the reason and source and clears the lifecycle alert. `inbox` removes the member rows and any exclusion.
  - `D_PLACE` Valid Link, No Conflict, Under Cap?: `voting` takes the given real links, else the member's current voting links, else the row's proposed links, else no link. `silent` takes exactly one of Context, ETFs or Bench (Context by default).
  - `REFUSED` 422 or 409 Naming the Problem: A link not on the card, a silent link for a voting move, a conflict or a cap breach is refused whole with a sentence; the row and the basket are unchanged.
  - `LINKS` Link Operations and Spin-Out: Rename cascades to members, link-scoped terms and proposed links.
  - `BASKET` basket_member, Snapshot, Exclusions: The card's basket and exclusions are written in the same transaction as the candidate row, so the Inbox and the basket never disagree.
- **7. A Basket Add Starts the Member Load** (workbench.py::start_member_load · _plan_lane · the onboarding chart)
  - `NOLOAD` Nothing New to the Card: A move between links, a silent-to-voting move of a name already on the card, a move back to the Inbox, an exclusion or a retirement adds no id, so no load starts.
  - `MEMBER_LOAD` start_member_load: The commit (once per card in Playbook mode), a transition, a bulk move, a manual add and the SPAC and fund radar attach routes all hand their new ids here after their commit.
  - `ONBOARD` The Member Load (Not Drawn Here): Prices, insider, 8-K and 13D filings and fund shares for the new members load from here; the response carries the job or the queue count.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Term gate | Boilerplate; bare short acronym; SIGNAL over 300 hits or capped | Dropped; demoted to BROAD; demoted to BROAD | `BP_GATE` |
| Anchor resolution | Exact ticker in the master | Member and manual candidate; else skipped (named in the Blueprint's cut_notes and in the commit's reply) | `D_ANCHOR` |
| Start | Discovery already running on the card; running jobs at the cap | 409; 429; else 202 and one chain_draft unit | `DISC_START` |
| Term source | Any thesis_term rows; a link scope | thesis_term else term_set; scoped terms else card-wide | `TERM_SRC` |
| CIK bind | EFTS filer CIK has a master row | Bound; else dropped, counted (`efts_unbound_count`) and shown on Admin | `D_CIK` |
| Enrichment queue | Pre-tier 1 or 2 with a CIK, best first | Enriched up to 200; the rest kept un-enriched and listed (`enrich_skipped`) | `PRE_TIER` |
| Tail-sweep bind | A bullet line with a bare or US-exchange ticker in the master | Bound with source tail_sweep; else unresolved. A bullet that cannot be read is still an unresolved row with its raw line, counted in `tail_unparsed_count` (loud). A line that names several companies, each with its own parenthesis, makes one row per company with the shared role. Unbound rows are told apart by name and ticker: two non-US listings of one name share a row that lists both, and a line for a name that is already an unresolved fund holding adds its role, listing and text to that row | `D_TAIL` |
| Tail-sweep line with no bullet | A short `Name (TICKER)` followed by a separator or comma and a role, for a company the run does not already have | Read like a bullet: bound on an exact ticker in the master, else unresolved, and the row keeps its raw line. These lines are placed after every bullet. On a line with several companies and no role, the first binds and the others are unresolved rows with the symbol as evidence | `D_TAIL` |
| Tail-sweep line that ends at its ticker | No bullet, and nothing after the parenthesis but a colon or period: `Name (TICK)`, a heading such as `Radio frequency (RF):`, or `Name (TSX: ABC)` | Never bound, even when the symbol is in the master: an unresolved row with its raw line, the symbol kept as evidence (`tail_sweep_listing`). The row leaves when a line with the exact same name binds, in either order, and the row shows no other symbol: its text goes on the bound row. A heading with text after it still reads as a company with a role and can bind | `TAIL_UNRES` |
| Tail-sweep table row | A table row in the reply | The header's Ticker or Symbol column decides the symbol and the row binds like a bullet. With no header, one symbol-like cell is the ticker; two make one unresolved row with no ticker, counted as unread (loud). A cell that names several companies, each with its own parenthesis, makes one row per company; a cell with one `Name (TICKER)` and no symbol cell makes none | `D_TAIL` |
| Lines outside the list format, on the report | The run made a row from a line with no bullet | A quiet count of the lines that made a row, with the lines on hover (`tail_unbulleted_count`, up to ten in `tail_unbulleted_lines`); it joins the issues line only when the run has a real gap. An older saved run that recorded `tail_left_out_count` still shows those lines as left out, loud | `RUNLOG` |
| Who is screened | Tier 1 or 2, status not inactive, top 250 by evidence | Sent in batches of 10; else `evidence_json.grounded` false | `POOL` |
| Sub-tier | Fund; shell, inactive, no ticker, stale; boilerplate; off_thesis; core evidence; cap | 3a; 3b; 3c; 2b (Conflict) or 3c; 1a (1b, market cap $25B or more, only on the Inbox read, which has the market cap); else 2a (Verify) or 3c | `SUBTIER` |
| Upsert | Row exists; its state is human | State kept (and tier, links if human); evidence refreshed | `PERSIST` |
| Placement | Real link on the card; one silent link; no conflict; under caps | Basket written; else 422 or 409, nothing written | `D_PLACE` |
| Member load | Ids new to the card | Fast lane or onboarding queue; none when nothing new | `MEMBER_LOAD` |

## Scenarios

1. A SIGNAL name from EFTS becomes a member: `DISC_START [job runs] -> TERM_SRC [1] -> NET1 [filer CIKs] -> D_CIK [bound] -> PRE_TIER [up to 200] -> ENRICH [identity] -> TIER -> POOL [top 250] -> GROUND [off_thesis, fit, link] -> SUBTIER [inbox rows] -> PERSIST [then] -> RUNLOG -> INBOX [triage] -> D_TRANS [voting, silent] -> D_PLACE [ok] -> BASKET [ids new to the card] -> MEMBER_LOAD [job or queue] -> ONBOARD`
2. An EFTS filer with no master row: `DISC_START [job runs] -> TERM_SRC [1] -> NET1 [filer CIKs] -> D_CIK [no row] -> CIK_DROP`
3. A tail-sweep name with no US ticker: `PRE_TIER [names found so far] -> SWEEP -> D_TAIL [no bind] -> TAIL_UNRES [unresolved rows] -> PERSIST -> INBOX [triage] -> D_TRANS [unresolved row] -> UNRES_STUCK`
4. The model calls a strong name off-thesis: `TERM_SRC [2] -> NET2 [4: then radars] -> NET4 [corpus and radar ids] -> PRE_TIER [up to 200] -> ENRICH [identity] -> TIER -> POOL [top 250] -> GROUND [off_thesis, fit, link] -> SUBTIER [inbox rows] -> PERSIST -> INBOX [triage] -> D_TRANS [excluded, retired, inbox] -> OFF_BASKET [rows removed] -> BASKET`
5. A Blueprint commit with typed anchors: `BP_REQ -> BP_DRAFT -> BP_GATE [user edits, commits] -> COMMIT [anchors] -> TERMS -> D_ANCHOR [in master] -> ANCHOR_DROP -> ANCHOR_ADD [anchors added] -> MEMBER_LOAD [job or queue] -> ONBOARD`
6. Too many search pages fail: `DISC_START [job runs] -> TERM_SRC [1] -> NET1 [too many failed pages] -> JOB_FAIL`
7. A member is retired, then found again: `INBOX [triage] -> D_TRANS [excluded, retired, inbox] -> OFF_BASKET [rows removed] -> BASKET [ids new to the card] -> MEMBER_LOAD [none new] -> NOLOAD`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Blueprint, commit, terms, the job, Inbox read, triage routes, purity, Gardener, saved runs | `backend/app/routers/build_studio.py` | `generate_blueprint, commit_blueprint, _commit_single_card, replace_terms, probe_thesis_terms, start_discovery, _require_discovery_slot, get_build_studio, _enrich_candidates, transition_one_candidate, bulk_transition_candidates, add_manual_candidate, mutate_links, spin_out_link, extract_candidate_purity, run_gardener_check, load_saved_run` | `DISC_START` |
| Blueprint orchestration and term gate | `backend/workbench/blueprint.py, term_probe.py` | `build_thesis_blueprint, _gate_blueprint_term, extract_anchor_phrases, probe_terms` | `BP_GATE` |
| Blueprint draft and grounding model seams | `backend/llm/blueprint.py` | `draft_blueprint, ground_candidates, _ground_one_batch, sanitize_no_numbers` | `GROUND` |
| The five nets, tiers and the matrix | `backend/workbench/discovery_v2.py` | `run_multinet_discovery, _normalize_terms, _merge_efts_into_accum, _run_corpus_net, _run_etf_net, _run_radar_nets, _parse_tail_sweep_lines, stratify_tier, classify_inbox_sub_tier, is_etf_or_etp, matches_junk_tell, MultiNetRunReport` | `NET1` |
| Enrichment, sweep cache, ETF overlap | `backend/workbench/enrichment.py, research_runner.py, etf_overlap.py` | `identities_for_ciks, enrich_for_ciks, overlay_identity, run_research, classify` | `ENRICH` |
| Tail-sweep model pass | `backend/llm/chain_decomposition.py` | `research_tail_sweep` | `SWEEP` |
| Candidate store and transitions | `backend/repositories/candidate_repo.py` | `upsert_candidates, transition_candidate, delete_inbox_candidates, HUMAN_STATES` | `PERSIST` |
| Term store | `backend/repositories/term_repo.py` | `replace_terms, update_probe_stats` | `TERMS` |
| Run record and issue log | `backend/workbench/draft_run_log.py, discovery_issues.py, run_loader.py` | `write_build_discovery_run_log, report_degraded, report_failed, read_build_run` | `RUNLOG` |
| Placement rules | `backend/domain/thesis.py, backend/app/workspace_caps.py` | `silent_conflicts, fund_conflicts, context_role_conflicts, voting_thesis, check` | `D_PLACE` |
| Workbench routes on this path | `backend/app/routers/workbench.py` | `start_member_load, _plan_lane, ratify_fact, read_scored` | `MEMBER_LOAD` |
| Gardener | `backend/pipeline/gardener.py` | `run_gardener, _upsert_inbox_entrant` | `GARDENER` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| `POST /build/blueprint` | Any signed-in user | `require_user`, `allowance.charge("term_run")` |
| `POST /build/commit-blueprint`, `PUT .../terms`, `POST .../terms/probe` | Any signed-in user, own workspace | `get_workspace` / `get_thesis_or_404`, `workspace_caps.check`; the probe is uncounted |
| `POST /build/theses/{id}/discover` | Any signed-in user, own card | `_require_discovery_slot` (409, 429) before `allowance.charge("chain_draft")`; only a steward's run writes master identity |
| Transition, bulk, add-manual, links, spin-out, mark-seen, load a saved run | Any signed-in user, own card | `get_thesis_or_404`; placement rules and caps in `candidate_repo.transition_candidate` |
| `POST .../candidates/{id}/extract-purity` | Any signed-in user, own card | `allowance.charge("extract")`; writes the candidate row only |
| `POST .../gardener-check` | Any signed-in user, own card | `get_thesis_or_404`; no model, no push |
| Business-type re-tag | Steward | `require_super_admin` |
| `POST /workbench/facts` for purity | Any signed-in user, own workspace | `ratify_fact`; share counts and cash are steward-only |

## Settings

| Knob | Owner | Read by |
|---|---|---|
| `discovery_hit_cap`, `discovery_broad_hit_cap`, `discovery_max_workers`, `discovery_degraded_ratio` | Operator (`domain/settings.py`) | Net 1, EFTS |
| `llm_research_cache_ttl_s` (zero means the job's six-hour default) | Operator | The tail-sweep cache |
| `draft_jobs_max_running`, `draft_job_running_ttl_s` | Operator | The job's slot check and reaper |
| `allowance_chain_draft_per_day`, `allowance_term_run_per_day`, `allowance_extract_per_day`, `allowance_price_pull_per_day` | Operator | The allowance charges and the fast lane |
| `onboard_fast_lane_max`, `ingest_jobs_max_running` | Operator | `start_member_load` |
| `_MAX_ENRICH_CIKS`, `_MAX_GROUND_CANDIDATES`, `LARGE_CAP_CONTEXT_USD`, `_STALE_DAYS` (module constants) | Operator, by PR | `run_multinet_discovery`, the matrix |
| `BLUEPRINT_SIGNAL_MAX_HITS`, `MAX_PROBED_TERMS_PER_LINK` (module constants) | Operator, by PR | The Blueprint gate |

## Known limits

- A typed anchor not in the master is named in the Blueprint's `cut_notes` and in the commit's reply (`anchors_not_added`); the wizard shows the names before it opens the card.
- Still uncounted: a fund launch whose series is flagged private-to-public is skipped with no count (one with no symbol on file is counted, `fund_no_symbol_count`). A tail-sweep line outside the bullet format is recognized by its shape (a short `Name (TICKER)` or a table row with a symbol), so an unusual format can still be missed: a no-ticker marker alone on a line (`Name (NO US TICKER)`) reads as a heading and makes no row, and a company named only inside a sentence makes none; neither is counted. A line that starts `Name (TICK), ...` reads as a company line. A bound row made from a line with no bullet takes a place among the 250 names the model screens like any other tier 2 row, so in a run over that cap another row can go unscreened; that row is still made.
- Unresolved holdings with one name and no ticker share one Inbox row even when their CUSIPs differ (the Inbox keys an unbound row on ticker and name); every weight is kept on the row with its CUSIP and ISIN.
- A later run never re-binds an `unresolved` row: once the company binds, it gets a second row and the unresolved one stays. A manual add of it does the same.
- The corpus net builds one query per link, the three fixed silent links included, and never adds the card-wide terms to a query when the card has links.
- The job reads `thesis_term` when the card has any rows; a card whose terms are only in `term_set` (written before `thesis_term` existed) is searched on `term_set`.
- The Inbox recomputes each row's sub-tier on read without the corpus sections, from the sample filings' forms, so it can differ from the stored `triage_tier` the counts use.
- An `unresolved` row can never be accepted, excluded or deleted; it stays in the Inbox's unresolved count.
- A failed job keeps nothing: what the other nets found in that run is lost with the rollback.

## Acceptance questions

1. Where in a Build Studio discovery run can a company leave the flow without being counted anywhere, and which nets can still bring it back?
2. What may the grounding model decide about a candidate, what can it never decide, and how does its `off_thesis` flag change the name's tier?
3. A name was excluded last month and a new discovery run finds it again. What state is it in afterward, and what does the run refresh on its row?
4. Why can a tail-sweep name with no US ticker not be accepted, and how can that company still reach the basket?
5. Which writes start the member load, and which basket changes start none?

## Related

- Interactive flowchart: [discovery-to-basket.html](./discovery-to-basket.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Underneath: [sec-efts.md](./sec-efts.md) (EFTS search and the probe), [form-nport.md](./form-nport.md) (ETF holdings), [daily-index.md](./daily-index.md) (the SPAC and fund radars). Downstream: [onboarding.md](./onboarding.md), the `onboarding` chart (the member load).
- Owning repo docs: `docs/BUILD_STUDIO.md`, `docs/DISCOVERY.md`, `docs/WORKBENCH.md`, `docs/INVARIANTS.md`
