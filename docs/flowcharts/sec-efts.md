# SEC Full-Text Search (EFTS) processing flowchart

> **Verified against code, 2026-12-17.** The 38 backend files this chart cites are unchanged since that check (docstrings, comments and whitespace aside).

End-to-end processing of SEC EDGAR Full-Text Search (`https://efts.sec.gov/LATEST/search-index`) across its four consumers in Alpha Deck: Build Studio pre-flight term probing, discovery enumeration (Build Studio, the legacy Workbench draft and the operator's `pipeline.backfill_surfaced_terms`), weekly monthly term-mention counting for Narrative Adoption dashboards, and single-company vendor share-count filing searches for steward evidence. Plain users trigger interactive term probes and discovery jobs inside their own workspace and view Narrative Adoption dashboards; the machine runs weekly term mentions, nightly steward-queue filing searches, and Saturday vendor sweeps through the cron sidecar; the operator runs dry-run or `--apply` backfills and `--filings-only` checks; the steward views vendor filing search hits on Admin screens and the steward MCP tool. EFTS never feeds a call detector, Replay mirror, Editions cut, platform value writer, or whole-market radar (invariants #3, #4, #9, #10, #11). A discovered name reaches a call only when a person moves its Inbox candidate into the basket; from then on the call reads that member's own prices and filings, never an EFTS count.

Where a name can be dropped (invariant #9): an EFTS filer CIK with no `security_master` row is skipped at the bind in both discovery paths; Build Studio counts it on its run report (`efts_unbound_count`), the legacy draft does not. Only the tail-sweep or the ETF net can bring that company back. A term can also drop out before discovery: the Blueprint gate drops boilerplate terms (named in `cut_notes`), and the wizard starts 0-hit and over-cap terms unchecked. Everything after the bind is kept: failed pages, capped terms and empty terms are named on the run report, and every bound candidate lands in an Inbox tier. Read this companion alongside [sec-efts.html](./sec-efts.html) and the owning docs (`docs/DISCOVERY.md`, `docs/BUILD_STUDIO.md`, `docs/DATA_SOURCES.md`, `docs/FILINGS.md`, `docs/VENDOR_SHARE_CHECK.md`, `docs/dashboards/narrative-adoption.md`, `docs/CRON_SIDECAR.md`).

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [sec-efts.html](./sec-efts.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

End-to-end processing of SEC EDGAR Full-Text Search (`https://efts.sec.gov/LATEST/search-index`) across its four consumers in Alpha Deck: Build Studio Blueprint / pre-flight term probing, discovery enumeration (Build Studio Net 1, the legacy Workbench draft, and the operator's `pipeline.backfill_surfaced_terms` CLI), weekly monthly term-mention counts for the Narrative Adoption dashboards, and single-company vendor share-count filing searches for steward evidence. Every live call flows through one cache-first `EdgarClient`, one Postgres global `sec_request_budget`, and the `_check_body` + `_check_efts_page` response checks. EFTS is display, discovery, and steward evidence only: it never feeds a call detector, Replay mirror, Editions cut, or whole-market radar (invariants #3, #4, #9, #10, #11). A discovered name reaches a call only after a person moves its Inbox candidate into the basket; the call then reads that member's own prices and filings, never an EFTS count. Recall (invariant #9): an EFTS filer CIK with no `security_master` row is dropped at the bind, never guessed; Build Studio counts it on its run report (`efts_unbound_count`), the legacy draft does not.

- Discovery & probe tables (`WORKSPACE` scope): `thesis_candidate` (`state='inbox'` / `'unresolved'`, Build Studio), `thesis_term` probe telemetry (`last_probe_*`), and write-only run artifacts under `data/draft_runs/` (legacy Workbench `draft-chain` is response-only in memory plus run log).
- Monthly mentions (`WORKSPACE` scope): `fact_term_mentions` (append-only `no_update`, display-only, excluded from Replay mirrors) and run artifacts under `data/term_mentions/`.
- Steward filing evidence (`DATA` scope): `vendor_share_filing_search` (append-only `no_update`, one row per `(company, vendor, searched_count)`, steward-only).
- SEC Endpoint: `https://efts.sec.gov/LATEST/search-index` — 3 query shapes (`from=N`, `dateRange=custom`, `ciks=<10>`)
- Disk Cache Namespaces: Mutable default-refresh: `efts/` (`_DEFAULT_CACHE_TTL_S`), `efts_month/` (`RECURRING_CACHE_TTL_S`), `efts_phrase/` (interactive / recurring)
- Global SEC Budget: `sec_request_budget` Postgres upsert (`LANE_INTERACTIVE` vs `LANE_RECURRING`, `LANE_DEPTH`, local half-rate DB fallback)
- Non-Consumer Boundary: 0 call detectors (`SignalPointInTimeData`), 0 Replay/Editions tables (`DISPLAY_ONLY_FACT_TABLES`), 0 SPAC/Fund radar reads
- Invariants: #1 No lookahead, #3 Deterministic triggers, #4 Opinionated on timing, #6 Explainability, #9 Recall is sacred, #10 Person decides, #11 Exact membership, #12 Two tenant scopes

## Path

- **1. Entry Points & Query Shapes** (term_probe.py · discovery_v2.py · discovery.py · term_mentions.py · vendor_share_filing_search.py)
  - `T_PROBE` Blueprint & Term Probe: Two interactive Build Studio routes probe candidate search terms against EFTS page 0 before launching full discovery.
  - `T_DISC` Multi-Net & Draft Discovery: Interactive async discovery jobs enumerate US filers from a card's persisted SIGNAL and BROAD term set under concurrency ...
  - `T_TM` Weekly & Backfill Term Mentions: Counts monthly SEC filings mentioning each live card's SIGNAL terms (BROAD never counted) across a rolling calendar window.
  - `T_VS` Vendor Share Filing Search: When Massive.com's stored share count differs from the platform count or waiting candidate, prepares one exact-phrase EFTS query ...
- **2. SEC Client, Cache & Budget** (EdgarClient · sec_request_budget · polite_get · _check_efts_page (EftsErrorBody))
  - `CACHE_CHK` Disk Cache Freshness Check: All three EFTS prefixes fall in `EdgarClient`'s default mutable class (never `_IMMUTABLE_PREFIXES` `forms/` or `_FILING_GATED_PREFIXES` `companyfacts/`).
  - `BUDGET` Global SEC Budget & Polite HTTP GET: Coordinates every process talking to SEC under one Postgres slot table so concurrent API discovery, cron jobs, and ...
  - `VAL_BODY` Validate EFTS Search-Results Page: Rejects SEC 2xx-wrapped error replies (such as `ConnectionError: getaddrinfo EBUSY`) before counting completion or writing cache; poisoned cached copies on ...
  - `FAIL_PATH` Loud Failure, Retry or Defer: A failed EFTS fetch or error body NEVER masquerades as zero hits across any of the four consumers.
- **3. Mode Parsers & Pagination** (Page-0 probe · 2-phase per-tier discover() · monthly form/entity aggs · search_company_phrase())
  - `P_PROBE` Page-0 Telemetry & Term Filter: Scores each candidate term's filing volume, operating-form share, cap risk, and sample master tickers from a single page-0 ...
  - `P_DISC` Per-Tier Pagination & Pair Hit: Enumerates distinct filer CIKs across all card terms concurrently with deterministic input-order merging and per-tier hit caps.
  - `P_TM` Monthly Counts & New-Filer Walk: Parses one EFTS monthly reply into four additive form groups plus distinct filer CIKs, then walks months ascending ...
  - `P_VS` Single-Company Phrase Parse: Executes one page-0 EFTS query scoped to one 10-digit CIK and parses linkable filing hits without any date ...
- **4. Resolution & Persistence** (Exact CIK allowlist (#11, unbound CIKs dropped) · 1a..3c + unresolved · thesis_candidate · fact_term_mentions · vendor_share_filing_search)
  - `RES_DISC` CIK Master Bind & Stratification: Binds EFTS CIKs strictly against the `security_master` allowlist (never fuzzy guessing), merges sibling Build Studio nets, and stratifies ...
  - `DB_CAND` Thesis Candidate Inbox & Term Probe Stats: Build Studio stages every discovered candidate into `thesis_candidate` + durable `draft_job` and persists `thesis_term` probe stats; legacy Workbench ...
  - `DB_TM` Append Monthly Term Mentions: Appends versioned monthly counts under each card's workspace using store-on-diff per term transaction.
  - `DB_VS` Append Vendor Filing Search: Appends one immutable evidence row per `(company, vendor, searched_count)` under `DATA_TENANT_ID`, committing after each company.
- **5. Surfaces & Boundaries** (Build Studio · Narrative Adoption & Dashboards · Steward Admin / MCP · Strict Non-Consumers (#3, #4, #9, #10))
  - `UI_BS` Build Studio & Workbench Surfaces: Presents pre-flight probe metrics, stratified Inbox candidates, and EFTS honesty telemetry so the user decides every roster promotion.
  - `UI_DASH` Narrative Adoption & Dashboards: Three read-only cross-card and single-card dashboards read `PointInTimeData.term_mentions` on the selected as-of date.
  - `UI_STEW` Steward Admin & Agent Tools: Surfaces stored vendor filing search matches with direct SEC archive document links strictly to stewards on Admin screens ...
  - `BOUNDARY` Never Feeds Calls, Replay, Editions, Platform Values, or Whole-Market Radars: Hard code and test boundaries isolate EFTS from every trading call, historical replay mirror, platform value writer, and ...

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Discovery slot & allowance order | Build Studio `_require_discovery_slot`: active thesis job (409) or global cap (429); legacy `draft-chain`: `require_draft_room` (global 429) | Build Studio rejects both 409 & 429 BEFORE `allowance.charge('chain_draft')`; legacy `draft-chain` rejects only global 429 before charging | `T_DISC` |
| Term mentions lock & window yield | `--apply` inside nightly window, lock 6 held, or call-of-record lock 1 held (probed between terms); or `--weekly` on empty table | Refuse or stop cleanly keeping finished terms (exit 75); `--weekly` no-ops on empty table (exit 0) | `T_TM` |
| Vendor count searchability | Differing vendor count < `MIN_SEARCHED_COUNT`, non-whole number, or company has no master CIK | Skip EFTS (`0` requests) and append `status='not_searched'` with reason | `T_VS` |
| Cache freshness & TTL class | Key under `efts/`, `efts_month/`, or `efts_phrase/` past TTL (`_DEFAULT_CACHE_TTL_S` / `RECURRING_CACHE_TTL_S`), missing, or poisoned | Live client refetches on miss/stale/poisoned copy; `--no-live` serves stale copies and raises `CacheMiss` (missing) or `InvalidBody` (poisoned) | `CACHE_CHK` |
| Global SEC budget & throttle | Any live SEC attempt (including retries) or HTTP 429/503 throttle response | Reserve slot in `sec_request_budget` (`LANE_DEPTH` per lane; local half-rate fallback on DB outage); 429/503 penalizes every process globally | `BUDGET` |
| EFTS body validation | Response has top-level `errorType`, lacks `hits.hits` list, or lacks non-bool int `hits.total.value` | Live reply raises `InvalidBody` (`errorType`, from `_check_body`) or `EftsErrorBody` (no results page, from `_check_efts_page`) before completion/cache write; poisoned cached copy triggers live refetch when `allow_live=True` | `VAL_BODY` |
| Blueprint SIGNAL precision filter | LLM-proposed term in `_DROP_TERMS`, bare short acronym (`_SHORT_ABBREV_RE`), or live probe exceeds `BLUEPRINT_SIGNAL_MAX_HITS` / cap markers | Drop generic boilerplate or demote SIGNAL to BROAD (user can still override) | `P_PROBE` |
| Per-tier pagination cap, degraded threshold & ops issues | Keyword `total` exceeds tier cap (`SIGNAL` deep / `BROAD` shallow); or post-retry failed page ratio > `degraded_ratio`; or any recall-loss gap on completed/failed discovery | Record `capped_terms`; raise `DiscoveryDegraded` past threshold (else report `coverage.failed_terms`); `discovery_issues` enqueues one privacy-preserving `ops_issue` (`area='discovery'`, #12) for `GET /admin/issues` | `P_DISC` |
| Monthly gap deferral & exact filer check | Unstored month fails (no earlier version); or `documents > len(page)` and `entity_filter` incomplete | Defer all later planned months for that card-term (no `new_filers` across a gap); mark `filers_sampled=True` | `P_TM` |
| Vendor phrase linkability & consecutive fault stop | `total > 0` with zero linkable accessions; or `MAX_FAILURES_IN_A_ROW` consecutive search failures | Raise `EftsErrorBody` (store nothing); stop search unit keeping already committed companies | `P_VS` |
| Exact CIK allowlist & stratification | Enumerated CIK present vs absent in `security_master`; operating vs boilerplate / stale (`_STALE_DAYS`) / ETF / shell; the grounding model's `off_thesis` | Bind strictly by exact CIK (invariant #11); a CIK with no master row is dropped and counted (`efts_unbound_count`; the legacy draft does not count it); stratify every bound candidate into `1a`..`3c` with no drop (`off_thesis` moves a name to `2b` / `3c`); Build Studio stages `thesis_candidate` only (invariant #10) | `RES_DISC` |

## Scenarios

1. Blueprint & Pre-Flight Term Probe: `T_PROBE [efts/*_0] -> CACHE_CHK [miss / stale (live)] -> BUDGET [2xx body] -> VAL_BODY [page-0 + aggs] -> P_PROBE [persist probe stats] -> DB_CAND [Inbox, terms & honesty strip] -> UI_BS`
2. Build Studio Net 1 Discovery: `T_DISC [efts/*_<from>] -> CACHE_CHK [miss / stale (live)] -> BUDGET [2xx body] -> VAL_BODY [paginated hits] -> P_DISC [CIKs + hit metadata] -> RES_DISC [Inbox / unresolved] -> DB_CAND [Inbox, terms & honesty strip] -> UI_BS [never auto-votes (#10)] -> BOUNDARY`
3. Shared Page-0 Cache Hit (0 SEC Calls): `T_DISC [efts/*_<from>] -> CACHE_CHK [cached hit] -> VAL_BODY [paginated hits] -> P_DISC [CIKs + hit metadata] -> RES_DISC [Inbox / unresolved] -> DB_CAND`
4. Weekly Monthly Term Mentions -> Dashboards: `T_TM [efts_month/*] -> CACHE_CHK [miss / stale (live)] -> BUDGET [2xx body] -> VAL_BODY [month aggs] -> P_TM [store-on-diff] -> DB_TM [PIT.term_mentions] -> UI_DASH [off SignalPIT / Replay (#4)] -> BOUNDARY`
5. Vendor Share Count Found in SEC Filings: `T_VS [efts_phrase/*] -> CACHE_CHK [miss / stale (live)] -> BUDGET [2xx body] -> VAL_BODY [CIK phrase hits] -> P_VS [found / not_found] -> DB_VS [vendor_evidence.filing_hits] -> UI_STEW [evidence only; 0 fact writes] -> BOUNDARY`
6. Vendor Share Count Bypass (not_searched): `T_VS [not_searched (0 EFTS)] -> DB_VS [vendor_evidence.filing_hits] -> UI_STEW`
7. 2xx Error Reply or Exhausted Retries (Loud): `T_DISC [efts/*_<from>] -> CACHE_CHK [miss / stale (live)] -> BUDGET [2xx body] -> VAL_BODY [InvalidBody] -> FAIL_PATH`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| EFTS URL builder, validation, 2-phase discover & phrase search | `backend/ingest/edgar/fulltext.py` | `discover, _fetch_page, _check_efts_page, EftsErrorBody, _pair_hit, classify, OPERATING_FORMS, search_company_phrase, phrase_cache_key, padded_cik` | `P_DISC` |
| Cache-first SEC client, TTL classes & InvalidBody guard | `backend/ingest/edgar/client.py` | `EdgarClient, _is_stale, _check_body, _error_reply, RECURRING_CACHE_TTL_S, InvalidBody` | `CACHE_CHK` |
| Global Postgres SEC budget, fair-share lanes & polite HTTP | `backend/ingest/sec_budget.py, backend/ingest/http.py` | `SecBudget, BudgetStore, LANE_INTERACTIVE, LANE_RECURRING, LANE_DEPTH, polite_get, RateLimiter` | `BUDGET` |
| Pre-flight EFTS term probe & Blueprint term filter | `backend/workbench/term_probe.py, backend/workbench/blueprint.py` | `probe_terms, _probe_one_term, _parse_form_aggregation, build_thesis_blueprint, _gate_blueprint_term, BLUEPRINT_SIGNAL_MAX_HITS, MAX_PROBED_TERMS_PER_LINK` | `P_PROBE` |
| Build Studio multi-net discovery, stratification, ops issues & API routes | `backend/workbench/discovery_v2.py, discovery_issues.py, backend/db/ops_issue.py, backend/app/routers/build_studio.py, admin_issues.py` | `run_multinet_discovery, _merge_efts_into_accum, stratify_tier, classify_inbox_sub_tier, chain_draft_gaps, generate_blueprint, commit_blueprint, probe_thesis_terms, _require_discovery_slot, start_discovery` | `RES_DISC` |
| Legacy Workbench discovery & draft-chain async job | `backend/workbench/discovery.py, backend/app/routers/workbench.py` | `run_discovery, _relabel_placeable, DiscoveryNoTerms, DiscoveryNoSeeds, DiscoveryEmpty, execute_draft, start_draft_chain, require_draft_room` | `T_DISC` |
| Operator CLI that re-runs discovery to freeze members' surfaced terms | `backend/pipeline/backfill_surfaced_terms.py` | `backfill_thesis, run_backfill, main` | `T_DISC` |
| Monthly term-mentions pipeline, job lock 6, cron schedule & step status | `backend/pipeline/term_mentions.py, backend/pipeline/run_lock.py, backend/pipeline/cron_steps.py, backend/scripts/daily_cron.sh` | `run, build_plan, month_url, month_cache_key, fetch_group, parse_month, form_group, target_rows, LOCK_ID_TERM_MENTIONS, term_mentions_loop, note_step` | `P_TM` |
| Monthly mentions dashboards & PIT display accessor | `backend/dashboards/narrative_adoption.py, forming_quietly.py, theme_leaderboard.py, backend/signals/base.py` | `narrative_adoption, PointInTimeData.term_mentions` | `UI_DASH` |
| Vendor share filing search, nightly runner & weekly sweep | `backend/pipeline/vendor_share_filing_search.py, vendor_share_evidence.py, vendor_share_check.py, backend/scripts/daily_cron.sh` | `run_filing_search, differing, unsearched, not_searched_reason, run_vendor_share_evidence, main, vendor_share_check_loop` | `T_VS` |
| Vendor filing search store, steward views & Admin/MCP routes | `backend/repositories/vendor_share_repo.py, backend/platform_values/vendor_evidence.py, backend/app/routers/admin_platform_values.py, backend/agent_tools/views/admin/shared_facts.py` | `append_filing_search, filing_searches, search_of, load, evidence, filing_hits, disagreements` | `UI_STEW` |
| Display-only & non-consumer architectural guards | `backend/db/bitemporal.py, backend/ingest/edgar/dailyindex.py, backend/tests/replay/test_display_only_tables.py, backend/tests/pipeline/test_vendor_share_schedule.py` | `DISPLAY_ONLY_FACT_TABLES, fetch_daily_index` | `BOUNDARY` |

## Who can do what

| Entry point, route, or CLI | Who | Enforced by |
|---|---|---|
| `POST /build/blueprint`, `POST /build/commit-blueprint`, `POST /build/theses/{id}/terms/probe`, `POST /build/theses/{id}/discover` | Anyone signed in (own workspace) | `require_user`, `get_thesis_or_404`, `_require_discovery_slot` (409 and 429 before allowance), `allowance.charge("term_run")` (blueprint) / `allowance.charge("chain_draft")` (discover; probe is uncounted); plain users never write `security_master` (`steward=user.is_super_admin`) |
| `POST /workbench/theses/{id}/draft-chain` | Anyone signed in (own workspace) | `require_user`, `require_draft_room` (global 429 before allowance), `allowance.charge("chain_draft")`, `get_thesis_or_404`; response-only in memory (`workbench/draft_jobs.py`) plus `data/draft_runs/` log; plain users overlay identity in memory only |
| `GET /dashboards/narrative-adoption/{thesis_id}`, `/dashboards/narrative-adoption/cards`, `/dashboards/forming-quietly`, `/dashboards/theme-leaderboard` | Anyone signed in (own workspace) or `system` warm-up | `require_user` + `get_workspace` (`X-Alphadeck-Workspace` honored only for `system` principal) |
| `GET /admin/platform-values/...`, `GET /admin/issues` (read-only), and steward `get_shared_facts` MCP tool (vendor filing search hits, degraded discovery reports, cron step status) | Steward | `require_super_admin` (`app/main.py`, `app/routers/admin_issues.py`, `tests/app/test_admin_platform_values_vendor_api.py`); plain users never see vendor readings, filing searches, or ops issues |
| `python -m pipeline.backfill_surfaced_terms` (`--thesis` / `--baskets`, `--live`, `--overwrite`, `--force`) | Operator | No route; writes `basket_member.surfaced_terms` only, commits per card, refuses a card whose run had failed terms (exit 1) unless `--force`; cache-only unless `--live` |
| `python -m pipeline.term_mentions` (`--backfill` / `--weekly`, `--apply`) and cron `term_mentions_loop` | Operator (CLI) / Machine (weekly cron + boot catch-up) | Dry run by default (`conn.read_only = True`); `--apply` takes `LOCK_ID_TERM_MENTIONS` (6), yields to nightly window and call-of-record lock 1 (exit 75); cron records `data/cron_steps/term_mentions.json` via `note_step` for Admin Issues and calls `warm_dashboards` on success |
| `python -m pipeline.vendor_share_check` (`--apply`, `--filings-only`), nightly `vendor_share_evidence`, and cron `vendor_share_check_loop` | Operator (CLI) / Machine (nightly last step & weekly cron) | Dry run by default (`conn.read_only = True`); CLI refuses/stops inside nightly window (exit 75) and ignores superseded audit findings when ranking queue reasons; cron records `data/cron_steps/vendor_share_check.json` via `note_step` for Admin Issues; nightly stops within `RESERVE_S` of `cron_run_timeout_s`; writes `DATA_TENANT_ID` only (`require_write_tenant`) |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_USER_AGENT`, `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_CRON_AT`, `ALPHADECK_CRON_RUN_TIMEOUT_S` | `backend/domain/settings.py` | Yes (API and cron) |
| `ALPHADECK_DISCOVERY_HIT_CAP`, `ALPHADECK_DISCOVERY_BROAD_HIT_CAP` | `backend/domain/settings.py` | Yes (API only) |
| `ALPHADECK_DISCOVERY_MAX_WORKERS`, `ALPHADECK_DISCOVERY_DEGRADED_RATIO`, `ALPHADECK_EDGAR_RATE_PER_SEC`, `ALPHADECK_HTTP_TIMEOUT_S`, `ALPHADECK_ONBOARD_WINDOW_BEFORE_MIN`, `ALPHADECK_ONBOARD_WINDOW_AFTER_MIN`, `ALPHADECK_DRAFT_JOB_RUNNING_TTL_S`, `ALPHADECK_SEC_ARCHIVES_BASE` | `backend/domain/settings.py` | No (Settings defaults only) |
| `ALPHADECK_DRAFT_JOBS_MAX_RUNNING`, `ALPHADECK_ALLOWANCE_CHAIN_DRAFT_PER_DAY`, `ALPHADECK_ALLOWANCE_TERM_RUN_PER_DAY` | `backend/domain/settings.py` | Yes (API only) |
| `ALPHADECK_VENDOR_SHARE_FILING_SEARCH_MAX_NAMES`, `ALPHADECK_VENDOR_SHARE_CHECK_THRESHOLD_PCT`, `ALPHADECK_VENDOR_SHARE_EVIDENCE_MAX_NAMES`, `ALPHADECK_VENDOR_SHARE_EVIDENCE_FRESH_DAYS` | `backend/domain/settings.py` | Yes (API and cron) |
| `TERM_MENTIONS`, `TERM_MENTIONS_DOW`, `TERM_MENTIONS_AT`, `TERM_MENTIONS_TIMEOUT_S`, `VENDOR_SHARE_CHECK`, `VENDOR_SHARE_CHECK_DOW`, `VENDOR_SHARE_CHECK_AT`, `VENDOR_SHARE_CHECK_TIMEOUT_S` | `backend/scripts/daily_cron.sh` (host vars `ALPHADECK_TERM_MENTIONS*`, `ALPHADECK_VENDOR_SHARE_CHECK*`) | Yes (cron only) |
| `TERM_MENTIONS_RETRY_S`, `TERM_MENTIONS_RETRIES` | `backend/scripts/daily_cron.sh` | No (script defaults) |

## Known limits

- The global SEC budget (`sec_request_budget`) is scoped per Postgres database; prod and a dev stack running on the same host share an outbound IP without sharing a budget row.
- EFTS returns every filer CIK whose filings mention a term, but discovery keeps only CIKs present in `security_master`: the rest (foreign-only, unlisted, or simply missing from the master) are dropped at the bind, counted on Build Studio's run report (`efts_unbound_count`) but not on the legacy draft's. They rely on the ETF holdings and directed web tail-sweep nets (Build Studio) or the tail-sweep (legacy draft); a filer with no US filing never appears in EFTS at all.
- Per-tier hit caps (`discovery_hit_cap`, `discovery_broad_hit_cap`) truncate deep pages on high-volume terms; truncated terms are always surfaced in `capped_terms` rather than hidden.
- Narrative Adoption and the cross-card dashboards sum `fact_term_mentions` counts across a card's SIGNAL terms at read time (so a filing matching two terms counts under both); each stored row marks `filers_sampled=True` whenever neither the `PAGE_SIZE` page-0 slice nor `entity_filter` covers every matching filer.
- `vendor_share_filing_search` issues one page-0 query per `(company, vendor, searched_count)` with no date filter and keeps up to `_PHRASE_HITS_KEPT` newest hits; a hit proves the comma-formatted digits appear in the filing, never that the filing labels them as a share count.
- `POST /build/theses/{id}/terms/probe` bounds each call via `ProbeTermsRequest` in `app/routers/build_studio.py` and `build_thesis_blueprint` caps live probing at `MAX_PROBED_TERMS_PER_LINK` per link, keeping unprobed terms visible in `cut_notes`.

## Acceptance questions

1. Which parts of Alpha Deck query SEC full-text search, and which of them run on a schedule rather than on a person's click or command?
2. A SIGNAL term matches tens of thousands of filings. How far does discovery page through it, and does the run say it stopped short?
3. Full-text search returns a filer whose CIK has no row in the company master. What happens to that company in discovery, and does the run report count it?
4. SEC answers a full-text query with HTTP 200 but an error message in the body. Is it read as zero hits, and is the reply cached?
5. When does the monthly term-mentions count run, which of a card's terms does it count, and does the count ever feed a call?
6. A company's Massive.com share count differs from the platform's. When is SEC full-text search asked about that number, when is the search skipped, and who sees the result?

## Related

- Interactive flowchart: [sec-efts.html](./sec-efts.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Neighboring steps: Build Studio Net 3 ETF holdings [form-nport.html](./form-nport.html); Net 5 identity enrichment [submissions-json.html](./submissions-json.html); the SPAC and Fund radars behind Net 4 [daily-index.html](./daily-index.html)
- Owning repo docs: `docs/DISCOVERY.md`, `docs/BUILD_STUDIO.md`, `docs/DATA_SOURCES.md`, `docs/FILINGS.md`, `docs/VENDOR_SHARE_CHECK.md`, `docs/dashboards/narrative-adoption.md`, `docs/CRON_SIDECAR.md`, `docs/INVARIANTS.md`
