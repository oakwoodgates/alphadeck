# Companyfacts JSON (XBRL) processing flowchart

End-to-end processing of SEC EDGAR XBRL companyfacts (`data.sec.gov/api/xbrl/companyfacts/CIK<10>.json`)
from recurring prefetch planning and disk-only filing gating through CIK lineage merging, quarterly
revenue and share-count storage in `fact_fundamentals`, cover-share publication dating in
`fact_shares_outstanding`, deterministic signal detection (`revenue_acceleration`, `share_creep`),
platform-value extraction, call composition, dashboards, replay export, and operator repair CLIs.
The machine runs nightly step 1b, nightly platform extraction, and onboarding tail loads; the
steward triggers on-demand platform extraction and ratifies flagged values; users trigger read-only
interactive Workbench purity extraction and read calls, dashboards, and data flags; the operator runs
repair and re-ingest CLIs. The share counts and cash shown on screen (`fact_shares_outstanding`,
`fact_cash_burn`) come from a different path, [periodic-filings.md](./periodic-filings.md), and are not call
inputs; the XBRL numbers that do reach calls are the `fact_fundamentals` rows this chart stores. Read this companion alongside the interactive visual flowchart in
[companyfacts-xbrl.html](./companyfacts-xbrl.html) and the owning docs (`docs/FILINGS.md`,
`docs/DATA_SOURCES.md`, `docs/DETECTORS.md`, `docs/EXTRACTOR.md`, `docs/PLATFORM_EXTRACTION.md`).

## Code

| Piece | Module and symbols |
|---|---|
| Nightly step 1b orchestration, failure tracking, and Admin issues | `backend/pipeline/daily.py` (`_refresh_fundamentals`), `backend/pipeline/fundamentals_failures.py` (`pass_outcomes`, `assess`, `histories`, `last_failures`, `newly_missing`, `no_facts`, `FundamentalsPage`, `EVALUATED_KEY`), `backend/pipeline/nightly_issues.py`, `backend/agent_tools/views/admin/status.py` |
| Concurrent prefetch pool, pass memo, serial writer, CLI | `backend/pipeline/ingest_fundamentals.py` (`ingest_fundamentals_for_securities`, `_prefetch_companyfacts`, `_pull_companyfacts`, `_readers`, `_Settled`, `PassMemo`, `ingest_fundamentals`) |
| Onboarding tail leg, nightly extraction, and Workbench triggers | `backend/pipeline/onboarding.py` (`TAIL_LEGS`, `_run_leg`, `_extraction_step`), `backend/pipeline/nightly_extraction.py` (`run_nightly_extraction`), `backend/pipeline/extract_values.py`, `backend/app/deps.py` (`get_platform_sec_client`), `backend/app/routers/workbench.py` (`extract_scoring_facts`) |
| Filing-gated SEC client, negative cache, global budget | `backend/ingest/edgar/client.py` (`EdgarClient`, `_FILING_GATED_PREFIXES`, `RECURRING_CACHE_TTL_S`, `CachedNotFound`, `InvalidBody`, `would_fetch`), `backend/ingest/sec_budget.py` |
| Disk-only filing gate and XBRL form set | `backend/ingest/edgar/companyfacts_gate.py` (`companyfacts_due`, `XBRL_FORMS`, `BACKSTOP_S`, `ACCEPTANCE_GRACE_S`), `backend/ingest/edgar/acceptance.py` (`request_free_acceptance`, `resolve_listed_filing`, `public_date`) |
| CIK lineage merge and share-basis check | `backend/ingest/edgar/lineage_facts.py` (`merge_companyfacts`, `share_basis`, `lineage_listings`, `BASIS_CONCEPTS`), `backend/securities/cik_lineage.py` (`predecessor_ciks`) |
| Fundamentals parse, quality screens, version planner | `backend/ingest/fundamentals.py` (`select_revenue`, `_label_series`, `extract_share_points`, `dated_points`, `plan_versions`, `append_planned`, `ingest_fundamentals_for_security`) |
| Cover-share publication dating | `backend/ingest/shares.py` (`cover_rows`, `count_publication`, `shares_publication`, `ingest_shares_outstanding`) |
| Table schema, re-parse chain, set-asides, acceptance | `backend/db/migrations/0036_fact_fundamentals.sql`, `0057_fundamentals_filing_version_key.sql`, `0060_fundamentals_reparse_chain.sql`, `0062_fundamentals_set_aside.sql`, `0072_filing_acceptance_dates.sql` |
| Bitemporal read, first knowability, public clock | `backend/db/bitemporal.py` (`first_knowable_versions`, `KNOWABLE_FROM`, `KNOWABLE_SOURCE`), `backend/db/public_clock.py`, `backend/db/set_aside.py` (`exclusion_sql`) |
| Detectors | `backend/signals/revenue_acceleration.py` (`detect`, `score`, `horizons`), `backend/signals/share_creep.py` (`detect`, `score`, `horizons`, `_CONCEPT_LADDER`) |
| Platform value extractors and writers | `backend/ingest/edgar/extract.py` (`REVENUE_CONCEPTS`, `extract_facts`, `cover_after_filing`, `companyfacts_url`), `backend/ingest/edgar/annual_shares.py`, `backend/ingest/edgar/annual_runway.py`, `backend/platform_values/extraction.py`, `machine.py`, `steward.py` |
| Call assembly, confidence, filings, dashboards, flags, replay | `backend/calls/assembler.py`, `backend/calls/confidence.py`, `backend/dashboards/filings.py`, `backend/dashboards/fundamentals_multiples.py`, `backend/dashboards/market_cap.py`, `backend/dashboards/trigger_log.py`, `backend/domain/data_flags.py`, `backend/pipeline/data_flags.py`, `backend/pipeline/fundamentals_lag.py`, `backend/repositories/fundamentals_repo.py`, `backend/replay/export.py`, `backend/replay/key1.py` |
| Operator repair CLIs | `backend/pipeline/repair_filing_dates.py`, `backend/pipeline/reingest_fundamentals.py`, `backend/pipeline/set_aside_fundamentals.py` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Triggers and Prefetch Planning"]
        T_NIGHT(["Nightly step 1b: daily.py::_refresh_fundamentals"])
        T_ONB(["Onboarding tail | CLI | nightly_extraction | extract_values | Steward Extract now"])
        T_WB(["Interactive Workbench GET .../extract (12h TTL, read-only)"])
        D_PREF{"Nightly prefetch enabled and workers > 1?"}
        PREF_PLAN["Plan & pool-fetch due CIKs (_prefetch_companyfacts -> would_fetch)"]
        PASS_SERIAL["Serial writer: PassMemo + acquire_company_lock + _readers()"]

        T_NIGHT --> D_PREF
        D_PREF -- "Yes (pool)" --> PREF_PLAN
        PREF_PLAN -- "pool read of due CIKs" --> D_MODE
        PREF_PLAN -- "outcomes; not-due CIKs" --> PASS_SERIAL
        D_PREF -- "No (serial)" --> PASS_SERIAL
        T_ONB -- "fundamentals (workers=1)" --> PASS_SERIAL
        T_ONB -. "extract_one" .-> D_MODE
        PASS_SERIAL -- "cache-only if pooled, else recurring" --> D_MODE
        T_WB -- "interactive" --> D_MODE
    end

    subgraph S2["2. Filing Gate and SEC Fetch"]
        D_MODE{"Recurring filing-gated client (ttl <= RECURRING_CACHE_TTL_S)?"}
        INTER_TTL{"Interactive 12h mutable fresh? (ignores .404)"}
        GATE{"companyfacts_due(): 6.5d backstop | missing index | XBRL_FORMS + 24h grace"}
        NEG_404["Raise CachedNotFound (.404, 0 SEC reqs, known_absent=True)"]
        CACHE_HIT[("Serve cached JSON (_check_body, 0 SEC reqs)")]
        SEC_FETCH[("GET companyfacts/CIK{10}.json (RateLimiter + SecBudget + polite_get)")]
        D_HTTP{"HTTP 2xx valid body, 404, or error?"}
        ERR_HTTP["Raise InvalidBody or HTTP error (uncached, live_completed unchanged)"]
        MARK_404["Write .404 marker & raise"]
        WRITE_CACHE[("Atomic write JSON, live_completed++, unlink .404")]

        D_MODE -- "No (12h TTL)" --> INTER_TTL
        D_MODE -- "Yes (recurring)" --> GATE
        INTER_TTL -- "Fresh (<= 12h)" --> CACHE_HIT
        INTER_TTL -- "Miss / stale" --> SEC_FETCH
        GATE -- "Fresh .404" --> NEG_404
        GATE -- "Fresh JSON" --> CACHE_HIT
        GATE -- "Due / miss" --> SEC_FETCH
        SEC_FETCH --> D_HTTP
        D_HTTP -- "HTTP 404" --> MARK_404
        D_HTTP -- "InvalidBody / 5xx" --> ERR_HTTP
        D_HTTP -- "2xx valid" --> WRITE_CACHE
    end

    subgraph S3["3. Lineage Merge, Parsing, and Storage"]
        LIN_MERGE["Merge CIK lineage & verify 1:1 share_basis (predecessor_ciks)"]
        SH_PUB["Cover share publication dating (count_publication / shares_publication)"]
        PARSE_REV["Select current revenue label, derive Q4, run 3 quality screens"]
        PARSE_SH["Extract 3 XBRL share instant series (extract_share_points)"]
        DATE_CLK["Date new revenue via resolve_listed_filing & plan_versions (supersedes)"]
        DB_FUND[("Append to fact_fundamentals (DATA tenant, db_now, no_update, set_aside)")]

        WRITE_CACHE --> LIN_MERGE
        WRITE_CACHE --> SH_PUB
        WRITE_CACHE -.-> PV_EXT
        CACHE_HIT --> LIN_MERGE
        CACHE_HIT -.-> SH_PUB
        CACHE_HIT -.-> PV_EXT
        LIN_MERGE -- "USD revenue" --> PARSE_REV -- "rev points" --> DATE_CLK
        LIN_MERGE -- "current CIK shares; predecessor shares if 1:1 proven" --> PARSE_SH -- "share points" --> DATE_CLK
        LIN_MERGE -. "held_out (flag derived on read)" .-> UI_OUT
        DATE_CLK --> DB_FUND
    end

    subgraph S4["4. Detectors and Platform Values"]
        PIT_FK["PIT read + first_knowable_versions() (excludes set-asides, unbounded)"]
        PV_EXT["Periodic & annual cross-checks (extract.py, annual_shares.py, annual_runway.py)"]
        DET_REV{"Revenue acceleration flip (fresh quarter, floors, live)?"}
        DET_CREEP{"Share-count creep drip (enabled, ladder, ceiling, cum floor)?"}
        PV_STORE[("Platform values: fact_shares_outstanding, fact_cash_burn, candidates")]
        NOOP_DET["Decline / no signal emitted (None)"]

        DB_FUND --> PIT_FK
        DB_FUND -. "direct tape & mirror" .-> UI_OUT
        SH_PUB -. "cover pub date" .-> PV_STORE
        PIT_FK -- "revenue" --> DET_REV
        PIT_FK -- "3 share keys" --> DET_CREEP
        PV_EXT -- "AUTO / FLAG" --> PV_STORE
        DET_REV -- "No / stale" --> NOOP_DET
        DET_CREEP -- "No / ceiling" --> NOOP_DET
    end

    subgraph S5["5. Calls, UI, and Repairs"]
        SIG_REV(["Emit SignalEvent (ENTRY_TRIGGER, Kind.CATALYST, EARNINGS)"])
        SIG_CREEP(["Emit SignalEvent (RISK_SIGNAL, Kind.DILUTION_RISK, sub-veto)"])
        ASM["Call Assembler & Confidence (Key-1 WARM/ARM; collapsed DILUTION_RISK haircut)"]
        UI_OUT["CallCards, Filings Stream, Fundamentals Multiples, Market Map, Track Record, Data Flags, Replay Mirror"]
        REPAIR(["Operator CLIs: repair_filing_dates, reingest_fundamentals, set_aside_fundamentals"])

        DET_REV -- "Yes (live flip)" --> SIG_REV -- "Key-1 conviction" --> ASM
        DET_CREEP -- "Yes (drip)" --> SIG_CREEP -- "risk haircut" --> ASM
        ASM -- "CallCard" --> UI_OUT
        PV_STORE -. "mkt cap / runway" .-> UI_OUT
        REPAIR -. "repair / set-aside" .-> DB_FUND
        REPAIR -. "repair share dates" .-> SH_PUB
    end
```

## Data extracted

| Source document | Raw field | Stored column or target | Rules and notes |
|---|---|---|---|
| `submissions/CIK<10>.json` (disk) | `filings.recent.{form, accessionNumber, acceptanceDateTime, filingDate}` | *(gate and revenue acceptance)* | Read from disk only by `companyfacts_due` (51 measured `XBRL_FORMS` plus `/A` amendments, 24h `ACCEPTANCE_GRACE_S`) and by `dated_points` (`resolve_listed_filing`). |
| `companyfacts/CIK<10>.json` | `facts.us-gaap.<REVENUE_CONCEPTS>.units.USD[]` | `fact_fundamentals` (`metric_key='revenue'`, `unit='USD'`) | Picks one current label across the 5 `REVENUE_CONCEPTS`; extracts native 80-100d quarters plus positive derived Q4 (FY 350-380d minus same-year 9mo YTD 250-295d); screens out 3 invalid quarter shapes. |
| `companyfacts/CIK<10>.json` | `us-gaap:CommonStockSharesOutstanding` (`units.shares`) | `fact_fundamentals` (`metric_key='shares_out_xbrl'`) | Balance-sheet instant; rank 1 on the `share_creep` availability ladder. Stored verbatim with `valid_from = filed`. |
| `companyfacts/CIK<10>.json` | `dei:EntityCommonStockSharesOutstanding` (`units.shares`) | `fact_fundamentals` (`metric_key='shares_out_cover_xbrl'`) and `fact_shares_outstanding` | Cover-page instant; rank 2 on the `share_creep` ladder, Market Map and Track Record cover fallback, periodic shares extractor input, and `count_publication` dating basis. |
| `companyfacts/CIK<10>.json` | `us-gaap:CommonStockSharesIssued` (`units.shares`) | `fact_fundamentals` (`metric_key='shares_issued_xbrl'`) | Issued-shares instant; rank 3 on the `share_creep` availability ladder. |
| `companyfacts/CIK<10>.json` | `end`, `filed`, `accn`, `fp`, `fy` | `period_end`, `valid_from`, `accession`, `fiscal_period`, `fiscal_year` | Preserved per row across CIK lineage merges (invariant #1). New revenue uses `valid_from = public_date(accepted, filed)`; shares keep `valid_from = filed`. |
| `companyfacts/CIK<10>.json` | `us-gaap` `_CASH`, `_STI`, marketable LTI, `_COMBINED`, `_OCF_TAGS` | `fact_cash_burn` (via `platform_values`) | `extract.py` reads `_newest` on `_CASH` (`_pick_instant`) and `_OCF_TAGS`, and reads `_STI` and `_LT_MARKETABLE` strictly at the cash date (`_compose`, max same-dated value, off-date flagged); cross-checked against inline XBRL and `annual_runway.py`. |
| Database clock and side table | `db_now(conn)`, `supersedes`, `fundamentals_set_aside` | `recorded_at`, `supersedes` (plus side table) | Honest transaction timestamp (`db_now`); `supersedes` chains same-filing revenue label re-parses; `fundamentals_set_aside` reversibly excludes bad legacy versions or old-date twins. |
| Derived on read (`bitemporal.py`) | Trailing value-identical version run | `knowable_from`, `knowable_accession` (in-memory) | Computed by `first_knowable_versions` identically on Postgres and DuckDB so prior-year comparatives never reset a quarter's filing date. |
| Deliberately ignored or held out | `frame`, unproven predecessor shares, `cover_after_filing` dates | *(ignored or held out)* | `_row_key` ignores presentation `frame`; `share_basis != 'proven'` holds predecessor share rows out (`predecessor_share_basis` flag); cover dates after `filed` are refused. |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob |
|---|---|---|---|---|
| Prefetch | Nightly concurrent prefetch pool | `nightly_fundamentals_prefetch` enabled and `fetch_workers > 1` | Plans due current CIKs via `would_fetch`, pulls concurrently, discards bodies; serial loop parses and stores under lock | `Settings.nightly_fundamentals_prefetch`, `ingest_fetch_concurrency` |
| Fetch | Recurring filing-gated class | `cache_ttl_s <= RECURRING_CACHE_TTL_S` and key under `companyfacts/` | Enables `companyfacts_due` and `.404` negative cache (`LANE_RECURRING`); interactive clients use 12h TTL (`LANE_INTERACTIVE`) | `RECURRING_CACHE_TTL_S` |
| Fetch | Disk-only filing gate | Age `>= BACKSTOP_S` (6.5d), OR missing/unreadable submissions index, OR any `XBRL_FORMS` row accepted `> fetched_at - ACCEPTANCE_GRACE_S` (24h) or undatable | DUE triggers live fetch; otherwise serves cached JSON or raises `CachedNotFound` from `.404` | `BACKSTOP_S`, `ACCEPTANCE_GRACE_S`, `XBRL_FORMS` |
| Fetch | HTTP 404 and `InvalidBody` guard | SEC returns 404, OR 2xx JSON carries top-level `errorType` | 404 writes `<key>.404`, records as `absent` (never a refresh failure; clears earlier `fundamentals_refresh_failed`), and raises; `InvalidBody` raises without caching or incrementing `live_completed` | None |
| Nightly | Refresh failure tracking and newly missing 404s | Live step 1b failure, OR company previously clean / holding stored fundamentals returns 404 | Writes `fundamentals_evaluated`, `fundamentals_failures`, `fundamentals_clean`, `fundamentals_absent` on run artifact (lock-busy omitted); `fundamentals_refresh_failed` goes up on the first failing night (`last_failures`: the newest live pass that listed the company decides); the Slack page waits for the 2nd consecutive failing as-of and goes out once (`assess`: `fundamentals_failed_new`, `fundamentals_thesis_errors_new`, `fundamentals_missing_new`); a 404 raises `fundamentals_newly_missing` (`fundamentals_newly_missing` suppressed under a standing permanent Stale decision, restored on reopen) and surfaces on Admin Overview Nightly issues and steward MCP status | Fixed (`pipeline/fundamentals_failures.py`, `pipeline/nightly_issues.py`) |
| Nightly | When a new filing can first change a call | Live pass; the thesis's ingest re-pulled its members' submissions indexes | Step 1b refreshes companyfacts per thesis right after that re-pull and before the thesis's call is assembled, so a new 10-Q can change that night's call if SEC has already added it to companyfacts; otherwise a later pass picks it up | None |
| Merge | Predecessor 1:1 share basis and 404 isolation | Independent current-CIK filing agrees on `(concept, end)` across `BASIS_CONCEPTS` with zero disagreements; or predecessor CIK returns 404 | The current CIK's share rows always join; `proven` joins the predecessor's share rows; `differs` or `unproven` holds them out (USD revenue still joins) and returns them in `held_out`, raising nothing; the `predecessor_share_basis` flag is derived on read (`pipeline.predecessor_basis.read_bases` over the disk cache); a successor CIK whose predecessor 404s is still read and refreshed | Fixed (invariant #9) |
| Parse | Current revenue label and 3 screens | Multiple `REVENUE_CONCEPTS` present, OR row matches `fy_total_in_quarter`, `year_in_q4_context`, or `q4_restated_fy_basis` | Selects one current non-dominated label; rejects invalid rows into `ScreenedRow` without storing | `REVENUE_CONCEPTS`, `_SAME_TOTAL_TOL` |
| Store | Idempotency and label-switch re-parse | Same `(metric_key, period_end, valid_from)` held with equal value vs different revenue value | Equal value skips (0 rows appended); different revenue appends `supersedes` link unless held value appears later under current label | None |
| Detect | Revenue acceleration inflection | Fresh quarter (`knowable_from - period_end <= max_quarter_age_days`), consecutive QoQ and YoY, `a_prev <= 0 < a_q`, clears acceleration and YoY floors, live window | Emits `ENTRY_TRIGGER` (`Kind.CATALYST`, `CatalystType.EARNINGS`); otherwise declines (`None`) | `CallConfig.revenue_accel_*` |
| Detect | Share-count creep switch and drip | `share_creep_enabled` on, first fresh ladder concept, every pair `> 0` and `< pair_ceiling_pct`, cumulative `>= cum_min_pct` | Emits `RISK_SIGNAL` (`Kind.DILUTION_RISK`, ungraded sub-veto); otherwise declines (`None`) | `CallConfig.share_creep_*` |
| Values | Cover share publication and hold | Exact `(shares, as_of)` cover match (refusing `cover_after_filing`); `new_filing` held for `platform_extraction_hold_h` hours | Stamps `filing_accession` and `filing_accepted` on `fact_shares_outstanding`; waits for SEC XBRL lag before background extraction | `Settings.platform_extraction_hold_h` |
| Call | Computed Key-1 and collapsed dilution haircut | `revenue_acceleration` live; `share_creep` co-live with `dilution_clock` | Key-1 conviction WARMS alone and ARMS with a Key-2 breakout (`revenue_accel_key` and the core-confirmation dial can change that; both off by default); confidence takes ONE haircut per `Kind.DILUTION_RISK` (the max score) | `CallConfig.revenue_accel_key`, `computed_conviction_requires_core_confirmation` |

## Trace scenarios

1. **Nightly 10-Q triggers revenue acceleration:** the pool pulls first, `T_NIGHT -> D_PREF (Yes) -> PREF_PLAN -> D_MODE (Yes) -> GATE (Due) -> SEC_FETCH -> D_HTTP (2xx) -> WRITE_CACHE`; then the serial writer reads that copy through a cache-only client, `PREF_PLAN -> PASS_SERIAL -> D_MODE (No) -> INTER_TTL (Fresh) -> CACHE_HIT -> LIN_MERGE -> PARSE_REV -> DATE_CLK -> DB_FUND -> PIT_FK -> DET_REV (Yes) -> SIG_REV -> ASM -> UI_OUT`.
2. **Quiet night cache hit triggers share creep:** `T_NIGHT -> D_PREF (Yes) -> PREF_PLAN -> PASS_SERIAL -> D_MODE (Yes) -> GATE (Fresh JSON) -> CACHE_HIT -> LIN_MERGE -> PARSE_SH -> DATE_CLK -> DB_FUND -> PIT_FK -> DET_CREEP (Yes) -> SIG_CREEP -> ASM -> UI_OUT`.
3. **Known 404 answered from negative cache:** `T_NIGHT -> D_PREF (Yes) -> PREF_PLAN -> PASS_SERIAL -> D_MODE (Yes) -> GATE (Fresh .404) -> NEG_404` (zero SEC requests; `known_absent=True`).
4. **Live 404 writes `.404` marker:** `T_ONB -> PASS_SERIAL -> D_MODE (Yes) -> GATE (Due / miss) -> SEC_FETCH -> D_HTTP (HTTP 404) -> MARK_404`.
5. **Successor CIK lineage with held-out share basis:** `T_ONB -> PASS_SERIAL -> D_MODE (Yes) -> GATE (Fresh JSON) -> CACHE_HIT -> LIN_MERGE -> PARSE_REV -> DATE_CLK -> DB_FUND -> UI_OUT`, with `LIN_MERGE` holding the predecessor's share rows out (`held_out`) while its USD revenue still joins; `UI_OUT` shows the `predecessor_share_basis` flag, derived on read.
6. **Recurring platform extraction and cover dating:** `T_ONB -. "extract_one" .-> D_MODE (Yes) -> GATE (Due) -> SEC_FETCH -> D_HTTP (2xx) -> WRITE_CACHE -> PV_EXT` and `SH_PUB -> PV_STORE -> UI_OUT` (interactive Workbench `GET .../extract` is read-only and returns in-memory only).
7. **Operator date repair and honest detector decline:** `REPAIR -> DB_FUND` and `REPAIR -> SH_PUB -> PV_STORE`, while `DB_FUND -> PIT_FK -> DET_REV (No / stale) -> NOOP_DET` demonstrates stale comparatives declining cleanly.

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
