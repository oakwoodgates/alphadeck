# SEC Submissions JSON processing flowchart

End-to-end handling of SEC per-company submissions documents (`data.sec.gov/submissions/CIK<10>.json` and,
on deep repairs, older archive pages in `filings.files[]`) from caller TTL selection and CIK lineage
resolution through disk caching, global SEC request pacing, 2xx error-body rejection, shared `filings.recent`
fan-out, `fact_filing_index` storage, the disk-only `companyfacts` XBRL gate, and nightly health monitors.
The machine fetches and fans out submissions during the nightly pass, cold-name onboarding, recurring radars,
and interactive Workbench flows; the operator runs deep acceptance and predecessor backfill CLIs; users see
the resulting index rows and monitor summaries across filings dashboards, Ticker Lookup, and Admin panels.
Read this companion alongside the interactive visual flowchart in
[submissions-json.html](./submissions-json.html) and the owning docs (`docs/FILINGS.md`,
`docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/FEED_LOOP.md`).

## Code

| Piece | Module and symbols |
|---|---|
| Cache-first client, TTL dials, error-body guard, negative cache | `backend/ingest/edgar/client.py` (`EdgarClient`, `RECURRING_CACHE_TTL_S`, `_DEFAULT_CACHE_TTL_S`, `_is_stale`, `_check_body`, `_error_reply`, `InvalidBody`, `CachedNotFound`, `would_fetch`) |
| Global SEC budget and lane fair share | `backend/ingest/sec_budget.py` (`SecBudget`, `BudgetStore`, `LANE_RECURRING`, `LANE_INTERACTIVE`, `LANE_DEPTH`, `FALLBACK_RETRY_S`), `backend/db/migrations/0058_sec_request_budget.sql` |
| HTTP politeness and retry backoff | `backend/ingest/http.py` (`RateLimiter`, `polite_get`) |
| Submissions URL, parallel-array parsers, identity, deep pages | `backend/ingest/edgar/submissions.py` (`submissions_url`, `fetch_submissions`, `filings_of`, `index_filings`, `parse_identity`, `edgar_tickers`, `delisting_filings`, `deregistration`, `entity_name`, `former_names`, `name_change_filings`, `acceptance_times_deep`, `listings_deep`, `submissions_page_names`, `fetch_submissions_page`) |
| CIK lineage resolution | `backend/securities/cik_lineage.py` (`lineage`, `predecessor_ciks`, `ciks_for`, `cik10`) |
| Concurrent fetch-ahead and handoff replay | `backend/pipeline/fetch_ahead.py` (`FetchAhead`, `Handoff`, `ReplayingEdgar`, `fetch_workers`, `thread_completed`) |
| Per-thesis legs, passenger index, stop facts, walk memo | `backend/pipeline/ingest_thesis.py` (`_filers`, `_form4_leg`, `_form8k_leg`, `_schedule13_leg`, `_filing_index_leg`, `_stop_facts`, `NameResult`), `backend/pipeline/walk_memo.py` (`WalkMemo`, `is_clean`) |
| Filing index insert-only ingest and schema | `backend/ingest/edgar/filing_index.py` (`ingest_filing_index`, `stored_accessions`, `parse_is_xbrl`, `SKIP_REASONS`), `backend/db/migrations/0070_fact_filing_index.sql`, `backend/db/migrations/0221_filing_index_is_xbrl.sql` |
| Display-only registry and public clock | `backend/db/bitemporal.py` (`DISPLAY_ONLY_FACT_TABLES`, `_FACT_IDENTITY`), `backend/db/public_clock.py` (`PublicTime`) |
| Companyfacts XBRL disk gate and acceptance helpers | `backend/ingest/edgar/companyfacts_gate.py` (`companyfacts_due`, `XBRL_FORMS`, `BACKSTOP_S`, `ACCEPTANCE_GRACE_S`), `backend/ingest/edgar/acceptance.py` (`trusted_listed`, `request_free_acceptance`, `cached_listings`) |
| Freeze coverage floor and nightly health | `backend/pipeline/edgar_coverage.py` (`EdgarCoverage`, `company_sets`, `coverage_of`), `backend/pipeline/daily.py` (`assess_health`) |
| Split enumeration and succession evidence | `backend/pipeline/backfill_splits.py` (`SecReader`), `backend/pipeline/detect_splits.py`, `backend/ingest/edgar/succession.py` (`succession_filings`, `succession_context`) |
| Onboarding, deep backfill, dashboards, radars, extraction | `backend/pipeline/onboarding.py`, `backend/pipeline/backfill_accepted.py`, `backend/dashboards/filings.py`, `backend/radar/ipos.py`, `backend/platform_values/extraction.py` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Callers and CIK Lineage"]
        T_REC(["Recurring callers: nightly, onboarding, SPAC radar, successor scan (5m TTL)"])
        T_INT(["Interactive and repair callers: Workbench, extractors, backfill CLIs, offline --no-live (12h TTL)"])
        E_LIN["Resolve CIK lineage (_filers; empty CIK -> 0 fetches) and FetchAhead prefetch"]
        E_URL["Build submissions_url and mutable key submissions/CIK{10}.json (timed)"]

        T_REC -- "5m TTL, recurring" --> E_LIN
        T_INT -- "12h TTL / offline" --> E_LIN
        E_LIN --> E_URL
    end

    subgraph S2["2. Cache, SEC Budget, and Body Guard"]
        C_EXIST{"Cached on disk AND (offline OR age <= ttl)?"}
        C_CHK{"Cached body passes _check_body (no errorType)?"}
        C_HIT["Serve disk cache hit (sec_cached; 0 requests)"]
        D_LIVE{"Live pulls allowed (allow_live)?"}
        ERR_MISS["Raise CacheMiss or InvalidBody (0 network requests)"]
        B_BUDGET[("Per-client cap + Postgres sec_request_budget (LANE_DEPTH=2) + polite_get")]
        G_BODY{"Fresh 2xx passes _check_body?"}
        ERR_BODY["Raise InvalidBody (not cached; live_completed unchanged)"]
        W_ATOM[("Increment live_completed / thread_completed and write_atomic to disk")]

        E_URL --> C_EXIST
        C_EXIST -- "Fresh / offline" --> C_CHK
        C_EXIST -- "Miss / stale" --> D_LIVE
        C_CHK -- "Valid" --> C_HIT
        C_CHK -- "InvalidBody" --> D_LIVE
        D_LIVE -- "No (--no-live)" --> ERR_MISS
        D_LIVE -- "Yes (live)" --> B_BUDGET --> G_BODY
        G_BODY -- "Error reply" --> ERR_BODY
        G_BODY -- "Valid JSON" --> W_ATOM
    end

    subgraph S3["3. filings.recent Fan-Out (Shared Cached Read)"]
        F_RECENT["Read filings.recent parallel arrays and top-level issuer fields"]
        L_F4["Form 4 and 4/A leg (_form4_leg -> fact_insider_txn)"]
        L_8K["8-K corporate event leg (_form8k_leg -> fact_corporate_event)"]
        L_13D["Schedule 13D/G leg (_schedule13_leg -> fact_activist_stake)"]
        L_SPLITS["Split filings enumeration (SecReader: 6-K, Reg A, wide forms)"]
        L_EXTRACT["Identity, periodic extractors, SPAC radar, Gardener"]

        C_HIT --> F_RECENT
        W_ATOM --> F_RECENT
        F_RECENT --> L_F4
        F_RECENT --> L_8K
        F_RECENT --> L_13D
        F_RECENT --> L_SPLITS
        F_RECENT --> L_EXTRACT
    end

    subgraph S4["4. Filing Index Passenger and Companyfacts XBRL Gate"]
        FI_LEG["Filing index passenger (_filing_index_leg: all forms, never windowed)"]
        FI_VALID{"Row valid and accession unseen in fact_filing_index?"}
        FI_SKIP["Skip seen accession or count invalid/duplicate row"]
        FI_DB[("Batched insert -> fact_filing_index (DATA, insert-only, display-only)")]
        CF_GATE{"Recurring companyfacts disk gate: 6.5d backstop, missing index, or XBRL_FORMS + 24h grace?"}
        CF_PULL[("Due: re-pull companyfacts/ or retry .404")]
        CF_KEEP["Not due: reuse cache or raise CachedNotFound (0 requests)"]

        F_RECENT -- "all forms (recent)" --> FI_LEG --> FI_VALID
        FI_VALID -- "Seen / invalid" --> FI_SKIP
        FI_VALID -- "New valid" --> FI_DB
        W_ATOM -. "disk read (0 req)" .-> CF_GATE
        CF_GATE -- "Due / 6.5d / missing" --> CF_PULL
        CF_GATE -- "Not due" --> CF_KEEP
    end

    subgraph S5["5. Monitors, Deep Archive Pages, and Consumers"]
        STOP_FACTS["Current-CIK _stop_facts: delisting, edgar_tickers, rename, deregistration, succession"]
        COV_FLOOR["EDGAR freeze coverage floor (edgar_cik / edgar_completed -> assess_health)"]
        DEEP_PAGE[("Older pages filings.files[] (_PAGE_NAME guard: backfill_accepted --deep / cached_listings)")]
        UI_CONS["Filings dashboards, IPO Radar, Platform Extraction gate, Admin Price Feed and Cron Health"]

        F_RECENT -- "current CIK (0 req)" --> STOP_FACTS -- "tape health / rename" --> UI_CONS
        W_ATOM -. "edgar_completed" .-> COV_FLOOR -- "freeze alarm" --> UI_CONS
        FI_DB -- "fact_filing_index" --> UI_CONS
        F_RECENT -. "--deep / cached_listings" .-> DEEP_PAGE -. "acceptance repairs" .-> UI_CONS
    end
```

## Data extracted

| Source location | Raw field | Destination or consumer | Rules and notes |
|---|---|---|---|
| `filings.recent` | `form`, `accessionNumber`, `filingDate`, `primaryDocument` | `fact_filing_index`, Form 4/4A, 8-K, 13D/G, splits, extractors | Reverse-chronological parallel arrays (~1,000 newest filings or at least one year); short or missing arrays degrade safely to empty strings. |
| `filings.recent` | `reportDate` | `filings_of()["report_date"]` | Period-of-report date distinct from `filingDate`; preserves cover staleness checks in share-count extractors. |
| `filings.recent` | `acceptanceDateTime` | `accepted` and `valid_from` per leg | Validated against EDGAR hours and `filingDate` before storage: `resolve_filing_acceptance` (Form 4/4A), `resolve_public_acceptance` (8-K, 13D/G), request-free `trusted_listed` (`fact_filing_index`), and `request_free_acceptance` (`companyfacts_gate`). |
| `filings.recent` | `items` | `fact_corporate_event.items`, rename and deregistration evidence | Comma-joined 8-K item codes parsed via `parse_item_codes`; blank parses to `None` (unresolved), never `[]`. |
| `filings.recent` | `isXBRL` | `fact_filing_index.is_xbrl` (migration `0221`) | Parsed via `parse_is_xbrl` (`1`/`true` to True, `0`/`false` to False, missing to NULL); identifies tagged foreign 6-K filings for the extraction gate without extra SEC fetches. |
| Top-level JSON | `cik`, `name`, `tickers`, `exchanges`, `sicDescription`, `category`, `formerNames`, `stateOfIncorporationDescription`, `addresses.business` | `SecurityIdentity` (`parse_identity`) and `NameResult` (`_stop_facts`) | Descriptive identity and stop/rename/deregistration evidence; HTML tags stripped from `category`; `edgar_tickers` is checked by membership rather than first element; never treated as a call-triggering number (invariant #3). |
| `filings.files[]` | `files[].name` (`CIK<10>-submissions-<3>.json`) | `acceptance_times_deep`, `listings_deep`, `cached_listings`, `succession_context` | Validated against `_PAGE_NAME` regex before URL or path construction; fetched live only on `backfill_accepted --deep`, read disk-only in `cached_listings`, and checked as a boolean in `succession_context`. |
| Postgres operational table | `sec_request_budget(id=1, next_slot)` | `ingest/sec_budget.py` | Deployment-wide next request slot shared by every process; intentionally has no `tenant_id` because egress IP limits are deployment-wide. |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob |
|---|---|---|---|---|
| Callers | Recurring vs. interactive TTL | `cache_ttl_s <= RECURRING_CACHE_TTL_S` vs. default 12h | Recurring uses 5m TTL, `LANE_RECURRING`, `companyfacts` filing gate, and `.404` negative cache; interactive uses 12h TTL and `LANE_INTERACTIVE` | `RECURRING_CACHE_TTL_S`, `_DEFAULT_CACHE_TTL_S` |
| Prefetch | Fetch-ahead eligibility | Live walk with `ingest_fetch_concurrency > 1`, first row for security/CIK, not deferred | Prefetches lineage submissions and unseen Form 4/4A docs on worker threads and replays outcomes into the serial company-locked writer | `Settings.ingest_fetch_concurrency` |
| Cache | Mutable key freshness | `submissions/CIK<10>.json` exists and (`not allow_live` or `now - mtime <= cache_ttl_s`) | Serve from disk if body passes `_check_body`; otherwise fetch live or raise `CacheMiss` | `cache_ttl_s`, `allow_live` |
| Guard | SEC 2xx error-body guard | Response or cached file is a top-level JSON object containing `errorType` | Fresh: raises `InvalidBody`, never writes cache, never bumps `live_completed`; Cached: re-fetches if live, raises `InvalidBody` if offline | Fixed (`_error_reply`) |
| Budget | Global SEC budget and lane fairness | Every live request attempt (retries included) | Reserves slot in Postgres `sec_request_budget` behind per-lane `LANE_DEPTH` semaphore; DB outage falls back to local half-rate limiter (`FALLBACK_RETRY_S`); 429/503 pushes `next_slot` out globally | `Settings.sec_global_rate_per_sec`, `edgar_rate_per_sec` |
| Index | Filing index passenger and insert-only | Row invalid, accession already stored, or leg raises | Seen accessions no-op; invalid/duplicate rows are skipped and counted (`SKIP_REASONS`); leg failures record only on `NameResult.filing_index_error` | Fixed by design |
| Gate | Companyfacts XBRL disk gate | Recurring client and (`>= BACKSTOP_S` or missing index or `XBRL_FORMS` filing accepted after `fetched_at - ACCEPTANCE_GRACE_S`) | Due: re-pull `companyfacts/` or retry `.404` marker; Not due: reuse cache or raise `CachedNotFound` with 0 SEC requests | `BACKSTOP_S`, `ACCEPTANCE_GRACE_S`, `XBRL_FORMS` |
| Health | EDGAR freeze coverage floor | Live pass completes 0 EDGAR fetches or `fresh < freeze_completed_floor * eligible` | `daily.assess_health` pages FROZEN loudly | `Settings.freeze_completed_floor` |
| Archive | Older archive page name validation | `filings.files[].name` checked against `_PAGE_NAME` | Valid names fetched under `--deep` (`recent` wins overlaps; tolerable page failures counted in `pages_failed`); invalid names refused | CLI `--deep` |

## Trace scenarios

1. **Nightly pass shared read and fan-out:** `T_REC -> E_LIN -> E_URL -> C_EXIST (Miss / stale) -> D_LIVE (Yes) -> B_BUDGET -> G_BODY (Valid JSON) -> W_ATOM -> F_RECENT` fanning out to `L_F4`, `L_8K`, `L_13D`, `L_SPLITS`, `L_EXTRACT`, `FI_LEG -> FI_VALID -> FI_DB -> UI_CONS`, `STOP_FACTS -> UI_CONS`, and `W_ATOM -> COV_FLOOR -> UI_CONS`.
2. **Recurring cache hit within 5m:** `T_REC -> E_LIN -> E_URL -> C_EXIST (Fresh) -> C_CHK (Valid) -> C_HIT -> F_RECENT -> L_8K / L_13D / STOP_FACTS` (0 SEC requests after the first leg refreshes the file).
3. **Filing index insert-only passenger:** `C_HIT -> F_RECENT -> FI_LEG -> FI_VALID` routing seen or invalid rows to `FI_SKIP` and unseen valid rows in one batched insert per filer CIK to `FI_DB -> UI_CONS` without affecting `NameResult.error` or `leg_errors`.
4. **SEC 2xx error-body guard (`InvalidBody`):** `T_REC -> E_LIN -> E_URL -> C_EXIST -> D_LIVE -> B_BUDGET -> G_BODY (Error reply) -> ERR_BODY` (uncached, `live_completed` unchanged, `live_fetches` still records the attempt).
5. **Companyfacts gate disk check:** `W_ATOM -> CF_GATE` reading `submissions/CIK<10>.json` from disk only (0 requests) and routing due companies to `CF_PULL` and unchanged companies to `CF_KEEP` (cache reuse or `CachedNotFound`).
6. **Deep backfill older pages (`filings.files[]`):** `T_INT -> E_LIN -> E_URL -> C_EXIST -> C_CHK -> C_HIT -> F_RECENT -> DEEP_PAGE -> UI_CONS` (validates and fetches older `CIK<10>-submissions-<3>.json` pages on `backfill_accepted --deep`).
7. **Offline `--no-live` miss or poisoned cache:** `T_INT -> E_LIN -> E_URL -> C_EXIST (Miss) -> D_LIVE (No) -> ERR_MISS` on a missing file (`CacheMiss`), or `C_EXIST (Offline) -> C_CHK (InvalidBody) -> D_LIVE (No) -> ERR_MISS` on a poisoned disk file (`InvalidBody`), with 0 network traffic.

## Who can do what

| Entry point or CLI | Who | Enforced by |
|---|---|---|
| Nightly pass (`pipeline.daily`), staged onboarding (`pipeline.onboarding`), recurring jobs (`radar.spac`, `radar.shell_sweep`, `pipeline.gardener`, `pipeline.nightly_extraction`) | Machine (cron sidecar) | `pipeline/daily.py`, `pipeline/onboarding.py`, `db/write_lock.py`, `ingest/sec_budget.py` |
| Workbench enrichment, extractors, fast-lane promote (`start_ingest_job`) | User or steward (via API) | `app/routers/workbench.py` (`require_user`, daily allowance for plain users; plain users get purity-only on `/extract`, stewards get full extraction), `workbench/ingest_jobs.py` |
| `python -m pipeline.ingest_thesis --thesis <uuid>` | Operator | Local CLI (`--no-live` cache-only, `--force-refresh` bypasses price/fund cache); takes company lock per member |
| `python -m pipeline.backfill_accepted` (`--deep`, `--drift`, `--live`, `--execute`) | Operator | Dry run by default; every `--execute` (NULL-only or `--drift`) takes `repair_lock_or_exit` (exit 75 if busy) and writes a `data_repair` journal; `--drift --execute` also writes repair provenance under `data/repairs/` |
| `python -m pipeline.backfill_predecessor_filings` | Operator | Dry run by default (cache-only); `--apply` takes `repair_lock_or_exit` (exit 75 if busy), runs all four filing legs across lineage, writes `data_repair` journal |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_USER_AGENT` (`user_agent`) | `backend/domain/settings.py` | Yes (`backend`, `cron`) |
| `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC` (`sec_global_rate_per_sec`) | `backend/domain/settings.py` | Yes (`backend`, `cron`) |
| `ALPHADECK_INGEST_FETCH_CONCURRENCY` (`ingest_fetch_concurrency`) | `backend/domain/settings.py` | Yes (`backend`, `cron`) |
| `ALPHADECK_NIGHTLY_WALK_ONCE` (`nightly_walk_once`) | `backend/domain/settings.py` | Yes (`backend`, `cron`) |
| `ALPHADECK_EDGAR_RATE_PER_SEC`, `ALPHADECK_SEC_DATA_BASE`, `ALPHADECK_SEC_ARCHIVES_BASE`, `ALPHADECK_HTTP_TIMEOUT_S` | `backend/domain/settings.py` | No |
| `ALPHADECK_FREEZE_COMPLETED_FLOOR`, `ALPHADECK_INGEST_LOCK_WAIT_S`, `ALPHADECK_ONBOARD_NIGHTLY_WINDOW_DAYS`, `ALPHADECK_ONBOARD_NIGHTLY_MAX_NAMES` | `backend/domain/settings.py` | No |

## Known limits

- Normal nightly legs read `filings.recent` only (~1,000 newest filings or at least one year); older `filings.files[]` archive pages are fetched only by `pipeline.backfill_accepted --deep` (and read from disk by `acceptance.cached_listings`).
- `fact_filing_index` is insert-only (first sighting wins) to avoid nightly churn from SEC's drifting listed acceptance times; a later SEC correction to a filing's listed form or `primary_doc` is not re-versioned, and rows stored before migration `0221` keep `is_xbrl = NULL` (never counted as tagged).
- `fact_filing_index` is registered in `DISPLAY_ONLY_FACT_TABLES` and excluded from `SignalPointInTimeData` and replay mirrors; detectors never read it.
- A second recurring pass started within five minutes of an earlier pass hits the first pass's warm disk cache for recently fetched companies and can trigger the freeze coverage alarm once (loud, never silent).
- The Postgres `sec_request_budget` table coordinates all processes sharing one database, not separate databases sharing a host egress IP (for example, dev and prod running live SEC requests simultaneously on one host).
- `_stop_facts` inspects only the security's current CIK by design, never predecessor CIKs, so a predecessor's deregistration is never misread as a stop on the successor's tape.
- `fetch_submissions` calls `EdgarClient.get_json` with `validate=None`, so a syntactically valid 2xx JSON payload without `"errorType"` and without `"filings"` parses as an empty `filings.recent`, and a non-JSON 2xx payload without `"errorType"` (such as an HTML page) is written to disk and bumps `live_completed` before `json.loads` raises `JSONDecodeError`.

## Related

- Interactive flowchart: [submissions-json.html](./submissions-json.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/FILINGS.md`, `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/FEED_LOOP.md`, `docs/DASHBOARDS.md`, `docs/INVARIANTS.md`
