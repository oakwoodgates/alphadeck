# Companyfacts JSON (XBRL) processing flowchart

End-to-end processing of SEC EDGAR XBRL companyfacts (`data.sec.gov/api/xbrl/companyfacts/CIK<10>.json`) from recurring prefetch planning and disk-only filing gating through CIK lineage merging, quarterly revenue and share-count storage in `fact_fundamentals`, cover-share publication dating in `fact_shares_outstanding`, deterministic signal detection (`revenue_acceleration`, `share_creep`), platform-value extraction, call composition, dashboards, replay export, and operator repair CLIs. The machine runs nightly step 1b, nightly platform extraction, and onboarding tail loads; the steward triggers on-demand platform extraction and ratifies flagged values; users trigger read-only interactive Workbench purity extraction and read calls, dashboards, and data flags; the operator runs repair and re-ingest CLIs. The share counts and cash shown on screen (`fact_shares_outstanding`, `fact_cash_burn`) come from a different path, [periodic-filings.md](./periodic-filings.md), and are not call inputs; the XBRL numbers that do reach calls are the `fact_fundamentals` rows this chart stores. Read this companion alongside the interactive visual flowchart in [companyfacts-xbrl.html](./companyfacts-xbrl.html) and the owning docs (`docs/FILINGS.md`, `docs/DATA_SOURCES.md`, `docs/DETECTORS.md`, `docs/EXTRACTOR.md`, `docs/PLATFORM_EXTRACTION.md`).

Generated from the data block of [companyfacts-xbrl.html](./companyfacts-xbrl.html) by `python scripts/flowcharts.py --write`: edit the data, never this file. CI runs `--check`.

## Overview

Structured XBRL fact archive served by SEC EDGAR at `data.sec.gov/api/xbrl/companyfacts/CIK<10>.json`. One document carries a registrant's full multi-year reported revenue, share-count, cash, and operating-cash-flow history, each fact stamped with its own `filed` date and `accn`. Alpha Deck filing-gates pulls on recurring passes, merges predecessor CIK lineages with 1:1 share-basis verification, stores append-only quarterly series in `fact_fundamentals`, and cross-checks platform values and cover share publication dates. The share counts and cash shown on screen (`fact_shares_outstanding`, `fact_cash_burn`) come from a different path, `./periodic-filings.html`, and are not call inputs; the XBRL numbers that do reach calls are the `fact_fundamentals` rows this chart stores.

- Table: `fact_fundamentals` (`DATA_TENANT_ID`, `no_update`, `reparse_guard`, `fundamentals_set_aside` side table).
- Signals: `revenue_acceleration` (`ENTRY_TRIGGER`, `Kind.CATALYST`, `CatalystType.EARNINGS`) and `share_creep` (`RISK_SIGNAL`, `Kind.DILUTION_RISK`, ungraded sub-veto).
- Platform values: `fact_shares_outstanding` (with `filing_accession` / `filing_accepted` cover publication dates) and `fact_cash_burn`.
- SEC Endpoint & Cache Key: `data.sec.gov/api/xbrl/companyfacts/CIK<10>.json` -> `companyfacts/CIK<10>.json` (+ `.404` negative cache)
- Filing Gate (Recurring): 51 measured forms + `/A` variants (`XBRL_FORMS`), `ACCEPTANCE_GRACE_S` (24h), `BACKSTOP_S` (6.5d), disk-only index read
- Destination Table & Keys: `fact_fundamentals` (`DATA_TENANT_ID`) · Natural key: `(security_id, metric_key, period_end)` · Version unique: `(+ valid_from, supersedes)`
- Public & Knowability Clock: Revenue: `public_date(accepted, filed)` · Shares: `filed` · Read-side `first_knowable_versions` (`knowable_from`, `knowable_accession`)
- Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability, #9 Recall is sacred, #12 DATA tenant, #13 Pure & deterministic

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Nightly step 1b, failure tracking & Admin Nightly issues | `backend/pipeline/daily.py, fundamentals_failures.py, nightly_issues.py, agent_tools/views/admin/status.py` | `_refresh_fundamentals, PassMemo, pass_outcomes, assess, histories, last_failures, newly_missing, no_facts, FundamentalsPage, EVALUATED_KEY` | `T_NIGHT` |
| Concurrent prefetch pool, PassMemo, serial writer & CLI | `backend/pipeline/ingest_fundamentals.py` | `ingest_fundamentals_for_securities, _prefetch_companyfacts, _readers, _Settled` | `PREF_PLAN` |
| Onboarding tail, nightly extraction, backfill CLI & Workbench | `backend/pipeline/onboarding.py, nightly_extraction.py, extract_values.py, app/deps.py, app/routers/workbench.py` | `TAIL_LEGS, run_nightly_extraction, get_platform_sec_client, extract_scoring_facts` | `T_ONB` |
| Filing-gated cache client, .404 negative cache, SEC budget | `backend/ingest/edgar/client.py, ingest/sec_budget.py` | `EdgarClient, _FILING_GATED_PREFIXES, CachedNotFound, InvalidBody, would_fetch` | `D_MODE` |
| Pure disk-only filing gate & XBRL form set | `backend/ingest/edgar/companyfacts_gate.py, ingest/edgar/acceptance.py` | `companyfacts_due, XBRL_FORMS, BACKSTOP_S, ACCEPTANCE_GRACE_S, request_free_acceptance` | `GATE` |
| CIK lineage merge & 1:1 share-basis verification | `backend/ingest/edgar/lineage_facts.py, securities/cik_lineage.py` | `merge_companyfacts, share_basis, lineage_listings, BASIS_CONCEPTS` | `LIN_MERGE` |
| Revenue/share parsing, quality screens, acceptance dating, version planner | `backend/ingest/fundamentals.py` | `select_revenue, _label_series, extract_share_points, dated_points, plan_versions, append_planned` | `PARSE_REV` |
| Cover share publication dating (3 disk bases) | `backend/ingest/shares.py` | `cover_rows, count_publication, shares_publication, ingest_shares_outstanding` | `SH_PUB` |
| Table schema, re-parse chain, set-asides, acceptance column | `backend/db/migrations/` | `0036_fact_fundamentals, 0057, 0060_reparse_chain, 0062_set_aside, 0072_acceptance` | `DB_FUND` |
| Bitemporal as-of read, first-knowability walk, public clock | `backend/db/bitemporal.py, db/public_clock.py, db/set_aside.py` | `first_knowable_versions, KNOWABLE_FROM, KNOWABLE_SOURCE, exclusion_sql` | `PIT_FK` |
| Revenue acceleration & share-count creep detectors | `backend/signals/revenue_acceleration.py, signals/share_creep.py` | `detect, score, horizons, _CONCEPT_LADDER` | `DET_REV` |
| Platform value extraction, cross-checks, machine & steward writers | `backend/ingest/edgar/extract.py, annual_shares.py, annual_runway.py, platform_values/` | `extract_facts, REVENUE_CONCEPTS, machine.py, steward.py, extraction.py` | `PV_EXT` |
| Call assembly, confidence, filings, dashboards, flags & replay | `backend/calls/, dashboards/, domain/data_flags.py, pipeline/data_flags.py, repositories/fundamentals_repo.py, replay/` | `assembler.py, confidence.py, filings.py, fundamentals_multiples.py, market_cap.py, fundamentals_lag.py, fundamentals_refresh_failed, fundamentals_newly_missing, export.py, key1.py` | `UI_OUT` |
| Operator repair CLIs (date, re-ingest, set-aside) | `backend/pipeline/` | `repair_filing_dates.py, reingest_fundamentals.py, set_aside_fundamentals.py` | `REPAIR` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Triggers & Prefetch Planning"]
        T_NIGHT(["Nightly Fundamentals Refresh: daily.py::_refresh_fundamentals"])
        T_ONB(["Onboarding, CLI & Platform Extract: onboarding.py · ingest_fundamentals · extract_values · deps.py"])
        T_WB(["Workbench Ad-Hoc Extract: GET /workbench/.../extract · 12h TTL client"])
        D_PREF{"Nightly Prefetch Enabled?: nightly_fundamentals_prefetch & workers #gt; 1"}
        PREF_PLAN["Plan & Pool-Fetch Due CIKs: _prefetch_companyfacts -#gt; would_fetch()"]
        PASS_SERIAL["PassMemo & Company Write Lock: acquire_company_lock · _readers()"]
    end
    subgraph S2["2. Filing Gate & SEC Fetch"]
        D_MODE{"Recurring Filing-Gated Client?: cache_ttl_s #lt;= RECURRING_CACHE_TTL_S"}
        INTER_TTL{"Interactive 12h Mutable Fresh?: now - mtime #lt;= cache_ttl_s (ignores .404)"}
        GATE{"companyfacts_due() Verdict: 6.5d backstop #124; missing index #124; XBRL_FORMS + 24h grace"}
        NEG_404("Raise CachedNotFound (.404): status_code=404 · known_absent=True")
        CACHE_HIT[("Serve Cached companyfacts: _check_body() · note('sec_cached')")]
        SEC_FETCH[["GET companyfacts/CIK{10}.json: RateLimiter + SecBudget (recurring/interactive) + polite_get"]]
        D_HTTP{"HTTP 2xx Valid Body or 404?: _is_http_404 · _check_body (InvalidBody guard)"}
        ERR_HTTP("Raise InvalidBody or HTTP Error: Uncached · live_completed unchanged")
        MARK_404("Write .404 Marker & Raise: #lt;key#gt;.404 refreshed · retried on gate")
        WRITE_CACHE[("Write JSON & Unlink .404: write_atomic() · live_completed++")]
    end
    subgraph S3["3. Lineage Merge, Parsing & Storage"]
        LIN_MERGE["Merge Predecessor CIKs & Share Basis: merge_companyfacts() · share_basis() (1:1 check)"]
        SH_PUB["Resolve Cover Share Acceptance: ingest/shares.py::count_publication · shares_publication"]
        PARSE_REV["Select Current Label & Screen Quarters: select_revenue() · native + derived Q4 · 3 screens"]
        PARSE_SH["Extract 3 XBRL Share Instant Series: extract_share_points() · native instants"]
        DATE_CLK["Date Revenue & Plan Versions: dated_points() · plan_versions() (0060 supersedes)"]
        DB_FUND[("Append to fact_fundamentals: DATA_TENANT_ID · db_now() · no_update · set_aside")]
    end
    subgraph S4["4. Detectors & Platform Values"]
        PIT_FK["PIT Read & first_knowable_versions(): bitemporal.py · unbounded horizon · excludes set-asides"]
        PV_EXT["Periodic & Annual Cross-Checks: extract.py · annual_shares.py · annual_runway.py"]
        DET_REV{"Revenue Acceleration Inflection?: revenue_acceleration.py::score()"}
        DET_CREEP{"Share-Count Creep Drip?: share_creep.py::detect() / score()"}
        PV_STORE[("Machine Writer & Steward Queue: fact_shares_outstanding · fact_cash_burn · candidates")]
        NOOP_DET("No Signal Emitted (None): Gap, stale print, split spike, or disabled")
    end
    subgraph S5["5. Calls, UI & Repairs"]
        SIG_REV(["Emit Revenue Accel Signal: ENTRY_TRIGGER · Kind.CATALYST · EARNINGS · CORE"])
        SIG_CREEP(["Emit Share-Creep Risk Signal: RISK_SIGNAL · Kind.DILUTION_RISK · ungraded sub-veto"])
        ASM["Call Assembler & Confidence: Key-1 conviction (WARM/ARM) · collapsed DILUTION_RISK haircut"]
        UI_OUT[/"CallCards · Dashboards · Data Flags · Replay Mirror Export: Board · Multiples · Market Map · Track Record · fundamentals_not_current · predecessor_share_basis · Parquet mirror"/]
        REPAIR(["Date, Re-Ingest & Set-Aside CLIs: repair_filing_dates · reingest_fundamentals · set_aside_fundamentals"])
    end

    T_NIGHT --> D_PREF
    D_PREF -->|"Yes (pool)"| PREF_PLAN
    PREF_PLAN -->|"outcomes; not due"| PASS_SERIAL
    D_PREF -->|"No (serial)"| PASS_SERIAL
    T_ONB -->|"fundamentals (workers=1)"| PASS_SERIAL
    T_ONB -.->|"extract_one"| D_MODE
    PREF_PLAN -->|"pool read (due)"| D_MODE
    PASS_SERIAL -->|"cache-only if pooled, else recurring"| D_MODE
    T_WB -->|"interactive"| D_MODE
    D_MODE -->|"No (12h TTL)"| INTER_TTL
    D_MODE -->|"Yes (recurring)"| GATE
    INTER_TTL -->|"Fresh (#lt;= 12h)"| CACHE_HIT
    INTER_TTL -->|"Miss / stale"| SEC_FETCH
    GATE -->|"Fresh .404"| NEG_404
    GATE -->|"Fresh JSON"| CACHE_HIT
    GATE -->|"Due / miss"| SEC_FETCH
    SEC_FETCH --> D_HTTP
    D_HTTP -->|"HTTP 404"| MARK_404
    D_HTTP -->|"InvalidBody / 5xx"| ERR_HTTP
    D_HTTP -->|"2xx valid"| WRITE_CACHE
    WRITE_CACHE --> LIN_MERGE
    WRITE_CACHE --> SH_PUB
    WRITE_CACHE -.-> PV_EXT
    CACHE_HIT --> LIN_MERGE
    CACHE_HIT -.-> SH_PUB
    CACHE_HIT -.-> PV_EXT
    LIN_MERGE -->|"USD revenue"| PARSE_REV
    LIN_MERGE -->|"current shares; predecessor's if 1:1 proven"| PARSE_SH
    LIN_MERGE -.->|"held_out (flag on read)"| UI_OUT
    PARSE_REV -->|"rev points"| DATE_CLK
    PARSE_SH -->|"share points"| DATE_CLK
    DATE_CLK --> DB_FUND
    DB_FUND --> PIT_FK
    DB_FUND -.->|"direct tape & mirror"| UI_OUT
    SH_PUB -.->|"cover pub date"| PV_STORE
    PIT_FK -->|"revenue"| DET_REV
    PIT_FK -->|"3 share keys"| DET_CREEP
    PV_EXT -->|"AUTO / FLAG"| PV_STORE
    DET_REV -->|"No / stale"| NOOP_DET
    DET_CREEP -->|"No / ceiling"| NOOP_DET
    DET_REV -->|"Yes (live flip)"| SIG_REV
    DET_CREEP -->|"Yes (drip)"| SIG_CREEP
    PV_STORE -.->|"mkt cap / runway"| UI_OUT
    SIG_REV -->|"Key-1 conviction"| ASM
    SIG_CREEP -->|"risk haircut"| ASM
    ASM -->|"CallCard"| UI_OUT
    REPAIR -.->|"repair / set-aside"| DB_FUND
    REPAIR -.->|"repair share dates"| SH_PUB
```

## Steps

### 1. Triggers & Prefetch Planning

Stage `S1`: pipeline/daily.py (step 1b) · ingest_fundamentals.py · onboarding.py · workbench.py

- `T_NIGHT` Nightly Fundamentals Refresh (daily.py::_refresh_fundamentals), trigger.
  Runs per thesis on live nightly passes immediately AFTER `ingest_thesis` re-pulled tonight's submissions indexes and BEFORE call assembly, so a quarter accepted today can change tonight's call if SEC has already added it to companyfacts (otherwise a later pass picks it up).
  - Skipped on `--no-live` passes and for companies whose `ingest_thesis` walk hit `lock_busy` or `onboarding_deferred`.
  - Fail-open passenger: commits and rolls back per company; live passes write `fundamentals_evaluated: true`, `fundamentals_failures`, `fundamentals_clean`, and `fundamentals_absent` onto the run artifact (`pipeline/fundamentals_failures.py`, omitting lock-busy `'not refreshed: '` rows), page once on the 2nd consecutive evaluated failing as-of (`fundamentals_failed_new`, `fundamentals_thesis_errors_new`, `fundamentals_missing_new`), and never withhold or fail the call.
  - Shares one `PassMemo` across all theses in the pass so a security or CIK held by multiple baskets is handled at most once.
  - Code: `backend/pipeline/daily.py::_refresh_fundamentals`, `backend/pipeline/fundamentals_failures.py`, `backend/pipeline/ingest_fundamentals.py::PassMemo`
  - Invariants: #1 No lookahead, #12 DATA tenant
- `T_ONB` Onboarding, CLI & Platform Extract (onboarding.py · ingest_fundamentals · extract_values · deps.py), trigger.
  All non-nightly recurring callers construct `EdgarClient(..., cache_ttl_s=RECURRING_CACHE_TTL_S)` through the filing-gated class and recurring SEC budget lane.
  - Fundamentals writers (`PASS_SERIAL`, `prefetch_workers=1`): cold-name onboarding `fundamentals` tail leg (`pipeline/onboarding.py::_run_leg`, never blocks `done`, `known_absent` 404s do not raise) and manual CLI `python -m pipeline.ingest_fundamentals` (session `alphadeck-writer:cli-fundamentals`).
  - Direct platform-extraction callers (`extract_one`, bypassing `PassMemo` / `_readers()` and taking `acquire_company_lock` only inside `machine.py::record_extraction`): nightly platform extraction (`pipeline/nightly_extraction.py::run_nightly_extraction` via `daily.py::_platform_extraction_leg`), onboarding `_extraction_step`, `pipeline/extract_values.py` (lock 7), and Steward 'Extract now' (`app/routers/admin_platform_values.py::extract_now` via `app/deps.py::get_platform_sec_client`).
  - Code: `backend/pipeline/onboarding.py::_run_leg`, `backend/pipeline/ingest_fundamentals.py::ingest_fundamentals`, `backend/pipeline/nightly_extraction.py::run_nightly_extraction`, `backend/pipeline/extract_values.py`, `backend/app/deps.py::get_platform_sec_client`
  - Invariants: #12 DATA tenant
- `T_WB` Workbench Ad-Hoc Extract (GET /workbench/.../extract · 12h TTL client), trigger.
  Read-only `GET /workbench/securities/{security_id}/extract` builds an interactive `EdgarClient(allow_live=True)` with the default 12-hour mutable TTL (bypassing the filing gate and `.404` cache) and returns an in-memory `ExtractionResult` without writing `PV_STORE`.
  - Enforces `require_user`, `require_own_security`, `allowance.charge('extract')`, and `user.is_super_admin` branching.
  - Plain users receive purity extraction only (`extract_purity_for_security`, also called via `extract_annual_purity_for_security` in Build Studio); stewards receive the full three-meter extraction (`extract_with_annual_fallback`).
  - Live requests ride `LANE_INTERACTIVE` in the shared Postgres SEC budget (`ingest/sec_budget.py`) so interactive clicks keep their fair share against bulk background jobs.
  - Code: `backend/app/routers/workbench.py::extract_scoring_facts`, `backend/ingest/edgar/client.py::EdgarClient`
  - Invariants: #3 Deterministic triggers
- `D_PREF` Nightly Prefetch Enabled? (nightly_fundamentals_prefetch & workers > 1), decision.
  Nightly step 1b enables concurrent companyfacts prefetch when `Settings.nightly_fundamentals_prefetch` is true and `fetch_workers(allow_live) > 1` (`Settings.ingest_fetch_concurrency`).
  - Set `ALPHADECK_NIGHTLY_FUNDAMENTALS_PREFETCH=false` or `ALPHADECK_INGEST_FETCH_CONCURRENCY=1` to fall back to the serial loop.
  - Onboarding and the standalone CLI always pass `prefetch_workers=1`.
  - Code: `backend/pipeline/daily.py::_refresh_fundamentals`, `backend/domain/settings.py::Settings.nightly_fundamentals_prefetch`
- `PREF_PLAN` Plan & Pool-Fetch Due CIKs (_prefetch_companyfacts -> would_fetch()), process.
  Finds each pending security's current CIK not yet in `PassMemo` (and with no failed predecessor), asks `EdgarClient.would_fetch` (disk-only, 0 requests), and pulls only due companyfacts concurrently on a `ThreadPoolExecutor`.
  - Snapshots each due CIK's existing `.404` marker mtime before starting so an unconsumed failure (for example, a busy company lock) can restore the marker via `_Prefetch.restore_marker`.
  - Workers run `client.get_text(...)` and discard bodies immediately (never held in memory across the pool); timings fold into `concurrent_s` via `pass_timings.in_worker`.
  - Predecessor CIKs are never prefetched here; the serial loop fetches them only after the current CIK succeeds. Planning DB errors fail open to serial reads.
  - Code: `backend/pipeline/ingest_fundamentals.py::_prefetch_companyfacts`, `backend/pipeline/ingest_fundamentals.py::_pull_companyfacts`, `backend/ingest/edgar/client.py::EdgarClient.would_fetch`
  - Invariants: #9 Recall is sacred
- `PASS_SERIAL` PassMemo & Company Write Lock (acquire_company_lock · _readers()), process.
  Iterates securities serially on the writer connection: skips securities already handled in `PassMemo`, repeats any cached CIK/predecessor error without a second request, then takes the per-company advisory lock (`ingest_lock_wait_s`).
  - Busy lock (`CompanyLockBusy`): removes the security from `memo.securities` (so a later thesis can retry), reports the error visibly, and consumes no prefetched outcome.
  - Reader selection (`_readers`) runs under the lock: a CIK already pulled in `PassMemo` or successfully prefetched reads via a cache-only client (`allow_live=False`); a prefetched failure uses `_Settled` to raise that exact exception once; otherwise uses the live client.
  - After the loop, unconsumed prefetch successes record in `memo.companies` and unconsumed failures restore their prior `.404` markers.
  - Code: `backend/pipeline/ingest_fundamentals.py::ingest_fundamentals_for_securities`, `backend/pipeline/ingest_fundamentals.py::_readers`, `backend/pipeline/ingest_fundamentals.py::_Settled`, `backend/db/write_lock.py::acquire_company_lock`
  - Invariants: #12 DATA tenant

### 2. Filing Gate & SEC Fetch

Stage `S2`: ingest/edgar/client.py · companyfacts_gate.py (disk-only gate & .404 negative cache)

- `D_MODE` Recurring Filing-Gated Client? (cache_ttl_s <= RECURRING_CACHE_TTL_S), decision.
  `EdgarClient._gated(cache_key)` switches on the filing-gated freshness class and `.404` negative cache whenever `cache_ttl_s <= RECURRING_CACHE_TTL_S` (5 min) and the key starts with `companyfacts/` (`_FILING_GATED_PREFIXES`).
  - No per-call flag can drift: the recurring dial itself selects both the filing gate and the recurring SEC budget lane.
  - Interactive clients (default 12h TTL) treat `companyfacts/` as plain mutable and ignore `.404` markers.
  - Code: `backend/ingest/edgar/client.py::EdgarClient._gated`, `backend/ingest/edgar/client.py::_FILING_GATED_PREFIXES`
  - Invariants: #9 Recall is sacred
- `INTER_TTL` Interactive 12h Mutable Fresh? (now - mtime <= cache_ttl_s (ignores .404)), decision.
  Interactive clients bypass `companyfacts_due` and ignore `.404` markers, serving a cached JSON file if it is at most `cache_ttl_s` (12h) old (or if `allow_live=False`) and fetching live otherwise.
  - If SEC answers 404 to an interactive pull, the client still writes `<key>.404` on disk so subsequent recurring passes benefit from the observation.
  - Poisoned cached bodies (failing `_error_reply` or caller `validate`) count as a miss when live and raise `InvalidBody` when cache-only.
  - Code: `backend/ingest/edgar/client.py::EdgarClient._is_stale`, `backend/ingest/edgar/client.py::EdgarClient.get_text`
- `GATE` companyfacts_due() Verdict (6.5d backstop | missing index | XBRL_FORMS + 24h grace), decision.
  Pure disk-only check (`companyfacts_due`) run on a cached JSON file's mtime OR a cached `.404` marker's mtime (an uncached key with no `.404` marker is always due, or raises `CacheMiss` when `allow_live=False`).
  - 1. Weekly backstop first: `now - fetched_at >= BACKSTOP_S` (6.5 days, so a weekly cadence lands on the same weekday without slipping) -> DUE.
  - 2. Reads `submissions/CIK<10>.json` from DISK only (0 network requests). Missing or unreadable index -> DUE (fail toward fetching, #9).
  - 3. Scans `filings.recent` for any `form in XBRL_FORMS` (51 measured XBRL-bearing forms plus every `/A` amendment). Uses `request_free_acceptance(accepted, filingDate)`: unreadable date -> DUE; instant `> fetched_at - ACCEPTANCE_GRACE_S` (24h, absorbing SEC XBRL processing lag and clock skew) -> DUE.
  - 4. Otherwise NOT DUE -> serves cached JSON (`CACHE_HIT`) or raises `CachedNotFound` from `.404` (`NEG_404`).
  - Code: `backend/ingest/edgar/companyfacts_gate.py::companyfacts_due`, `backend/ingest/edgar/companyfacts_gate.py::XBRL_FORMS`, `backend/ingest/edgar/acceptance.py::request_free_acceptance`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `NEG_404` Raise CachedNotFound (.404) (status_code=404 · known_absent=True), skip.
  When no JSON is cached, `<key>.404` exists, and `companyfacts_due` says not due, raises `CachedNotFound` with zero network requests and zero `live_fetches` increment (`note('sec_cached_404')`).
  - Carries `response.status_code == 404` so callers handling live 404s (such as predecessor `_companyfacts_or_none` and annual extractors) treat it identically.
  - Nightly records `NameResult.known_absent=True` quietly instead of printing repeated nightly error lines; standalone CLI still counts it in its summary.
  - Code: `backend/ingest/edgar/client.py::CachedNotFound`, `backend/ingest/edgar/client.py::EdgarClient.get_text`
  - Invariants: #6 Explainability
- `CACHE_HIT` Serve Cached companyfacts (_check_body() · note('sec_cached')), store.
  Reads `companyfacts/CIK<10>.json` from disk, verifies `_check_body` (no 2xx-wrapped `errorType` reply), notes `sec_cached`, and hands the JSON downstream.
  - Even on a cache hit, the fundamentals leg still re-parses the cached document and runs idempotent version planning so no stored version is missed.
  - With `allow_live=False` (tests, `--no-live`), a stale cached file is still served rather than raising `CacheMiss`, unless it fails `_check_body`.
  - Code: `backend/ingest/edgar/client.py::EdgarClient.get_text`, `backend/ingest/edgar/client.py::_check_body`
  - Invariants: #9 Recall is sacred
- `SEC_FETCH` GET companyfacts/CIK{10}.json (RateLimiter + SecBudget (recurring/interactive) + polite_get), external.
  Fetches `data.sec.gov/api/xbrl/companyfacts/CIK<10>.json` with declared `ALPHADECK_USER_AGENT`, incrementing `live_fetches` (`note('sec_live')`) before the network call.
  - Pre-attempt throttle (`_acquire`): enforces process-local `edgar_rate_per_sec` then reserves a slot in the Postgres global `SecBudget` (`LANE_RECURRING` or `LANE_INTERACTIVE`, `sec_global_rate_per_sec`).
  - Uses `polite_get` with jittered 429/5xx backoff; any 429 or 503 penalizes both the local limiter and the global budget across every process (`_throttled`).
  - Code: `backend/ingest/edgar/client.py::EdgarClient._fetch`, `backend/ingest/edgar/extract.py::companyfacts_url`, `backend/ingest/sec_budget.py`
- `D_HTTP` HTTP 2xx Valid Body or 404? (_is_http_404 · _check_body (InvalidBody guard)), decision.
  Checks the SEC response before counting completion or touching the disk cache: HTTP 404 records a `.404` marker, `InvalidBody` (2xx JSON with `errorType`) raises without caching, and valid 2xx proceeds to atomic write.
  - Only valid 2xx bodies increment `live_completed` and `thread_completed` (what the nightly freeze detector reads).
  - Transient 5xx/network errors or `InvalidBody` leave any existing `.404` marker untouched and raise fail-visibly for the company.
  - Code: `backend/ingest/edgar/client.py::EdgarClient.get_text`, `backend/ingest/edgar/client.py::InvalidBody`
  - Invariants: #9 Recall is sacred
- `ERR_HTTP` Raise InvalidBody or HTTP Error (Uncached · live_completed unchanged), skip.
  A 2xx JSON payload carrying `errorType` raises `InvalidBody`, and non-404 HTTP or network failures raise directly without writing to disk, without modifying any `.404` marker, and without incrementing `live_completed`.
  - Fail-visible per company: live nightly passes record failures on the run artifact (`pipeline/fundamentals_failures.py`), raise the per-company `fundamentals_refresh_failed` data flag (`pipeline/data_flags.py`), page once on the 2nd consecutive evaluated failing as-of, and surface on Admin Overview's Nightly issues block (`pipeline/nightly_issues.py`) while continuing remaining securities.
  - Code: `backend/ingest/edgar/client.py::InvalidBody`, `backend/ingest/edgar/client.py::EdgarClient.get_text`, `backend/pipeline/fundamentals_failures.py`
  - Invariants: #9 Recall is sacred
- `MARK_404` Write .404 Marker & Raise (&lt;key>.404 refreshed · retried on gate), skip.
  Writes `<key>.404` beside the missing JSON path (refreshing its mtime) and re-raises the 404 error. Future recurring passes answer via `CachedNotFound` until a qualifying filing or 6.5d backstop.
  - Common for OTC and non-XBRL foreign filers that `data.sec.gov` does not serve. On live nightly passes, HTTP 404 is recorded as `fundamentals_absent` (never a refresh failure; clears an earlier `fundamentals_refresh_failed` flag); if the company was previously clean or holds stored fundamentals, raises `fundamentals_newly_missing` (suppressed while a standing permanent Stale companies decision holds; restored on reopen).
  - For a predecessor CIK in `ingest_fundamentals_for_security`, `_companyfacts_or_none` catches HTTP 404 / `CachedNotFound` and returns `None` quietly so a successor CIK whose predecessor 404s is still read and refreshed.
  - Code: `backend/ingest/edgar/client.py::EdgarClient.get_text`, `backend/ingest/fundamentals.py::_companyfacts_or_none`, `backend/pipeline/fundamentals_failures.py`
- `WRITE_CACHE` Write JSON & Unlink .404 (write_atomic() · live_completed++), store.
  Atomically writes the validated JSON to `companyfacts/CIK<10>.json` (refreshing mtime), increments `live_completed`, and removes any stale `<key>.404` marker.
  - Atomic rename ensures concurrent readers and dashboards never see a half-written companyfacts file.
  - Unlinking `.404` immediately clears prior absence if an issuer starts filing XBRL.
  - Code: `backend/ingest/edgar/client.py::EdgarClient.get_text`, `backend/ingest/__init__.py::write_atomic`

### 3. Lineage Merge, Parsing & Storage

Stage `S3`: lineage_facts.py · ingest/fundamentals.py -> fact_fundamentals · ingest/shares.py

- `LIN_MERGE` Merge Predecessor CIKs & Share Basis (merge_companyfacts() · share_basis() (1:1 check)), process.
  Joins confirmed predecessor CIKs (`cik_lineage.predecessor_ciks`, current CIK first) into one companyfacts document while preserving each row's original `filed` and `accn` (invariant #1).
  - Deduplicates identical rows by `(accn, start, end, val, fy, fp, form)` current-first so co-filed reports count once.
  - Share-basis gate (`share_basis`): checks the 3 `BASIS_CONCEPTS` across independent filings (excluding co-filed accessions). Only `proven` (at least one agreeing `(concept, end)` pair, zero differing pairs) joins predecessor share-denominated units (`'shares'` in unit).
  - `differs` or `unproven` holds predecessor share rows out while still joining USD revenue rows; `pipeline/data_flags.py` runs this same pure judge on disk cache to surface the `predecessor_share_basis` flag.
  - Code: `backend/ingest/edgar/lineage_facts.py::merge_companyfacts`, `backend/ingest/edgar/lineage_facts.py::share_basis`, `backend/securities/cik_lineage.py`, `backend/pipeline/data_flags.py::share_basis_flag`
  - Invariants: #1 No lookahead, #6 Explainability, #9 Recall is sacred
- `SH_PUB` Resolve Cover Share Acceptance (ingest/shares.py::count_publication · shares_publication), process.
  Reads `dei:EntityCommonStockSharesOutstanding` (`cover_rows`) from cached companyfacts alongside `cited_publication` and `cited_text_publication` to date when a platform share count became public.
  - `count_publication`: finds the earliest cover row matching exact `(shares, as_of)`, refusing `cover_after_filing(as_of, filed)` typos; resolves trusted acceptance via `resolve_listed_filing`, else `filing_date_bound(filed)` (end of filing day ET).
  - `shares_publication`: takes the earliest public instant across the 3 disk-only bases (`companyfacts`, `cited-cover`, `cited-text`); returns `(None, None)` when unmatched so `recorded_at` stands (late, never early).
  - Stamps `filing_accession` and `filing_accepted` on `fact_shares_outstanding` in `platform_values/machine.py`, `steward.py`, and `pipeline/repair_filing_dates.py`.
  - Code: `backend/ingest/shares.py::count_publication`, `backend/ingest/shares.py::shares_publication`, `backend/ingest/shares.py::cover_rows`
  - Invariants: #1 No lookahead, #6 Explainability
- `PARSE_REV` Select Current Label & Screen Quarters (select_revenue() · native + derived Q4 · 3 screens), process.
  Picks ONE current revenue concept across `REVENUE_CONCEPTS` (never splices labels across an ASC 606 switch), extracts native quarters plus derived Q4, and screens out 3 impossible XBRL quarter shapes.
  - Label pick (`select_revenue`): newest `period_end` -> drop dominated subsets (`_dominated`, 0.5% tolerance) -> most quarters -> `REVENUE_CONCEPTS` order. Stamps `source = companyfacts:<concept>`.
  - Series: native standalone quarters (80-100d span) plus derived Q4 = FY (350-380d) - same-year 9mo YTD (250-295d) where no native Q4 ends at FY end, positive only, dated at the 10-K's `filed`.
  - Point-in-time data-quality screen (`_label_series`, using only rows filed <= judged row): rejects `fy_total_in_quarter`, `year_in_q4_context`, and `q4_restated_fy_basis` into `ScreenedRow` (never stored; printed and recorded on run artifacts).
  - Code: `backend/ingest/fundamentals.py::select_revenue`, `backend/ingest/fundamentals.py::_label_series`, `backend/ingest/edgar/extract.py::REVENUE_CONCEPTS`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #9 Recall is sacred
- `PARSE_SH` Extract 3 XBRL Share Instant Series (extract_share_points() · native instants), process.
  Extracts all 3 `SHARE_CONCEPTS` (`shares_out_xbrl`, `shares_out_cover_xbrl`, `shares_issued_xbrl`) as native instant points riding the same single companyfacts pull.
  - Each point requires `(end, val, filed, accn)`, deduped per `(metric_key, period_end, filed)` so restatements on later filings stay distinct versions.
  - Degenerate values (such as a 0-share XBRL row) are stored verbatim on the evidence tape (invariant #9); read-side detectors screen them out.
  - No span classification or derived Q4; every point uses `basis='native'` and `unit='shares'`.
  - Code: `backend/ingest/fundamentals.py::extract_share_points`, `backend/ingest/fundamentals.py::SHARE_CONCEPTS`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `DATE_CLK` Date Revenue & Plan Versions (dated_points() · plan_versions() (0060 supersedes)), process.
  Applies rule `2026-11-filings-dated-by-acceptance` to new revenue filings from cached submissions/headers, preserves stored dating on existing filings, and computes minimal append-only versions.
  - `dated_points`: dates new revenue rows via `resolve_listed_filing` over `lineage_listings` (0 network requests) -> `accepted`, `valid_from = public_date(accepted, filed)`. Share rows keep `valid_from = filed`. Existing filings retain stored dating (`carry_stored_acceptance`).
  - `plan_versions`: collapses duplicate `(metric_key, period_end, valid_from)` to the latest filing, skips unchanged held versions (idempotent), and for revenue label switches appends a `supersedes` re-parse version naming the prior row id (unless the held value also appears on a later filing of the current label). A share filing already held with a different value is skipped, never superseded.
  - Code: `backend/ingest/fundamentals.py::dated_points`, `backend/ingest/fundamentals.py::plan_versions`, `backend/ingest/edgar/acceptance.py::resolve_listed_filing`
  - Invariants: #1 No lookahead, #6 Explainability
- `DB_FUND` Append to fact_fundamentals (DATA_TENANT_ID · db_now() · no_update · set_aside), store.
  Appends planned versions into `fact_fundamentals` using one honest database clock stamp (`db_now(conn)`) per batch (never backdated) and commits per company under the advisory lock.
  - Schema & triggers: `no_update` trigger (append-only), `UNIQUE NULLS NOT DISTINCT (tenant_id, security_id, metric_key, period_end, valid_from, supersedes)`, and `reparse_guard` ensuring a `supersedes` link targets the same filing with a different value.
  - Columns: `metric_key`, `period_end`, `fiscal_period`, `fiscal_year`, `value`, `unit`, `basis`, `accession`, `source`, `valid_from`, `accepted`, `recorded_at`, `supersedes`.
  - Side table `fundamentals_set_aside` (`action` in `set_aside`/`revoke`, `no_update`) lets reads skip bad legacy rows or old-date twins reversibly without deleting rows.
  - Code: `backend/ingest/fundamentals.py::append_planned`, `backend/db/migrations/0036_fact_fundamentals.sql`, `backend/db/migrations/0057_fundamentals_filing_version_key.sql`, `backend/db/migrations/0060_fundamentals_reparse_chain.sql`, `backend/db/migrations/0062_fundamentals_set_aside.sql`
  - Invariants: #1 No lookahead, #6 Explainability, #12 DATA tenant

### 4. Detectors & Platform Values

Stage `S4`: db/bitemporal.py (first_knowable) · revenue_acceleration.py · share_creep.py · platform_values

- `PIT_FK` PIT Read & first_knowable_versions() (bitemporal.py · unbounded horizon · excludes set-asides), process.
  Reads all visible versions of `fact_fundamentals` (excluding active `fundamentals_set_aside`), picks the latest filing per `(security_id, metric_key, period_end)`, and annotates `knowable_from` and `knowable_accession`.
  - Live reads use the record clock (`valid_from <= asof AND recorded_at <= known_at`); history views and public mirrors use `db/public_clock.py` (`accepted`, else 06:00 ET of `valid_from`). Both Postgres and DuckDB run the exact same Python `first_knowable_versions`.
  - Orders ascending `(valid_from, recorded_at, id)`, collapses each filing date to its latest re-parse, then walks backward through the trailing run of exact value-identical versions so re-reported prior-year comparatives never reset a quarter's filing date.
  - Both detectors declare horizon `fact_fundamentals: None` (unbounded) and read `knowable_from` / `knowable_accession` strictly (never falling back to `valid_from`).
  - Code: `backend/db/bitemporal.py::first_knowable_versions`, `backend/db/public_clock.py`, `backend/db/set_aside.py::exclusion_sql`
  - Invariants: #1 No lookahead, #13 Pure & deterministic
- `PV_EXT` Periodic & Annual Cross-Checks (extract.py · annual_shares.py · annual_runway.py), process.
  Deterministic extractors combine `companyfacts` with 10-Q/10-K or 20-F/40-F/6-K documents to produce `AUTO`, `FLAG`, or `HUMAN` candidates for shares outstanding, cash/burn, and purity.
  - Periodic shares (`extract.py`): reads `dei:EntityCommonStockSharesOutstanding` (refusing `cover_after_filing`), checks against the filing's inline XBRL (`companyfacts-behind`, multi-class sums, EPS base agreement).
  - Periodic cash & burn (`extract.py`): reads `_newest` across `_CASH` (`_pick_instant`) and `_OCF_TAGS`; reads `_STI` and `_LT_MARKETABLE` strictly AT the cash date (`_compose`, taking the largest same-dated value, never summing, and flagging off-date tags as `investments-off-date`), reconciled to `_COMBINED`; falls back to inline XBRL when `companyfacts-behind`.
  - Annual foreign filers (`annual_shares.py`, `annual_runway.py`): FLAG-only cover shares (never companyfacts-only; requires located cover passage) and runway cross-checks where companyfacts may supply unread cash or cite a newer 6-K interim. Interactive Workbench `GET .../extract` returns this `ExtractionResult` in memory (read-only); recurring `extract_one` and steward ratify write `PV_STORE`.
  - Code: `backend/ingest/edgar/extract.py::extract_facts`, `backend/ingest/edgar/annual_shares.py`, `backend/ingest/edgar/annual_runway.py`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `DET_REV` Revenue Acceleration Inflection? (revenue_acceleration.py::score()), decision.
  Checks `metric_key = 'revenue'` for a fresh, live YoY growth re-acceleration flip (`a_prev <= 0 < a_q`) clearing both acceleration and YoY level floors.
  - Freshness cap: `knowable_from - period_end <= revenue_accel_max_quarter_age_days` (a restated year-old comparative stays as a YoY base but cannot be the cited firing quarter).
  - Series math: matches consecutive prior quarters (60-130d gap) and year-prior quarters (365 +/- 45d, positive base); requires `a_prev <= 0 < a_q`, `a_q >= revenue_accel_min_accel`, `g_q >= revenue_accel_min_yoy`, and `entry_signal_is_live(filed, revenue_accel_alpha_liveness_days, asof)`.
  - Picks `max(hits, key=(filed, period_end))` so same-day multi-quarter filings cite the newest quarter.
  - Code: `backend/signals/revenue_acceleration.py::detect`, `backend/signals/revenue_acceleration.py::score`, `backend/domain/config.py::CallConfig`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #9 Recall is sacred
- `DET_CREEP` Share-Count Creep Drip? (share_creep.py::detect() / score()), decision.
  Checks master switch `share_creep_enabled` first (0 PIT reads if off), walks the 3-concept availability ladder, and fires only on a sustained positive trailing quarterly drip below the split/recap ceiling.
  - Fixed availability ladder: `shares_out_xbrl` -> `shares_out_cover_xbrl` -> `shares_issued_xbrl`. Drops `<= 0` rows on read; takes the FIRST concept with `share_creep_window_quarters` consecutive QoQ pairs (60-130d) and a live anchor (`share_creep_liveness_days`), never concept-shopping past a computable window's honest no-creep.
  - Verdict on chosen series: rejects any pair `>= share_creep_pair_ceiling_pct` (splits, recaps, XBRL scale glitches), rejects any pair `<= 0` (flat/shrinking breaks the drip), and requires cumulative rise `>= share_creep_cum_min_pct`.
  - Code: `backend/signals/share_creep.py::detect`, `backend/signals/share_creep.py::score`, `backend/domain/config.py::CallConfig`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #9 Recall is sacred
- `PV_STORE` Machine Writer & Steward Queue (fact_shares_outstanding · fact_cash_burn · candidates), store.
  Writes auto-eligible values into `fact_shares_outstanding` and `fact_cash_burn` (`DATA_TENANT_ID`) and queues flagged candidates for steward ratification (`platform_values/machine.py`, `steward.py`).
  - Every share-count write (machine auto or steward confirm) resolves `filing_accession` / `filing_accepted` via disk-only `shares_publication` (`SH_PUB`) unless only ADS/basis metadata changed on an already-stored count.
  - Background scheduling (`platform_values/extraction.py`) holds `new_filing` due checks for `Settings.platform_extraction_hold_h` (`ALPHADECK_PLATFORM_EXTRACTION_HOLD_H`) hours after filing acceptance so SEC companyfacts can catch up before extraction runs.
  - Code: `backend/platform_values/machine.py`, `backend/platform_values/steward.py`, `backend/platform_values/extraction.py`, `backend/ingest/shares.py::ingest_shares_outstanding`
  - Invariants: #1 No lookahead, #10 Model recommends; person decides, #12 DATA tenant
- `NOOP_DET` No Signal Emitted (None) (Gap, stale print, split spike, or disabled), skip.
  Detectors decline cleanly without fabricating missing quarters, extrapolating across holes, firing on restated year-old comparatives, or mislabeling stock splits as ATM creep.
  - Stored rows remain intact in `fact_fundamentals` for charts, dashboards, and future comparison bases.
  - Code: `backend/signals/revenue_acceleration.py::score`, `backend/signals/share_creep.py::score`
  - Invariants: #7 Inverse loudness, #9 Recall is sacred

### 5. Calls, UI & Repairs

Stage `S5`: calls/assembler.py · dashboards · replay/export.py · pipeline repair CLIs

- `SIG_REV` Emit Revenue Accel Signal (ENTRY_TRIGGER · Kind.CATALYST · EARNINGS · CORE), event.
  Emits a deterministic `SignalEvent` anchored on `q.filed` (`knowable_from`), reusing `Kind.CATALYST` (`CatalystType.EARNINGS`) with provenance source `'xbrl'`.
  - `detector='revenue_acceleration'` | `grade=cfg.revenue_accel_grade` | `score` = core or flip calibration | `alpha_liveness_days=cfg.revenue_accel_alpha_liveness_days`.
  - Provenance carries `accession`, `metric='revenue'`, `period_end`, `yoy_growth`, `prior_yoy_growth`, `acceleration`, and `prior_acceleration`.
  - Code: `backend/signals/revenue_acceleration.py::score`, `backend/domain/enums.py::Kind.CATALYST`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `SIG_CREEP` Emit Share-Creep Risk Signal (RISK_SIGNAL · Kind.DILUTION_RISK · ungraded sub-veto), event.
  Emits a deterministic `SignalEvent` anchored on the newest chain point's `knowable_from`, reusing `Kind.DILUTION_RISK` (realized dilution beside `dilution_clock`'s potential convert overhang).
  - `detector='share_creep'` | `grade=None` | `alpha_liveness_days=None` (detector-enforced freshness) | `score=cfg.share_creep_score` (strictly below `risk_block_severity` at default config, pinned by ceiling test, so it does not withhold an arm).
  - Provenance lists every point in the trailing chain (`metric`, `period_end`, `shares`, `filed`, `accession`) plus `cum_pct`, `max_pair_pct`, and `window_quarters` on the anchor.
  - Code: `backend/signals/share_creep.py::score`, `backend/domain/enums.py::Kind.DILUTION_RISK`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `ASM` Call Assembler & Confidence (Key-1 conviction (WARM/ARM) · collapsed DILUTION_RISK haircut), process.
  Pure deterministic composition (`calls/assembler.py` + `calls/confidence.py`): routes `revenue_acceleration` into Key 1 (`revenue_accel_key`) and applies a collapsed per-kind dilution haircut for `share_creep`.
  - `revenue_acceleration` turns Key 1 by default (WARMS alone, ARMS with co-located Key 2 breakout); optional backtest dials `revenue_accel_key` and `computed_conviction_requires_core_confirmation` gate it by `SignalEvent.detector`.
  - `share_creep` feeds the counter-case and confidence haircut; `calls/confidence.py` collapses `share_creep` and `dilution_clock` to ONE haircut per `Kind.DILUTION_RISK` (max score).
  - Code: `backend/calls/assembler.py::_is_conviction`, `backend/calls/confidence.py`
  - Invariants: #4 Opinionated on timing, #5 Advisory only, #7 Inverse loudness, #13 Pure & deterministic
- `UI_OUT` CallCards · Dashboards · Data Flags · Replay Mirror Export (Board · Multiples · Market Map · Track Record · fundamentals_not_current · predecessor_share_basis · Parquet mirror), ui.
  Powers live and historical CallCards, direct `fact_fundamentals` dashboards, disk-only upstream-lag and lineage data flags, Workbench meters, and Parquet replay mirrors.
  - CallCards & attribution: Board, Cockpit, Editions, Scoreboard, Trigger Log (`dashboards/trigger_log.py::is_revenue_acceleration`), and Replay Key-1 (`replay/key1.py` maps XBRL catalyst provenance to `'revenue_accel'`).
  - Direct `fact_fundamentals` readers: Filings Stream & Read-Throughs (`dashboards/filings.py`, `metric_key='revenue'` grouped by accession), Fundamentals Multiples (`dashboards/fundamentals_multiples.py`), and Market Map & Track Record cover-share fallback (`dashboards/market_cap.py` reading `shares_out_cover_xbrl` for 10-Q filers). Production `app/call_cache.py` reads `fundamentals_set_aside`, `security_change`, and `data_repair` (never scanning `fact_fundamentals` outside pytest).
  - Live data flags & Admin Nightly issues (`pipeline/data_flags.py`, `pipeline/nightly_issues.py`, `GET /admin/status` `nightly_issues`, steward MCP `agent_tools/views/admin/status.py`): disk-only `fundamentals_not_current` (`pipeline/fundamentals_lag.py` detecting SEC XBRL lag past `ACCEPTANCE_GRACE_S`) and `predecessor_share_basis` (`pipeline/predecessor_basis.py`), plus run-artifact-backed `fundamentals_refresh_failed` and `fundamentals_newly_missing` (suppressed under standing permanent Stale decisions, restored on reopen).
  - Replay Mirror Export (`replay/export.py::FACT_TABLES`): exports `fact_fundamentals` and active `fundamentals_set_aside` exclusions to Parquet (`clock='public'` uses `accepted`, else 06:00 ET of `valid_from`) for DuckDB parity (`replay/pit.py`).
  - Code: `backend/dashboards/filings.py`, `backend/dashboards/fundamentals_multiples.py`, `backend/dashboards/market_cap.py`, `backend/dashboards/trigger_log.py`, `backend/pipeline/data_flags.py`, `backend/pipeline/nightly_issues.py`, `backend/agent_tools/views/admin/status.py`, `backend/replay/export.py`, `backend/replay/key1.py`
  - Invariants: #1 No lookahead, #6 Explainability, #9 Recall is sacred
- `REPAIR` Date, Re-Ingest & Set-Aside CLIs (repair_filing_dates · reingest_fundamentals · set_aside_fundamentals), trigger.
  Operator maintenance CLIs. Each is read-only dry-run by default; `--apply` takes the global repair lock (`repair_lock_or_exit` or `acquire_repair_lock`, exit 75 if busy), verifies exact table counts in one transaction, and writes BOTH a `data/repairs/` provenance JSON and a `data_repair` journal row.
  - `pipeline.repair_filing_dates`: cache-only; appends earlier-day revenue twins and sets aside old-date versions (`filings-dated-by-acceptance`), appends `filing_accession`/`filing_accepted` share restatements via `count_publication` (skipping steward-decided and non-DATA rows via `platform_repair_guard`), and stamps `mark_changed`.
  - `pipeline.reingest_fundamentals`: fetches uncached companyfacts live by default on `--apply` (`--no-live` forces cache-only), re-parses active basket companies under current `select_revenue`, and appends missing quarters or `supersedes` re-parse links.
  - `pipeline.set_aside_fundamentals`: cache-only; appends reversible `fundamentals_set_aside` rows (`--revoke` / `--revoke-all` supported) for legacy rows caught by the 3 revenue quality screens.
  - Code: `backend/pipeline/repair_filing_dates.py`, `backend/pipeline/reingest_fundamentals.py`, `backend/pipeline/set_aside_fundamentals.py`, `backend/pipeline/run_lock.py::repair_lock_or_exit`
  - Invariants: #1 No lookahead, #9 Recall is sacred

## Data extracted

| Source | Raw field | Stored column or target | Rules and notes | Node |
|---|---|---|---|---|
| submissions/CIK<10>.json (disk) | filings.recent.{form, accessionNumber, acceptanceDateTime, filingDate} | (filing gate + revenue accepted) | Disk-only read in `companyfacts_due` (51 `XBRL_FORMS` + `/A` variants, 24h `ACCEPTANCE_GRACE_S`) and `dated_points` (`resolve_listed_filing`). | `GATE` |
| companyfacts/CIK<10>.json | facts.us-gaap.&lt;REVENUE_CONCEPTS>.units.USD[] | fact_fundamentals (metric_key='revenue', unit='USD') | Current label chosen across 5 `REVENUE_CONCEPTS`; native 80-100d quarters + derived Q4 (`FY 350-380d - 9mo YTD 250-295d`); 3 bad shapes screened out. | `PARSE_REV` |
| companyfacts/CIK<10>.json | us-gaap:CommonStockSharesOutstanding (units.shares) | fact_fundamentals (metric_key='shares_out_xbrl') | Balance-sheet instant; rank #1 in `share_creep` availability ladder. Stored verbatim with `valid_from = filed`. | `PARSE_SH` |
| companyfacts/CIK<10>.json | dei:EntityCommonStockSharesOutstanding (units.shares) | fact_fundamentals (metric_key='shares_out_cover_xbrl') + fact_shares_outstanding | Cover-page instant; rank #2 in `share_creep`, cover fallback in Market Map/Track Record, periodic shares extractor input, and `count_publication` dating basis. | `SH_PUB` |
| companyfacts/CIK<10>.json | us-gaap:CommonStockSharesIssued (units.shares) | fact_fundamentals (metric_key='shares_issued_xbrl') | Issued-shares instant; rank #3 in `share_creep` availability ladder. | `PARSE_SH` |
| companyfacts/CIK<10>.json | end, filed, accn, fp, fy | period_end, valid_from, accession, fiscal_period, fiscal_year | Each row keeps its own `filed`/`accn` across lineage merges (invariant #1). Revenue `valid_from = public_date(accepted, filed)`; shares `valid_from = filed`. | `DATE_CLK` |
| companyfacts/CIK<10>.json | us-gaap._CASH, _STI, marketable LTI, _COMBINED, _OCF_TAGS | fact_cash_burn (via platform_values) | `extract.py` reads `_newest` on `_CASH` (`_pick_instant`) and `_OCF_TAGS`, and reads `_STI` / `_LT_MARKETABLE` strictly at the cash date (`_compose`, max same-dated value, off-date flagged); cross-checked against iXBRL and `annual_runway.py`. | `PV_EXT` |
| DB clock + lineage / set-aside | db_now(conn), supersedes, fundamentals_set_aside | recorded_at, supersedes (+ side table) | Honest transaction stamp (`db_now`); `supersedes` chains same-filing revenue label re-parses; side table reversibly hides bad legacy rows or old-date twins. | `DB_FUND` |
| Derived on read (bitemporal) | trailing value-identical version run | knowable_from, knowable_accession (in-memory) | Annotated by `first_knowable_versions` on both Postgres and DuckDB so prior-year comparative re-reports never re-anchor freshness. | `PIT_FK` |
| Deliberately ignored / held out | frame presentation labels · unproven predecessor shares · cover_after_filing | (not trusted / held out) | Ignored. `_row_key` ignores `frame`; `share_basis != 'proven'` holds predecessor share rows out (`predecessor_share_basis` flag); cover dates after `filed` are refused. | `LIN_MERGE` |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob | Node |
|---|---|---|---|---|---|
| Prefetch | Nightly concurrent prefetch pool | `nightly_fundamentals_prefetch` on AND `fetch_workers > 1` | Pools due current CIKs via `would_fetch`, discards bodies; serial loop parses/stores under lock | Settings.nightly_fundamentals_prefetch, ingest_fetch_concurrency | `D_PREF` |
| Fetch | Recurring filing-gated class | `cache_ttl_s <= RECURRING_CACHE_TTL_S` AND key starts with `companyfacts/` | Uses `companyfacts_due` + `.404` negative cache (`LANE_RECURRING`); interactive clients use 12h TTL (`LANE_INTERACTIVE`) | RECURRING_CACHE_TTL_S (client dial) | `D_MODE` |
| Fetch | Disk-only filing gate | Age >= 6.5d OR missing/unreadable submissions index OR any `XBRL_FORMS` row accepted > `fetched_at - 24h` (or undatable) | DUE -> live SEC fetch; else serves cached JSON or raises `CachedNotFound` from `.404` | BACKSTOP_S, ACCEPTANCE_GRACE_S, XBRL_FORMS | `GATE` |
| Fetch | HTTP 404 & InvalidBody guard | SEC returns 404 OR 2xx JSON containing `errorType` | 404 writes `<key>.404`, records as `absent` (never a failure; clears `fundamentals_refresh_failed`), and raises; `InvalidBody` raises without caching or counting `live_completed` | — | `D_HTTP` |
| Nightly | Refresh failure tracking & newly missing 404s | Live step 1b failure, OR previously clean/stored company returns 404 | Records artifact lists (omitting lock-busy); `fundamentals_refresh_failed` goes up on the first failing night (`last_failures`); the Slack page waits for the 2nd consecutive failing as-of and goes out once (`assess`); a 404 raises `fundamentals_newly_missing` (suppressed under permanent Stale decision); surfaces on Admin Nightly issues & steward MCP status | Fixed (fundamentals_failures.py, nightly_issues.py) | `T_NIGHT` |
| Nightly | When a new filing can first change a call | Live pass; the thesis's ingest re-pulled its members' submissions indexes | Step 1b refreshes companyfacts per thesis right after that re-pull and before the thesis's call is assembled, so a new 10-Q can change that night's call if SEC has already added it to companyfacts; otherwise a later pass picks it up | — | `T_NIGHT` |
| Merge | Predecessor 1:1 share basis & 404 isolation | Independent current-CIK filing agrees on `(concept, end)` across 3 `BASIS_CONCEPTS` with zero disagreements; or predecessor 404s | Current CIK share rows always join; `proven` joins the predecessor's share rows; `differs`/`unproven` holds them out (USD still joins) and returns them in `held_out`, raising nothing; `predecessor_share_basis` is derived on read (`pipeline.predecessor_basis.read_bases`); successor CIK whose predecessor 404s still refreshes | Fixed (invariant #9) | `LIN_MERGE` |
| Parse | Revenue label & 3 quality screens | Multiple `REVENUE_CONCEPTS` present OR quarter matches FY total / annual Q4-as-year / restated FY-9mo mismatch | Picks ONE current non-dominated label; screens bad rows into `ScreenedRow` (never stored) | REVENUE_CONCEPTS, _SAME_TOTAL_TOL | `PARSE_REV` |
| Store | Idempotency & label-switch re-parse | Same `(metric, period_end, valid_from)` held with same value vs different revenue value | Identical skips (0 rows); different revenue appends `supersedes` link unless held value appears later under current label | — | `DATE_CLK` |
| Detect | Revenue acceleration inflection | Fresh quarter (`<= max_quarter_age_days`), consecutive QoQ + YoY, `a_prev <= 0 < a_q`, clears min accel & YoY floors, live window | Emits `ENTRY_TRIGGER` (`Kind.CATALYST`, `EARNINGS`); else declines (`None`) | CallConfig.revenue_accel_* | `DET_REV` |
| Detect | Share-count creep master switch & drip | `share_creep_enabled`, first fresh ladder concept, all pairs `> 0` and `< pair_ceiling_pct`, cumulative `>= cum_min_pct` | Emits `RISK_SIGNAL` (`Kind.DILUTION_RISK`, ungraded sub-veto); else declines (`None`) | CallConfig.share_creep_* | `DET_CREEP` |
| Values | Cover share publication & hold window | Exact `(shares, as_of)` cover match (not `cover_after_filing`); `new_filing` held for `platform_extraction_hold_h` hours | Stamps `filing_accession`/`filing_accepted` on `fact_shares_outstanding`; waits before background extraction | Settings.platform_extraction_hold_h | `PV_STORE` |
| Call | Computed Key-1 & collapsed risk haircut | `revenue_acceleration` live; `share_creep` co-live with `dilution_clock` | Key-1 conviction WARMS alone and ARMS with a Key-2 breakout (`revenue_accel_key` and the core-confirmation dial can change that; both off by default); confidence takes ONE haircut per `Kind.DILUTION_RISK` (the max score) | CallConfig.revenue_accel_key, computed_conviction_requires_core_confirmation | `ASM` |

## Trace scenarios

1. Nightly 10-Q -> Rev Accel Fires (good): A company files a 10-Q tonight (`XBRL_FORMS`). Step 1b's pool runs the gate and pulls the due companyfacts first; the serial writer then reads that copy through a cache-only client, dates the revenue row by trusted SEC acceptance, appends to `fact_fundamentals`, and `revenue_acceleration` emits a Key-1 `Kind.CATALYST` signal.
   Path: `T_NIGHT -> D_PREF [Yes (pool)] -> PREF_PLAN [pool read (due)] -> D_MODE [Yes (recurring)] -> GATE [Due / miss] -> SEC_FETCH -> D_HTTP [2xx valid] -> WRITE_CACHE -> PASS_SERIAL [cache-only if pooled, else recurring] -> INTER_TTL [Fresh (<= 12h)] -> CACHE_HIT -> LIN_MERGE [USD revenue] -> PARSE_REV [rev points] -> DATE_CLK -> DB_FUND -> PIT_FK [revenue] -> DET_REV [Yes (live flip)] -> SIG_REV [Key-1 conviction] -> ASM [CallCard] -> UI_OUT`
2. Quiet Night Cache Hit -> Share Creep (warn): No qualifying filing since last pull and within 6.5d backstop: gate skips the network (`CACHE_HIT`, 0 SEC reqs), serial loop re-parses cached share counts, and `share_creep` fires a sub-veto `Kind.DILUTION_RISK` haircut.
   Path: `T_NIGHT -> D_PREF [Yes (pool)] -> PREF_PLAN [outcomes; not due] -> PASS_SERIAL [cache-only if pooled, else recurring] -> D_MODE [Yes (recurring)] -> GATE [Fresh JSON] -> CACHE_HIT -> LIN_MERGE [current shares; predecessor's if 1:1 proven] -> PARSE_SH [share points] -> DATE_CLK -> DB_FUND -> PIT_FK [3 share keys] -> DET_CREEP [Yes (drip)] -> SIG_CREEP [risk haircut] -> ASM [CallCard] -> UI_OUT`
3. Known 404 -> CachedNotFound (drop): An OTC or foreign issuer has a cached `.404` marker and no new XBRL filing within the 6.5d backstop. The recurring client raises `CachedNotFound` with 0 SEC requests, recorded quietly as `known_absent=True`.
   Path: `T_NIGHT -> D_PREF [Yes (pool)] -> PREF_PLAN [outcomes; not due] -> PASS_SERIAL [cache-only if pooled, else recurring] -> D_MODE [Yes (recurring)] -> GATE [Fresh .404] -> NEG_404`
4. Live 404 -> Write .404 Marker (drop): On onboarding or after the 6.5d backstop, an uncached issuer with no SEC XBRL returns HTTP 404. `EdgarClient` writes `<key>.404` and raises so future recurring nights stay silent until a qualifying filing lands.
   Path: `T_ONB [fundamentals (workers=1)] -> PASS_SERIAL [cache-only if pooled, else recurring] -> D_MODE [Yes (recurring)] -> GATE [Due / miss] -> SEC_FETCH -> D_HTTP [HTTP 404] -> MARK_404`
5. Successor CIK -> Share Basis Held Out (warn): A reorganized issuer merges its confirmed predecessor CIK. `share_basis` is `differs` or `unproven`, so predecessor USD revenue still joins into `fact_fundamentals` while predecessor share rows are held out (`held_out`); `UI_OUT` shows the `predecessor_share_basis` flag, derived on read.
   Path: `T_ONB [fundamentals (workers=1)] -> PASS_SERIAL [cache-only if pooled, else recurring] -> D_MODE [Yes (recurring)] -> GATE [Fresh JSON] -> CACHE_HIT -> LIN_MERGE [USD revenue] -> PARSE_REV [rev points] -> DATE_CLK -> DB_FUND [direct tape & mirror] -> UI_OUT`
6. Recurring Extract -> Platform Values (good): Nightly extraction, onboarding `_extraction_step`, or Steward 'Extract now' calls `extract_one` directly on the recurring filing-gated client (fetching lock-free), runs `extract.py` cross-checks, dates cover shares via `SH_PUB`, and writes `PV_STORE` under the company lock (note: Workbench `GET .../extract` is read-only and returns in-memory only).
   Path: `T_ONB [extract_one] -> D_MODE [Yes (recurring)] -> GATE [Due / miss] -> SEC_FETCH -> D_HTTP [2xx valid] -> WRITE_CACHE -> PV_EXT [AUTO / FLAG] -> SH_PUB [cover pub date] -> PV_STORE [mkt cap / runway] -> UI_OUT`
7. Cache-Only Repair & Honest Decline (warn): Operator runs `repair_filing_dates --apply` (appending earlier-day revenue twins + setting aside old-date versions on `DB_FUND` and dating `fact_shares_outstanding` via `SH_PUB`), while `first_knowable_versions` keeps restated year-old comparatives from firing `revenue_acceleration`, which declines at `NOOP_DET` (a split spike is `share_creep`'s ceiling case, not this detector's).
   Path: `REPAIR [repair / set-aside] -> DB_FUND -> SH_PUB [cover pub date] -> PV_STORE -> PIT_FK [revenue] -> DET_REV [No / stale] -> NOOP_DET`

## Who can do what

| Entry point or CLI | Who | Enforced by |
|---|---|---|
| Nightly step 1b (`_refresh_fundamentals`), nightly platform extraction (`run_nightly_extraction`), onboarding `fundamentals` tail leg and `_extraction_step` | Machine (cron sidecar) | `pipeline/daily.py`, `pipeline/nightly_extraction.py`, `pipeline/onboarding.py`, `db/write_lock.py` (`acquire_company_lock`) |
| Workbench extract (`GET /workbench/securities/{security_id}/extract`, read-only) | Plain user (purity only) or steward (full extract) | `app/routers/workbench.py` (`require_user`, `require_own_security`, `allowance.charge("extract")`, `user.is_super_admin`) |
| Steward "Extract now" (`POST /admin/platform-values/{security_id}/extract`) | Steward | `app/routers/admin_platform_values.py` (`require_super_admin`), `app/deps.py` (`get_platform_sec_client`) |
| `python -m pipeline.ingest_fundamentals` | Operator | Manual CLI; per-company `acquire_company_lock`, session `alphadeck-writer:cli-fundamentals` |
| `python -m pipeline.extract_values` | Operator | Dry run by default; `--apply` takes `LOCK_ID_EXTRACTION` (lock 7), refuses nightly window or active pass (exit 75) |
| `python -m pipeline.repair_filing_dates` | Operator | Dry run by default (read-only, cache-only); `--apply` takes `repair_lock_or_exit` (exit 75), checks row counts, stamps `mark_changed`, writes `data/repairs/` JSON and `data_repair` journal |
| `python -m pipeline.reingest_fundamentals` | Operator | Dry run by default; `--apply` fetches uncached companyfacts live by default (`--no-live` for cache-only), takes `acquire_repair_lock` (exit 75 if busy), checks row counts, writes `data/repairs/` JSON and `data_repair` journal |
| `python -m pipeline.set_aside_fundamentals` | Operator | Dry run by default (cache-only); `--apply` takes `repair_lock_or_exit` (exit 75), appends reversible `fundamentals_set_aside` rows (`--revoke` supported), writes `data/repairs/` JSON and `data_repair` journal |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `revenue_accel_min_yoy`, `revenue_accel_min_accel`, `revenue_accel_alpha_liveness_days`, `revenue_accel_max_quarter_age_days`, `revenue_accel_grade`, `revenue_accel_key`, `computed_conviction_requires_core_confirmation` | `backend/domain/config.py` (`CallConfig`) | No (config, not environment) |
| `share_creep_enabled`, `share_creep_window_quarters`, `share_creep_cum_min_pct`, `share_creep_pair_ceiling_pct`, `share_creep_liveness_days`, `share_creep_score` | `backend/domain/config.py` (`CallConfig`) | No (config, not environment) |
| `ALPHADECK_SHARE_CREEP` (replay CLI `--share-creep`) | `backend/replay/run.py` | No |
| `ALPHADECK_NIGHTLY_FUNDAMENTALS_PREFETCH`, `ALPHADECK_INGEST_FETCH_CONCURRENCY`, `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_USER_AGENT`, `ALPHADECK_PREDECESSOR_LINK_RELEVANCE_DAYS`, `ALPHADECK_PLATFORM_EXTRACTION_HOLD_H` | `backend/domain/settings.py` | Yes |
| `ALPHADECK_EDGAR_RATE_PER_SEC`, `ALPHADECK_INGEST_LOCK_WAIT_S` | `backend/domain/settings.py` | No |

## Known limits

- SEC EDGAR can lag weeks behind a filed 10-Q or 10-K before adding its rows to `companyfacts`; the live `fundamentals_not_current` data flag surfaces this upstream lag, and platform extraction holds `new_filing` runs for `Settings.platform_extraction_hold_h` hours, but `revenue_acceleration` and `share_creep` remain blind to that filing until SEC publishes it.
- Foreign private issuers on 20-F or 40-F annual cadence, fresh IPOs, and dual-class filers whose per-class `dei` dimensions SEC omits from `companyfacts` lack a quarterly share series; `share_creep` declines on them rather than fabricating counts.
- `share_creep` evaluates only the first concept on its availability ladder that carries a fresh trailing window; a concept-specific anomaly in `shares_out_xbrl` can mask a clean fallback series.
- `first_knowable_versions` requires exact numeric equality across consecutive versions; a rounding or precision restatement counts as new knowledge at the later filing.
- Predecessor CIKs are not prefetched on the nightly worker pool; they are fetched serially under the company write lock only after the current CIK succeeds.
- Step 1b runs only on a live pass, and skips any name whose ingest was blocked by a busy company lock (`lock_busy`) or deferred past the onboarding cap (`onboarding_deferred`); those names wait for a later pass.
- A share filing already held with a different value is skipped, never superseded; only revenue appends a `supersedes` re-parse (`plan_versions`).
- `shares_publication` dates a platform share count by the earliest of three disk-only bases (the companyfacts cover row through `count_publication`, the cited filing's inline cover, the cited annual filing's printed cover), so the date can come from a filing other than the companyfacts row this chart reads.
- `companyfacts_due` scans `filings.recent` only; a newly introduced XBRL form outside `XBRL_FORMS` waits up to `BACKSTOP_S` (6.5 days) to trigger a re-pull.

## Related

- Interactive flowchart: [companyfacts-xbrl.html](./companyfacts-xbrl.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/FILINGS.md`, `docs/DATA_SOURCES.md`, `docs/DETECTORS.md`, `docs/EXTRACTOR.md`, `docs/EXTRACTOR_ANNUAL.md`, `docs/PLATFORM_EXTRACTION.md`, `docs/CALL_LOGIC.md`, `docs/INVARIANTS.md`
