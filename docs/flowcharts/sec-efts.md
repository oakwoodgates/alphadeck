# SEC Full-Text Search (EFTS) processing flowchart

End-to-end processing of SEC EDGAR Full-Text Search (`https://efts.sec.gov/LATEST/search-index`) across its four consumers in Alpha Deck: Build Studio pre-flight term probing, discovery enumeration (Build Studio, the legacy Workbench draft and the operator's `pipeline.backfill_surfaced_terms`), weekly monthly term-mention counting for Narrative Adoption dashboards, and single-company vendor share-count filing searches for steward evidence. Plain users trigger interactive term probes and discovery jobs inside their own workspace and view Narrative Adoption dashboards; the machine runs weekly term mentions, nightly steward-queue filing searches, and Saturday vendor sweeps through the cron sidecar; the operator runs dry-run or `--apply` backfills and `--filings-only` checks; the steward views vendor filing search hits on Admin screens and the steward MCP tool. EFTS never feeds a call detector, Replay mirror, Editions cut, platform value writer, or whole-market radar (invariants #3, #4, #9, #10, #11). A discovered name reaches a call only when a person moves its Inbox candidate into the basket; from then on the call reads that member's own prices and filings, never an EFTS count.

Where a name can be dropped (invariant #9): an EFTS filer CIK with no `security_master` row is skipped at the bind in both discovery paths and is not counted on the run report; only the tail-sweep or the ETF net can bring that company back. A term can also drop out before discovery: the Blueprint gate drops boilerplate terms, and the wizard starts 0-hit and over-cap terms unchecked. Everything after the bind is kept: failed pages, capped terms and empty terms are named on the run report, and every bound candidate lands in an Inbox tier. Read this companion alongside [sec-efts.html](./sec-efts.html) and the owning docs (`docs/DISCOVERY.md`, `docs/BUILD_STUDIO.md`, `docs/DATA_SOURCES.md`, `docs/FILINGS.md`, `docs/VENDOR_SHARE_CHECK.md`, `docs/dashboards/narrative-adoption.md`, `docs/CRON_SIDECAR.md`).

Generated from the data block of [sec-efts.html](./sec-efts.html) by `python scripts/flowcharts.py --write`: edit the data, never this file. CI runs `--check`.

## Overview

End-to-end processing of SEC EDGAR Full-Text Search (`https://efts.sec.gov/LATEST/search-index`) across its four consumers in Alpha Deck: Build Studio Blueprint / pre-flight term probing, discovery enumeration (Build Studio Net 1, the legacy Workbench draft, and the operator's `pipeline.backfill_surfaced_terms` CLI), weekly monthly term-mention counts for the Narrative Adoption dashboards, and single-company vendor share-count filing searches for steward evidence. Every live call flows through one cache-first `EdgarClient`, one Postgres global `sec_request_budget`, and the `_check_body` + `_check_efts_page` response checks. EFTS is display, discovery, and steward evidence only: it never feeds a call detector, Replay mirror, Editions cut, or whole-market radar (invariants #3, #4, #9, #10, #11). A discovered name reaches a call only after a person moves its Inbox candidate into the basket; the call then reads that member's own prices and filings, never an EFTS count. Recall (invariant #9): an EFTS filer CIK with no `security_master` row is dropped at the bind, uncounted on the run report.

- Discovery & probe tables (`WORKSPACE` scope): `thesis_candidate` (`state='inbox'` / `'unresolved'`, Build Studio), `thesis_term` probe telemetry (`last_probe_*`), and write-only run artifacts under `data/draft_runs/` (legacy Workbench `draft-chain` is response-only in memory plus run log).
- Monthly mentions (`WORKSPACE` scope): `fact_term_mentions` (append-only `no_update`, display-only, excluded from Replay mirrors) and run artifacts under `data/term_mentions/`.
- Steward filing evidence (`DATA` scope): `vendor_share_filing_search` (append-only `no_update`, one row per `(company, vendor, searched_count)`, steward-only).
- SEC Endpoint: `https://efts.sec.gov/LATEST/search-index` — 3 query shapes (`from=N`, `dateRange=custom`, `ciks=<10>`)
- Disk Cache Namespaces: Mutable default-refresh: `efts/` (`_DEFAULT_CACHE_TTL_S`), `efts_month/` (`RECURRING_CACHE_TTL_S`), `efts_phrase/` (interactive / recurring)
- Global SEC Budget: `sec_request_budget` Postgres upsert (`LANE_INTERACTIVE` vs `LANE_RECURRING`, `LANE_DEPTH`, local half-rate DB fallback)
- Non-Consumer Boundary: 0 call detectors (`SignalPointInTimeData`), 0 Replay/Editions tables (`DISPLAY_ONLY_FACT_TABLES`), 0 SPAC/Fund radar reads
- Invariants: #1 No lookahead, #3 Deterministic triggers, #4 Opinionated on timing, #6 Explainability, #9 Recall is sacred, #10 Person decides, #11 Exact membership, #12 Two tenant scopes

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

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Entry Points & Query Shapes"]
        T_PROBE(["Blueprint & Term Probe: POST /blueprint #124; POST /terms/probe"])
        T_DISC(["Multi-Net & Draft Discovery: POST /discover (202) #124; POST /draft-chain #124; backfill_surfaced_terms"])
        T_TM(["Weekly & Backfill Term Mentions: pipeline.term_mentions · lock 6 · weekly cron"])
        T_VS(["Vendor Share Filing Search: vendor_share_evidence #124; vendor_share_check"])
    end
    subgraph S2["2. SEC Client, Cache & Budget"]
        CACHE_CHK{"Disk Cache Freshness Check: data/edgar_cache/{efts,efts_month,efts_phrase}/"}
        BUDGET[["Global SEC Budget & Polite HTTP GET: RateLimiter -#gt; sec_request_budget -#gt; polite_get(efts.sec.gov)"]]
        VAL_BODY{"Validate EFTS Search-Results Page: _check_body() + _check_efts_page() -#gt; EftsErrorBody"}
        FAIL_PATH("Loud Failure, Retry or Defer: error #124; DiscoveryDegraded #124; deferred #124; unstored")
    end
    subgraph S3["3. Mode Parsers & Pagination"]
        P_PROBE["Page-0 Telemetry & Term Filter: form_filter · OPERATING_FORMS · BLUEPRINT_SIGNAL_MAX_HITS"]
        P_DISC["Per-Tier Pagination & Pair Hit: discover() · _pair_hit() · capped_terms · empty_terms"]
        P_TM["Monthly Counts & New-Filer Walk: parse_month() · form_group() · target_rows()"]
        P_VS["Single-Company Phrase Parse: search_company_phrase() · _phrase_hit() · _PHRASE_HITS_KEPT"]
    end
    subgraph S4["4. Resolution & Persistence"]
        RES_DISC["CIK Master Bind & Stratification: master.ids_for_ciks · Nets 2-5 merge · 1a..3c + unresolved"]
        DB_CAND[("Thesis Candidate Inbox & Term Probe Stats: thesis_candidate (Build Studio) · thesis_term · data/draft_runs/")]
        DB_TM[("Append Monthly Term Mentions: fact_term_mentions (no_update) · data/term_mentions/")]
        DB_VS[("Append Vendor Filing Search: vendor_share_filing_search (no_update) · per-company commit")]
    end
    subgraph S5["5. Surfaces & Boundaries"]
        UI_BS[/"Build Studio & Workbench Surfaces: BlueprintWizard term chips · 1a..3c Inbox · EFTS honesty strip"/]
        UI_DASH[/"Narrative Adoption & Dashboards: narrative_adoption · forming_quietly · theme_leaderboard"/]
        UI_STEW[/"Steward Admin & Agent Tools: admin_platform_values · vendor_evidence · get_shared_facts"/]
        BOUNDARY("Never Feeds Calls, Replay, Editions, Platform Values, or Whole-Market Radars: SignalPointInTimeData excludes term_mentions · DISPLAY_ONLY_FACT_TABLES · SPAC/Fund radars use daily-index/master.idx")
    end

    T_PROBE -->|"efts/*_0"| CACHE_CHK
    T_DISC -->|"efts/*_#lt;from#gt;"| CACHE_CHK
    T_TM -->|"efts_month/*"| CACHE_CHK
    T_VS -->|"efts_phrase/*"| CACHE_CHK
    T_VS -.->|"not_searched (0 EFTS)"| DB_VS
    CACHE_CHK -->|"miss / stale (live)"| BUDGET
    CACHE_CHK -->|"cached hit"| VAL_BODY
    CACHE_CHK -->|"no-live CacheMiss"| FAIL_PATH
    BUDGET -->|"2xx body"| VAL_BODY
    VAL_BODY -.->|"bad cache (live)"| BUDGET
    BUDGET -->|"HTTP / net error"| FAIL_PATH
    VAL_BODY -->|"InvalidBody"| FAIL_PATH
    VAL_BODY -->|"page-0 + aggs"| P_PROBE
    VAL_BODY -->|"paginated hits"| P_DISC
    VAL_BODY -->|"month aggs"| P_TM
    VAL_BODY -->|"CIK phrase hits"| P_VS
    P_PROBE -->|"persist probe stats"| DB_CAND
    P_PROBE -.->|"blueprint / live probe"| UI_BS
    P_DISC -->|"CIKs + hit metadata"| RES_DISC
    RES_DISC -->|"Inbox / unresolved"| DB_CAND
    P_TM -->|"store-on-diff"| DB_TM
    P_VS -->|"found / not_found"| DB_VS
    DB_CAND -->|"Inbox, terms & honesty strip"| UI_BS
    DB_TM -->|"PIT.term_mentions"| UI_DASH
    DB_VS -->|"vendor_evidence.filing_hits"| UI_STEW
    UI_BS -.->|"never auto-votes (#10)"| BOUNDARY
    UI_DASH -.->|"off SignalPIT / Replay (#4)"| BOUNDARY
    UI_STEW -.->|"evidence only; 0 fact writes"| BOUNDARY
```

## Steps

### 1. Entry Points & Query Shapes

Stage `S1`: term_probe.py · discovery_v2.py · discovery.py · term_mentions.py · vendor_share_filing_search.py

- `T_PROBE` Blueprint & Term Probe (POST /blueprint | POST /terms/probe), trigger.
  Two interactive Build Studio routes probe candidate search terms against EFTS page 0 before launching full discovery.
  - `POST /build/blueprint` (`allowance.charge('term_run')`): drafts value-chain links + terms, reverse-seeds anchor Item 1 phrases, and probes the seeds, umbrella terms, reverse-seeded phrases and up to `MAX_PROBED_TERMS_PER_LINK` terms per link in one batch (extra terms stay unprobed and are named in `cut_notes`, invariant #9). `POST /build/commit-blueprint` makes no EFTS request: it stores the probe stats the wizard sends back onto `thesis_term`.
  - `POST /build/theses/{id}/terms/probe` (`get_thesis_or_404`, uncounted): cache-first page-0 probe bounded by the per-call cap in `ProbeTermsRequest`; releases the read transaction (`conn.rollback()`) before outbound EFTS reads.
  - Builds `?q="<term>"&from=0` under the EXACT `efts/<slug>_0.json` key that `fulltext.discover` reads, so a following discovery run reuses every probed page-0 for free.
  - Code: `backend/app/routers/build_studio.py::generate_blueprint`, `backend/app/routers/build_studio.py::commit_blueprint`, `backend/app/routers/build_studio.py::probe_thesis_terms`, `backend/workbench/blueprint.py::build_thesis_blueprint`, `backend/workbench/term_probe.py::probe_terms`
  - Invariants: #6 Explainability, #9 Recall is sacred
- `T_DISC` Multi-Net & Draft Discovery (POST /discover (202) | POST /draft-chain | backfill_surfaced_terms), trigger.
  Interactive async discovery jobs enumerate US filers from a card's persisted SIGNAL and BROAD term set under concurrency caps and daily user allowances; one operator CLI re-runs the same enumeration.
  - Build Studio `POST /build/theses/{id}/discover` (202 durable Postgres `draft_job`): runs `get_thesis_or_404` and `_require_discovery_slot` (per-thesis 409 + `draft_jobs_max_running` 429) BEFORE `allowance.charge('chain_draft')`, then executes `discovery_v2.run_multinet_discovery` Net 1 (link-scoped or umbrella fallback).
  - Legacy Workbench `POST /workbench/theses/{id}/draft-chain` (202 response-only in-memory job): checks `require_draft_room` (global 429) before `allowance.charge('chain_draft')` (per-thesis 409 `DraftInFlight` and `get_thesis_or_404` run after); supports `scope='full'` or `scope='seeds_only'` (`DiscoveryNoSeeds` when SIGNAL is empty) via `workbench/discovery.py::run_discovery`.
  - Operator CLI `python -m pipeline.backfill_surfaced_terms` (cache-only unless `--live`) runs the same `run_discovery` per card and freezes each basket member's matched terms into `basket_member.surfaced_terms` (display provenance on the chain map, never a call input); a run with failed terms is refused unless `--force`.
  - Uses `get_edgar_client()` (`allow_live=True`, `_DEFAULT_CACHE_TTL_S`, `LANE_INTERACTIVE`); builds `?q="<term>"&from=<N>` under `efts/<slug>_<from>.json`.
  - Code: `backend/app/routers/build_studio.py::start_discovery`, `backend/workbench/discovery_v2.py::run_multinet_discovery`, `backend/app/routers/workbench.py::start_draft_chain`, `backend/workbench/discovery.py::run_discovery`, `backend/pipeline/backfill_surfaced_terms.py::backfill_thesis`
  - Invariants: #9 Recall is sacred, #10 Person decides
- `T_TM` Weekly & Backfill Term Mentions (pipeline.term_mentions · lock 6 · weekly cron), trigger.
  Counts monthly SEC filings mentioning each live card's SIGNAL terms (BROAD never counted) across a rolling calendar window.
  - CLI `python -m pipeline.term_mentions` (`--backfill` / `--weekly`, dry-run by default; `--apply` writes under each card's own `WORKSPACE` tenant). Cron sidecar (`term_mentions_loop`) fires `--weekly --apply --run-kind cron` on `TERM_MENTIONS_DOW` at `TERM_MENTIONS_AT` plus boot `--if-stale-days` catch-up, records `data/cron_steps/term_mentions.json` via `note_step` for Admin Issues (`pipeline/cron_steps.py`), and runs `warm_dashboards` on success.
  - `--weekly` no-ops when `fact_term_mentions` is empty for the tenant (first backfill is always the operator's call). `--apply` takes session advisory lock 6 (`LOCK_ID_TERM_MENTIONS`), probes call-of-record lock 1, and refuses or stops cleanly between terms inside the nightly window (exit 75).
  - Runs one workspace at a time (every workspace unless `--workspace`) and deduplicates SIGNAL terms case-insensitively across that workspace's cards; recurring-lane `EdgarClient(cache_ttl_s=RECURRING_CACHE_TTL_S)` builds `?q="<term>"&dateRange=custom&startdt=...&enddt=...` under `efts_month/<slug>_<sha1>_<YYYY-MM>.json`.
  - Code: `backend/pipeline/term_mentions.py::run`, `backend/pipeline/term_mentions.py::build_plan`, `backend/pipeline/term_mentions.py::month_url`, `backend/scripts/daily_cron.sh`
  - Invariants: #1 No lookahead, #12 Two tenant scopes
- `T_VS` Vendor Share Filing Search (vendor_share_evidence | vendor_share_check), trigger.
  When Massive.com's stored share count differs from the platform count or waiting candidate, prepares one exact-phrase EFTS query inside that company's own CIK.
  - Runs last in the nightly pass (`pipeline/vendor_share_evidence.py`, after `nightly_extraction`, over the steward's share-count queue only, off without `MASSIVE_API_KEY`, `RECURRING_CACHE_TTL_S` client, stops within `RESERVE_S` of `cron_run_timeout_s`) and at the end of the weekly `pipeline/vendor_share_check.py --apply` or `--filings-only` (`_DEFAULT_CACHE_TTL_S` client, stops inside nightly window; cron records `data/cron_steps/vendor_share_check.json` via `note_step` for Admin Issues).
  - Orders owed unsearched differing companies: steward queue first (ignoring superseded audit findings), then largest absolute `gap_pct`. Bounded by `vendor_share_filing_search_max_names` (0 = off).
  - Pre-request bypass: counts `< MIN_SEARCHED_COUNT`, non-whole numbers, or companies with no master CIK skip EFTS (`0` requests) and store `status='not_searched'` with reason. Valid whole counts build `?q="<comma-count>"&ciks=<cik10>` under `efts_phrase/<cik10>_<slug>.json`.
  - Code: `backend/pipeline/vendor_share_filing_search.py::run_filing_search`, `backend/pipeline/vendor_share_evidence.py::run_vendor_share_evidence`, `backend/pipeline/vendor_share_check.py::main`, `backend/ingest/edgar/fulltext.py::phrase_cache_key`
  - Invariants: #6 Explainability, #11 Exact membership, #12 Two tenant scopes

### 2. SEC Client, Cache & Budget

Stage `S2`: EdgarClient · sec_request_budget · polite_get · _check_efts_page (EftsErrorBody)

- `CACHE_CHK` Disk Cache Freshness Check (data/edgar_cache/{efts,efts_month,efts_phrase}/), decision.
  All three EFTS prefixes fall in `EdgarClient`'s default mutable class (never `_IMMUTABLE_PREFIXES` `forms/` or `_FILING_GATED_PREFIXES` `companyfacts/`).
  - Interactive clients (`get_edgar_client`, `vendor_share_check` CLI) use `_DEFAULT_CACHE_TTL_S`; recurring clients (`term_mentions`, nightly `vendor_share_evidence`) use `RECURRING_CACHE_TTL_S`.
  - Cache hit (fresh when live, OR even stale when `allow_live=False`) reads disk with zero network calls (`note('sec_cached')`), STILL running `_check_body` + `_check_efts_page`. On a poisoned cached copy (`InvalidBody`), `allow_live=True` falls through to refetch live via `BUDGET`, while `allow_live=False` raises `InvalidBody`.
  - Missing file when `allow_live=False` (`--no-live` / test transport) raises `CacheMiss` immediately without touching the network.
  - Code: `backend/ingest/edgar/client.py::EdgarClient._is_stale`, `backend/ingest/edgar/client.py::EdgarClient.get_text`, `backend/ingest/edgar/client.py::EdgarClient.get_json`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `BUDGET` Global SEC Budget & Polite HTTP GET (RateLimiter -> sec_request_budget -> polite_get(efts.sec.gov)), external.
  Coordinates every process talking to SEC under one Postgres slot table so concurrent API discovery, cron jobs, and CLIs stay under SEC's per-host fair-access limit.
  - Per-attempt pre-hook (`_acquire`): process-local `RateLimiter` (`edgar_rate_per_sec`) followed by Postgres `sec_request_budget` atomic upsert (`sec_global_rate_per_sec`, bounded `statement_timeout`).
  - Fair share: `LANE_INTERACTIVE` vs `LANE_RECURRING` each hold at most `LANE_DEPTH` pending reservations so high-fan-out discovery cannot starve nightly jobs. On DB outage, falls back to local half-rate limiter for `FALLBACK_RETRY_S` without failing fetches.
  - `polite_get` sends declared `ALPHADECK_USER_AGENT`, retries 429/500/502/503/504 with jittered exponential backoff + numeric `Retry-After`, and calls `_throttled` on 429/503 to pause EVERY process globally.
  - Code: `backend/ingest/edgar/client.py::EdgarClient._fetch`, `backend/ingest/sec_budget.py::SecBudget.acquire`, `backend/ingest/sec_budget.py::SecBudget.penalize`, `backend/ingest/http.py::polite_get`
  - Invariants: #6 Explainability
- `VAL_BODY` Validate EFTS Search-Results Page (_check_body() + _check_efts_page() -> EftsErrorBody), decision.
  Rejects SEC 2xx-wrapped error replies (such as `ConnectionError: getaddrinfo EBUSY`) before counting completion or writing cache; poisoned cached copies on `allow_live=True` fall back to live refetch.
  - Generic `_check_body` runs first on every body: one starting with `{` that carries a top-level `"errorType"` raises plain `InvalidBody` there, before the EFTS validator is called.
  - Caller validator `_check_efts_page` (an `EftsErrorBody`, a subclass of `InvalidBody`, on failure) requires a JSON dict with `hits.hits` as a `list` (empty list is a valid zero-hit page) AND `hits.total.value` as a non-bool `int` (preventing silent pagination truncation when `total` is missing).
  - If a cached copy fails validation while `allow_live=True`, `EdgarClient.get_text` catches `InvalidBody` and refetches live through `BUDGET`. Only validated live 2xx bodies increment `live_completed` / `thread_completed()` and persist via `write_atomic(path, text)`.
  - Code: `backend/ingest/edgar/client.py::_error_reply`, `backend/ingest/edgar/client.py::_check_body`, `backend/ingest/edgar/fulltext.py::_check_efts_page`, `backend/ingest/edgar/fulltext.py::EftsErrorBody`
  - Invariants: #9 Recall is sacred
- `FAIL_PATH` Loud Failure, Retry or Defer (error | DiscoveryDegraded | deferred | unstored), skip.
  A failed EFTS fetch or error body NEVER masquerades as zero hits across any of the four consumers.
  - Term Probe (`term_probe.py`): fail-open per term; records `error` string on `TermProbeResult` without failing sibling terms.
  - Discovery (`fulltext.discover`, `workbench/discovery_issues.py`): skips failed page during Phases A/B, gives failed pages ONE retry pass (plus owed deep pages of recovered page-0s), raises `DiscoveryDegraded` if `still_failed / attempted > discovery_degraded_ratio`, and surfaces within-tolerance gaps in `coverage.failed_terms`. Any completed/failed discovery run with a gap (failed pages, capped terms, truncated/failed/busy tail sweep, unreadable sweep lines, failed/cut-off LLM batch, or `DiscoveryDegraded`) enqueues one privacy-preserving `ops_issue` row (`area='discovery'`, integers/fixed words/user ID only — never card names, IDs, terms, tickers, or model output, invariant #12) shown on Admin Issues (`GET /admin/issues`); clean runs report nothing.
  - Term Mentions (`term_mentions.py`): leaves failed month unstored (or keeps older version) and defers all later planned months across an unstored gap so `new_filers` is never computed over a hole.
  - Vendor Search (`vendor_share_filing_search.py`): stores NO row on failure (retried next run; never `not_found`) and stops the unit after `MAX_FAILURES_IN_A_ROW` consecutive failures.
  - Code: `backend/ingest/edgar/fulltext.py::DiscoveryDegraded`, `backend/workbench/discovery_issues.py`, `backend/db/ops_issue.py`, `backend/workbench/term_probe.py::_probe_one_term`, `backend/pipeline/term_mentions.py::target_rows`, `backend/pipeline/vendor_share_filing_search.py::run_filing_search`
  - Invariants: #6 Explainability, #9 Recall is sacred

### 3. Mode Parsers & Pagination

Stage `S3`: Page-0 probe · 2-phase per-tier discover() · monthly form/entity aggs · search_company_phrase()

- `P_PROBE` Page-0 Telemetry & Term Filter (form_filter · OPERATING_FORMS · BLUEPRINT_SIGNAL_MAX_HITS), process.
  Scores each candidate term's filing volume, operating-form share, cap risk, and sample master tickers from a single page-0 reply.
  - Runs across `_PROBE_MAX_WORKERS` threads; uses `aggregations.form_filter` buckets (rolling `sum_other_doc_count` into non-operating) when present, falling back to page-0 hits; raises `total_hits` to agg sum when `relation == 'gte'`.
  - Unions page-0 `_pair_hit` CIKs + `entity_filter` embedded CIKs, then resolves `master.ids_for_ciks` ONCE on the caller thread for `in_master_count` and sample tickers, plus `will_cap_signal` / `will_cap_broad`.
  - Blueprint `_gate_blueprint_term` drops `_DROP_TERMS` boilerplate and demotes bare short acronyms (`_SHORT_ABBREV_RE`) or terms exceeding `BLUEPRINT_SIGNAL_MAX_HITS` / cap markers (`will_cap_signal` / `will_cap_broad`) from SIGNAL to BROAD.
  - Code: `backend/workbench/term_probe.py::_probe_one_term`, `backend/workbench/term_probe.py::_parse_form_aggregation`, `backend/workbench/blueprint.py::_gate_blueprint_term`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred, #11 Exact membership
- `P_DISC` Per-Tier Pagination & Pair Hit (discover() · _pair_hit() · capped_terms · empty_terms), process.
  Enumerates distinct filer CIKs across all card terms concurrently with deterministic input-order merging and per-tier hit caps.
  - Phase A fetches page 0 for every keyword on `ThreadPoolExecutor(discovery_max_workers)`; Phase B fans out remaining offsets up to `discovery_hit_cap` (SIGNAL or terms in both tiers) vs `discovery_broad_hit_cap` (BROAD-only). Records `capped_terms`, `empty_terms`, and `coverage`.
  - `_pair_hit` pairs `_source.ciks` to `_source.display_names` by embedded `(CIK 000...)` (order-proof against joint-filing counterparty misbinds like merger 425/S-4 or 13D/G; index fallback only when a display embeds no CIK).
  - Tracks `hit_count`, `operating_hits`, `non_operating_hits` (`OPERATING_FORMS`), `forms`, `latest_filing_date`, `latest_form`, and up to `_SAMPLE_FILING_CAP` archive links per CIK at zero extra HTTP cost.
  - Code: `backend/ingest/edgar/fulltext.py::discover`, `backend/ingest/edgar/fulltext.py::_pair_hit`, `backend/ingest/edgar/fulltext.py::_merge_rows`, `backend/ingest/edgar/fulltext.py::OPERATING_FORMS`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #9 Recall is sacred
- `P_TM` Monthly Counts & New-Filer Walk (parse_month() · form_group() · target_rows()), process.
  Parses one EFTS monthly reply into four additive form groups plus distinct filer CIKs, then walks months ascending to derive `new_filers`.
  - `fetch_group` runs up to `FETCH_WORKERS` threads per distinct term, then fans parsed `MonthCount`s out to every card sharing that term.
  - `documents`: exact `hits.total.value` (`relation='eq'`), or uncapped `form_filter` sum when `relation='gte'` (EFTS hit-count ceiling); `MonthParseError` fails the month loudly if counts cannot be stated honestly.
  - Buckets `form_filter` into `reports`, `events`, `issuance`, and `other = documents - named`; unions page-0 (`PAGE_SIZE`) + `entity_filter` CIKs (`filers_sampled=True` if neither is complete). `target_rows` sets `new_filers=NULL` on a term's first stored month and re-derives later stored months when an earlier month fills in.
  - Code: `backend/pipeline/term_mentions.py::parse_month`, `backend/pipeline/term_mentions.py::form_group`, `backend/pipeline/term_mentions.py::fetch_group`, `backend/pipeline/term_mentions.py::target_rows`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability
- `P_VS` Single-Company Phrase Parse (search_company_phrase() · _phrase_hit() · _PHRASE_HITS_KEPT), process.
  Executes one page-0 EFTS query scoped to one 10-digit CIK and parses linkable filing hits without any date filter.
  - Quotes comma-formatted integer (`"45,278,499"`, preserving commas via `safe=','`) and restricts via `&ciks=<cik10>`.
  - Validates `total >= 0` and `(total > 0) == bool(found)`: if EFTS claims hits exist but none yield a valid dashed accession (`\d{10}-\d{2}-\d{6}`), raises `EftsErrorBody` so the search fails rather than storing an empty hit list.
  - Reads document filename from `_id` tail guarded by `_DOCUMENT_RE` (no path traversal; `None` falls back to filing index URL), deduplicates on `(accession, document)`, sorts newest `filed` descending, and keeps `_PHRASE_HITS_KEPT`.
  - Code: `backend/ingest/edgar/fulltext.py::search_company_phrase`, `backend/ingest/edgar/fulltext.py::_phrase_hit`, `backend/ingest/edgar/fulltext.py::padded_cik`
  - Invariants: #6 Explainability, #9 Recall is sacred

### 4. Resolution & Persistence

Stage `S4`: Exact CIK allowlist (#11, unbound CIKs dropped) · 1a..3c + unresolved · thesis_candidate · fact_term_mentions · vendor_share_filing_search

- `RES_DISC` CIK Master Bind & Stratification (master.ids_for_ciks · Nets 2-5 merge · 1a..3c + unresolved), process.
  Binds EFTS CIKs strictly against the `security_master` allowlist (never fuzzy guessing), merges sibling Build Studio nets, and stratifies every bound candidate without dropping one. An EFTS CIK with no master row is the one drop: skipped, and not counted on the run report.
  - Exact CIK allowlist (`master.ids_for_ciks`, `DATA_TENANT_ID`): unbound foreign/private CIKs are never guessed. They are also not kept: Build Studio's `_merge_efts_into_accum` skips them (no `unresolved` row; `unresolved` holds only ETF-holding and tail-sweep names), and the legacy `fulltext.classify` omits them. Only the tail-sweep (exact ticker) or the ETF net can bring such a company back (invariant #9). Legacy `workbench/discovery.py` classifies `placed` (>=1 SIGNAL) vs `verify` (BROAD-only), relabels from master (`_relabel_placeable`), and raises `DiscoveryEmpty` if nothing resolves.
  - Build Studio `discovery_v2` merges Net 1 EFTS with Net 2 (SEC business corpus hybrid search), Net 3 (ETF N-PORT holdings), Net 4 (SPAC/Fund Radar DB rows), and Net 5 (parallel submissions enrichment capped at `_MAX_ENRICH_CIKS` + cached Opus tail-sweep; plain users overlay identities in memory without writing `security_master`).
  - Deterministic `stratify_tier` / `classify_inbox_sub_tier` sorts every bound candidate into the 7 Inbox sub-tiers `1a`/`1b`/`2a`/`2b`/`3a`/`3b`/`3c` (plus the `unresolved` drawer); no bound candidate is dropped. The bounded filing-grounded LLM pass (`_MAX_GROUND_CANDIDATES`) writes `fit_summary`, a proposed link and an `~est` purity, and its `off_thesis` verdict is a tier input: it moves a name to `2b` or `3c`, never out of the Inbox (invariant #10).
  - Code: `backend/workbench/discovery_v2.py::_merge_efts_into_accum`, `backend/workbench/discovery_v2.py::stratify_tier`, `backend/workbench/discovery_v2.py::classify_inbox_sub_tier`, `backend/workbench/discovery.py::_relabel_placeable`, `backend/ingest/edgar/fulltext.py::classify`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred, #11 Exact membership
- `DB_CAND` Thesis Candidate Inbox & Term Probe Stats (thesis_candidate (Build Studio) · thesis_term · data/draft_runs/), store.
  Build Studio stages every discovered candidate into `thesis_candidate` + durable `draft_job` and persists `thesis_term` probe stats; legacy Workbench `draft-chain` is response-only in memory plus run log.
  - Build Studio `thesis_candidate` (`Scope.WORKSPACE`): a failed job stores no candidate; a completed one upserts `state='inbox'` (master-bound) or `state='unresolved'` (unbound ETF/tail-sweep names), carrying `triage_tier`, `discovery_sources`, `matched_terms`, `filing_hit_count`, `operating_hits`, `non_operating_hits`, `latest_filing_date`, `latest_form`, and `evidence_json`, and completes Postgres `draft_job` with `MultiNetRunReport` + `write_build_discovery_run_log`. Never auto-places into live voting or `fact_revenue_mix` (invariant #10).
  - `thesis_term` (`Scope.WORKSPACE`): `POST /build/theses/{id}/terms/probe` (`persist=true`) AND `POST /build/commit-blueprint` call `term_repo.update_probe_stats` to persist `last_probe_hits`, `last_probe_op_ratio`, `last_probe_sample_tickers`, and `last_probe_at`.
  - Legacy Workbench `POST /workbench/theses/{id}/draft-chain`: tracks job state only in memory (`workbench/draft_jobs.py`, returning `ChainDraftOut` on poll) and writes `data/draft_runs/` via `write_draft_run_log` (zero `thesis_candidate` or Postgres `draft_job` writes).
  - Code: `backend/app/routers/build_studio.py::start_discovery`, `backend/app/routers/build_studio.py::commit_blueprint`, `backend/app/routers/build_studio.py::probe_thesis_terms`, `backend/repositories/candidate_repo.py`, `backend/repositories/term_repo.py`
  - Invariants: #6 Explainability, #10 Person decides, #12 Two tenant scopes
- `DB_TM` Append Monthly Term Mentions (fact_term_mentions (no_update) · data/term_mentions/), store.
  Appends versioned monthly counts under each card's workspace using store-on-diff per term transaction.
  - `fact_term_mentions` (`Scope.WORKSPACE`, append-only `no_update` trigger, `UNIQUE (tenant_id, thesis_id, term, month, recorded_at)`): stores `documents`, `reports`, `events`, `issuance`, `other`, `filers`, `filers_sampled`, `filer_ciks`, `new_filers`, `source_ref` (EFTS URL), `fetched_at`, and `valid_from = month_last_day`.
  - Store-on-diff (`_same`): identical re-fetches append zero rows; one Postgres commit per distinct term so all cards sharing that term commit atomically.
  - Public clock: `PublicTime('date', 'valid_from')` (06:00 ET of month's last day). Writes one JSON run artifact per workspace under `data/term_mentions/`.
  - Code: `backend/db/migrations/0071_fact_term_mentions.sql`, `backend/pipeline/term_mentions.py::_execute`, `backend/db/public_clock.py::PUBLIC_TIME`
  - Invariants: #1 No lookahead, #6 Explainability, #12 Two tenant scopes
- `DB_VS` Append Vendor Filing Search (vendor_share_filing_search (no_update) · per-company commit), store.
  Appends one immutable evidence row per `(company, vendor, searched_count)` under `DATA_TENANT_ID`, committing after each company.
  - `vendor_share_filing_search` (`Scope.DATA`, enforced by `require_write_tenant`, append-only `no_update`, `ON CONFLICT DO NOTHING` on `vendor_share_filing_search_one_per_count`).
  - Strict DB shape constraint (`vendor_share_filing_search_shape`): `found` (`cik`, `total_hits > 0`, non-empty `hits` JSONB), `not_found` (`cik`, `total_hits = 0`, `hits = []`), or `not_searched` (non-empty `reason`, `total_hits IS NULL`, `hits = []`).
  - Per-company commit preserves completed searches if the run stops for the nightly window, time reserve, or `MAX_FAILURES_IN_A_ROW` consecutive failures.
  - Code: `backend/db/migrations/0231_vendor_share_filing_search.sql`, `backend/repositories/vendor_share_repo.py::append_filing_search`, `backend/pipeline/vendor_share_filing_search.py::run_filing_search`
  - Invariants: #6 Explainability, #12 Two tenant scopes

### 5. Surfaces & Boundaries

Stage `S5`: Build Studio · Narrative Adoption & Dashboards · Steward Admin / MCP · Strict Non-Consumers (#3, #4, #9, #10)

- `UI_BS` Build Studio & Workbench Surfaces (BlueprintWizard term chips · 1a..3c Inbox · EFTS honesty strip), ui.
  Presents pre-flight probe metrics, stratified Inbox candidates, and EFTS honesty telemetry so the user decides every roster promotion.
  - `BlueprintWizard.tsx` (step-2 Blueprint term chips) & `BuildStudio.tsx` (Terms & Spine `Test SEC Filings` button): display per-term EFTS hit count, operating-filing ratio, sample tickers, and cap warnings before discovery runs. The wizard starts a term whose probe found 0 hits or `will_cap_broad` unchecked; an unchecked term is not committed, so discovery never searches it unless the user checks it again (one click, invariant #9).
  - Honesty strips: Build Studio (`BuildStudio.tsx`) renders the job's `efts_pages_ok / efts_pages_attempted` and names `efts_failed_terms`, `capped_terms` and `empty_terms`; the legacy Workbench `DraftStatusStrip.tsx` renders the draft report's `coverage.pages_ok / pages_attempted`, `failed_terms`, `capped_terms` and `empty_terms`. No gap is hidden (invariant #9).
  - Human promotion only (invariant #10): candidates stay staged in `thesis_candidate` (`1a`..`3c` plus `unresolved`) until the user moves one into the basket (`candidate_repo.transition_candidate`). Only then can it reach a call, as a basket member whose call reads its own prices and filings.
  - Code: `frontend/src/build/BlueprintWizard.tsx`, `frontend/src/build/BuildStudio.tsx`, `frontend/src/workbench/DraftStatusStrip.tsx`, `backend/app/routers/build_studio.py::get_build_studio`, `backend/repositories/candidate_repo.py::transition_candidate`
  - Invariants: #6 Explainability, #9 Recall is sacred, #10 Person decides
- `UI_DASH` Narrative Adoption & Dashboards (narrative_adoption · forming_quietly · theme_leaderboard), ui.
  Three read-only cross-card and single-card dashboards read `PointInTimeData.term_mentions` on the selected as-of date.
  - `dashboards/narrative_adoption.py` (`GET /dashboards/narrative-adoption/{id}` & `/cards`): multi-year stacked filing counts (`reports`, `events`, `issuance`, `other`), filer & `new_filers` curves summed across SIGNAL terms on read, `filers_sampled` / `read_early` markers, per-term table, and basket vs SPY overlay.
  - `dashboards/forming_quietly.py` and `dashboards/theme_leaderboard.py`: read stored monthly adoption slope from `PointInTimeData.term_mentions` (all three warmed by `pipeline/warm_dashboards.py`).
  - Respects both `record` (live) and `public` (past as-of) clocks: unclosed months stay absent (never fake zero), and retired stored terms stay on disk without cluttering current curves.
  - Code: `backend/dashboards/narrative_adoption.py`, `backend/dashboards/forming_quietly.py`, `backend/dashboards/theme_leaderboard.py`, `backend/signals/base.py::PointInTimeData.term_mentions`
  - Invariants: #1 No lookahead, #4 Opinionated on timing, #6 Explainability
- `UI_STEW` Steward Admin & Agent Tools (admin_platform_values · vendor_evidence · get_shared_facts), ui.
  Surfaces stored vendor filing search matches with direct SEC archive document links strictly to stewards on Admin screens and the steward MCP tool.
  - `platform_values/vendor_evidence.py`: batches `load()` (splits, latest readings, stored filing searches) in 3 fixed queries; `filing_hits()` formats exact EDGAR archive URLs (`<sec_archives_base>/<int(cik)>/<acc_nodash>/<doc>`, or `<accession>-index.htm` when `document` is `None`).
  - Mounted on `app/routers/admin_platform_values.py` (`require_super_admin`: queue, company detail, and disagreements tab) and steward `get_shared_facts` MCP tool (`agent_tools/views/admin/shared_facts.py`). Read-only `GET /admin/issues` (`app/routers/admin_issues.py`) also surfaces `discovery_issues` (`ops_issue` `area='discovery'`) and cron step status files (`term_mentions.json`, `vendor_share_check.json`).
  - Never exposed to plain users; copy explicitly states 'appears in' (proves the digits appear in a filing, never that they are a share count) so the steward reads the filing before clicking Fix.
  - Code: `backend/platform_values/vendor_evidence.py::filing_hits`, `backend/app/routers/admin_platform_values.py`, `backend/app/routers/admin_issues.py`, `backend/agent_tools/views/admin/shared_facts.py`
  - Invariants: #6 Explainability, #10 Person decides, #12 Two tenant scopes
- `BOUNDARY` Never Feeds Calls, Replay, Editions, Platform Values, or Whole-Market Radars (SignalPointInTimeData excludes term_mentions · DISPLAY_ONLY_FACT_TABLES · SPAC/Fund radars use daily-index/master.idx), skip.
  Hard code and test boundaries isolate EFTS from every trading call, historical replay mirror, platform value writer, and whole-market radar.
  - Call detectors (`signals/`, `calls/`): `SignalPointInTimeData` deliberately omits `term_mentions`; neither `thesis_candidate` nor `vendor_share_filing_search` is readable by any detector or call assembler (invariants #3, #4). A `fact_term_mentions` write only bumps the read cache's generation token (`app/call_cache.py`), which re-reads a call without changing it.
  - Replay & Editions (`replay/export.py`, `editions/`): `fact_term_mentions` is listed in `db.bitemporal.DISPLAY_ONLY_FACT_TABLES` (pinned by `tests/replay/test_display_only_tables.py`); `vendor_share_filing_search` is pinned off call/replay/editions imports by `tests/pipeline/test_vendor_share_schedule.py`.
  - Whole-market radars (`radar/spac.py`, `radar/funds.py`): deliberately read `ingest/edgar/dailyindex.py` (`master.YYYYMMDD.idx`), NEVER `fulltext.py`, so radar sweeps cannot drift the recall-tested discovery universe (invariant #9).
  - Code: `backend/db/bitemporal.py::DISPLAY_ONLY_FACT_TABLES`, `backend/tests/replay/test_display_only_tables.py`, `backend/tests/pipeline/test_vendor_share_schedule.py`, `backend/ingest/edgar/dailyindex.py`
  - Invariants: #3 Deterministic triggers, #4 Opinionated on timing, #9 Recall is sacred

## Data extracted

| Source | Raw field | Stored target | Rules and notes | Node |
|---|---|---|---|---|
| EFTS page-0 JSON (?q="&lt;term>"&from=0) | hits.total, aggregations.form_filter, aggregations.entity_filter, hits.hits[]._source | TermProbeResult; thesis_term (last_probe_hits, last_probe_op_ratio, last_probe_sample_tickers, last_probe_at) | Shares `efts/<slug>_0.json` cache key with Discovery; persisted via `POST /terms/probe` (`persist=true`) and `POST /build/commit-blueprint`. | `P_PROBE` |
| EFTS paginated JSON (?q="&lt;term>"&from=&lt;N>) | _source.ciks, _source.display_names, form/root_forms, file_date, adsh | Filer -> thesis_candidate (Build Studio) / ChainDraftOut (legacy Workbench) | Pairs each CIK to its own display string via embedded `(CIK 000...)`; binds strictly via `master.ids_for_ciks` (invariant #11). | `P_DISC` |
| EFTS monthly JSON (dateRange=custom&startdt=...&enddt=...) | hits.total (eq/gte), aggregations.form_filter, aggregations.entity_filter, page-0 _source.ciks | fact_term_mentions (documents, reports, events, issuance, other, filers, filers_sampled, filer_ciks, new_filers, source_ref, fetched_at, valid_from) | SIGNAL terms only (`WORKSPACE` scope, append-only `no_update`, `valid_from = month_last_day`, store-on-diff). | `P_TM` |
| EFTS single-CIK JSON (?q="&lt;comma-count>"&ciks=&lt;cik10>) | hits.total.value, _id (&lt;accession>:&lt;document>), _source.adsh / form / file_type / file_date | vendor_share_filing_search (searched_count, searched_text, cik, status, reason, total_hits, hits) | Keeps up to `_PHRASE_HITS_KEPT` newest hits (`DATA` scope, append-only `no_update`, steward-only evidence, never a share count). | `P_VS` |
| SEC 2xx error replies (errorType / missing hits.total.value) | {"errorType": "ConnectionError", ...} or truncated JSON | (rejected; never cached, never stored as zero) | Ignored. An `errorType` reply raises `InvalidBody` (`_check_body`); a body with no hits list or int total raises `EftsErrorBody` (`_check_efts_page`); both before `live_completed` and `write_atomic` (invariant #9). | `VAL_BODY` |
| Deliberately excluded from EFTS | Call detectors, Replay Parquet mirrors, Scoreboard Editions, SPAC/Fund whole-market radars | (0 EFTS reads) | Ignored. Radars read `daily-index/master.idx`; `fact_term_mentions` is in `DISPLAY_ONLY_FACT_TABLES`; `SignalPointInTimeData` omits it (#3, #4, #9). | `BOUNDARY` |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob | Node |
|---|---|---|---|---|---|
| Triggers | Discovery slot & allowance order | Build Studio `_require_discovery_slot`: active thesis job (409) or global cap (429); legacy `draft-chain`: `require_draft_room` (global 429) | Build Studio rejects both 409 & 429 BEFORE `allowance.charge('chain_draft')`; legacy `draft-chain` rejects only global 429 before charging | Settings.draft_jobs_max_running, allowance_chain_draft_per_day | `T_DISC` |
| Triggers | Term mentions lock & window yield | `--apply` inside nightly window, lock 6 held, or call-of-record lock 1 held (probed between terms); or `--weekly` on empty table | Refuse or stop cleanly keeping finished terms (exit 75); `--weekly` no-ops on empty table (exit 0) | LOCK_ID_TERM_MENTIONS (6), cron_run_at / onboard_window_* | `T_TM` |
| Triggers | Vendor count searchability | Differing vendor count < `MIN_SEARCHED_COUNT`, non-whole number, or company has no master CIK | Skip EFTS (`0` requests) and append `status='not_searched'` with reason | MIN_SEARCHED_COUNT (fixed) | `T_VS` |
| SEC Client | Cache freshness & TTL class | Key under `efts/`, `efts_month/`, or `efts_phrase/` past TTL (`_DEFAULT_CACHE_TTL_S` / `RECURRING_CACHE_TTL_S`), missing, or poisoned | Live client refetches on miss/stale/poisoned copy; `--no-live` serves stale copies and raises `CacheMiss` (missing) or `InvalidBody` (poisoned) | _DEFAULT_CACHE_TTL_S / RECURRING_CACHE_TTL_S (fixed) | `CACHE_CHK` |
| SEC Client | Global SEC budget & throttle | Any live SEC attempt (including retries) or HTTP 429/503 throttle response | Reserve slot in `sec_request_budget` (`LANE_DEPTH` per lane; local half-rate fallback on DB outage); 429/503 penalizes every process globally | Settings.sec_global_rate_per_sec, edgar_rate_per_sec | `BUDGET` |
| SEC Client | EFTS body validation | Response has top-level `errorType`, lacks `hits.hits` list, or lacks non-bool int `hits.total.value` | Live reply raises `InvalidBody` (`errorType`, from `_check_body`) or `EftsErrorBody` (no results page, from `_check_efts_page`) before completion/cache write; poisoned cached copy triggers live refetch when `allow_live=True` | Fixed (_check_efts_page) | `VAL_BODY` |
| Parsers | Blueprint SIGNAL precision filter | LLM-proposed term in `_DROP_TERMS`, bare short acronym (`_SHORT_ABBREV_RE`), or live probe exceeds `BLUEPRINT_SIGNAL_MAX_HITS` / cap markers | Drop generic boilerplate or demote SIGNAL to BROAD (user can still override) | BLUEPRINT_SIGNAL_MAX_HITS, _SHORT_ABBREV_RE (fixed) | `P_PROBE` |
| Parsers | Per-tier pagination cap, degraded threshold & ops issues | Keyword `total` exceeds tier cap (`SIGNAL` deep / `BROAD` shallow); or post-retry failed page ratio > `degraded_ratio`; or any recall-loss gap on completed/failed discovery | Record `capped_terms`; raise `DiscoveryDegraded` past threshold (else report `coverage.failed_terms`); `discovery_issues` enqueues one privacy-preserving `ops_issue` (`area='discovery'`, #12) for `GET /admin/issues` | Settings.discovery_hit_cap, discovery_broad_hit_cap, discovery_degraded_ratio | `P_DISC` |
| Parsers | Monthly gap deferral & exact filer check | Unstored month fails (no earlier version); or `documents > len(page)` and `entity_filter` incomplete | Defer all later planned months for that card-term (no `new_filers` across a gap); mark `filers_sampled=True` | PAGE_SIZE (fixed) | `P_TM` |
| Parsers | Vendor phrase linkability & consecutive fault stop | `total > 0` with zero linkable accessions; or `MAX_FAILURES_IN_A_ROW` consecutive search failures | Raise `EftsErrorBody` (store nothing); stop search unit keeping already committed companies | MAX_FAILURES_IN_A_ROW (fixed), Settings.vendor_share_filing_search_max_names | `P_VS` |
| Store | Exact CIK allowlist & stratification | Enumerated CIK present vs absent in `security_master`; operating vs boilerplate / stale (`_STALE_DAYS`) / ETF / shell; the grounding model's `off_thesis` | Bind strictly by exact CIK (invariant #11); a CIK with no master row is dropped, uncounted (the #9 gap); stratify every bound candidate into `1a`..`3c` with no drop (`off_thesis` moves a name to `2b` / `3c`); Build Studio stages `thesis_candidate` only (invariant #10) | _STALE_DAYS, LARGE_CAP_CONTEXT_USD (fixed) | `RES_DISC` |

## Trace scenarios

1. Blueprint & Pre-Flight Term Probe (good): A user drafts a Build Studio Blueprint or clicks Test SEC Filings. Each phrase runs one page-0 EFTS fetch (`efts/<slug>_0.json`) under the interactive budget lane, parses `form_filter` operating ratios and master sample tickers, demotes terms over `BLUEPRINT_SIGNAL_MAX_HITS`, and returns telemetry (persisting `last_probe_*` onto `thesis_term` on `persist=true` or `POST /build/commit-blueprint`).
   Path: `T_PROBE [efts/*_0] -> CACHE_CHK [miss / stale (live)] -> BUDGET [2xx body] -> VAL_BODY [page-0 + aggs] -> P_PROBE [persist probe stats] -> DB_CAND [Inbox, terms & honesty strip] -> UI_BS`
2. Build Studio Net 1 Discovery (good): A user starts `POST /build/theses/{id}/discover` (202). Net 1 fans out per-tier capped EFTS pages (`SIGNAL` deep / `BROAD` shallow), pairs joint-filing CIKs by embedded CIK, binds strictly against `security_master` (invariant #11), merges Nets 2-5, stratifies into `1a`..`3c` plus `unresolved`, stages `thesis_candidate` Inbox rows, and renders coverage on screen without auto-voting.
   Path: `T_DISC [efts/*_<from>] -> CACHE_CHK [miss / stale (live)] -> BUDGET [2xx body] -> VAL_BODY [paginated hits] -> P_DISC [CIKs + hit metadata] -> RES_DISC [Inbox / unresolved] -> DB_CAND [Inbox, terms & honesty strip] -> UI_BS [never auto-votes (#10)] -> BOUNDARY`
3. Shared Page-0 Cache Hit (0 SEC Calls) (good): Discovery runs right after a pre-flight term probe. Because `term_probe` and `fulltext.discover` share the exact `efts/<slug>_0.json` cache key under `_DEFAULT_CACHE_TTL_S`, page 0 hits disk, passes `_check_efts_page`, and enters `P_DISC` with zero SEC requests.
   Path: `T_DISC [efts/*_<from>] -> CACHE_CHK [cached hit] -> VAL_BODY [paginated hits] -> P_DISC [CIKs + hit metadata] -> RES_DISC [Inbox / unresolved] -> DB_CAND`
4. Weekly Monthly Term Mentions -> Dashboards (good): Weekly cron runs `pipeline.term_mentions --weekly --apply` under job lock 6 and the recurring budget lane. Each distinct SIGNAL term queries `dateRange=custom` for the current and prior months plus any window month not yet stored for a card, derives `new_filers`, appends store-on-diff rows to `fact_term_mentions`, and feeds Narrative Adoption while staying off `SignalPointInTimeData` and Replay.
   Path: `T_TM [efts_month/*] -> CACHE_CHK [miss / stale (live)] -> BUDGET [2xx body] -> VAL_BODY [month aggs] -> P_TM [store-on-diff] -> DB_TM [PIT.term_mentions] -> UI_DASH [off SignalPIT / Replay (#4)] -> BOUNDARY`
5. Vendor Share Count Found in SEC Filings (good): After nightly platform extraction and Massive.com queue reads, a differing whole share count >= `MIN_SEARCHED_COUNT` queries EFTS with `&ciks=<cik10>`. `search_company_phrase` parses up to `_PHRASE_HITS_KEPT` linkable filing hits, appends `status='found'` to `vendor_share_filing_search`, and surfaces SEC archive links to stewards only.
   Path: `T_VS [efts_phrase/*] -> CACHE_CHK [miss / stale (live)] -> BUDGET [2xx body] -> VAL_BODY [CIK phrase hits] -> P_VS [found / not_found] -> DB_VS [vendor_evidence.filing_hits] -> UI_STEW [evidence only; 0 fact writes] -> BOUNDARY`
6. Vendor Share Count Bypass (not_searched) (drop): A differing Massive.com count under `MIN_SEARCHED_COUNT`, a non-whole count, or a company lacking a master CIK skips EFTS completely (`0` requests), records `status='not_searched'` with its reason in `vendor_share_filing_search`, and displays that reason to the steward.
   Path: `T_VS [not_searched (0 EFTS)] -> DB_VS [vendor_evidence.filing_hits] -> UI_STEW`
7. 2xx Error Reply or Exhausted Retries (Loud) (warn): SEC returns HTTP 200 with `{"errorType": "ConnectionError", ...}` (or a body with no hits list or total), or exhausts `polite_get` retries on 429/5xx. `_check_body` raises `InvalidBody` for the error reply (`_check_efts_page` raises `EftsErrorBody` for a non-results page) before completion or cache write, routing to `FAIL_PATH` so the gap is loud (`DiscoveryDegraded`, deferred months, or unstored vendor search) and never recorded as zero hits.
   Path: `T_DISC [efts/*_<from>] -> CACHE_CHK [miss / stale (live)] -> BUDGET [2xx body] -> VAL_BODY [InvalidBody] -> FAIL_PATH`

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
- EFTS returns every filer CIK whose filings mention a term, but discovery keeps only CIKs present in `security_master`: the rest (foreign-only, unlisted, or simply missing from the master) are dropped at the bind and not counted on the run report. They rely on the ETF holdings and directed web tail-sweep nets (Build Studio) or the tail-sweep (legacy draft); a filer with no US filing never appears in EFTS at all.
- Per-tier hit caps (`discovery_hit_cap`, `discovery_broad_hit_cap`) truncate deep pages on high-volume terms; truncated terms are always surfaced in `capped_terms` rather than hidden.
- Narrative Adoption and the cross-card dashboards sum `fact_term_mentions` counts across a card's SIGNAL terms at read time (so a filing matching two terms counts under both); each stored row marks `filers_sampled=True` whenever neither the `PAGE_SIZE` page-0 slice nor `entity_filter` covers every matching filer.
- `vendor_share_filing_search` issues one page-0 query per `(company, vendor, searched_count)` with no date filter and keeps up to `_PHRASE_HITS_KEPT` newest hits; a hit proves the comma-formatted digits appear in the filing, never that the filing labels them as a share count.
- `POST /build/theses/{id}/terms/probe` bounds each call via `ProbeTermsRequest` in `app/routers/build_studio.py` and `build_thesis_blueprint` caps live probing at `MAX_PROBED_TERMS_PER_LINK` per link, keeping unprobed terms visible in `cut_notes`.

## Related

- Interactive flowchart: [sec-efts.html](./sec-efts.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Neighboring steps: Build Studio Net 3 ETF holdings [form-nport.html](./form-nport.html); Net 5 identity enrichment [submissions-json.html](./submissions-json.html); the SPAC and Fund radars behind Net 4 [daily-index.html](./daily-index.html)
- Owning repo docs: `docs/DISCOVERY.md`, `docs/BUILD_STUDIO.md`, `docs/DATA_SOURCES.md`, `docs/FILINGS.md`, `docs/VENDOR_SHARE_CHECK.md`, `docs/dashboards/narrative-adoption.md`, `docs/CRON_SIDECAR.md`, `docs/INVARIANTS.md`
