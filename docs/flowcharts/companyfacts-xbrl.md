# Companyfacts JSON (XBRL) processing flowchart

> **Code changed since last check** (verified 2026-12-30). Changed since then: `backend/calls/assembler.py`, `backend/domain/enums.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

End-to-end processing of SEC EDGAR XBRL companyfacts (`data.sec.gov/api/xbrl/companyfacts/CIK<10>.json`) from recurring prefetch planning and disk-only filing gating through CIK lineage merging, quarterly revenue and share-count storage in `fact_fundamentals`, cover-share publication dating in `fact_shares_outstanding`, deterministic signal detection (`revenue_acceleration`, `share_creep`), platform-value extraction, call composition, dashboards, replay export, and operator repair CLIs. The machine runs nightly step 1b, nightly platform extraction, and onboarding tail loads; the steward triggers on-demand platform extraction and ratifies flagged values; users trigger read-only purity extraction (the MCP `get_extract` tool) and read calls, dashboards, and data flags; the operator runs repair and re-ingest CLIs. The share counts and cash shown on screen (`fact_shares_outstanding`, `fact_cash_burn`) come from a different path, [periodic-filings.md](./periodic-filings.md), and are not call inputs; the XBRL numbers that do reach calls are the `fact_fundamentals` rows this chart stores. Read this companion alongside the interactive visual flowchart in [companyfacts-xbrl.html](./companyfacts-xbrl.html) and the owning docs (`docs/FILINGS.md`, `docs/DATA_SOURCES.md`, `docs/DETECTORS.md`, `docs/EXTRACTOR.md`, `docs/PLATFORM_EXTRACTION.md`).

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [companyfacts-xbrl.html](./companyfacts-xbrl.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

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

## Path

- **1. Triggers & Prefetch Planning** (pipeline/daily.py (step 1b) · ingest_fundamentals.py · onboarding.py · workbench.py)
  - `T_NIGHT` Nightly Fundamentals Refresh: Runs per thesis on live nightly passes immediately AFTER `ingest_thesis` re-pulled tonight's submissions indexes and BEFORE call assembly, so a quarter accepted today can change tonight's call if SEC has already added it to companyfacts.
  - `T_ONB` Onboarding, CLI & Platform Extract: All non-nightly recurring callers construct `EdgarClient(..., cache_ttl_s=RECURRING_CACHE_TTL_S)` through the filing-gated class and recurring SEC budget lane.
  - `T_WB` Workbench Ad-Hoc Extract: Read-only `GET /workbench/securities/{security_id}/extract` builds an interactive `EdgarClient(allow_live=True)` with the default 12-hour mutable TTL (bypassing the filing gate and `.404` cache) and returns an in-memory `ExtractionResult` without writing `PV_STORE`.
  - `D_PREF` Nightly Prefetch Enabled?: Nightly step 1b enables concurrent companyfacts prefetch when `Settings.nightly_fundamentals_prefetch` is true and `fetch_workers(allow_live) > 1` (`Settings.ingest_fetch_concurrency`).
  - `PREF_PLAN` Plan & Pool-Fetch Due CIKs: Finds each pending security's current CIK not yet in `PassMemo` (and with no failed predecessor), asks `EdgarClient.would_fetch` (disk-only, 0 requests), and pulls only due companyfacts concurrently on a `ThreadPoolExecutor`.
  - `PASS_SERIAL` PassMemo & Company Write Lock: Iterates securities serially on the writer connection: skips securities already handled in `PassMemo`, repeats any cached CIK/predecessor error without a second request, then takes the per-company advisory lock (`ingest_lock_wait_s`).
- **2. Filing Gate & SEC Fetch** (ingest/edgar/client.py · companyfacts_gate.py (disk-only gate & .404 negative cache))
  - `D_MODE` Recurring Filing-Gated Client?: `EdgarClient._gated(cache_key)` switches on the filing-gated freshness class and `.404` negative cache whenever `cache_ttl_s <= RECURRING_CACHE_TTL_S` (5 min) and the key starts with `companyfacts/` (`_FILING_GATED_PREFIXES`).
  - `INTER_TTL` Interactive 12h Mutable Fresh?: Interactive clients bypass `companyfacts_due` and ignore `.404` markers, serving a cached JSON file if it is at most `cache_ttl_s` (12h) old (or if `allow_live=False`) and fetching live otherwise.
  - `GATE` companyfacts_due() Verdict: Pure disk-only check (`companyfacts_due`) run on a cached JSON file's mtime OR a cached `.404` marker's mtime (an uncached key with no `.404` marker is always due, or raises `CacheMiss` when `allow_live=False`).
  - `NEG_404` Raise CachedNotFound (.404): When no JSON is cached, `<key>.404` exists, and `companyfacts_due` says not due, raises `CachedNotFound` with zero network requests and zero `live_fetches` increment (`note('sec_cached_404')`).
  - `CACHE_HIT` Serve Cached companyfacts: Reads `companyfacts/CIK<10>.json` from disk, verifies `_check_body` (no 2xx-wrapped `errorType` reply), notes `sec_cached`, and hands the JSON downstream.
  - `SEC_FETCH` GET companyfacts/CIK{10}.json: Fetches `data.sec.gov/api/xbrl/companyfacts/CIK<10>.json` with declared `ALPHADECK_USER_AGENT`, incrementing `live_fetches` (`note('sec_live')`) before the network call.
  - `D_HTTP` HTTP 2xx Valid Body or 404?: Checks the SEC response before counting completion or touching the disk cache:
  - `ERR_HTTP` Raise InvalidBody or HTTP Error: A 2xx JSON payload carrying `errorType` raises `InvalidBody`, and non-404 HTTP or network failures raise directly without writing to disk, without modifying any `.404` marker, and without incrementing `live_completed`.
  - `MARK_404` Write .404 Marker & Raise: Writes `<key>.404` beside the missing JSON path (refreshing its mtime) and re-raises the 404 error.
  - `WRITE_CACHE` Write JSON & Unlink .404: Atomically writes the validated JSON to `companyfacts/CIK<10>.json` (refreshing mtime), increments `live_completed`, and removes any stale `<key>.404` marker.
- **3. Lineage Merge, Parsing & Storage** (lineage_facts.py · ingest/fundamentals.py -> fact_fundamentals · ingest/shares.py)
  - `LIN_MERGE` Merge Predecessor CIKs & Share Basis: Joins confirmed predecessor CIKs (`cik_lineage.predecessor_ciks`, current CIK first) into one companyfacts document while preserving each row's original `filed` and `accn` (invariant #1).
  - `SH_PUB` Resolve Cover Share Acceptance: Reads `dei:EntityCommonStockSharesOutstanding` (`cover_rows`) from cached companyfacts alongside `cited_publication` and `cited_text_publication` to date when a platform share count became public.
  - `PARSE_REV` Select Current Label & Screen Quarters: Picks ONE current revenue concept across `REVENUE_CONCEPTS` (never splices labels across an ASC 606 switch), extracts native quarters plus derived Q4, and screens out 3 impossible XBRL quarter shapes.
  - `PARSE_SH` Extract 3 XBRL Share Instant Series: Extracts all 3 `SHARE_CONCEPTS` (`shares_out_xbrl`, `shares_out_cover_xbrl`, `shares_issued_xbrl`) as native instant points riding the same single companyfacts pull.
  - `DATE_CLK` Date Revenue & Plan Versions: Applies rule `2026-11-filings-dated-by-acceptance` to new revenue filings from cached submissions/headers, preserves stored dating on existing filings, and computes minimal append-only versions.
  - `DB_FUND` Append to fact_fundamentals: Appends planned versions into `fact_fundamentals` using one honest database clock stamp (`db_now(conn)`) per batch (never backdated) and commits per company under the advisory lock.
- **4. Detectors & Platform Values** (db/bitemporal.py (first_knowable) · revenue_acceleration.py · share_creep.py · platform_values)
  - `PIT_FK` PIT Read & first_knowable_versions(): Reads all visible versions of `fact_fundamentals` (excluding active `fundamentals_set_aside`), picks the latest filing per `(security_id, metric_key, period_end)`, and annotates `knowable_from` and `knowable_accession`.
  - `PV_EXT` Periodic & Annual Cross-Checks: Deterministic extractors combine `companyfacts` with 10-Q/10-K or 20-F/40-F/6-K documents to produce `AUTO`, `FLAG`, or `HUMAN` candidates for shares outstanding, cash/burn, and purity.
  - `DET_REV` Revenue Acceleration Inflection?: Checks `metric_key = 'revenue'` for a fresh, live YoY growth re-acceleration flip (`a_prev <= 0 < a_q`) clearing both acceleration and YoY level floors.
  - `DET_CREEP` Share-Count Creep Drip?: Checks master switch `share_creep_enabled` first (0 PIT reads if off), walks the 3-concept availability ladder, and fires only on a sustained positive trailing quarterly drip below the split/recap ceiling.
  - `PV_STORE` Machine Writer & Steward Queue: Writes auto-eligible values into `fact_shares_outstanding` and `fact_cash_burn` (`DATA_TENANT_ID`) and queues flagged candidates for steward ratification (`platform_values/machine.py`, `steward.py`).
  - `NOOP_DET` No Signal Emitted (None): Detectors decline cleanly without fabricating missing quarters, extrapolating across holes, firing on restated year-old comparatives, or mislabeling stock splits as ATM creep.
- **5. Calls, UI & Repairs** (calls/assembler.py · dashboards · replay/export.py · pipeline repair CLIs)
  - `SIG_REV` Emit Revenue Accel Signal: Emits a deterministic `SignalEvent` anchored on `q.filed` (`knowable_from`), reusing `Kind.CATALYST` (`CatalystType.EARNINGS`) with provenance source `'xbrl'`.
  - `SIG_CREEP` Emit Share-Creep Risk Signal: Emits a deterministic `SignalEvent` anchored on the newest chain point's `knowable_from`, reusing `Kind.DILUTION_RISK` (realized dilution beside `dilution_clock`'s potential convert overhang).
  - `ASM` Call Assembler & Confidence: Pure deterministic composition (`calls/assembler.py` + `calls/confidence.py`): routes `revenue_acceleration` into Key 1 (`revenue_accel_key`) and applies a collapsed per-kind dilution haircut for `share_creep`.
  - `UI_OUT` CallCards · Dashboards · Data Flags · Replay Mirror Export: Powers live and historical CallCards, direct `fact_fundamentals` dashboards, disk-only upstream-lag and lineage data flags, Workbench meters, and Parquet replay mirrors.
  - `REPAIR` Date, Re-Ingest & Set-Aside CLIs: Operator maintenance CLIs.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Nightly concurrent prefetch pool | `nightly_fundamentals_prefetch` on AND `fetch_workers > 1` | Pools due current CIKs via `would_fetch`, discards bodies; serial loop parses/stores under lock | `D_PREF` |
| Recurring filing-gated class | `cache_ttl_s <= RECURRING_CACHE_TTL_S` AND key starts with `companyfacts/` | Uses `companyfacts_due` + `.404` negative cache (`LANE_RECURRING`); interactive clients use 12h TTL (`LANE_INTERACTIVE`) | `D_MODE` |
| Disk-only filing gate | Age >= 6.5d OR missing/unreadable submissions index OR any `XBRL_FORMS` row accepted > `fetched_at - 24h` (or undatable) | DUE -> live SEC fetch; else serves cached JSON or raises `CachedNotFound` from `.404` | `GATE` |
| HTTP 404 & InvalidBody guard | SEC returns 404 OR 2xx JSON containing `errorType` | 404 writes `<key>.404`, records as `absent` (never a failure; clears `fundamentals_refresh_failed`), and raises; `InvalidBody` raises without caching or counting `live_completed` | `D_HTTP` |
| Refresh failure tracking & newly missing 404s | Live step 1b failure, OR previously clean/stored company returns 404 | Records artifact lists (a company another job held goes on `fundamentals_skipped` and raises `fundamentals_refresh_skipped`, never a page); `fundamentals_refresh_failed` goes up on the first failing night (`last_failures`); the Slack page waits for the 2nd consecutive failing as-of and goes out once (`assess`); a 404 raises `fundamentals_newly_missing` (suppressed under permanent Stale decision); surfaces on Admin Nightly issues & steward MCP status | `T_NIGHT` |
| When a new filing can first change a call | Live pass; the thesis's ingest re-pulled its members' submissions indexes | Step 1b refreshes companyfacts per thesis right after that re-pull and before the thesis's call is assembled, so a new 10-Q can change that night's call if SEC has already added it to companyfacts; otherwise the gate is due about one more night, then waits for the next XBRL-bearing filing or the 6.5-day backstop | `T_NIGHT` |
| Predecessor 1:1 share basis & 404 isolation | Independent current-CIK filing agrees on `(concept, end)` across 3 `BASIS_CONCEPTS` with zero disagreements; or predecessor 404s | Current CIK share rows always join; `proven` joins the predecessor's share rows; `differs`/`unproven` holds out every predecessor row whose unit contains `shares` (counts and `USD/shares` per-share figures; USD revenue still joins) and returns them in `held_out`, raising nothing; `predecessor_share_basis` is derived on read (`pipeline.predecessor_basis.read_bases`); successor CIK whose predecessor 404s still refreshes | `LIN_MERGE` |
| Revenue label & 3 quality screens | Multiple `REVENUE_CONCEPTS` present OR quarter matches FY total / annual Q4-as-year / restated FY-9mo mismatch | Picks ONE current non-dominated label; screens bad rows into `ScreenedRow` (never stored) | `PARSE_REV` |
| Idempotency & label-switch re-parse | Same `(metric, period_end, valid_from)` held with same value vs different revenue value | Identical skips (0 rows); different revenue appends `supersedes` link unless held value appears later under current label. A restatement in a LATER filing has its own `valid_from`, so it is a new row with no `supersedes` link; the older row stays, the read picks the later filing and dates it from that filing (`first_knowable_versions`) | `DATE_CLK` |
| Revenue acceleration inflection | Fresh quarter (`<= max_quarter_age_days`), consecutive QoQ + YoY, `a_prev <= 0 < a_q`, clears min accel & YoY floors, live window | Emits `ENTRY_TRIGGER` (`Kind.CATALYST`, `EARNINGS`); else declines (`None`) | `DET_REV` |
| Share-count creep master switch & drip | `share_creep_enabled`, first fresh ladder concept, all pairs `> 0` and `< pair_ceiling_pct`, cumulative `>= cum_min_pct` | Emits `RISK_SIGNAL` (`Kind.DILUTION_RISK`, ungraded sub-veto); else declines (`None`) | `DET_CREEP` |
| Cover share publication & hold window | Exact `(shares, as_of)` cover match (not `cover_after_filing`); `new_filing` held for `platform_extraction_hold_h` hours | Stamps `filing_accession`/`filing_accepted` on `fact_shares_outstanding`; waits before background extraction | `PV_STORE` |
| Computed Key-1 & collapsed risk haircut | `revenue_acceleration` live; `share_creep` co-live with `dilution_clock` | Key-1 conviction WARMS alone and ARMS with a Key-2 breakout (`revenue_accel_key` and the core-confirmation dial can change that; both off by default); confidence takes ONE haircut per `Kind.DILUTION_RISK` (the max score) | `ASM` |

## Scenarios

1. Nightly 10-Q -> Rev Accel Fires: `T_NIGHT -> D_PREF [Yes (pool)] -> PREF_PLAN [pool read (due)] -> D_MODE [Yes (recurring)] -> GATE [Due / miss] -> SEC_FETCH -> D_HTTP [2xx valid] -> WRITE_CACHE -> PASS_SERIAL [cache-only if pooled, else recurring] -> INTER_TTL [Fresh (<= 12h)] -> CACHE_HIT -> LIN_MERGE [USD revenue] -> PARSE_REV [rev points] -> DATE_CLK -> DB_FUND -> PIT_FK [revenue] -> DET_REV [Yes (live flip)] -> SIG_REV [Key-1 conviction] -> ASM [CallCard] -> UI_OUT`
2. Quiet Night Cache Hit -> Share Creep: `T_NIGHT -> D_PREF [Yes (pool)] -> PREF_PLAN [outcomes; not due] -> PASS_SERIAL [cache-only if pooled, else recurring] -> D_MODE [Yes (recurring)] -> GATE [Fresh JSON] -> CACHE_HIT -> LIN_MERGE [current shares; predecessor's if 1:1 proven] -> PARSE_SH [share points] -> DATE_CLK -> DB_FUND -> PIT_FK [3 share keys] -> DET_CREEP [Yes (drip)] -> SIG_CREEP [risk haircut] -> ASM [CallCard] -> UI_OUT`
3. Known 404 -> CachedNotFound: `T_NIGHT -> D_PREF [Yes (pool)] -> PREF_PLAN [outcomes; not due] -> PASS_SERIAL [cache-only if pooled, else recurring] -> D_MODE [Yes (recurring)] -> GATE [Fresh .404] -> NEG_404`
4. Live 404 -> Write .404 Marker: `T_ONB [fundamentals (workers=1)] -> PASS_SERIAL [cache-only if pooled, else recurring] -> D_MODE [Yes (recurring)] -> GATE [Due / miss] -> SEC_FETCH -> D_HTTP [HTTP 404] -> MARK_404`
5. Successor CIK -> Share Basis Held Out: `T_ONB [fundamentals (workers=1)] -> PASS_SERIAL [cache-only if pooled, else recurring] -> D_MODE [Yes (recurring)] -> GATE [Fresh JSON] -> CACHE_HIT -> LIN_MERGE [USD revenue] -> PARSE_REV [rev points] -> DATE_CLK -> DB_FUND [direct tape & mirror] -> UI_OUT`
6. Recurring Extract -> Platform Values: `T_ONB [extract_one] -> D_MODE [Yes (recurring)] -> GATE [Due / miss] -> SEC_FETCH -> D_HTTP [2xx valid] -> WRITE_CACHE -> PV_EXT [AUTO / FLAG] -> SH_PUB [cover pub date] -> PV_STORE [mkt cap / runway] -> UI_OUT`
7. Cache-Only Repair & Honest Decline: `REPAIR [repair / set-aside] -> DB_FUND -> SH_PUB [cover pub date] -> PV_STORE -> PIT_FK [revenue] -> DET_REV [No / stale] -> NOOP_DET`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Nightly step 1b, failure tracking & Admin Nightly issues | `backend/pipeline/daily.py, fundamentals_failures.py, nightly_issues.py, agent_tools/views/admin/status.py` | `_refresh_fundamentals, PassMemo, pass_outcomes, pass_skips, assess, histories, last_failures, last_skips, newly_missing, no_facts, FundamentalsPage, EVALUATED_KEY` | `T_NIGHT` |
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
| Call assembly, confidence, filings, dashboards, flags & replay | `backend/calls/, dashboards/, domain/data_flags.py, pipeline/data_flags.py, repositories/fundamentals_repo.py, replay/` | `assembler.py, confidence.py, filings.py, fundamentals_multiples.py, market_cap.py, fundamentals_lag.py, fundamentals_refresh_failed, fundamentals_refresh_skipped, fundamentals_newly_missing, export.py, key1.py` | `UI_OUT` |
| Operator repair CLIs (date, re-ingest, set-aside) | `backend/pipeline/` | `repair_filing_dates.py, reingest_fundamentals.py, set_aside_fundamentals.py` | `REPAIR` |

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

- SEC EDGAR can lag weeks behind a filed 10-Q or 10-K before adding its rows to `companyfacts`; the live `fundamentals_not_current` data flag surfaces this upstream lag, and platform extraction holds `new_filing` runs for `Settings.platform_extraction_hold_h` hours, but `revenue_acceleration` and `share_creep` remain blind to that filing until SEC publishes it. The filing gate re-pulls for only about two nights after the acceptance (`ACCEPTANCE_GRACE_S` counts back from the last fetch), so a quarter SEC adds later waits for the next XBRL-bearing filing or the 6.5-day backstop.
- Foreign private issuers on 20-F or 40-F annual cadence, fresh IPOs, and dual-class filers whose per-class `dei` dimensions SEC omits from `companyfacts` lack a quarterly share series; `share_creep` declines on them rather than fabricating counts.
- `share_creep` evaluates only the first concept on its availability ladder that carries a fresh trailing window; a concept-specific anomaly in `shares_out_xbrl` can mask a clean fallback series.
- `first_knowable_versions` requires exact numeric equality across consecutive versions; a rounding or precision restatement counts as new knowledge at the later filing.
- Predecessor CIKs are not prefetched on the nightly worker pool; they are fetched serially under the company write lock only after the current CIK succeeds.
- Step 1b runs only on a live pass, and skips any name whose ingest was blocked by a busy company lock (`lock_busy`) or deferred past the onboarding cap (`onboarding_deferred`); those names wait for a later pass.
- A share filing already held with a different value is skipped, never superseded; only revenue appends a `supersedes` re-parse (`plan_versions`).
- `shares_publication` dates a platform share count by the earliest of three disk-only bases (the companyfacts cover row through `count_publication`, the cited filing's inline cover, the cited annual filing's printed cover), so the date can come from a filing other than the companyfacts row this chart reads.
- `companyfacts_due` scans `filings.recent` only; a newly introduced XBRL form outside `XBRL_FORMS` waits up to `BACKSTOP_S` (6.5 days) to trigger a re-pull.

## Acceptance questions

1. A company's 10-Q is accepted by SEC this afternoon. On tonight's live pass, can its revenue change tonight's call, and what if SEC has not yet added the quarter to companyfacts?
2. A revenue quarter is stored from companyfacts. From what date does it count on the public clock: the period end, the filing date or SEC's acceptance?
3. A later 10-Q reports a different revenue figure for a quarter already stored. What is written, which figure does the detector read, and from what date?
4. A successor company's companyfacts is merged with a predecessor CIK whose share basis cannot be proven one-for-one. Which predecessor rows are stored and which are held out?
5. SEC answers a company's companyfacts request with a 404 on a recurring pass. What do the next nights do, and does it count as a refresh failure?
6. Which numbers read from companyfacts can change a call, and which reach only the screen?

## Related

- Interactive flowchart: [companyfacts-xbrl.html](./companyfacts-xbrl.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/FILINGS.md`, `docs/DATA_SOURCES.md`, `docs/DETECTORS.md`, `docs/EXTRACTOR.md`, `docs/EXTRACTOR_ANNUAL.md`, `docs/PLATFORM_EXTRACTION.md`, `docs/CALL_LOGIC.md`, `docs/INVARIANTS.md`
