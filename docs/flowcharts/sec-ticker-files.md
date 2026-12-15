# SEC ticker files processing flowchart

End-to-end processing of SEC's two published ticker files: `company_tickers_exchange.json` (operating companies with per-instrument exchange) and `company_tickers_mf.json` (mutual funds and ETFs keyed by trust CIK and series ID). The machine runs the weekly company-list refresh, boot catch-up, nightly tape-health rename guard, rename auto-adoption, successor-CIK scan, and Fund Radar symbol leg; the operator runs dry-run plans or manual `--live --apply` refreshes; the steward curates ticker-reuse conflicts, successor-CIK adopts, and predecessor links on Admin; plain users search former tickers, view canonical securities, and trigger on-the-fly ETF holdings resolution. Identity writes never enter a fact table or feed a call detector (invariant #3). Read this companion alongside the interactive visual flowchart in [sec-ticker-files.html](./sec-ticker-files.html) and the owning docs (`docs/DATA_SOURCES.md`, `docs/ADMIN.md`, `docs/FEED_MONITORS.md`, `docs/CRON_SIDECAR.md`, `docs/FUND_RADAR.md`, `docs/DISCOVERY.md`).

## Code

| Piece | Module and symbols |
|---|---|
| Exchange file fetch, cache, normalization, and composite primary rank | `backend/securities/sec_tickers.py` (`fetch_raw`, `store_raw`, `read_cached_raw`, `rows_from_raw`, `quadruples`, `flag_primaries`, `canonical_sort_key`, `line_form`, `class_base`, `cached_tickers_by_cik`, `cached_tickers_for_cik`) |
| Pure master diff plan, atomic apply, rename writer, and price pin | `backend/securities/master_refresh.py` (`plan_refresh`, `apply_plan`, `write_rename`, `pin_rename`, `current_primary`, `_sticky`, `_plan_new_company`, `duplicate_primaries`, `former_tickers`) |
| Refresh CLI, staleness check, lock 5, pass probe, fund tail, and artifacts | `backend/pipeline/populate_master.py` (`run`, `_refresh`, `latest_master_run`, `latest_finished_master_run`, `conflict_key`, `ack_key`, `carry_conflicts`, `_write_artifact`), `backend/pipeline/run_lock.py` (`LOCK_ID_MASTER_REFRESH`, `acquire_job_lock`, `JobLock.call_of_record_holder`, `EXIT_ALREADY_RUNNING`) |
| Weekly cron schedule, boot catch-up, and step status | `backend/scripts/daily_cron.sh` (`master_refresh_loop`, `master_refresh_run`, `next_weekly_epoch`, `note_step`), `backend/pipeline/cron_steps.py` |
| Admin conflicts read model, live overlay, and rename refusal rule | `backend/app/company_list_conflicts.py` (`conflicts_out`, `_reading`, `rename_refusal`, `standing_renames_out`), `backend/app/routers/admin.py` (`_master_refresh_out`) |
| Steward conflict action routes and append-only repository | `backend/app/routers/admin_company_list.py`, `backend/repositories/company_list_repo.py` (`acknowledge`, `revoke`, `apply_rename`, `undo_rename`, `_refresh_lock`) |
| Nightly tape rename guard and strict splice auto-adoption | `backend/pipeline/ingest_thesis.py`, `backend/pipeline/tape_health.py` (`classify_stop`), `backend/pipeline/rename_probe.py` (`pinned_ids`, `run_auto_adopt`, `AUTO_ADOPT_MIN_OVERLAP`) |
| Nightly successor-CIK and predecessor-link scan, CIK adopt, and lineage | `backend/pipeline/successor_cik.py` (`run_successor_scan`, `successor_ciks`), `backend/ingest/edgar/succession.py` (`TICKER_MAP_CACHE_KEY`, `fetch_ticker_map`, `parse_ticker_map`), `backend/repositories/cik_change_repo.py` (`adopt`, `undo`), `backend/app/routers/admin_price_feed.py`, `backend/securities/cik_lineage.py` |
| Master identity writers, canonical reads, search, coherence, audit, and splits | `backend/securities/master.py` (`ids_for_ciks`, `all_cik_primary_ids`, `canonicalize_ids`, `primary_flag_gaps`, `search`, `resolve`, `set_cik`, `restore_ticker_identity`), `backend/securities/coherence.py` (`classify_members`), `backend/workbench/pick_list.py`, `backend/pipeline/audit_identity.py` (`audit_draft_runs`), `backend/pipeline/detect_splits.py` (`former_tickers`), `backend/pipeline/split_history.py`, `backend/app/routers/dashboards/ticker_lookup.py` (`read_former_tickers`) |
| Fund ticker resolution and fail-open refresh | `backend/securities/fund_tickers.py` (`FundIdentity`, `resolve`, `refresh`), `backend/app/routers/workbench.py`, `backend/workbench/discovery_v2.py` |
| Fund Launch Radar SEC and Nasdaq symbol legs, CLI, and router | `backend/radar/funds.py` (`SEC_TICKER_CACHE_KEY`, `parse_sec_ticker_file`, `parse_nasdaq_etf_symbols`, `run_symbol_legs`), `backend/pipeline/fund_radar.py`, `backend/app/routers/fund_radar.py` |
| Schema migrations | `backend/db/migrations/0017_master_is_primary.sql`, `0049_security_cik_change.sql`, `0066_security_ticker_history.sql`, `0074_fund_radar.sql`, `0225_security_predecessor.sql`, `0227_company_list_conflict_actions.sql`, `0234_predecessor_link_ack.sql` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Triggers, Locks, and Exchange File"]
        T1(["Weekly cron | Boot stale | CLI | Nightly | ETF"])
        G_LOCK{"Apply window, lock 5, and pass probe? (if_stale, window_bounds, pg_locks)"}
        SKIP_REF["Refuse (exit 75) or quiet skip (exit 0; fresh / no prior run)"]
        F_EXCH[("Load company_tickers_exchange.json (sec_tickers or EdgarClient)")]

        T1 -- "populate_master" --> G_LOCK
        G_LOCK -- "No (exit 75 / fresh)" --> SKIP_REF
        G_LOCK -- "Yes / dry-run" --> F_EXCH
    end

    subgraph S2["2. Canonical Rank and Pure Master Plan"]
        RANK["Dedup and canonical primary rank (flag_primaries, canonical_sort_key, line_form)"]
        DRY_OUT["Print dry-run plan (conn.read_only=True, exit 0, 0 writes)"]
        D_DIFF{"Plan diff vs security_master (plan_refresh, sticky primacy, live baskets)"}
        CONF["Surface ticker-reuse conflicts (unapplied, carry_conflicts)"]

        F_EXCH -- "normalized rows" --> RANK
        RANK -- "is_primary flags" --> D_DIFF
        D_DIFF -- "dry run (default)" --> DRY_OUT
        D_DIFF -- "ticker held by other" --> CONF
    end

    subgraph S3["3. Atomic Apply, Price Pin, and Cache"]
        DB_SM[("Apply security_master + security_ticker_history (1 tx, dup-primary check)")]
        D_PIN{"Renamed row has stored_bars > 0 and no price_symbol?"}
        DB_PIN[("Pin price_symbol to old ticker (price_symbol_change, system:rename-pin)")]
        CACHE_W[("Atomic store_raw -> fail-open fund_tickers.refresh -> data/master_runs/")]

        D_DIFF -- "--apply (1 tx)" --> DB_SM
        DB_SM -- "on rename" --> D_PIN
        DB_SM -- "commit (no rename)" --> CACHE_W
        D_PIN -- "Yes (has bars)" --> DB_PIN
        D_PIN -- "No (follows/kept)" --> CACHE_W
        DB_PIN -- "commit (same tx)" --> CACHE_W
    end

    subgraph S4["4. Steward Conflicts and Nightly Monitors"]
        SUCC_CIK["Nightly successor-CIK and predecessor scan (files/company_tickers_exchange.json)"]
        ADM_CONF["Admin Company-List Conflicts (6 exact readings, live overlay, owed vs quiet)"]
        AUTO_AD["Tape health rename guard (cached_tickers_for_cik) and splice auto-adopt"]
        ADOPT_CIK["Steward CIK Adopt (master.set_cik) and predecessor link (exact Undo)"]
        STEW_ACT["Steward Acknowledge/Revoke or Apply rename/Undo (lock 5 + FOR UPDATE)"]

        F_EXCH -. "same URL (EdgarClient)" .-> SUCC_CIK
        CACHE_W -- "finished artifact" --> ADM_CONF
        CACHE_W -. "cached map" .-> AUTO_AD
        DB_PIN -. "system:rename-pin" .-> AUTO_AD
        CONF -. "artifact conflicts" .-> ADM_CONF
        SUCC_CIK -. "possible_successor" .-> ADM_CONF
        SUCC_CIK -- "steward confirm" --> ADOPT_CIK
        ADM_CONF -- "owed / review" --> STEW_ACT
    end

    subgraph S5["5. Fund Ticker File and Downstream Consumers"]
        CONS_ID["Universe resolution (ids_for_ciks, canonicalize_ids), former search, coherence, pick_list, splits"]
        F_MF[("SEC company_tickers_mf.json (sec_cache + EdgarClient mutable key)")]
        FUND_RES["On-the-fly fund_tickers.resolve() -> FundIdentity (never writes security_master.cik)"]
        FUND_RAD["Fund Radar symbol leg (radar/funds.py + Nasdaq directories -> fact_fund_symbol)"]

        T1 -. "ETF / Fund Radar" .-> F_MF
        CACHE_W -- "master + history" --> CONS_ID
        CACHE_W -. "fund_tickers.refresh" .-> F_MF
        ADOPT_CIK -- "set_cik / lineage" --> CONS_ID
        STEW_ACT -- "write_rename / ack" --> CONS_ID
        AUTO_AD -- "system:auto-adopt" --> CONS_ID
        F_MF -- "on-the-fly resolve" --> FUND_RES
        F_MF -- "EdgarClient TTL" --> FUND_RAD
    end
```

## Data extracted

| Source document | Raw field | Stored column or target | Rules and notes |
|---|---|---|---|
| `company_tickers_exchange.json` (`{fields, data}`) | `cik` | `security_master.cik` | Zero-padded to 10 digits (`010d`). Rows missing `cik` or `ticker` are skipped (exact allowlist, invariant #11). |
| `company_tickers_exchange.json` | `ticker` | `security_master.ticker`, `security_ticker_history` | Upper-cased. In-place renames keep `security_id` intact so FK-linked facts stay attached and append `(old_ticker, new_ticker, source)` to append-only `security_ticker_history` (`no_update` trigger). |
| `company_tickers_exchange.json` | `name`, `exchange` | `security_master.name`, `security_master.exchange` | Per-instrument venue (`Nasdaq`, `NYSE`, `CBOE`, `OTC`, or NULL) is authoritative; `master.enrich` fills `exchange` only when NULL. |
| `company_tickers_exchange.json` (derived) | Composite rank and file order | `security_master.is_primary` | `sec_tickers.flag_primaries` sets one `TRUE` per CIK in SEC's file: instrument class (`plain`/`class` < `preferred` < sibling-relative `warrant`/`unit`/`right`), then exchange (`Nasdaq`/`NYSE`/`CBOE` < `OTC` < other), then OTC `F`-ordinary demotion beside a non-`F` sibling, then file order. |
| Refresh rename price guard | `old_ticker`, `stored_bars` | `security_master.price_symbol`, `price_symbol_change` | Renamed rows with stored price bars and NULL `price_symbol` are pinned to `old_ticker` (`basis="system:rename-pin"`) until splice-verified. |
| Refresh run artifact | `counts`, `written`, `plan`, `conflicts[]` | `data/master_runs/<started>.json` | Atomic JSON artifact storing holder snapshots (`listed_in_file`, `lists_ticker`, `in_basket`) plus carried `first_seen` and `refreshes_seen`. |
| Steward conflict actions | `conflict_key` (`ack_key`), `reason`, `prior_values`, `new_values` | `company_list_conflict_ack`, `security_ticker_change` | Append-only (`no_update`) audit logs in `DATA_TENANT_ID` backing Acknowledge/Revoke and Apply rename/Undo (WB#1). |
| Successor-CIK scan and steward actions | `edgar_tickers == ()`, ticker-map CIK, `8-K12B`/`8-K12G3`/`8-K15D5` | `security_master.cik`, `security_cik_change`, `security_predecessor`, `predecessor_link_ack` | Nightly scan emits pending recommendations only (invariant #10); steward Adopt updates `cik` and `CIK_IDENTITY_COLUMNS` in place with verbatim Undo; predecessor links extend `cik_lineage`. |
| `company_tickers_mf.json` (`{fields, data}`) | `cik`, `seriesId`, `classId`, `symbol` | On-the-fly `FundIdentity` (never `security_master.cik`) | Trust CIK is never written to `security_master.cik` because extraction keys on operating-company `cik` and multiple ETFs share one trust CIK. |
| `company_tickers_mf.json` + Nasdaq Trader directories | `seriesId`, `classId`, `symbol` (`ETF=Y`, `Test Issue=N`) | `fact_fund_symbol` (`DATA_TENANT_ID`) | Fund Radar tracks `KIND_NEW` fund launches and dates each symbol by the first night observed (`source="sec_ticker_file"` or `"nasdaq_directory"`, invariant #1). |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob |
|---|---|---|---|---|
| Fetch | Boot catch-up staleness skip | `--if-stale-days` set AND (no prior applied run OR newest run younger than threshold) | Exit 0 quietly with zero locks, fetches, or writes | `--if-stale-days` (`daily_cron.sh`) |
| Fetch | Apply window and lock guards | `--apply` inside nightly window, OR lock 5 (`LOCK_ID_MASTER_REFRESH`) busy, OR lock 1 present in `pg_locks` | Refuse with exit 75 (`EXIT_ALREADY_RUNNING`); cron retries hourly up to retry cap | `Settings.cron_run_at`, `onboard_window_before_min`, `onboard_window_after_min` |
| Plan | Composite primary rank | Multi-row CIK in `company_tickers_exchange.json` | Lowest `(class_rank, exchange_rank, otc_f_ordinary, file_index)` wins `is_primary=True` | Fixed (`sec_tickers.canonical_sort_key`) |
| Plan | Sticky primacy on file-order tie | Current primary ticker still listed in SEC's file AND structural rank ties or beats file's pick | Keep current row primary; insert any new ticker non-primary (`KIND_NEW_CLASS`) | Fixed (`master_refresh._sticky`) |
| Plan | Ticker-reuse conflict rule | Wanted ticker held by another CIK (for rename/new class/new primary, or any live-basket row for a new company) | Leave unapplied and record `Conflict`; non-basket new-company overlap inserts as `shared` (invariant #9) | Fixed (`master_refresh.plan_refresh`) |
| Plan | Vanished CIK preservation | CIK no longer present in SEC's file (delisted) | Leave row untouched (never deleted, never re-flagged) | Fixed (`master_refresh.plan_refresh`) |
| Apply | Drift and duplicate-primary guard | Renamed row no longer holds `old_ticker` OR any file CIK ends with >1 `is_primary` row | Raise `RefreshConflict` and roll back entire refresh transaction | Fixed (`master_refresh.apply_plan`) |
| Apply | Rename price-feed pin | Renamed row has `stored_bars > 0` AND `price_symbol IS NULL` | Pin `price_symbol` to `old_ticker` (`system:rename-pin`); else `follows` (0 bars) or `kept` | Fixed (`Rename.pin`) |
| Apply | Fail-open cache and fund tail | Post-commit disk cache write or `fund_tickers.refresh()` fails | Log one line (and record `doc["funds"]` error) without failing the committed master refresh | Fixed (`populate_master._refresh`) |
| Monitor | Tape-health rename guard | Stopped price tape has a CIK whose cached ticker map lists a different symbol | Keep row as loud `renamed` repair row instead of silencing it as `closed` | Fixed (`sec_tickers.cached_tickers_for_cik`, `tape_health.classify_stop`) |
| Monitor | Strict splice auto-adopt | Standing `system:rename-pin`, never auto-adopted before, `overlap >= AUTO_ADOPT_MIN_OVERLAP`, median ratio reads `x1.000` on `master.ticker` | Auto-adopt `master.ticker` (`system:auto-adopt`, undoable); else leave on Admin | `AUTO_ADOPT_MIN_OVERLAP` (`rename_probe.py`) |
| Steward | Apply rename conflict guard | Reading is `held_by_delisted_row`, live overlay OK, our row and holders unmoved, no holder bar within `tape_stale_days` | Allow `apply_rename` under lock 5 try-lock + `FOR UPDATE`; else return HTTP 409 | `Settings.tape_stale_days` |
| Monitor | Successor-CIK and predecessor relevance | Stored CIK lists `()` + map assigns symbol to other CIK; or `8-K12B`/`12G3` without linked predecessor | Emit pending recommendation; quiet `stale_report` or `own_history`; `wrong_direction` stays loud | `Settings.predecessor_link_relevance_days` |
| Funds | On-the-fly fund identity boundary | Fund symbol lookup via `fund_tickers.resolve()` | Return `FundIdentity(trust_cik, series_id, class_id)` in memory; never write `trust_cik` into `security_master.cik` | Fixed (ETF sleeve boundary) |

## Trace scenarios

1. **Clean weekly refresh (new companies and classes):** `T1 -> G_LOCK (Yes) -> F_EXCH -> RANK -> D_DIFF -> DB_SM -> CACHE_W -> CONS_ID` (and `CACHE_W -.-> F_MF` refreshes the fund cache fail-open).
2. **In-place rename with price pin and auto-adopt:** `T1 -> G_LOCK -> F_EXCH -> RANK -> D_DIFF -> DB_SM -> D_PIN (Yes) -> DB_PIN -> CACHE_W`, then nightly `DB_PIN -.-> AUTO_AD` and `CACHE_W -.-> AUTO_AD -> CONS_ID` once the old tape stops and the strict splice passes.
3. **Ticker-reuse conflict to steward Apply rename:** `T1 -> G_LOCK -> F_EXCH -> RANK -> D_DIFF -> CONF -.-> ADM_CONF -> STEW_ACT -> CONS_ID` (writing through `write_rename` and `pin_rename` under lock 5 + `FOR UPDATE`, with verbatim Undo).
4. **Nightly successor-CIK scan to steward Adopt:** `F_EXCH -.-> SUCC_CIK` (also feeding `possible_successor` into `ADM_CONF`) `-> ADOPT_CIK -> CONS_ID` (re-pointing `security_master.cik` in place via `master.set_cik` with verbatim Undo).
5. **Default dry-run plan (read-only):** `T1 -> G_LOCK (dry-run) -> F_EXCH -> RANK -> D_DIFF -> DRY_OUT` (`conn.read_only=True`, exit 0, zero writes).
6. **Nightly window or lock refusal (exit 75):** `T1 -> G_LOCK (No) -> SKIP_REF` (writes nothing; cron retries exit 75 hourly up to the retry cap).
7. **Fund resolution and Fund Radar (`company_tickers_mf.json`):** `T1 -.-> F_MF -> FUND_RES` (on-the-fly `FundIdentity`, never writing `security_master.cik`) and `F_MF -> FUND_RAD` (nightly `EdgarClient` read + Nasdaq directories -> `fact_fund_symbol`).

## Who can do what

| Entry point, route, or CLI | Who | Enforced by |
|---|---|---|
| Weekly `master_refresh_loop` and boot `--if-stale-days` catch-up | Machine (cron sidecar) | `backend/scripts/daily_cron.sh`, window check, lock 5 (`LOCK_ID_MASTER_REFRESH`), `pg_locks` probe of lock 1; records `data/cron_steps/master_refresh.json` via `note_step` for Admin Issues (`pipeline/cron_steps.py`) |
| Nightly `cached_tickers_for_cik`, `run_auto_adopt`, `run_successor_scan`, and `run_fund_radar` | Machine (cron sidecar) | `pipeline/daily.py`, read-only DB connection in `successor_cik.py`, strict splice checks in `rename_probe.py` |
| `python -m pipeline.populate_master` (`--live`, `--apply`, `--tenant-id`, `--run-kind`, `--if-stale-days`) and `python -m pipeline.fund_radar` | Operator (or cron sidecar) | `populate_master`: dry run by default (`conn.read_only=True`), `--apply` enforces window, lock 5, and lock 1 probe (exit 75 if busy); `fund_radar`: live by default (`--no-live` cache-only) |
| `POST /admin/company-list/conflicts/acknowledge`, `/acks/{ack_id}/revoke`, `/rename`, `/renames/{change_id}/undo` | Steward | `require_super_admin` (`app/main.py`, `tests/app/test_auth_gate.py`), `ack_key` match (409), lock 5 try-lock + `FOR UPDATE`, `tests/app/test_admin_company_list_actions.py` |
| `POST /admin/price-feed/changes/{change_id}/undo`, `/{security_id}/adopt-cik`, `/cik-changes/{change_id}/undo`, `/{security_id}/link-predecessor`, `/predecessor-links/{link_id}/undo`, `/{security_id}/no-predecessor`, `/predecessor-acks/{ack_id}/revoke` | Steward | `require_super_admin` (`app/main.py`, `tests/app/test_auth_gate.py`), `FOR UPDATE` row locks, `tests/app/test_admin_successor_cik_api.py` and `tests/app/test_admin_predecessor_link_api.py` |
| `GET /workbench/securities/{security_id}/etf-holdings` | Anyone signed in (role-split) | `require_user`; plain users pass own-card check and `allowance_holdings_per_day` (429 when spent); stewards exempt |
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
- A ticker-reuse conflict blocked by a delisted CIK never clears automatically on subsequent refreshes; it remains listed on Admin until the steward acknowledges it or confirms Apply rename (when eligible).
- Two independent caches hold `company_tickers_mf.json` (`data/sec_cache/company_tickers_mf.json` for `fund_tickers.py` and `EdgarClient`'s `fund-tickers/company_tickers_mf.json` for `radar/funds.py`), and `pipeline/successor_cik.py` reads `company_tickers_exchange.json` under `EdgarClient`'s `files/company_tickers_exchange.json` rather than `sec_tickers.py`'s cache.

## Related

- Interactive flowchart: [sec-ticker-files.html](./sec-ticker-files.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/DATA_SOURCES.md`, `docs/ADMIN.md`, `docs/FEED_MONITORS.md`, `docs/CRON_SIDECAR.md`, `docs/FUND_RADAR.md`, `docs/DISCOVERY.md`, `docs/INVARIANTS.md`
