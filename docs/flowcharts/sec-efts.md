# SEC Full-Text Search (EFTS) processing flowchart

End-to-end processing of SEC EDGAR Full-Text Search (`https://efts.sec.gov/LATEST/search-index`) across all four consumers in Alpha Deck: Build Studio pre-flight term probing, Build Studio and Workbench discovery enumeration, weekly monthly term-mention counting for Narrative Adoption dashboards, and single-company vendor share-count filing searches for steward evidence. Plain users trigger interactive term probes and discovery jobs inside their own workspace and view Narrative Adoption dashboards; the machine runs weekly term mentions, nightly steward-queue filing searches, and Saturday vendor sweeps through the cron sidecar; the operator runs dry-run or `--apply` backfills and `--filings-only` checks; the steward views vendor filing search hits on Admin screens and the steward MCP tool. EFTS never feeds a call detector, Replay mirror, Editions cut, platform value writer, or whole-market radar (invariants #3, #4, #9, #10, #11). Read this companion alongside [sec-efts.html](./sec-efts.html) and the owning docs (`docs/DISCOVERY.md`, `docs/BUILD_STUDIO.md`, `docs/DATA_SOURCES.md`, `docs/FILINGS.md`, `docs/VENDOR_SHARE_CHECK.md`, `docs/dashboards/narrative-adoption.md`, `docs/CRON_SIDECAR.md`).

## Code

| Piece | Module and symbols |
|---|---|
| EFTS URL builder, page validator, two-phase enumerator, and phrase search | `backend/ingest/edgar/fulltext.py` (`discover`, `_fetch_page`, `_check_efts_page`, `EftsErrorBody`, `_pair_hit`, `classify`, `OPERATING_FORMS`, `search_company_phrase`, `phrase_cache_key`, `padded_cik`) |
| Cache-first SEC client, TTL classes, and body check | `backend/ingest/edgar/client.py` (`EdgarClient`, `_is_stale`, `_check_body`, `_error_reply`, `RECURRING_CACHE_TTL_S`, `InvalidBody`) |
| Global Postgres SEC budget, fair-share lanes, and polite HTTP | `backend/ingest/sec_budget.py` (`SecBudget`, `BudgetStore`, `LANE_INTERACTIVE`, `LANE_RECURRING`, `LANE_DEPTH`), `backend/ingest/http.py` (`polite_get`, `RateLimiter`) |
| Pre-flight EFTS term probe and Blueprint precision filter | `backend/workbench/term_probe.py` (`probe_terms`, `_probe_one_term`, `_parse_form_aggregation`), `backend/workbench/blueprint.py` (`build_thesis_blueprint`, `_gate_blueprint_term`, `BLUEPRINT_SIGNAL_MAX_HITS`, `MAX_PROBED_TERMS_PER_LINK`) |
| Build Studio multi-net discovery, stratification, issue reporting, and API routes | `backend/workbench/discovery_v2.py` (`run_multinet_discovery`, `_merge_efts_into_accum`, `stratify_tier`, `classify_inbox_sub_tier`), `backend/workbench/discovery_issues.py` (`chain_draft_gaps`), `backend/db/ops_issue.py`, `backend/app/routers/build_studio.py` (`generate_blueprint`, `commit_blueprint`, `probe_thesis_terms`, `_require_discovery_slot`, `start_discovery`), `backend/app/routers/admin_issues.py` |
| Legacy Workbench discovery and draft-chain async job | `backend/workbench/discovery.py` (`run_discovery`, `_relabel_placeable`, `DiscoveryNoTerms`, `DiscoveryNoSeeds`, `DiscoveryEmpty`), `backend/app/routers/workbench.py` (`execute_draft`, `start_draft_chain`, `require_draft_room`) |
| Monthly term-mentions pipeline, job lock 6, cron schedule, and step status | `backend/pipeline/term_mentions.py` (`run`, `build_plan`, `month_url`, `month_cache_key`, `fetch_group`, `parse_month`, `form_group`, `target_rows`), `backend/pipeline/run_lock.py` (`LOCK_ID_TERM_MENTIONS`), `backend/scripts/daily_cron.sh` (`term_mentions_loop`, `note_step`), `backend/pipeline/cron_steps.py` |
| Narrative Adoption and cross-card dashboards | `backend/dashboards/narrative_adoption.py` (`narrative_adoption`), `backend/dashboards/forming_quietly.py`, `backend/dashboards/theme_leaderboard.py`, `backend/signals/base.py` (`PointInTimeData.term_mentions`) |
| Vendor share filing search, nightly runner, and weekly sweep | `backend/pipeline/vendor_share_filing_search.py` (`run_filing_search`, `differing`, `unsearched`, `not_searched_reason`), `backend/pipeline/vendor_share_evidence.py` (`run_vendor_share_evidence`), `backend/pipeline/vendor_share_check.py` (`main`), `backend/scripts/daily_cron.sh` (`vendor_share_check_loop`) |
| Vendor filing search store, steward views, and Admin/MCP routes | `backend/repositories/vendor_share_repo.py` (`append_filing_search`, `filing_searches`, `search_of`), `backend/platform_values/vendor_evidence.py` (`load`, `evidence`, `filing_hits`, `disagreements`), `backend/app/routers/admin_platform_values.py`, `backend/agent_tools/views/admin/shared_facts.py` |
| Non-consumer boundaries and import guards | `backend/db/bitemporal.py` (`DISPLAY_ONLY_FACT_TABLES`), `backend/ingest/edgar/dailyindex.py` (`fetch_daily_index`), `backend/tests/replay/test_display_only_tables.py`, `backend/tests/pipeline/test_vendor_share_schedule.py` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Entry Points and Query Shapes"]
        T_PROBE(["Blueprint / Pre-Flight Term Probe (POST /blueprint | POST /terms/probe)"])
        T_DISC(["Build Studio & Workbench Discovery (POST /discover | POST /draft-chain)"])
        T_TM(["Weekly & Backfill Term Mentions (pipeline.term_mentions, lock 6)"])
        T_VS(["Vendor Share Filing Search (nightly vendor_share_evidence | weekly sweep)"])
    end

    subgraph S2["2. SEC Client, Cache, and Budget"]
        CACHE_CHK{"Disk cache freshness check (efts/ | efts_month/ | efts_phrase/)"}
        BUDGET[("Global SEC budget and polite HTTP GET (sec_request_budget, polite_get)")]
        VAL_BODY{"Validate EFTS search-results page (_check_body + _check_efts_page)"}
        FAIL_PATH["Fail-visible, retry, or defer (error | DiscoveryDegraded | deferred | unstored)"]

        T_PROBE -- "efts/*_0" --> CACHE_CHK
        T_DISC -- "efts/*_<from>" --> CACHE_CHK
        T_TM -- "efts_month/*" --> CACHE_CHK
        T_VS -- "efts_phrase/*" --> CACHE_CHK

        CACHE_CHK -- "miss / stale (live)" --> BUDGET
        CACHE_CHK -- "cached hit" --> VAL_BODY
        CACHE_CHK -- "no-live CacheMiss" --> FAIL_PATH
        BUDGET -- "2xx body" --> VAL_BODY
        VAL_BODY -. "bad cache (live)" .-> BUDGET
        BUDGET -- "HTTP / net error" --> FAIL_PATH
        VAL_BODY -- "EftsErrorBody" --> FAIL_PATH
    end

    subgraph S3["3. Mode Parsers and Pagination"]
        P_PROBE["Page-0 telemetry and Blueprint precision filter (form_filter, OPERATING_FORMS)"]
        P_DISC["Two-phase per-tier pagination and pair hit (discover, _pair_hit)"]
        P_TM["Monthly form/entity aggregations and new-filer walk (parse_month, target_rows)"]
        P_VS["Single-company exact phrase parse (search_company_phrase, _PHRASE_HITS_KEPT)"]

        VAL_BODY -- "page-0 + aggs" --> P_PROBE
        VAL_BODY -- "paginated hits" --> P_DISC
        VAL_BODY -- "month aggs" --> P_TM
        VAL_BODY -- "CIK phrase hits" --> P_VS
    end

    subgraph S4["4. Resolution and Persistence"]
        RES_DISC["Exact CIK master bind (#11), Nets 2-5 merge, and stratification (1a..3c + unresolved)"]
        DB_CAND[("Thesis candidate Inbox and term probe stats (thesis_candidate, thesis_term)")]
        DB_TM[("Append monthly term mentions (fact_term_mentions, no_update, WORKSPACE)")]
        DB_VS[("Append vendor filing search (vendor_share_filing_search, no_update, DATA)")]

        P_PROBE -- "persist probe stats" --> DB_CAND
        P_DISC -- "CIKs + hit metadata" --> RES_DISC
        RES_DISC -- "Inbox / unresolved" --> DB_CAND
        P_TM -- "store-on-diff" --> DB_TM
        P_VS -- "found / not_found" --> DB_VS
        T_VS -. "not_searched (0 EFTS)" .-> DB_VS
    end

    subgraph S5["5. Surfaces and Boundaries"]
        UI_BS["Build Studio and Workbench surfaces (BlueprintWizard, 1a..3c Inbox, honesty strip)"]
        UI_DASH["Narrative Adoption and cross-card dashboards (PointInTimeData.term_mentions)"]
        UI_STEW["Steward Admin and agent tools (vendor_evidence.filing_hits, get_shared_facts)"]
        BOUNDARY["Strict non-consumers: 0 call detectors, 0 Replay/Editions, 0 SPAC/Fund radars"]

        P_PROBE -. "blueprint / live probe" .-> UI_BS
        DB_CAND -- "Inbox, terms & honesty strip" --> UI_BS
        DB_TM -- "PIT.term_mentions" --> UI_DASH
        DB_VS -- "vendor_evidence.filing_hits" --> UI_STEW
        UI_BS -. "never auto-votes (#10)" .-> BOUNDARY
        UI_DASH -. "off SignalPIT / Replay (#4)" .-> BOUNDARY
        UI_STEW -. "evidence only; 0 fact writes" .-> BOUNDARY
    end
```

## Data extracted

| Source query | Raw EFTS fields | Stored target | Rules and notes |
|---|---|---|---|
| `?q="<term>"&from=0` (Term Probe) | `hits.total`, `aggregations.form_filter`, `aggregations.entity_filter`, page-0 `_source` | `TermProbeResult`; `thesis_term` (`last_probe_hits`, `last_probe_op_ratio`, `last_probe_sample_tickers`, `last_probe_at`) | Shares `efts/<slug>_0.json` with Discovery; persisted via `POST /terms/probe` (`persist=true`) and `POST /build/commit-blueprint`. |
| `?q="<term>"&from=<N>` (Discovery Net 1) | `_source.ciks`, `_source.display_names`, `form` / `root_forms`, `file_date`, `adsh` | `Filer` -> `thesis_candidate` (Build Studio) / in-memory `ChainDraftOut` (legacy Workbench) | `_pair_hit` joins CIKs to display names by embedded `(CIK 000...)`; binds strictly via `master.ids_for_ciks` (invariant #11). |
| `?q="<term>"&dateRange=custom&startdt=...&enddt=...` (Term Mentions) | `hits.total` (`eq`/`gte`), `aggregations.form_filter`, `aggregations.entity_filter`, page-0 `_source.ciks` | `fact_term_mentions` (`documents`, `reports`, `events`, `issuance`, `other`, `filers`, `filers_sampled`, `filer_ciks`, `new_filers`, `source_ref`, `fetched_at`, `valid_from`) | SIGNAL terms only (`WORKSPACE` scope, append-only `no_update`, `valid_from = month_last_day`, store-on-diff). |
| `?q="<comma-count>"&ciks=<cik10>` (Vendor Share Search) | `hits.total.value`, `_id` (`<accession>:<document>`), `_source.adsh`, `form` / `file_type`, `file_date` | `vendor_share_filing_search` (`searched_count`, `searched_text`, `cik`, `status`, `reason`, `total_hits`, `hits`) | Keeps up to `_PHRASE_HITS_KEPT` newest linkable hits (`DATA` scope, append-only `no_update`); steward evidence only, never a share count. |
| SEC 2xx error replies (`errorType` or missing `hits.total.value`) | `{"errorType": "ConnectionError", ...}` or malformed JSON | *(rejected; never cached, never stored as zero)* | Raises `EftsErrorBody(InvalidBody)` before `live_completed` and `write_atomic` (invariant #9). |
| Deliberately excluded from EFTS | Call detectors, Replay Parquet mirrors, Scoreboard Editions, SPAC and Fund radars | *(0 EFTS reads)* | Radars read `daily-index/master.idx`; `fact_term_mentions` stays in `DISPLAY_ONLY_FACT_TABLES`; `SignalPointInTimeData` omits it (invariants #3, #4, #9). |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob |
|---|---|---|---|---|
| Triggers | Discovery slot and allowance order | Build Studio `_require_discovery_slot`: active thesis job (409) or global cap (429); legacy `draft-chain`: `require_draft_room` (global 429) | Build Studio rejects both 409 and 429 before `allowance.charge("chain_draft")`; legacy `draft-chain` rejects only global 429 before charging | `Settings.draft_jobs_max_running`, `allowance_chain_draft_per_day` |
| Triggers | Term mentions lock and window yield | `--apply` inside nightly window, lock 6 held, or call-of-record lock 1 held (probed between terms); or `--weekly` on empty table | Refuse or stop cleanly keeping finished terms (exit 75); `--weekly` no-ops on empty table (exit 0) | `LOCK_ID_TERM_MENTIONS`, `cron_run_at`, `onboard_window_*` |
| Triggers | Vendor count searchability | Differing vendor count below `MIN_SEARCHED_COUNT`, non-whole number, or missing master CIK | Skip EFTS (`0` requests) and append `status='not_searched'` with reason | Fixed (`MIN_SEARCHED_COUNT`) |
| SEC Client | Disk cache freshness and TTL class | Mutable key (`efts/`, `efts_month/`, `efts_phrase/`) past TTL (`_DEFAULT_CACHE_TTL_S` / `RECURRING_CACHE_TTL_S`), missing, or poisoned | Live client refetches via global SEC budget (including poisoned cached copies); `--no-live` serves stale copies and raises `CacheMiss` (missing) or `InvalidBody` (poisoned) | Fixed (`_DEFAULT_CACHE_TTL_S`, `RECURRING_CACHE_TTL_S`) |
| SEC Client | Global SEC budget and throttle pause | Any live SEC attempt (retries included) or HTTP 429/503 response | Reserve slot in `sec_request_budget` (`LANE_DEPTH` fair share; local half-rate fallback on DB outage); 429/503 pauses every process | `Settings.sec_global_rate_per_sec`, `edgar_rate_per_sec` |
| SEC Client | EFTS search-page body check | Top-level `errorType`, missing `hits.hits` list, or missing non-bool int `hits.total.value` | Live reply raises `EftsErrorBody(InvalidBody)` before completion count and atomic cache write; poisoned cached copy triggers live refetch when `allow_live=True` | Fixed (`_check_efts_page`) |
| Parsers | Blueprint term precision filter | Term in `_DROP_TERMS`, bare short acronym (`_SHORT_ABBREV_RE`), or live probe exceeds `BLUEPRINT_SIGNAL_MAX_HITS` / cap markers (`will_cap_signal`, `will_cap_broad`) | Drop generic boilerplate or demote SIGNAL to BROAD (user can override) | Fixed (`BLUEPRINT_SIGNAL_MAX_HITS`, `_SHORT_ABBREV_RE`) |
| Parsers | Per-tier pagination cap, degraded cutoff, and ops issues | Keyword `total` exceeds tier cap (`SIGNAL` deep / `BROAD` shallow); or post-retry failure ratio exceeds `degraded_ratio`; or any recall-loss gap on a completed/failed discovery run | Record `capped_terms`; raise `DiscoveryDegraded` past cutoff (else surface `coverage.failed_terms`); `workbench/discovery_issues.py` enqueues one privacy-preserving `ops_issue` row (`area='discovery'`, integers/fixed words/user ID only — invariant #12) for Admin Issues (`GET /admin/issues`) | `Settings.discovery_hit_cap`, `discovery_broad_hit_cap`, `discovery_degraded_ratio` |
| Parsers | Monthly gap deferral and exact filer rule | Unstored month fails with no prior version; or `documents > len(page)` with incomplete `entity_filter` | Defer later planned months for that card-term (never compute `new_filers` across a gap); set `filers_sampled=True` | Fixed (`PAGE_SIZE`) |
| Parsers | Phrase linkability and consecutive fault stop | `total > 0` with zero linkable accessions; or `MAX_FAILURES_IN_A_ROW` consecutive search failures | Raise `EftsErrorBody` (store nothing); stop search unit while keeping committed rows | Fixed (`MAX_FAILURES_IN_A_ROW`), `Settings.vendor_share_filing_search_max_names` |
| Store | Exact CIK allowlist and stratification | Enumerated CIK present vs absent in `security_master`; operating vs boilerplate, stale (`_STALE_DAYS`), ETF, or shell | Bind strictly by exact CIK (invariant #11); stratify every bound row into `1a`..`3c` (+ `unresolved`) with zero drops (invariant #9); Build Studio stages `thesis_candidate` only (invariant #10) | Fixed (`_STALE_DAYS`, `LARGE_CAP_CONTEXT_USD`) |

## Trace scenarios

1. **Blueprint and pre-flight term probe:** `T_PROBE -> CACHE_CHK -> BUDGET -> VAL_BODY -> P_PROBE -> UI_BS` (and `P_PROBE -> DB_CAND -> UI_BS` when `persist=true` on `/terms/probe` or on `POST /build/commit-blueprint`).
2. **Build Studio Net 1 discovery:** `T_DISC -> CACHE_CHK -> BUDGET -> VAL_BODY -> P_DISC -> RES_DISC -> DB_CAND -> UI_BS -> BOUNDARY`.
3. **Shared page-0 cache hit (zero SEC fetches):** `T_DISC -> CACHE_CHK (cached hit) -> VAL_BODY -> P_DISC -> RES_DISC -> DB_CAND`, reusing the warm `efts/<slug>_0.json` copy written by a prior probe.
4. **Weekly monthly term mentions to Narrative Adoption:** `T_TM -> CACHE_CHK -> BUDGET -> VAL_BODY -> P_TM -> DB_TM -> UI_DASH -> BOUNDARY`.
5. **Vendor share count found in SEC filings:** `T_VS -> CACHE_CHK -> BUDGET -> VAL_BODY -> P_VS -> DB_VS -> UI_STEW -> BOUNDARY`.
6. **Vendor share count bypass (`not_searched`):** `T_VS -. "not_searched (0 EFTS)" .-> DB_VS -> UI_STEW` when a differing count is below `MIN_SEARCHED_COUNT`, not a whole number, or lacks a master CIK.
7. **2xx SEC error reply or exhausted retries (loud failure):** `T_DISC -> CACHE_CHK -> BUDGET -> VAL_BODY (EftsErrorBody) -> FAIL_PATH` (or `BUDGET -> FAIL_PATH` on exhausted HTTP retries), never caching the bad body and never recording zero hits.

## Who can do what

| Entry point, route, or CLI | Who | Enforced by |
|---|---|---|
| `POST /build/blueprint`, `POST /build/commit-blueprint`, `POST /build/theses/{id}/terms/probe`, `POST /build/theses/{id}/discover` | Anyone signed in (own workspace) | `require_user`, `get_thesis_or_404`, `_require_discovery_slot` (409 and 429 before allowance), `allowance.charge("term_run")` (blueprint) / `allowance.charge("chain_draft")` (discover; probe is uncounted); plain users never write `security_master` (`steward=user.is_super_admin`) |
| `POST /workbench/theses/{id}/draft-chain` | Anyone signed in (own workspace) | `require_user`, `require_draft_room` (global 429 before allowance), `allowance.charge("chain_draft")`, `get_thesis_or_404`; response-only in memory (`workbench/draft_jobs.py`) plus `data/draft_runs/` log; plain users overlay identity in memory only |
| `GET /dashboards/narrative-adoption/{thesis_id}`, `/dashboards/narrative-adoption/cards`, `/dashboards/forming-quietly`, `/dashboards/theme-leaderboard` | Anyone signed in (own workspace) or `system` warm-up | `require_user` + `get_workspace` (`X-Alphadeck-Workspace` honored only for `system` principal) |
| `GET /admin/platform-values/...`, `GET /admin/issues` (read-only), and steward `get_shared_facts` MCP tool (vendor filing search hits, degraded discovery reports, cron step status) | Steward | `require_super_admin` (`app/main.py`, `app/routers/admin_issues.py`, `tests/app/test_admin_platform_values_vendor_api.py`); plain users never see vendor readings, filing searches, or ops issues |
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
- EFTS full-text enumeration covers US-filing CIKs present in `security_master`; foreign-only and unlisted names are omitted by EFTS and rely on Build Studio's ETF holdings and directed web tail-sweep nets.
- Per-tier hit caps (`discovery_hit_cap`, `discovery_broad_hit_cap`) truncate deep pages on high-volume terms; truncated terms are always surfaced in `capped_terms` rather than hidden.
- Narrative Adoption and the cross-card dashboards sum `fact_term_mentions` counts across a card's SIGNAL terms at read time (so a filing matching two terms counts under both); each stored row marks `filers_sampled=True` whenever neither the `PAGE_SIZE` page-0 slice nor `entity_filter` covers every matching filer.
- `vendor_share_filing_search` issues one page-0 query per `(company, vendor, searched_count)` with no date filter and keeps up to `_PHRASE_HITS_KEPT` newest hits; a hit proves the comma-formatted digits appear in the filing, never that the filing labels them as a share count.
- `POST /build/theses/{id}/terms/probe` bounds each call via `ProbeTermsRequest` in `app/routers/build_studio.py` and `build_thesis_blueprint` caps live probing at `MAX_PROBED_TERMS_PER_LINK` per link, keeping unprobed terms visible in `cut_notes`.

## Related

- Interactive flowchart: [sec-efts.html](./sec-efts.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/DISCOVERY.md`, `docs/BUILD_STUDIO.md`, `docs/DATA_SOURCES.md`, `docs/FILINGS.md`, `docs/VENDOR_SHARE_CHECK.md`, `docs/dashboards/narrative-adoption.md`, `docs/CRON_SIDECAR.md`, `docs/INVARIANTS.md`
