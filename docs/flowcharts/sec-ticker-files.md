# SEC ticker files processing flowchart

> **Code changed since last check** (verified 2026-12-29). Changed since then: `backend/securities/master.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

End-to-end processing of SEC's two published ticker files: `company_tickers_exchange.json` (operating companies with per-instrument exchange) and `company_tickers_mf.json` (mutual funds and ETFs keyed by trust CIK and series ID). The machine runs the weekly company-list refresh, boot catch-up, nightly tape-health rename guard, rename auto-adoption, successor-CIK scan, and Fund Radar symbol leg; the operator runs dry-run plans or manual `--live --apply` refreshes; the steward curates ticker-reuse conflicts, successor-CIK adopts, and predecessor links on Admin; plain users search former tickers, view canonical securities, and trigger on-the-fly ETF holdings resolution. Identity writes never enter a fact table or feed a call detector (invariant #3). Read this companion alongside the interactive visual flowchart in [sec-ticker-files.html](./sec-ticker-files.html) and the owning docs (`docs/DATA_SOURCES.md`, `docs/ADMIN.md`, `docs/FEED_MONITORS.md`, `docs/CRON_SIDECAR.md`, `docs/FUND_RADAR.md`, `docs/DISCOVERY.md`).

What depends on the security master: entity resolution is an exact allowlist (invariant #11), and `security_master` is the list. A name becomes a known security only when a row exists for it: the weekly refresh inserts every exact row of SEC's company file, and a steward's fund attach (`master.resolve`) is the only other route that inserts one (the benchmark and dev seeds aside). Every later step binds by exact CIK or ticker (`ids_for_ciks`, `ids_for_tickers`), so a company with no row is dropped or shown as unresolved where it is bound, never guessed. Dropped: an EFTS filer CIK at the discovery bind, counted on Build Studio's run report only ([sec-efts.md](./sec-efts.md)); a daily-index CIK the business corpus would profile, and a SPAC match or fund launch symbol in Discovery Net 4 ([daily-index.md](./daily-index.md)). Shown as unresolved: an ETF holding in Discovery Net 3 ([form-nport.md](./form-nport.md)). The filing legs ([submissions-json.md](./submissions-json.md)) read only members that already have a row. Search, Ticker Lookup and a manual add reach master rows only.

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [sec-ticker-files.html](./sec-ticker-files.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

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

## Path

- **1. Triggers, Locks & Exchange File** (daily_cron.sh · pipeline/populate_master.py · sec_tickers.py · master.resolve)
  - `T1` Refresh & Read Triggers: The entry points that read SEC's ticker files: the weekly cron schedule and boot catch-up, the operator CLI, nightly monitors (tape health, successor CIK, Fund Radar), interactive ETF holdings clicks and Discovery Net 3, the steward's ETF resolve (`master.resolve` -> `sec_tickers.cik_for`), and the operator's `pipeline.audit_identity` (`sec_tickers.load_all`).
  - `G_LOCK` Window, Lock 5 & Pass Probe?: Enforces freshness skip (`--if-stale-days`) and `--apply` safety checks: refuses inside the nightly window, takes session advisory lock 5 (`LOCK_ID_MASTER_REFRESH`), and probes `pg_locks` for lock 1 without acquiring it.
  - `SKIP_REF` Exit 75 Refusal or Quiet Skip (0): Exits cleanly with zero database writes or cache changes.
  - `F_EXCH` Load company_tickers_exchange.json: Represents SEC's operating-company table `{fields, data}` (`cik`, `name`, `ticker`, `exchange`), read by `sec_tickers.py` for master refreshes (live or cached) and independently by `successor_cik.py` via `EdgarClient`.
  - `M_RES` Steward Fund Attach Inserts a Row: Outside the weekly refresh, a steward's fund attach is the one route that adds a `security_master` row: an exact ticker already in the master is marked `etf` in place; an absent one is inserted with `cik` from the company file's exact ticker match (`sec_tickers.cik_for`), `NULL` when the file does not list it.
- **2. Canonical Rank & Pure Master Plan** (sec_tickers.flag_primaries · master_refresh.plan_refresh)
  - `RANK` Dedup & Canonical Primary Rank: `plan_refresh` first deduplicates `(cik, ticker)` defensively (and skips a row missing either), then `flag_primaries` flags exactly ONE canonical `is_primary = True` row per CIK using a four-part composite key so warrants, units, preferreds, and OTC foreign ordinaries never outrank the tradeable common/ADR line.
  - `DRY_OUT` Print Dry-Run Plan (Exit 0): When `--apply` is omitted, prints the complete plain-English plan (`report_lines`), rolls back the read-only connection, and exits 0 without touching the database, caches, or artifacts.
  - `D_DIFF` Plan Diff vs. security_master: Compares ranked SEC file rows against `security_master`, live baskets across ALL workspaces (`_live_basket_ids`), and priced rows (`_priced_ids`) to build a pure `MasterPlan`.
  - `CONF` Surface Ticker-Reuse Conflicts: Any rename, new class, new primary, or live-basket-colliding new company whose wanted ticker is held by another CIK (a `security_master` row of another CIK or of no CIK, or another CIK in SEC's file) is left unapplied and recorded with full holder evidence.
- **3. Atomic Apply, Price Pin & Cache** (master_refresh.apply_plan · security_ticker_history · data/master_runs/)
  - `DB_SM` Apply Master & Ticker History: Writes renames, identity/flag updates, inserts, and any `system:rename-pin` rows in ONE Postgres transaction, appends rename pairs to `security_ticker_history`, enforces the one-primary-per-CIK invariant, and stamps `mark_changed` before `populate_master._refresh` commits once.
  - `D_PIN` Renamed Row Has Bars & No Pin?: Guards existing price histories against silent series switches after an in-place ticker rename: only never-priced rows immediately follow the new ticker.
  - `DB_PIN` Write Rename Price Pin: Inside the same apply transaction, pins `security_master.price_symbol` to the OLD ticker through the repair log (`price_feed_repo.apply_change`, basis `system:rename-pin`), keeping the change visible and undoable on Admin.
  - `CACHE_W` Cache Files & Write Run Artifact: After Postgres commits, atomically caches the applied exchange file, runs a fail-open refresh of `company_tickers_mf.json`, and writes the JSON run artifact under `data/master_runs/`.
- **4. Steward Conflicts & Nightly Monitors** (company_list_conflicts · admin_company_list · rename_probe · successor_cik)
  - `SUCC_CIK` Successor-CIK & Predecessor Scan: Runs nightly over ingested basket members, lazily fetching `company_tickers_exchange.json` via `EdgarClient` (`files/company_tickers_exchange.json`, `RECURRING_CACHE_TTL_S`) to detect CIK re-registrations and unlinked successor issuers.
  - `ADM_CONF` Admin Company-List Conflicts: Powers `GET /admin/status` (`master_refresh`) and Admin > Prices & splits > Company list conflicts by overlaying the newest FINISHED run artifact with live DB state, successor-scan state, and steward decisions.
  - `AUTO_AD` Tape Health & Rename Auto-Adopt: Uses the cached exchange file as a zero-network rename guard during nightly tape classification, and automatically adopts a pinned rename's new SEC ticker once the splice proves exact continuity.
  - `ADOPT_CIK` CIK Adopt & Predecessor Link: Steward endpoints (`require_super_admin`) re-point `security_master.cik` in place for a recommended successor issuer or link a predecessor CIK into `cik_lineage`, each with an exact verbatim Undo.
  - `STEW_ACT` Acknowledge or Apply Rename: Steward routes (`require_super_admin`) act on company-list conflicts by `ack_key` (409 if stale): either flag as seen (`company_list_conflict_ack`) or apply a delisted-holder rename (`security_ticker_change`) with exact Undo.
- **5. Fund Ticker File & Downstream Consumers** (fund_tickers.py · radar/funds.py · master.py · coherence.py · the exact binds)
  - `CONS_ID` Universe Resolution, Search, Coherence & Split Matching: Every identity consumer reads `security_master` and `security_ticker_history` from `DATA_TENANT_ID` so CIK lookups stay canonical, former tickers remain searchable, basket saves align renames, and split matching spans ticker changes.
  - `F_MF` SEC company_tickers_mf.json: SEC's mutual-fund and ETF table mapping fund symbols to trust CIK, `seriesId`, and `classId` (`Settings.sec_company_tickers_mf_url`).
  - `FUND_RES` Fund Identity Resolution & N-PORT: Resolves an ETF symbol on the fly to `FundIdentity(trust_cik, series_id, class_id)` for N-PORT holdings pulls without ever writing `trust_cik` to `security_master.cik`.
  - `FUND_RAD` Fund Radar Symbol Leg: Matches newly registered fund `seriesId`s (`KIND_NEW` from daily index `N-1A`/`485APOS`/`485BPOS`) against `company_tickers_mf.json` and Nasdaq Trader ETF directories to record launch symbols.
  - `DROP` A Name With No Master Row: Every downstream bind looks a CIK or ticker up exactly in `security_master` (`ids_for_ciks`, `ids_for_tickers`), which omit a name with no row.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Boot catch-up staleness skip | `--if-stale-days` set AND (no applied run on record OR `now - ran < if_stale_days`, where the newest applied run may be a failed one) | Print one line and exit 0 (no lock, no fetch, no write) | `G_LOCK` |
| Apply window & lock guards | `--apply` inside nightly window, OR lock 5 (`LOCK_ID_MASTER_REFRESH`) busy, OR lock 1 held in `pg_locks` or unreadable | Refuse with exit 75 (`EXIT_ALREADY_RUNNING`); nothing written; cron retries hourly | `G_LOCK` |
| Canonical primary composite rank | Multi-row CIK in `company_tickers_exchange.json` | Min of `(class_rank, exchange_rank, otc_f_ordinary, file_index)` wins `is_primary = True` | `RANK` |
| Sticky primacy on file-order tie | Current primary row still in SEC's file AND structural rank `(class, exchange, F-ordinary)` ties or beats file's pick | Keep current row primary; insert any new sibling non-primary (`KIND_NEW_CLASS`) | `D_DIFF` |
| Ticker-reuse conflict rule | Wanted ticker held by a row of another (or no) CIK or another CIK in SEC's file (rename, new class, new primary); for a new company, a live-basket row of another CIK holding its primary ticker | Leave unapplied, record `Conflict` with `holders[]`; non-basket new-company overlap inserts as `shared` (invariant #9) | `CONF` |
| Vanished CIK preservation | CIK no longer present in SEC's file (delisted) | Leave row untouched (never deleted, never re-flagged) | `D_DIFF` |
| Transaction drift & duplicate-primary guard | Renamed row no longer holds `old_ticker` OR any file CIK ends with >1 `is_primary` row | Raise `RefreshConflict` and roll back entire refresh transaction (0 rows written) | `DB_SM` |
| Rename price-feed pin rule | Renamed row has `stored_bars > 0` AND `price_symbol IS NULL` | Pin `price_symbol` to `old_ticker` (`system:rename-pin`); else `follows` (0 bars) or `kept` (already set) | `D_PIN` |
| Fail-open cache & fund tail | Post-commit disk cache write or `fund_tickers.refresh()` fails | Log one line and record the error (`doc['file_cache']`, `doc['funds']`), shown on Admin's company-list line, without failing the committed master refresh | `CACHE_W` |
| Tape-health rename guard | Stopped price tape has a CIK whose cached ticker map lists a different symbol | Keep row as loud `renamed` repair row instead of silencing it as `closed` | `AUTO_AD` |
| Strict splice auto-adopt | Standing `system:rename-pin`, never auto-adopted before, `overlap >= AUTO_ADOPT_MIN_OVERLAP`, median ratio reads `x1.000` on `master.ticker` | Adopt `master.ticker` (`system:auto-adopt`, undoable); else leave recommendation on Admin | `AUTO_AD` |
| Steward Apply rename eligibility | Reading is `held_by_delisted_row`, live overlay OK, our row & holders unmoved, no holder bar within `tape_stale_days` | Offer & execute `apply_rename` under lock 5 + `FOR UPDATE`; else refuse with HTTP 409 | `STEW_ACT` |
| Successor-CIK & predecessor relevance | Stored CIK lists `()` + map assigns symbol to other CIK; or `8-K12B`/`12G3` without linked predecessor | Emit pending recommendation; quiet stale reports (> relevance window) or CIKs with prior periodic history; `wrong_direction` stays loud | `SUCC_CIK` |
| Steward fund attach | The typed ticker has no master row (an exact `ids_for_tickers` miss) | Insert one `etf` row through `master.resolve` (`cik` from `cik_for`, else `NULL`); a hit is re-marked `etf` in place, never re-inserted | `M_RES` |
| Exact bind downstream | A CIK or ticker has no `security_master` row | Omitted by `ids_for_ciks` / `ids_for_tickers`: dropped (EFTS bind, Net 4, the corpus) or shown as unresolved (ETF holdings, tail-sweep); never guessed | `DROP` |
| On-the-fly fund identity boundary | Fund symbol lookup via `fund_tickers.resolve()` | Return `FundIdentity(trust_cik, series_id, class_id)` in memory; never write `trust_cik` into `security_master.cik` | `FUND_RES` |

## Scenarios

1. Clean Weekly Refresh (New Companies & Classes): `T1 [populate_master] -> G_LOCK [Yes / dry-run] -> F_EXCH [normalized rows] -> RANK [is_primary flags] -> D_DIFF [--apply (1 tx)] -> DB_SM [commit (no rename)] -> CACHE_W [fund_tickers.refresh] -> F_MF -> CONS_ID`
2. In-Place Rename -> Price Pin -> Auto-Adopt: `T1 [populate_master] -> G_LOCK [Yes / dry-run] -> F_EXCH [normalized rows] -> RANK [is_primary flags] -> D_DIFF [--apply (1 tx)] -> DB_SM [on rename] -> D_PIN [Yes (has bars)] -> DB_PIN [commit (same tx)] -> CACHE_W [cached map] -> AUTO_AD [system:auto-adopt] -> CONS_ID`
3. Ticker-Reuse Conflict -> Steward Apply Rename: `T1 [populate_master] -> G_LOCK [Yes / dry-run] -> F_EXCH [normalized rows] -> RANK [is_primary flags] -> D_DIFF [ticker held by other] -> CONF [artifact conflicts] -> ADM_CONF [owed / review] -> STEW_ACT [write_rename / ack] -> CONS_ID`
4. Nightly Successor-CIK Scan -> Steward Adopt: `F_EXCH [same URL (EdgarClient)] -> SUCC_CIK [possible_successor] -> ADM_CONF -> ADOPT_CIK [set_cik / lineage] -> CONS_ID`
5. Default Dry-Run Plan (Read-Only): `T1 [populate_master] -> G_LOCK [Yes / dry-run] -> F_EXCH [normalized rows] -> RANK [is_primary flags] -> D_DIFF [dry run (default)] -> DRY_OUT`
6. Nightly Window / Lock Refusal (Exit 75): `T1 [populate_master] -> G_LOCK [No (exit 75 / fresh)] -> SKIP_REF`
7. Fund Resolution & Radar (company_tickers_mf.json): `T1 [ETF / Fund Radar] -> F_MF [on-the-fly resolve] -> FUND_RES -> FUND_RAD`
8. Steward ETF Resolve (A Row Outside the Refresh): `T1 -> F_EXCH [cik_for (cached)] -> M_RES`
9. A Company With No Master Row Downstream: `CONS_ID [no master row] -> DROP`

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
| Security master identity writers, canonical reads, coherence & splits | `backend/securities/master.py, coherence.py, backend/pipeline/detect_splits.py, split_history.py` | `ids_for_ciks, canonicalize_ids, primary_flag_gaps, search, set_cik, classify_members, former_tickers` | `CONS_ID` |
| Rows outside the refresh: a steward's fund attach and the benchmark seed | `backend/app/routers/fund_radar.py, backend/securities/master.py, backend/securities/benchmarks.py` | `_resolve_fund, resolve, mark_instrument_kind, seed_benchmarks` | `M_RES` |
| Exact downstream binds that omit a name with no master row | `backend/securities/master.py, backend/workbench/discovery_v2.py, backend/pipeline/business_corpus.py` | `ids_for_ciks, ids_for_tickers, _merge_efts_into_accum, _run_radar_nets, run_corpus_ingest` | `DROP` |
| Fund ticker resolution (on-the-fly) & weekly fail-open refresh | `backend/securities/fund_tickers.py` | `FundIdentity, resolve, refresh` | `FUND_RES` |
| Fund Launch Radar SEC + Nasdaq symbol legs, CLI & router | `backend/radar/funds.py, backend/pipeline/fund_radar.py, backend/app/routers/fund_radar.py` | `SEC_TICKER_CACHE_KEY, parse_sec_ticker_file, parse_nasdaq_etf_symbols, run_symbol_legs` | `FUND_RAD` |

## Who can do what

| Entry point, route, or CLI | Who | Enforced by |
|---|---|---|
| Weekly `master_refresh_loop` and boot `--if-stale-days` catch-up | Machine (cron sidecar) | `backend/scripts/daily_cron.sh`, window check, lock 5 (`LOCK_ID_MASTER_REFRESH`), `pg_locks` probe of lock 1; records `data/cron_steps/master_refresh.json` via `note_step` for Admin Issues (`pipeline/cron_steps.py`) |
| Nightly `cached_tickers_for_cik`, `run_auto_adopt`, `run_successor_scan`, and `run_fund_radar` | Machine (cron sidecar) | `pipeline/daily.py`, read-only DB connection in `successor_cik.py`, strict splice checks in `rename_probe.py` |
| `python -m pipeline.populate_master` (`--live`, `--apply`, `--tenant-id`, `--run-kind`, `--if-stale-days`) and `python -m pipeline.fund_radar` | Operator (or cron sidecar) | `populate_master`: dry run by default (`conn.read_only=True`), `--apply` enforces window, lock 5, and lock 1 probe (exit 75 if busy); `fund_radar`: live by default (`--no-live` cache-only) |
| `POST /admin/company-list/conflicts/acknowledge`, `/acks/{ack_id}/revoke`, `/rename`, `/renames/{change_id}/undo` | Steward | `require_super_admin` (`app/main.py`, `tests/app/test_auth_gate.py`), `ack_key` match (409), lock 5 try-lock + `FOR UPDATE`, `tests/app/test_admin_company_list_actions.py` |
| `POST /admin/price-feed/changes/{change_id}/undo`, `/{security_id}/adopt-cik`, `/cik-changes/{change_id}/undo`, `/{security_id}/link-predecessor`, `/predecessor-links/{link_id}/undo`, `/{security_id}/no-predecessor`, `/predecessor-acks/{ack_id}/revoke` | Steward | `require_super_admin` (`app/main.py`, `tests/app/test_auth_gate.py`), `FOR UPDATE` row locks, `tests/app/test_admin_successor_cik_api.py` and `tests/app/test_admin_predecessor_link_api.py` |
| `POST /radar/funds/attach` (a fund not yet in the master) | Steward | the steward check in `fund_radar._resolve_fund` (403 for a plain user; the attach answers a plain user 404 first); inserts or re-marks a `security_master` row under `DATA_TENANT_ID`; live OpenFIGI and SEC reads only on this click |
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
- A company with no `security_master` row is invisible to every exact bind: discovery drops its EFTS CIK (counted on Build Studio's run report, not the legacy draft's), the corpus never profiles it and the radar nets skip it. Only the weekly refresh (from SEC's company file) or the steward's ETF resolve creates the row; there is no other path for a plain user.
- Two independent caches hold `company_tickers_mf.json` (`data/sec_cache/company_tickers_mf.json` for `fund_tickers.py` and `EdgarClient`'s `fund-tickers/company_tickers_mf.json` for `radar/funds.py`), and `pipeline/successor_cik.py` reads `company_tickers_exchange.json` under `EdgarClient`'s `files/company_tickers_exchange.json` rather than `sec_tickers.py`'s cache.

## Acceptance questions

1. When does SEC's company ticker file get loaded into the company master, and what makes it run if the machine was off at that time?
2. The weekly company-list refresh comes due while the nightly pass is running. What does it do?
3. A company changes its ticker in SEC's file. What changes in the company master, and what happens to the price history stored under the old ticker?
4. A company new to SEC's file wants a ticker that a different company on a live basket already holds. Is the new company added, and who settles it?
5. A company re-registers under a new CIK and keeps its ticker. Does the weekly refresh move the master row to the new CIK, and if not, what does?
6. A brand-new ETF is not yet in the cached copy of SEC's fund ticker file. Can its holdings be resolved, and when does that change?

## Related

- Interactive flowchart: [sec-ticker-files.html](./sec-ticker-files.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Downstream charts: [sec-efts.md](./sec-efts.md) (the EFTS discovery bind), [daily-index.md](./daily-index.md) (the business corpus and the radar nets), [form-nport.md](./form-nport.md) (ETF holdings and their unresolved bucket), [submissions-json.md](./submissions-json.md) (the filing legs a master row feeds), [form-25-and-15.md](./form-25-and-15.md) (tape health, which reads the cached ticker map)
- Owning repo docs: `docs/DATA_SOURCES.md`, `docs/ADMIN.md`, `docs/FEED_MONITORS.md`, `docs/CRON_SIDECAR.md`, `docs/FUND_RADAR.md`, `docs/DISCOVERY.md`, `docs/INVARIANTS.md`
