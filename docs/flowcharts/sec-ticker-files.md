# SEC ticker files processing flowchart

End-to-end processing of SEC's two published ticker files: `company_tickers_exchange.json` (operating companies with per-instrument exchange) and `company_tickers_mf.json` (mutual funds and ETFs keyed by trust CIK and series ID). The machine runs the weekly company-list refresh, boot catch-up, nightly tape-health rename guard, rename auto-adoption, successor-CIK scan, and Fund Radar symbol leg; the operator runs dry-run plans or manual `--live --apply` refreshes; the steward curates ticker-reuse conflicts, successor-CIK adopts, and predecessor links on Admin; plain users search former tickers, view canonical securities, and trigger on-the-fly ETF holdings resolution. Identity writes never enter a fact table or feed a call detector (invariant #3). Read this companion alongside the interactive visual flowchart in [sec-ticker-files.html](./sec-ticker-files.html) and the owning docs (`docs/DATA_SOURCES.md`, `docs/ADMIN.md`, `docs/FEED_MONITORS.md`, `docs/CRON_SIDECAR.md`, `docs/FUND_RADAR.md`, `docs/DISCOVERY.md`).

What depends on the security master: entity resolution is an exact allowlist (invariant #11), and `security_master` is the list. A name becomes a known security only when a row exists for it: the weekly refresh inserts every exact row of SEC's company file, and the steward's ETF resolve (`master.resolve`) is the only other route that inserts one (the benchmark and dev seeds aside). Every later step binds by exact CIK or ticker (`ids_for_ciks`, `ids_for_tickers`), so a company with no row is dropped or shown as unresolved where it is bound, never guessed. Dropped: an EFTS filer CIK at the discovery bind, uncounted ([sec-efts.md](./sec-efts.md)); a daily-index CIK the business corpus would profile, and a SPAC match or fund launch symbol in Discovery Net 4 ([daily-index.md](./daily-index.md)). Shown as unresolved: an ETF holding in the Workbench overlap and Discovery Net 3 ([form-nport.md](./form-nport.md)). The filing legs ([submissions-json.md](./submissions-json.md)) read only members that already have a row. Search, Ticker Lookup and the promote reach master rows only.

Generated from the data block of [sec-ticker-files.html](./sec-ticker-files.html) by `python scripts/flowcharts.py --write`: edit the data, never this file. CI runs `--check`.

## Overview

End-to-end processing of SEC's two published ticker files: `company_tickers_exchange.json` (operating companies with per-instrument exchange) and `company_tickers_mf.json` (mutual funds and ETFs keyed by trust CIK and series ID). Maintains `security_master` in place under `DATA_TENANT_ID`, records ticker renames in `security_ticker_history`, surfaces ticker-reuse conflicts for steward curation, drives nightly rename auto-adoption and successor-CIK detection, and resolves fund series on the fly without writing trust CIKs to `security_master`. A name becomes a known security when a row for it exists in `security_master`: the weekly refresh inserts every exact row of SEC's company file, and the only other inserts are the steward's ETF resolve (`master.resolve`), the benchmark seed and the dev seed. Every bind downstream is an exact allowlist over that table (invariant #11), so a company with no master row is dropped or shown as unresolved by the step that binds it, never guessed.

- Identity table: `security_master` (`DATA_TENANT_ID`, UPDATE-in-place identity; `is_primary`, `ticker`, `name`, `exchange`, `cik`, `price_symbol`).
- Append-only audit tables (`no_update`): `security_ticker_history`, `company_list_conflict_ack`, `security_ticker_change`, `security_cik_change`, `security_predecessor`, `predecessor_link_ack`, `price_symbol_change`.
- Disk caches & artifacts: `data/sec_cache/company_tickers_exchange.json`, `data/sec_cache/company_tickers_mf.json`, `data/master_runs/<started>.json`, plus `fact_fund_symbol` for Fund Radar.
- SEC Files Read: `company_tickers_exchange.json` (`{fields, data}`) & `company_tickers_mf.json` (`{cik, seriesId, classId, symbol}`)
- Master Table & Scope: `security_master` (`DATA_TENANT_ID`, UPDATE-in-place identity; never read as-of; never a call input)
- Primary Invariant: At most ONE `is_primary = TRUE` per CIK in SEC's file (checked inside apply transaction)
- Concurrency & Exit Code: Session lock 5 (`LOCK_ID_MASTER_REFRESH`) + `pg_locks` probe of lock 1 · refusal exits `75`
- Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability, #9 Recall is sacred, #10 Person decides, #11 Exact membership, #12 DATA tenant, WB#1 Reversibility, WB#2 Keep it visible, WB#3 Honest loudness

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Exchange file fetch, cache, normalization & composite primary rank | `backend/securities/sec_tickers.py` | `fetch_raw, store_raw, read_cached_raw, rows_from_raw, flag_primaries, canonical_sort_key, line_form, cached_tickers_for_cik` | `RANK` |
| Pure master diff plan, atomic apply, rename writer & price pin | `backend/securities/master_refresh.py` | `plan_refresh, apply_plan, write_rename, pin_rename, current_primary, _sticky, duplicate_primaries, former_tickers` | `DB_SM` |
| CLI, lock 5 / lock 1 probe, window refusal, fund tail & artifacts | `backend/pipeline/populate_master.py` | `run, _refresh, latest_master_run, latest_finished_master_run, ack_key, carry_conflicts, _write_artifact` | `G_LOCK` |
| Weekly cron schedule, boot catch-up, step status & hourly retries | `backend/scripts/daily_cron.sh, backend/pipeline/cron_steps.py` | `master_refresh_loop, master_refresh_run, next_weekly_epoch, note_step` | `T1` |
| Advisory job locks & call-of-record pg_locks probe | `backend/pipeline/run_lock.py` | `LOCK_ID_MASTER_REFRESH, acquire_job_lock, JobLock.call_of_record_holder, EXIT_ALREADY_RUNNING` | `G_LOCK` |
| Admin conflicts read model, live overlay & rename refusal rule | `backend/app/company_list_conflicts.py` | `conflicts_out, _reading, rename_refusal, standing_renames_out` | `ADM_CONF` |
| Steward conflict action routes & append-only repository | `backend/app/routers/admin_company_list.py, backend/repositories/company_list_repo.py` | `acknowledge, revoke, apply_rename, undo_rename, _refresh_lock` | `STEW_ACT` |
| Nightly tape rename guard & strict splice auto-adoption | `backend/pipeline/tape_health.py, backend/pipeline/rename_probe.py` | `classify_stop, pinned_ids, run_auto_adopt, AUTO_ADOPT_MIN_OVERLAP` | `AUTO_AD` |
| Nightly successor-CIK & predecessor-link scan + CIK adopt | `backend/pipeline/successor_cik.py, backend/ingest/edgar/succession.py, backend/repositories/cik_change_repo.py` | `run_successor_scan, successor_ciks, fetch_ticker_map, parse_ticker_map, adopt, undo` | `SUCC_CIK` |
| Security master identity writers, canonical reads, coherence & splits | `backend/securities/master.py, coherence.py, backend/workbench/pick_list.py, backend/pipeline/detect_splits.py, split_history.py` | `ids_for_ciks, canonicalize_ids, primary_flag_gaps, search, set_cik, classify_members, former_tickers` | `CONS_ID` |
| Rows outside the refresh: the steward's ETF resolve and the benchmark seed | `backend/app/routers/workbench.py, backend/securities/master.py, backend/securities/benchmarks.py` | `resolve_etf, resolve, mark_instrument_kind, seed_benchmarks` | `M_RES` |
| Exact downstream binds that omit a name with no master row | `backend/securities/master.py, backend/workbench/discovery_v2.py, backend/pipeline/business_corpus.py` | `ids_for_ciks, ids_for_tickers, _merge_efts_into_accum, _run_radar_nets, run_corpus_ingest` | `DROP` |
| Fund ticker resolution (on-the-fly) & weekly fail-open refresh | `backend/securities/fund_tickers.py` | `FundIdentity, resolve, refresh` | `FUND_RES` |
| Fund Launch Radar SEC + Nasdaq symbol legs, CLI & router | `backend/radar/funds.py, backend/pipeline/fund_radar.py, backend/app/routers/fund_radar.py` | `SEC_TICKER_CACHE_KEY, parse_sec_ticker_file, parse_nasdaq_etf_symbols, run_symbol_legs` | `FUND_RAD` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Triggers, Locks & Exchange File"]
        T1(["Refresh & Read Triggers: Weekly cron #124; Boot stale #124; CLI #124; Nightly #124; ETF"])
        G_LOCK{"Window, Lock 5 & Pass Probe?: if_stale #124; window_bounds #124; lock 5 #124; pg_locks"}
        SKIP_REF("Exit 75 Refusal or Quiet Skip (0): window #124; lock 5 busy #124; pass running #124; fresh")
        F_EXCH[["Load company_tickers_exchange.json: sec_tickers (fetch/cache) · EdgarClient (successor_cik)"]]
        M_RES["Steward ETF Resolve Inserts a Row: POST /workbench/securities/resolve-etf · master.resolve"]
    end
    subgraph S2["2. Canonical Rank & Pure Master Plan"]
        RANK["Dedup & Canonical Primary Rank: flag_primaries · canonical_sort_key · line_form"]
        DRY_OUT("Print Dry-Run Plan (Exit 0): conn.read_only=True · report_lines() · 0 writes")
        D_DIFF{"Plan Diff vs. security_master: plan_refresh() · in-place rename · sticky primacy"}
        CONF("Surface Ticker-Reuse Conflicts: Conflict (rename #124; new_company #124; new_class #124; new_primary)")
    end
    subgraph S3["3. Atomic Apply, Price Pin & Cache"]
        DB_SM[("Apply Master & Ticker History: apply_plan() · security_master · security_ticker_history")]
        D_PIN{"Renamed Row Has Bars & No Pin?: stored_bars #gt; 0 AND price_symbol IS NULL"}
        DB_PIN[("Write Rename Price Pin: pin_rename() -#gt; price_symbol_change (system:rename-pin)")]
        CACHE_W[("Cache Files & Write Run Artifact: store_raw -#gt; fund_tickers.refresh -#gt; data/master_runs/")]
    end
    subgraph S4["4. Steward Conflicts & Nightly Monitors"]
        SUCC_CIK["Successor-CIK & Predecessor Scan: pipeline/successor_cik.py · files/company_tickers_exchange.json"]
        ADM_CONF[/"Admin Company-List Conflicts: company_list_conflicts.py · 6 exact readings · owed vs quiet"/]
        AUTO_AD["Tape Health & Rename Auto-Adopt: cached_tickers_for_cik · rename_probe.run_auto_adopt"]
        ADOPT_CIK["CIK Adopt & Predecessor Link: /admin/price-feed/{id}/adopt-cik · master.set_cik · lineage"]
        STEW_ACT["Acknowledge or Apply Rename: routers/admin_company_list.py · company_list_repo"]
    end
    subgraph S5["5. Fund Ticker File & Downstream Consumers"]
        CONS_ID[/"Universe Resolution, Search, Coherence & Split Matching: ids_for_ciks · canonicalize_ids · search(include_former) · coherence · pick_list · detect_splits"/]
        F_MF[["SEC company_tickers_mf.json: {cik, seriesId, classId, symbol} · sec_cache & EdgarClient"]]
        FUND_RES["Fund Identity Resolution & N-PORT: fund_tickers.resolve() -#gt; FundIdentity(trust_cik, series_id)"]
        FUND_RAD["Fund Radar Symbol Leg: radar/funds.py::run_symbol_legs -#gt; fact_fund_symbol"]
        DROP("A Name With No Master Row: ids_for_ciks / ids_for_tickers omit it · dropped or unresolved")
    end

    T1 -->|"populate_master"| G_LOCK
    G_LOCK -->|"No (exit 75 / fresh)"| SKIP_REF
    G_LOCK -->|"Yes / dry-run"| F_EXCH
    F_EXCH -.->|"cik_for (cached)"| M_RES
    T1 -.->|"ETF / Fund Radar"| F_MF
    F_EXCH -->|"normalized rows"| RANK
    F_EXCH -.->|"same URL (EdgarClient)"| SUCC_CIK
    RANK -->|"is_primary flags"| D_DIFF
    D_DIFF -->|"dry run (default)"| DRY_OUT
    D_DIFF -->|"ticker held by other"| CONF
    D_DIFF -->|"--apply (1 tx)"| DB_SM
    DB_SM -->|"on rename"| D_PIN
    DB_SM -->|"commit (no rename)"| CACHE_W
    D_PIN -->|"Yes (has bars)"| DB_PIN
    D_PIN -->|"No (follows/kept)"| CACHE_W
    DB_PIN -->|"commit (same tx)"| CACHE_W
    CACHE_W -->|"finished artifact"| ADM_CONF
    CACHE_W -.->|"cached map"| AUTO_AD
    DB_PIN -.->|"system:rename-pin"| AUTO_AD
    CONF -.->|"artifact conflicts"| ADM_CONF
    CACHE_W -->|"master + history"| CONS_ID
    CACHE_W -.->|"fund_tickers.refresh"| F_MF
    SUCC_CIK -.->|"possible_successor"| ADM_CONF
    SUCC_CIK -->|"steward confirm"| ADOPT_CIK
    ADM_CONF -->|"owed / review"| STEW_ACT
    ADOPT_CIK -->|"set_cik / lineage"| CONS_ID
    STEW_ACT -->|"write_rename / ack"| CONS_ID
    AUTO_AD -->|"system:auto-adopt"| CONS_ID
    CONS_ID -->|"no master row"| DROP
    F_MF -->|"on-the-fly resolve"| FUND_RES
    F_MF -->|"EdgarClient TTL"| FUND_RAD
```

## Steps

### 1. Triggers, Locks & Exchange File

Stage `S1`: daily_cron.sh · pipeline/populate_master.py · sec_tickers.py · master.resolve

- `T1` Refresh & Read Triggers (Weekly cron | Boot stale | CLI | Nightly | ETF), trigger.
  The entry points that read SEC's ticker files: the weekly cron schedule and boot catch-up, the operator CLI, nightly monitors (tape health, successor CIK, Fund Radar), interactive ETF holdings clicks and Discovery Net 3, the steward's ETF resolve (`master.resolve` -> `sec_tickers.cik_for`), and the operator's `pipeline.audit_identity` (`sec_tickers.load_all`).
  - Weekly cron (`backend/scripts/daily_cron.sh::master_refresh_loop`): fires `python -m pipeline.populate_master --live --apply --run-kind cron` on `MASTER_REFRESH_DOW` at `MASTER_REFRESH_AT` (container market TZ), bounded by `MASTER_REFRESH_TIMEOUT_S`. Retries exit 75 up to `MASTER_REFRESH_RETRIES` times every `MASTER_REFRESH_RETRY_S`; records `data/cron_steps/master_refresh.json` via `note_step` for Admin Issues (`pipeline/cron_steps.py`); runs `warm_dashboards` on exit 0; kill switch `MASTER_REFRESH=0`.
  - Boot catch-up: `master_refresh_loop` runs once at container start with `--if-stale-days` so a missed weekly run catches up automatically (quiet no-op before the first applied run or when the latest applied run is fresh).
  - Operator CLI: `python -m pipeline.populate_master` defaults to dry-run against the cached file; `--live` fetches SEC's current file; `--apply` writes under `DATA_TENANT_ID` (or `--tenant-id`).
  - Interactive & nightly fund paths: `GET /workbench/securities/{id}/etf-holdings` and Discovery Net 3 read `fund_tickers.resolve()`; `radar/funds.py` reads `company_tickers_mf.json` on its own `EdgarClient` key.
  - Cache-first company-file readers outside the refresh: the steward's `POST /workbench/securities/resolve-etf` (`master.resolve` -> `sec_tickers.cik_for`, live allowed) and `python -m pipeline.audit_identity` (`sec_tickers.load_all`, live only with `--live`). With live pulls on and no cached copy, each fetches the file and caches it (`_load_rows`).
  - Code: `backend/scripts/daily_cron.sh::master_refresh_loop`, `backend/pipeline/populate_master.py::main`, `backend/app/routers/workbench.py`, `backend/radar/funds.py`
  - Invariants: #11 Exact membership, #12 DATA tenant
- `G_LOCK` Window, Lock 5 & Pass Probe? (if_stale | window_bounds | lock 5 | pg_locks), decision.
  Enforces freshness skip (`--if-stale-days`) and `--apply` safety checks: refuses inside the nightly window, takes session advisory lock 5 (`LOCK_ID_MASTER_REFRESH`), and probes `pg_locks` for lock 1 without acquiring it.
  - Staleness check (`--if-stale-days`, the boot run passes 7): reads `latest_master_run()`, the newest applied artifact, a FAILED one included (`finished_only` is off). If none exists (first deploy) or `now - ran < if_stale_days`, prints one line and exits 0. It runs before the lock and window checks, on a dry run too.
  - Nightly window (`window_bounds` around `Settings.cron_run_at` using `onboard_window_before_min` / `onboard_window_after_min`): `--apply` refuses inside the window.
  - Job lock 5 (`pipeline.run_lock.acquire_job_lock(lock_id=LOCK_ID_MASTER_REFRESH)`): dedicated autocommit session try-lock prevents overlapping refreshes.
  - Call-of-record probe (`lock.call_of_record_holder()`): read-only `pg_locks` join on lock 1 (`LOCK_ID_CALL_OF_RECORD`). Never acquires lock 1 so a refresh can never cause a starting nightly pass to exit 75.
  - Dry runs (no `--apply`) skip all lock and window checks and open Postgres with `conn.read_only = True`.
  - Code: `backend/pipeline/populate_master.py::run`, `backend/pipeline/run_lock.py::acquire_job_lock`, `backend/pipeline/run_lock.py::LOCK_ID_MASTER_REFRESH`, `backend/pipeline/onboarding.py::window_bounds`
  - Invariants: #1 No lookahead
- `SKIP_REF` Exit 75 Refusal or Quiet Skip (0) (window | lock 5 busy | pass running | fresh), skip.
  Exits cleanly with zero database writes or cache changes. Refusals exit `75` (`EXIT_ALREADY_RUNNING`); fresh or uninitialized `--if-stale-days` runs exit `0`.
  - Exit `75` (`EX_TEMPFAIL`): returned when `--apply` hits the nightly window, another refresh holds lock 5, or a nightly pass / backfill holds lock 1. The cron loop retries exit 75 up to `MASTER_REFRESH_RETRIES` times.
  - Exit `0`: returned by `--if-stale-days` when no prior applied run exists yet or the newest applied run is still within the freshness threshold.
  - Not a skip, for contrast: exit `1` is a failed run (no cached file, a fetch or parse fault, a planning fault, or an apply rolled back whole). An `--apply` run then writes a `failed` artifact (`status`, `error`, `attention`, an `admin_line` naming the failure); the cron loop does not retry exit 1 or a timeout (124) and waits for the next week.
  - Code: `backend/pipeline/populate_master.py::run`, `backend/pipeline/run_lock.py::EXIT_ALREADY_RUNNING`
- `F_EXCH` Load company_tickers_exchange.json (sec_tickers (fetch/cache) · EdgarClient (successor_cik)), external.
  Represents SEC's operating-company table `{fields, data}` (`cik`, `name`, `ticker`, `exchange`), read by `sec_tickers.py` for master refreshes (live or cached) and independently by `successor_cik.py` via `EdgarClient`.
  - Refresh live (`--live`): `sec_tickers.fetch_raw()` acquires a slot from `sec_budget(LANE_INTERACTIVE)`, sends `ALPHADECK_USER_AGENT` to `Settings.sec_company_tickers_url`, validates `fields` and `data` lists, and keeps the payload in memory (never caches until DB commit succeeds).
  - Refresh cached (default): `sec_tickers.read_cached_raw()` reads `data/sec_cache/company_tickers_exchange.json` with zero network calls (`CacheMiss` fails the run with exit 1).
  - Normalization (`rows_from_raw` / `quadruples`): zero-pads `cik` to 10 digits (`010d`), upper-cases `ticker`, keeps per-instrument `exchange`, skips rows with missing CIK or ticker (exact allowlist, invariant #11), and preserves file order as the final primary tiebreak.
  - Nightly successor scan (`pipeline/successor_cik.py` -> `ingest/edgar/succession.py::fetch_ticker_map`): fetches the same SEC URL independently through `EdgarClient` under `files/company_tickers_exchange.json` (`RECURRING_CACHE_TTL_S`), separate from `sec_tickers.py`'s cache.
  - Other readers of the cached copy: the nightly tape guard (`cached_tickers_for_cik`, cache-only), `master.resolve` (`cik_for`) and `pipeline.audit_identity` (`load_all`). The last two fill a missing copy live when allowed, so the file on disk is not always the one the master was refreshed from.
  - Code: `backend/securities/sec_tickers.py::fetch_raw`, `backend/securities/sec_tickers.py::read_cached_raw`, `backend/securities/sec_tickers.py::rows_from_raw`, `backend/ingest/sec_budget.py`
  - Invariants: #11 Exact membership
- `M_RES` Steward ETF Resolve Inserts a Row (POST /workbench/securities/resolve-etf · master.resolve), process.
  Outside the weekly refresh, the steward's ETF resolve is the one route that adds a `security_master` row: an exact ticker already in the master is marked `etf` in place; an absent one is inserted with `cik` from the company file's exact ticker match (`sec_tickers.cik_for`), `NULL` when the file does not list it.
  - Route (`require_super_admin`, 403 for a plain user): exact `ids_for_tickers` lookup under `DATA_TENANT_ID`. A hit is re-marked `instrument_kind='etf'` (`mark_instrument_kind`), never re-inserted.
  - A miss calls `master.resolve(instrument_kind=ETF, allow_live=True)`: OpenFIGI names it (`figi.map_ticker`), `cik_for` reads the cached `company_tickers_exchange.json` (fetching and caching it when missing), and the row is inserted with `valid_from = market_today()`. A fund absent from the company file keeps `cik = NULL`; the trust CIK from `company_tickers_mf.json` is never written.
  - `master.resolve` never updates an existing row. The other inserts are reference or dev rows: `securities/benchmarks.seed_benchmarks` (benchmark ETFs, no CIK) and `pipeline/seed.py` (dev fixtures, off unless `ALPHADECK_SEED_ON_BOOT`).
  - Code: `backend/app/routers/workbench.py::resolve_etf`, `backend/securities/master.py::resolve`, `backend/securities/sec_tickers.py::cik_for`, `backend/securities/benchmarks.py::seed_benchmarks`
  - Invariants: #2 Attaches to a thesis, #11 Exact membership, #12 DATA tenant

### 2. Canonical Rank & Pure Master Plan

Stage `S2`: sec_tickers.flag_primaries · master_refresh.plan_refresh

- `RANK` Dedup & Canonical Primary Rank (flag_primaries · canonical_sort_key · line_form), process.
  `plan_refresh` first deduplicates `(cik, ticker)` defensively (and skips a row missing either), then `flag_primaries` flags exactly ONE canonical `is_primary = True` row per CIK using a four-part composite key so warrants, units, preferreds, and OTC foreign ordinaries never outrank the tradeable common/ADR line.
  - 1. Instrument class (`line_form`, sibling-relative): `plain` or `class` (`^[A-Z0-9]+[-.][A-OQSTVX-Z]$`) -> `0`; preferred (`-P[A-Z]*$`) -> `1`; derivative extending a sibling's stripped base ticker with `W`/`WS`/`WT` (warrant), `U`/`UN` (unit), or `R`/`RT` (right) -> `2`. A standalone ticker ending in `W` with no base sibling reads `plain`.
  - 2. Exchange rank: major venue (`Nasdaq`, `NYSE`, `CBOE`) -> `0`; `OTC` -> `1`; missing/other -> `2`.
  - 3. OTC F-ordinary demotion: `1` when `exchange == 'OTC'`, ticker ends in `F`, and at least one sibling does not end in `F` (ranks the US Y-ADR ahead of the F-ordinary).
  - 4. SEC file order (`file_index`): final tiebreak among equal-rank lines (such as dual-class common shares on the same venue).
  - Code: `backend/securities/sec_tickers.py::flag_primaries`, `backend/securities/sec_tickers.py::canonical_sort_key`, `backend/securities/sec_tickers.py::line_form`, `backend/securities/sec_tickers.py::class_base`
  - Invariants: #3 Deterministic triggers, #11 Exact membership
- `DRY_OUT` Print Dry-Run Plan (Exit 0) (conn.read_only=True · report_lines() · 0 writes), skip.
  When `--apply` is omitted, prints the complete plain-English plan (`report_lines`), rolls back the read-only connection, and exits 0 without touching the database, caches, or artifacts.
  - Reports counts of new companies, renames (highlighting live-basket rows and price-pin/follow actions), new classes, conflicts, primary-flag changes, identity updates, shared tickers, basket repoints, and stray duplicate primaries outside SEC's file.
  - Structurally cannot write because `populate_master._refresh` sets `conn.read_only = True` before calling `plan_refresh`.
  - Code: `backend/pipeline/populate_master.py::_refresh`, `backend/securities/master_refresh.py::MasterPlan.report_lines`
  - Invariants: #6 Explainability
- `D_DIFF` Plan Diff vs. security_master (plan_refresh() · in-place rename · sticky primacy), decision.
  Compares ranked SEC file rows against `security_master`, live baskets across ALL workspaces (`_live_basket_ids`), and priced rows (`_priced_ids`) to build a pure `MasterPlan`.
  - In-place rename (`KIND_RENAME`): when a known CIK's current primary ticker vanished from SEC's file, re-keys that row in place to the file's primary ticker (preserving `security_id` and all FK-linked facts), even if an empty same-CIK placeholder row holds the new ticker (placeholder stays non-primary, never deleted).
  - Sticky primacy (`_sticky`): while the company's current row is still listed in SEC's file, primacy moves to another line ONLY on structural grounds (class, venue, or F-ordinary rank), never on SEC file order alone.
  - New companies (`KIND_NEW_COMPANY`): inserted with the file's flags; if a non-basket row of another CIK holds the ticker, inserts anyway (invariant #9) and lists it as `shared`; if a live-basket row of another CIK holds the primary ticker, refuses the whole company as a conflict (protects successor-CIK Adopt).
  - New primary (`KIND_NEW_PRIMARY`): when the current row is still listed but SEC's rank moves primacy STRUCTURALLY to a ticker new to the CIK, that ticker is inserted as the primary and the old row is demoted (a conflict instead when another CIK holds it).
  - New classes (`KIND_NEW_CLASS`): inserted non-primary unless another CIK holds the ticker. CIKs no longer in SEC's file (delisted) are left untouched; vanished secondary primaries on listed CIKs are demoted.
  - Basket repoints: a live-basket member on the row its CIK resolves to today that will resolve to another row after the refresh is listed (`basket_repoints`); it re-points at its next Save.
  - Code: `backend/securities/master_refresh.py::plan_refresh`, `backend/securities/master_refresh.py::current_primary`, `backend/securities/master_refresh.py::_sticky`, `backend/securities/master_refresh.py::_plan_new_company`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred, #11 Exact membership, #12 DATA tenant
- `CONF` Surface Ticker-Reuse Conflicts (Conflict (rename | new_company | new_class | new_primary)), skip.
  Any rename, new class, new primary, or live-basket-colliding new company whose wanted ticker is held by another CIK (a `security_master` row of another CIK or of no CIK, or another CIK in SEC's file) is left unapplied and recorded with full holder evidence.
  - Captures every `Holder` (`cik`, `security_id`, `ticker`, `name`, `in_basket`, plus `listed_in_file` and `lists_ticker` snapshot from this run's SEC file).
  - Before writing the run artifact, `carry_conflicts()` carries `first_seen` and increments `refreshes_seen` from the newest finished run on `(kind, cik, ticker)`.
  - Each weekly refresh plans from scratch: a conflict clears on its own when the holder moves or SEC's file updates, while a rename blocked by a delisted CIK waits for steward review.
  - Code: `backend/securities/master_refresh.py::Conflict`, `backend/securities/master_refresh.py::Holder`, `backend/pipeline/populate_master.py::carry_conflicts`
  - Invariants: #6 Explainability, #10 Person decides, #11 Exact membership

### 3. Atomic Apply, Price Pin & Cache

Stage `S3`: master_refresh.apply_plan · security_ticker_history · data/master_runs/

- `DB_SM` Apply Master & Ticker History (apply_plan() · security_master · security_ticker_history), store.
  Writes renames, identity/flag updates, inserts, and any `system:rename-pin` rows in ONE Postgres transaction, appends rename pairs to `security_ticker_history`, enforces the one-primary-per-CIK invariant, and stamps `mark_changed` before `populate_master._refresh` commits once.
  - Renames (`write_rename`): updates `ticker`, `name`, `exchange`, `is_primary = TRUE`, `recorded_at = now()` with `WHERE ticker = old_ticker` drift guard (`RefreshConflict` rolls back whole run if row moved), and appends `(old_ticker, new_ticker, source='sec:company_tickers_exchange')` to append-only `security_ticker_history` (`no_update` trigger).
  - Updates & inserts: updates changed `name`/`exchange`/`is_primary` (demoting vanished duplicate primaries) and inserts new rows with `valid_from = market_today()`.
  - Post-write invariant guard: runs `duplicate_primaries(conn, ciks=plan.file_cik_set)` inside the transaction; any CIK with >1 primary raises `RefreshConflict` and rolls back everything.
  - Calls `mark_changed` on every inserted, updated, and renamed `security_id` so dashboard caches refresh.
  - Code: `backend/securities/master_refresh.py::apply_plan`, `backend/securities/master_refresh.py::write_rename`, `backend/securities/master_refresh.py::duplicate_primaries`, `backend/db/migrations/0066_security_ticker_history.sql`
  - Invariants: #6 Explainability, #11 Exact membership, #12 DATA tenant
- `D_PIN` Renamed Row Has Bars & No Pin? (stored_bars > 0 AND price_symbol IS NULL), decision.
  Guards existing price histories against silent series switches after an in-place ticker rename: only never-priced rows immediately follow the new ticker.
  - `price_symbol` already set -> `kept` (operator/steward or resolver override is never touched).
  - `stored_bars == 0` -> `follows` (no stored tape to protect; next price pass pulls under the new ticker).
  - `stored_bars > 0` and `price_symbol IS NULL` -> `pin` to `old_ticker` so the nightly rename probe can splice-verify the new ticker before switching.
  - Code: `backend/securities/master_refresh.py::Rename.pin`, `backend/securities/master_refresh.py::Rename.price_action`
  - Invariants: #1 No lookahead, #6 Explainability
- `DB_PIN` Write Rename Price Pin (pin_rename() -> price_symbol_change (system:rename-pin)), store.
  Inside the same apply transaction, pins `security_master.price_symbol` to the OLD ticker through the repair log (`price_feed_repo.apply_change`, basis `system:rename-pin`), keeping the change visible and undoable on Admin.
  - Appends an immutable `set` row to `price_symbol_change` recording `old_ticker`, `new_ticker`, `stored_bars`, and `source`.
  - Prevents the next price pass from pulling a different series whose overlap could silently re-version stored bars before splice verification.
  - Code: `backend/securities/master_refresh.py::pin_rename`, `backend/domain/price_feed_basis.py::BASIS_RENAME_PIN`, `backend/repositories/price_feed_repo.py::apply_change`
  - Invariants: #6 Explainability, WB#1 Reversibility
- `CACHE_W` Cache Files & Write Run Artifact (store_raw -> fund_tickers.refresh -> data/master_runs/), store.
  After Postgres commits, atomically caches the applied exchange file, runs a fail-open refresh of `company_tickers_mf.json`, and writes the JSON run artifact under `data/master_runs/`.
  - 1. `sec_tickers.store_raw(raw)` (`--live` only): writes temp file + `os.replace` to `data/sec_cache/company_tickers_exchange.json` so disk matches what was committed.
  - 2. `fund_tickers.refresh()` (`--live` only, fail-open): one live GET + atomic replace of `data/sec_cache/company_tickers_mf.json`; errors are recorded on `doc['funds']` and never fail the refresh.
  - 3. `_write_artifact` (fail-open, atomic): writes `data/master_runs/<YYYYMMDDTHHMMSSZ>.json` with `counts`, `written`, `plan` (with carried `conflicts`), `admin_line`, and `attention`.
  - Code: `backend/pipeline/populate_master.py::_refresh`, `backend/securities/sec_tickers.py::store_raw`, `backend/securities/fund_tickers.py::refresh`, `backend/pipeline/populate_master.py::_write_artifact`
  - Invariants: #6 Explainability

### 4. Steward Conflicts & Nightly Monitors

Stage `S4`: company_list_conflicts · admin_company_list · rename_probe · successor_cik

- `SUCC_CIK` Successor-CIK & Predecessor Scan (pipeline/successor_cik.py · files/company_tickers_exchange.json), process.
  Runs nightly over ingested basket members, lazily fetching `company_tickers_exchange.json` via `EdgarClient` (`files/company_tickers_exchange.json`, `RECURRING_CACHE_TTL_S`) to detect CIK re-registrations and unlinked successor issuers.
  - Successor CIK rule (`successor_ciks`): flags a member when its stored CIK lists `edgar_tickers == ()` AND SEC's ticker map assigns its `ticker` or `price_symbol` to a DIFFERENT CIK. Recommends when exactly one candidate exists.
  - Predecessor link rule: flags a member whose own submissions list an `8-K12B`/`8-K12G3`/`8-K15D5` succession report with no linked predecessor in `cik_lineage`, recommending a unique sibling master row whose CIK is absent from SEC's ticker map.
  - Relevance quiet rules (on pass `asof`): quiets reports older than `predecessor_link_relevance_days` (`stale_report`) or CIKs with prior periodic filings (`own_history`), while keeping `wrong_direction` (Form 15/25 after succession without carry-on reporting + listed ticker) loud.
  - Pending recommendations only (invariant #10); pages once via carried keys (`carried_successors`). The rows show on Admin > Prices & splits > Price feed repairs; a company-list conflict on the successor's CIK reads `possible_successor`.
  - Live passes only: a `--no-live` pass does not scan. The scan opens its master connection read-only and fetches the map lazily, so a night with no member to judge makes no request.
  - Code: `backend/pipeline/successor_cik.py::run_successor_scan`, `backend/pipeline/successor_cik.py::successor_ciks`, `backend/ingest/edgar/succession.py::fetch_ticker_map`, `backend/ingest/edgar/succession.py::parse_ticker_map`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #10 Person decides, #11 Exact membership
- `ADM_CONF` Admin Company-List Conflicts (company_list_conflicts.py · 6 exact readings · owed vs quiet), ui.
  Powers `GET /admin/status` (`master_refresh`) and Admin > Prices & splits > Company list conflicts by overlaying the newest FINISHED run artifact with live DB state, successor-scan state, and steward decisions.
  - Reads `latest_finished_master_run()` so a failed refresh never hides standing conflicts (names the prior date in `conflicts_from`).
  - Live overlay (read-only): current `ticker`/`cik`, live card count across all workspaces (counted, never named), last stored EOD bar, successor state, active acknowledgments, and standing steward renames.
  - Six deterministic display readings (first match wins, invariant #11): `possible_successor`, `holder_renamed_away`, `listed_twice`, `held_by_basket_row`, `held_by_delisted_row`, `held`.
  - Owed (`owed = touches_basket and ack is None and renamed is None`): loud only when owed or when the newest run failed (WB#3); non-basket and acted rows sit visible in the quiet fold (WB#2).
  - Code: `backend/app/company_list_conflicts.py::conflicts_out`, `backend/app/company_list_conflicts.py::_reading`, `backend/app/company_list_conflicts.py::rename_refusal`, `backend/app/routers/admin.py::_master_refresh_out`
  - Invariants: #6 Explainability, #11 Exact membership, WB#2 Keep it visible, WB#3 Honest loudness
- `AUTO_AD` Tape Health & Rename Auto-Adopt (cached_tickers_for_cik · rename_probe.run_auto_adopt), process.
  Uses the cached exchange file as a zero-network rename guard during nightly tape classification, and automatically adopts a pinned rename's new SEC ticker once the splice proves exact continuity.
  - Rename guard (`ingest_thesis.py` -> `sec_tickers.cached_tickers_for_cik`): cache-only dict memoized per `(path, mtime_ns)`. In `tape_health.classify_stop`, if SEC's cached map lists a different symbol for the CIK, a stopped tape stays a loud `renamed` repair row instead of being silenced as `closed`.
  - Strict auto-adopt (`rename_probe.run_auto_adopt`): inspects ONLY names carrying a standing `system:rename-pin` never auto-adopted before. Adopts `master.ticker` via `price_feed_repo.apply_change(basis='system:auto-adopt')` ONLY when the splice has `>= AUTO_ADOPT_MIN_OVERLAP` shared sessions and median ratio reads `x1.000`.
  - Anything short of the strict splice stays a pending recommendation on Admin; a steward-undone auto-adopt (`POST /admin/price-feed/changes/{change_id}/undo`) is never re-applied automatically.
  - Code: `backend/securities/sec_tickers.py::cached_tickers_for_cik`, `backend/pipeline/tape_health.py::classify_stop`, `backend/pipeline/rename_probe.py::run_auto_adopt`, `backend/pipeline/rename_probe.py::AUTO_ADOPT_MIN_OVERLAP`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #9 Recall is sacred, WB#1 Reversibility
- `ADOPT_CIK` CIK Adopt & Predecessor Link (/admin/price-feed/{id}/adopt-cik · master.set_cik · lineage), process.
  Steward endpoints (`require_super_admin`) re-point `security_master.cik` in place for a recommended successor issuer or link a predecessor CIK into `cik_lineage`, each with an exact verbatim Undo.
  - Adopt successor CIK (`POST /admin/price-feed/{id}/adopt-cik` -> `cik_change_repo.adopt`): locks row `FOR UPDATE`, verifies drift against `expected_cik` and no duplicate CIK row, runs `master.set_cik` + `master.enrich` + `master.set_name` (0 network), and appends `security_cik_change` (`prior_values`/`new_values`). `populate_master` never re-keys a CIK.
  - Undo CIK adopt (`POST /admin/price-feed/cik-changes/{id}/undo`): restores all `CIK_IDENTITY_COLUMNS` verbatim (`master.restore_cik_identity`) if standing and unchanged (WB#1).
  - Predecessor link (`POST /admin/price-feed/{id}/link-predecessor`, `/predecessor-links/{id}/undo`, `/{id}/no-predecessor`, `/predecessor-acks/{id}/revoke`): appends `security_predecessor` or `predecessor_link_ack` without altering `security_master`.
  - Code: `backend/app/routers/admin_price_feed.py`, `backend/repositories/cik_change_repo.py::adopt`, `backend/securities/master.py::set_cik`, `backend/securities/cik_lineage.py`
  - Invariants: #10 Person decides, #11 Exact membership, WB#1 Reversibility
- `STEW_ACT` Acknowledge or Apply Rename (routers/admin_company_list.py · company_list_repo), process.
  Steward routes (`require_super_admin`) act on company-list conflicts by `ack_key` (409 if stale): either flag as seen (`company_list_conflict_ack`) or apply a delisted-holder rename (`security_ticker_change`) with exact Undo.
  - Acknowledge / Revoke (`POST /admin/company-list/conflicts/acknowledge`, `/acks/{id}/revoke`): appends reasoned flag to `company_list_conflict_ack` under a per-key advisory xact lock; never edits `security_master`. Offered only on owed rows; a changed holder changes `ack_key` and reopens the conflict.
  - Apply rename (`POST /admin/company-list/conflicts/rename`): offered ONLY on `held_by_delisted_row` renames when our row and every holder stayed put and no holder has a bar within `tape_stale_days`. Takes transaction try-lock on `LOCK_ID_MASTER_REFRESH` + `FOR UPDATE` on our row and holders, calls `master_refresh.write_rename` & `pin_rename`, and appends `security_ticker_change` (holder row is never touched).
  - Undo rename (`POST /admin/company-list/conflicts/renames/{id}/undo`): refuses if a later rename or price change stands or master values drifted; undoes price pin via `price_feed_repo.undo_change`, restores `TICKER_IDENTITY_COLUMNS` verbatim, appends reverse `security_ticker_history` row (`steward:undo-rename`), and logs `undo`.
  - Code: `backend/app/routers/admin_company_list.py`, `backend/repositories/company_list_repo.py::acknowledge`, `backend/repositories/company_list_repo.py::apply_rename`, `backend/repositories/company_list_repo.py::undo_rename`
  - Invariants: #10 Person decides, WB#1 Reversibility, WB#2 Keep it visible

### 5. Fund Ticker File & Downstream Consumers

Stage `S5`: fund_tickers.py · radar/funds.py · master.py · coherence.py · pick_list.py · the exact binds

- `CONS_ID` Universe Resolution, Search, Coherence & Split Matching (ids_for_ciks · canonicalize_ids · search(include_former) · coherence · pick_list · detect_splits), ui.
  Every identity consumer reads `security_master` and `security_ticker_history` from `DATA_TENANT_ID` so CIK lookups stay canonical, former tickers remain searchable, basket saves align renames, and split matching spans ticker changes.
  - Canonical CIK resolution (`master.ids_for_ciks`, `all_cik_primary_ids`, `canonicalize_ids`): picks `is_primary DESC NULLS LAST, recorded_at DESC, id`. A ticker resolves by exact match (`ids_for_tickers`: the newest row per ticker, `recorded_at DESC, id`), never through the primary flag. `pipeline/daily.py` and `audit_identity.py` warn on `master.primary_flag_gaps` when multi-row CIKs carry zero flags; `audit_identity.audit_draft_runs` also reads `sec_tickers.load_all` for `LABEL_DRIFT`.
  - Former-ticker search & lookup: `master.search(include_former=True, ranked=True)` (`GET /workbench/securities`), `GET /dashboards/ticker-lookup/resolve?former=true`, and `ticker_lookup.read_former_tickers` resolve renamed companies from `security_ticker_history`. Both read master rows only: a ticker with no row (current or former) finds nothing in the search and is a 404 in Ticker Lookup.
  - Identity coherence (`securities/coherence.py`): promote classifies a basket label matching `security_ticker_history.old_ticker` as `CoherenceKind.RENAMED` (alignable on Save, not cross-company drift).
  - Multi-line labels (`workbench/pick_list.py`) use `sec_tickers.line_form` and `class_base`; price/split readers (`ingest_thesis.py`, `detect_splits.py`, `backfill_splits.py`, `split_history.py`) consume `price_symbol` and `security_ticker_history` across ticker changes.
  - Code: `backend/securities/master.py::ids_for_ciks`, `backend/securities/master.py::search`, `backend/securities/coherence.py::classify_members`, `backend/workbench/pick_list.py`, `backend/pipeline/detect_splits.py::former_tickers`
  - Invariants: #6 Explainability, #9 Recall is sacred, #11 Exact membership, #12 DATA tenant
- `F_MF` SEC company_tickers_mf.json ({cik, seriesId, classId, symbol} · sec_cache & EdgarClient), external.
  SEC's mutual-fund and ETF table mapping fund symbols to trust CIK, `seriesId`, and `classId` (`Settings.sec_company_tickers_mf_url`). Consumed through two independent cache paths under the shared SEC budget.
  - Path A (`securities/fund_tickers.py`): caches raw payload at `data/sec_cache/company_tickers_mf.json`, updated atomically at the fail-open tail of `populate_master --live --apply` (or fetched on first cache miss when `allow_live=True`).
  - Path B (`radar/funds.py`): fetches the same URL through `EdgarClient` under mutable cache key `fund-tickers/company_tickers_mf.json` (`RECURRING_CACHE_TTL_S`).
  - Exact mappings only (invariant #11): rows missing `cik`, `seriesId`, or `symbol` are skipped; `cik` zero-padded to 10 digits, `symbol` upper-cased.
  - Code: `backend/securities/fund_tickers.py::resolve`, `backend/securities/fund_tickers.py::refresh`, `backend/radar/funds.py::parse_sec_ticker_file`, `backend/radar/funds.py::SEC_TICKER_CACHE_KEY`
  - Invariants: #11 Exact membership
- `FUND_RES` Fund Identity Resolution & N-PORT (fund_tickers.resolve() -> FundIdentity(trust_cik, series_id)), process.
  Resolves an ETF symbol on the fly to `FundIdentity(trust_cik, series_id, class_id)` for N-PORT holdings pulls without ever writing `trust_cik` to `security_master.cik`.
  - Locked boundary: the trust CIK is never written to `security_master.cik`, because extraction and companyfacts key on operating-company `cik`, and multiple ETFs share one trust CIK (only `seriesId` distinguishes their N-PORT filings). A fund row the steward's ETF resolve creates takes `cik` from the company file only, so a fund absent from it stays `cik = NULL`.
  - Interactive Workbench (`GET /workbench/securities/{id}/etf-holdings`): plain users pass own-card check + `allowance_holdings_per_day` (stewards exempt); resolves `series_id`, fetches N-PORT via `browse-edgar` atom feed, verifies `report.series_id == ident.series_id`, maps CUSIPs via OpenFIGI, and computes basket overlap (response-only).
  - Discovery Net 3 (`workbench/discovery_v2.py`): resolves attached thematic ETFs via `fund_tickers.resolve()` to pull N-PORT constituents.
  - Code: `backend/securities/fund_tickers.py::FundIdentity`, `backend/app/routers/workbench.py`, `backend/workbench/discovery_v2.py`
  - Invariants: #6 Explainability, #9 Recall is sacred, #11 Exact membership
- `FUND_RAD` Fund Radar Symbol Leg (radar/funds.py::run_symbol_legs -> fact_fund_symbol), process.
  Matches newly registered fund `seriesId`s (`KIND_NEW` from daily index `N-1A`/`485APOS`/`485BPOS`) against `company_tickers_mf.json` and Nasdaq Trader ETF directories to record launch symbols.
  - Reads `company_tickers_mf.json` via `EdgarClient` under `fund-tickers/company_tickers_mf.json` (fail-open: records `symbols_skipped` on `CacheMiss` or appends `errors` on fetch/parse fault without blocking the Nasdaq leg).
  - Appends first-seen `(series_id, class_id, symbol, source='sec_ticker_file', night)` to `fact_fund_symbol` (`DATA_TENANT_ID`, dated by the first night observed because the symbol file carries no date, invariant #1).
  - Then checks Nasdaq Trader ETF files (`nasdaqtraded.txt`, `otherlisted.txt`, `ETF=Y`, `Test Issue=N`) to record `source='nasdaq_directory'` live listings. Display-only; never imports `calls/`.
  - Code: `backend/radar/funds.py::run_symbol_legs`, `backend/radar/funds.py::parse_sec_ticker_file`, `backend/radar/funds.py::parse_nasdaq_etf_symbols`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #9 Recall is sacred, #12 DATA tenant
- `DROP` A Name With No Master Row (ids_for_ciks / ids_for_tickers omit it · dropped or unresolved), skip.
  Every downstream bind looks a CIK or ticker up exactly in `security_master` (`ids_for_ciks`, `ids_for_tickers`), which omit a name with no row. Each step then either drops it or shows it as unresolved; none guesses a row (invariant #11), and a drop is a recall gap (invariant #9).
  - Dropped, uncounted: an EFTS filer CIK with no master row at the discovery bind (Build Studio Net 1 `_merge_efts_into_accum`, the legacy draft, the term probe). Owner: the SEC EFTS chart.
  - Never profiled: the business corpus profiles only master CIKs (`run_corpus_ingest`: `ids_for_ciks` on `--daily`, else `all_cik_primary_ids`), so Net 2 cannot surface an unmastered company. Owner: the SEC Daily Index chart.
  - Skipped in Discovery Net 4 (`_run_radar_nets`): a SPAC match CIK or a fund launch symbol with no master row adds no candidate; the radar rows themselves keep a `NULL` `security_id` and stay on `/radar`. Owner: the SEC Daily Index chart.
  - Shown, never dropped: an ETF holding with no master row lands in the `unresolved` bucket (Workbench holdings and Net 3, `etf_overlap.classify`; owner: the Form N-PORT chart), and a tail-sweep name in the Build Studio `unresolved` drawer.
  - Cannot be added: the Add-a-name search reads master rows only, Ticker Lookup and a plain user's fund attach (`POST /radar/funds/attach`) answer 404, and the promote refuses a `security_id` outside the master (404). A radar Send to Inbox keeps it as an `unresolved` candidate. Only the weekly refresh or the steward's ETF resolve creates the row.
  - Code: `backend/securities/master.py::ids_for_ciks`, `backend/securities/master.py::ids_for_tickers`, `backend/workbench/discovery_v2.py::_merge_efts_into_accum`, `backend/workbench/discovery_v2.py::_run_radar_nets`, `backend/pipeline/business_corpus.py::run_corpus_ingest`
  - Invariants: #9 Recall is sacred, #11 Exact membership

## Data extracted

| Source | Raw field | Stored column or target | Rules and notes | Node |
|---|---|---|---|---|
| company_tickers_exchange.json | cik | security_master.cik | Zero-padded to 10 digits (`010d`); rows missing `cik` or `ticker` are skipped (exact mappings only, invariant #11). | `F_EXCH` |
| company_tickers_exchange.json | ticker | security_master.ticker, security_ticker_history | Upper-cased; in-place renames preserve `security_id` and append `(old_ticker, new_ticker, source)` to `security_ticker_history`. | `DB_SM` |
| company_tickers_exchange.json | name, exchange | security_master.name, security_master.exchange | Per-instrument exchange (`Nasdaq`/`NYSE`/`CBOE`/`OTC`/`NULL`) is authoritative over company-level `submissions.exchanges[0]`. | `DB_SM` |
| company_tickers_exchange.json (derived) | Composite rank + file order | security_master.is_primary | `flag_primaries` sets exactly one `TRUE` per CIK in SEC's file (class > exchange > OTC F-ordinary > file order); sticky on file-order ties. | `RANK` |
| Master refresh rename guard | old_ticker, stored_bars | security_master.price_symbol, price_symbol_change | Renamed rows with stored bars and no `price_symbol` are pinned to `old_ticker` (`system:rename-pin`) until splice-verified (`system:auto-adopt`). | `DB_PIN` |
| Master refresh artifact | Conflict, Holder (listed_in_file, lists_ticker) | data/master_runs/&lt;started>.json | Atomic JSON artifact carrying `counts`, `written`, `plan`, and `first_seen`/`refreshes_seen` per conflict across finished runs. | `CACHE_W` |
| Steward conflict actions | ack_key, reason, prior_values, new_values | company_list_conflict_ack, security_ticker_change | Append-only (`no_update`) audit logs in `DATA_TENANT_ID` backing Acknowledge/Revoke and Apply rename/Undo (WB#1). | `STEW_ACT` |
| Successor-CIK scan & adopt | edgar_tickers == () + ticker-map CIK + 8-K12B/12G3 | security_master.cik, security_cik_change, security_predecessor, predecessor_link_ack | Nightly scan recommends only; steward Adopt updates `cik` in place (`master.set_cik`) with verbatim Undo; predecessor links extend `cik_lineage`. | `ADOPT_CIK` |
| company_tickers_exchange.json (cached) | ticker -> cik (exact match) | security_master.cik on a row master.resolve inserts | The steward's ETF resolve takes `cik` from the first exact ticker match in the cached file (`cik_for`); `NULL` when the file does not list the ticker. OpenFIGI supplies `name` and `figi`. | `M_RES` |
| company_tickers_mf.json | cik, seriesId, classId, symbol | On-the-fly FundIdentity (never security_master.cik) | Trust CIK is intentionally never written to `security_master.cik` so extraction/companyfacts are never pointed at a multi-series fund trust. | `FUND_RES` |
| company_tickers_mf.json + Nasdaq Trader | seriesId, classId, symbol (ETF=Y, Test Issue=N) | fact_fund_symbol (DATA_TENANT_ID) | Fund Radar matches `KIND_NEW` fund series and dates each symbol by the first night observed (`source='sec_ticker_file'` / `'nasdaq_directory'`, invariant #1). | `FUND_RAD` |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob | Node |
|---|---|---|---|---|---|
| 1. Fetch | Boot catch-up staleness skip | `--if-stale-days` set AND (no applied run on record OR `now - ran < if_stale_days`, where the newest applied run may be a failed one) | Print one line and exit 0 (no lock, no fetch, no write) | --if-stale-days (daily_cron.sh) | `G_LOCK` |
| 1. Fetch | Apply window & lock guards | `--apply` inside nightly window, OR lock 5 (`LOCK_ID_MASTER_REFRESH`) busy, OR lock 1 held in `pg_locks` | Refuse with exit 75 (`EXIT_ALREADY_RUNNING`); nothing written; cron retries hourly | cron_run_at, onboard_window_before_min, onboard_window_after_min | `G_LOCK` |
| 2. Plan | Canonical primary composite rank | Multi-row CIK in `company_tickers_exchange.json` | Min of `(class_rank, exchange_rank, otc_f_ordinary, file_index)` wins `is_primary = True` | Fixed (sec_tickers.canonical_sort_key) | `RANK` |
| 2. Plan | Sticky primacy on file-order tie | Current primary row still in SEC's file AND structural rank `(class, exchange, F-ordinary)` ties or beats file's pick | Keep current row primary; insert any new sibling non-primary (`KIND_NEW_CLASS`) | Fixed (master_refresh._sticky) | `D_DIFF` |
| 2. Plan | Ticker-reuse conflict rule | Wanted ticker held by a row of another (or no) CIK or another CIK in SEC's file (rename, new class, new primary); for a new company, a live-basket row of another CIK holding its primary ticker | Leave unapplied, record `Conflict` with `holders[]`; non-basket new-company overlap inserts as `shared` (invariant #9) | Fixed (master_refresh.plan_refresh) | `CONF` |
| 2. Plan | Vanished CIK preservation | CIK no longer present in SEC's file (delisted) | Leave row untouched (never deleted, never re-flagged) | Fixed (master_refresh.plan_refresh) | `D_DIFF` |
| 3. Apply | Transaction drift & duplicate-primary guard | Renamed row no longer holds `old_ticker` OR any file CIK ends with >1 `is_primary` row | Raise `RefreshConflict` and roll back entire refresh transaction (0 rows written) | Fixed (master_refresh.apply_plan) | `DB_SM` |
| 3. Apply | Rename price-feed pin rule | Renamed row has `stored_bars > 0` AND `price_symbol IS NULL` | Pin `price_symbol` to `old_ticker` (`system:rename-pin`); else `follows` (0 bars) or `kept` (already set) | Fixed (Rename.pin) | `D_PIN` |
| 3. Apply | Fail-open cache & fund tail | Post-commit disk cache write or `fund_tickers.refresh()` fails | Log one line (and record `doc['funds']` error) without failing the committed master refresh | Fixed (populate_master._refresh) | `CACHE_W` |
| 4. Monitor | Tape-health rename guard | Stopped price tape has a CIK whose cached ticker map lists a different symbol | Keep row as loud `renamed` repair row instead of silencing it as `closed` | Fixed (cached_tickers_for_cik, classify_stop) | `AUTO_AD` |
| 4. Monitor | Strict splice auto-adopt | Standing `system:rename-pin`, never auto-adopted before, `overlap >= AUTO_ADOPT_MIN_OVERLAP`, median ratio reads `x1.000` on `master.ticker` | Adopt `master.ticker` (`system:auto-adopt`, undoable); else leave recommendation on Admin | AUTO_ADOPT_MIN_OVERLAP (rename_probe.py) | `AUTO_AD` |
| 4. Steward | Steward Apply rename eligibility | Reading is `held_by_delisted_row`, live overlay OK, our row & holders unmoved, no holder bar within `tape_stale_days` | Offer & execute `apply_rename` under lock 5 + `FOR UPDATE`; else refuse with HTTP 409 | Settings.tape_stale_days | `STEW_ACT` |
| 4. Monitor | Successor-CIK & predecessor relevance | Stored CIK lists `()` + map assigns symbol to other CIK; or `8-K12B`/`12G3` without linked predecessor | Emit pending recommendation; quiet stale reports (> relevance window) or CIKs with prior periodic history; `wrong_direction` stays loud | Settings.predecessor_link_relevance_days | `SUCC_CIK` |
| 1. Fetch | Steward ETF resolve | The typed ticker has no master row (an exact `ids_for_tickers` miss) | Insert one `etf` row through `master.resolve` (`cik` from `cik_for`, else `NULL`); a hit is re-marked `etf` in place, never re-inserted | Fixed (resolve_etf, require_super_admin) | `M_RES` |
| 5. Reads | Exact bind downstream | A CIK or ticker has no `security_master` row | Omitted by `ids_for_ciks` / `ids_for_tickers`: dropped (EFTS bind, Net 4, the corpus) or shown as unresolved (ETF holdings, tail-sweep); never guessed | Fixed (invariant #11) | `DROP` |
| 5. Funds | On-the-fly fund identity boundary | Fund symbol lookup via `fund_tickers.resolve()` | Return `FundIdentity(trust_cik, series_id, class_id)` in memory; never write `trust_cik` into `security_master.cik` | Fixed (ETF sleeve boundary) | `FUND_RES` |

## Trace scenarios

1. Clean Weekly Refresh (New Companies & Classes) (ok): Weekly cron or CLI `--live --apply` acquires lock 5, verifies no pass holds lock 1, ranks primaries, inserts new companies and non-primary classes in one transaction, caches the exchange file, refreshes the fund file fail-open, and exposes updated rows to universe readers.
   Path: `T1 [populate_master] -> G_LOCK [Yes / dry-run] -> F_EXCH [normalized rows] -> RANK [is_primary flags] -> D_DIFF [--apply (1 tx)] -> DB_SM [commit (no rename)] -> CACHE_W [fund_tickers.refresh] -> F_MF -> CONS_ID`
2. In-Place Rename -> Price Pin -> Auto-Adopt (ok): A listed CIK drops its old primary ticker for a new one: `apply_plan` updates `security_master` in place (preserving `security_id`), logs `security_ticker_history`, pins `price_symbol` to the old ticker (`system:rename-pin`), and once the old tape stops, the nightly rename probe auto-adopts the new ticker on an `AUTO_ADOPT_MIN_OVERLAP` x1.000 splice.
   Path: `T1 [populate_master] -> G_LOCK [Yes / dry-run] -> F_EXCH [normalized rows] -> RANK [is_primary flags] -> D_DIFF [--apply (1 tx)] -> DB_SM [on rename] -> D_PIN [Yes (has bars)] -> DB_PIN [commit (same tx)] -> CACHE_W [cached map] -> AUTO_AD [system:auto-adopt] -> CONS_ID`
3. Ticker-Reuse Conflict -> Steward Apply Rename (warn): Another CIK's delisted master row already holds the wanted ticker: the refresh leaves the conflict unapplied in `data/master_runs/`, Admin overlays live state (`held_by_delisted_row`), and the steward confirms Apply rename (with exact Undo) under lock 5 + `FOR UPDATE`.
   Path: `T1 [populate_master] -> G_LOCK [Yes / dry-run] -> F_EXCH [normalized rows] -> RANK [is_primary flags] -> D_DIFF [ticker held by other] -> CONF [artifact conflicts] -> ADM_CONF [owed / review] -> STEW_ACT [write_rename / ack] -> CONS_ID`
4. Nightly Successor-CIK Scan -> Steward Adopt (warn): A company re-registers under a new CIK and keeps its ticker: the nightly scan reads `company_tickers_exchange.json` via `EdgarClient`, flags the dead CIK (`edgar_tickers == ()`) mapped to the new CIK, lists the row on Admin's Price feed repairs (a company-list conflict on the new CIK reads `possible_successor`), and the steward ratifies `master.set_cik` in place.
   Path: `F_EXCH [same URL (EdgarClient)] -> SUCC_CIK [possible_successor] -> ADM_CONF -> ADOPT_CIK [set_cik / lineage] -> CONS_ID`
5. Default Dry-Run Plan (Read-Only) (warn): Running `python -m pipeline.populate_master` without `--apply` skips locks, opens a read-only Postgres connection, computes the full `MasterPlan`, prints `report_lines()`, and exits 0 with zero writes.
   Path: `T1 [populate_master] -> G_LOCK [Yes / dry-run] -> F_EXCH [normalized rows] -> RANK [is_primary flags] -> D_DIFF [dry run (default)] -> DRY_OUT`
6. Nightly Window / Lock Refusal (Exit 75) (drop): An `--apply` run inside the nightly window, while another refresh holds lock 5, or while a pass holds lock 1 refuses immediately with exit 75 (`EXIT_ALREADY_RUNNING`) and writes nothing; the weekly cron run retries every `MASTER_REFRESH_RETRY_S` (an hour by default), at most `MASTER_REFRESH_RETRIES` times; the boot catch-up run is not retried.
   Path: `T1 [populate_master] -> G_LOCK [No (exit 75 / fresh)] -> SKIP_REF`
7. Fund Resolution & Radar (company_tickers_mf.json) (ok): ETF holdings clicks and Discovery Net 3 resolve `FundIdentity(trust_cik, series_id, class_id)` on the fly from `company_tickers_mf.json` without writing a trust CIK to `security_master`, while Fund Radar reads the same file via `EdgarClient` to record new fund symbols in `fact_fund_symbol`.
   Path: `T1 [ETF / Fund Radar] -> F_MF [on-the-fly resolve] -> FUND_RES -> FUND_RAD`
8. Steward ETF Resolve (A Row Outside the Refresh) (ok): The steward types a fund ticker the master lacks: `master.resolve` names it through OpenFIGI, looks its CIK up in the cached company file (`cik_for`, `NULL` when the file does not list it) and inserts an `etf` row under `DATA_TENANT_ID`; from then on every exact bind finds it.
   Path: `T1 -> F_EXCH [cik_for (cached)] -> M_RES`
9. A Company With No Master Row Downstream (drop): A company SEC's company file does not list (and no steward resolve added) has no `security_master` row: discovery drops its EFTS CIK uncounted, the corpus never profiles it, the radar nets skip it, ETF holdings and the tail-sweep show it as unresolved, and search, Ticker Lookup and the promote cannot reach it.
   Path: `CONS_ID [no master row] -> DROP`

## Who can do what

| Entry point, route, or CLI | Who | Enforced by |
|---|---|---|
| Weekly `master_refresh_loop` and boot `--if-stale-days` catch-up | Machine (cron sidecar) | `backend/scripts/daily_cron.sh`, window check, lock 5 (`LOCK_ID_MASTER_REFRESH`), `pg_locks` probe of lock 1; records `data/cron_steps/master_refresh.json` via `note_step` for Admin Issues (`pipeline/cron_steps.py`) |
| Nightly `cached_tickers_for_cik`, `run_auto_adopt`, `run_successor_scan`, and `run_fund_radar` | Machine (cron sidecar) | `pipeline/daily.py`, read-only DB connection in `successor_cik.py`, strict splice checks in `rename_probe.py` |
| `python -m pipeline.populate_master` (`--live`, `--apply`, `--tenant-id`, `--run-kind`, `--if-stale-days`) and `python -m pipeline.fund_radar` | Operator (or cron sidecar) | `populate_master`: dry run by default (`conn.read_only=True`), `--apply` enforces window, lock 5, and lock 1 probe (exit 75 if busy); `fund_radar`: live by default (`--no-live` cache-only) |
| `POST /admin/company-list/conflicts/acknowledge`, `/acks/{ack_id}/revoke`, `/rename`, `/renames/{change_id}/undo` | Steward | `require_super_admin` (`app/main.py`, `tests/app/test_auth_gate.py`), `ack_key` match (409), lock 5 try-lock + `FOR UPDATE`, `tests/app/test_admin_company_list_actions.py` |
| `POST /admin/price-feed/changes/{change_id}/undo`, `/{security_id}/adopt-cik`, `/cik-changes/{change_id}/undo`, `/{security_id}/link-predecessor`, `/predecessor-links/{link_id}/undo`, `/{security_id}/no-predecessor`, `/predecessor-acks/{ack_id}/revoke` | Steward | `require_super_admin` (`app/main.py`, `tests/app/test_auth_gate.py`), `FOR UPDATE` row locks, `tests/app/test_admin_successor_cik_api.py` and `tests/app/test_admin_predecessor_link_api.py` |
| `GET /workbench/securities/{security_id}/etf-holdings` | Anyone signed in (role-split) | `require_user`; plain users pass own-card check and `allowance_holdings_per_day` (429 when spent); stewards exempt |
| `POST /workbench/securities/resolve-etf` | Steward | `require_super_admin` on the route (403 for a plain user); inserts or re-marks a `security_master` row under `DATA_TENANT_ID`; live OpenFIGI and SEC reads only on this click |
| `GET /workbench/securities`, `GET /dashboards/ticker-lookup/resolve`, `GET /radar/funds` | Anyone signed in | `require_user`; read-only lookups over `DATA_TENANT_ID` (`security_master`, `security_ticker_history`, and `fact_fund_symbol`) |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_USER_AGENT`, `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_CRON_AT`, `ALPHADECK_MARKET_TZ`, `ALPHADECK_PREDECESSOR_LINK_RELEVANCE_DAYS` | `backend/domain/settings.py` | Yes (API and cron) |
| `ALPHADECK_ALLOWANCE_HOLDINGS_PER_DAY` | `backend/domain/settings.py` | Yes (API only) |
| `ALPHADECK_MASTER_REFRESH`, `ALPHADECK_MASTER_REFRESH_DOW`, `ALPHADECK_MASTER_REFRESH_AT`, `ALPHADECK_MASTER_REFRESH_TIMEOUT_S` | `docker-compose.yml` -> `backend/scripts/daily_cron.sh` (`MASTER_REFRESH*`) | Yes (cron only) |
| `MASTER_REFRESH_RETRY_S`, `MASTER_REFRESH_RETRIES` | `backend/scripts/daily_cron.sh` | No (script defaults) |
| `ALPHADECK_SEC_COMPANY_TICKERS_URL`, `ALPHADECK_SEC_COMPANY_TICKERS_MF_URL`, `ALPHADECK_HTTP_TIMEOUT_S`, `ALPHADECK_TAPE_STALE_DAYS`, `ALPHADECK_ONBOARD_WINDOW_BEFORE_MIN`, `ALPHADECK_ONBOARD_WINDOW_AFTER_MIN` | `backend/domain/settings.py` | No |

## Known limits

- `sec_tickers.line_form` infers instrument type strictly from SEC's ticker conventions (the file names no instrument type), so a plain-ticker preferred, ETN, or tracking stock without `-P` or a sibling base suffix reads as `plain` (rank 0).
- Dual-class issuers listed on the same major exchange tie on structural rank and fall back to SEC file order (governance-primary rather than necessarily highest-liquidity class); primacy stays sticky on ties while the existing row remains listed.
- `company_tickers_exchange.json` and `company_tickers_mf.json` carry no effective dates: ticker renames are recorded at `seen_at = now()` when the refresh runs, and Fund Radar dates newly observed symbols by the first night seen.
- A newly launched ETF absent from `data/sec_cache/company_tickers_mf.json` does not resolve via `fund_tickers.resolve()` until the weekly `populate_master --live --apply` tail refreshes the cache (or the cache file is removed so the next live resolve re-pulls it).
- `populate_master` never re-keys `security_master.cik`: a company that re-registers under a new CIK and keeps its ticker requires the nightly successor-CIK scan and an explicit steward Adopt (`master.set_cik`).
- A ticker-reuse conflict blocked by a delisted CIK never clears automatically on subsequent refreshes: each refresh lists it again. An acknowledgment only moves it to the quiet fold (still listed, with Revoke); a steward Apply rename (when eligible) clears it at the next refresh.
- The boot catch-up (`--if-stale-days 7`) measures from the newest APPLIED artifact, a failed one included, so a refresh that failed within the week suppresses the catch-up until the next scheduled run.
- The cached `company_tickers_exchange.json` has writers besides the refresh: `cik_for` and `load_all` fetch and cache it when it is missing and live pulls are on (`_load_rows`), so on a fresh box the cached copy can predate any applied refresh.
- A company with no `security_master` row is invisible to every exact bind: discovery drops its EFTS CIK uncounted, the corpus never profiles it and the radar nets skip it. Only the weekly refresh (from SEC's company file) or the steward's ETF resolve creates the row; there is no other path for a plain user.
- Two independent caches hold `company_tickers_mf.json` (`data/sec_cache/company_tickers_mf.json` for `fund_tickers.py` and `EdgarClient`'s `fund-tickers/company_tickers_mf.json` for `radar/funds.py`), and `pipeline/successor_cik.py` reads `company_tickers_exchange.json` under `EdgarClient`'s `files/company_tickers_exchange.json` rather than `sec_tickers.py`'s cache.

## Related

- Interactive flowchart: [sec-ticker-files.html](./sec-ticker-files.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Downstream charts: [sec-efts.md](./sec-efts.md) (the EFTS discovery bind), [daily-index.md](./daily-index.md) (the business corpus and the radar nets), [form-nport.md](./form-nport.md) (ETF holdings and their unresolved bucket), [submissions-json.md](./submissions-json.md) (the filing legs a master row feeds), [form-25-and-15.md](./form-25-and-15.md) (tape health, which reads the cached ticker map)
- Owning repo docs: `docs/DATA_SOURCES.md`, `docs/ADMIN.md`, `docs/FEED_MONITORS.md`, `docs/CRON_SIDECAR.md`, `docs/FUND_RADAR.md`, `docs/DISCOVERY.md`, `docs/INVARIANTS.md`
