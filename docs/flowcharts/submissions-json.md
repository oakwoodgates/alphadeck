# SEC Submissions JSON processing flowchart

> **Code changed since last check** (verified 2026-12-29). Changed since then: `backend/ingest/edgar/extract.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

End-to-end handling of SEC per-company submissions documents (`data.sec.gov/submissions/CIK<10>.json` and, on deep repairs, older archive pages in `filings.files[]`) from caller TTL selection and CIK lineage resolution through disk caching, global SEC request pacing, 2xx error-body rejection, shared `filings.recent` fan-out, `fact_filing_index` storage, the disk-only `companyfacts` XBRL gate, and nightly health monitors. The machine fetches and fans out submissions during the nightly pass, cold-name onboarding, recurring radars, and interactive Workbench flows; the operator runs deep acceptance and predecessor backfill CLIs; users see the resulting index rows and monitor summaries across filings dashboards, Ticker Lookup, and Admin panels. Read this companion alongside the interactive visual flowchart in [submissions-json.html](./submissions-json.html) and the owning docs (`docs/FILINGS.md`, `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/FEED_LOOP.md`).

Who depends on this file, and the chart that owns each reader: the Form 4 and 4/A leg ([form-4-and-4a.md](./form-4-and-4a.md)); the 8-K item tape and the split filings ([form-8k.md](./form-8k.md)); the 13D/G tape ([schedule-13d-13g.md](./schedule-13d-13g.md)); the companyfacts filing gate ([companyfacts-xbrl.md](./companyfacts-xbrl.md)); the share-count, cash and annual extractors and the platform extraction gate ([periodic-filings.md](./periodic-filings.md)); the delisting, deregistration, rename and succession evidence on the tape monitor ([form-25-and-15.md](./form-25-and-15.md)); the SPAC radar and shell sweep ([daily-index.md](./daily-index.md)); and the ticker map the stop facts read beside it ([sec-ticker-files.md](./sec-ticker-files.md)). This chart owns the read itself, the cache and budget rules, `fact_filing_index` and the freeze floor. Nothing here sources a call input on its own: `fact_filing_index` is display only, and the legs that reach a call are described in their own charts.

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [submissions-json.html](./submissions-json.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

Per-CIK EDGAR filing index (`submissions/CIK<10>.json`) fetched once per company pass under the global Postgres SEC budget and fanned out across Form 4 / 4/A, 8-K, Schedule 13D/G, split enumeration, `fact_filing_index`, the disk-only `companyfacts` XBRL gate, tape-health stop/rename/succession monitors, and entity extractors. Older archive pages (`filings.files[]`) are read only by deep acceptance repairs and disk-only cache readers.

- Disk cache: `data/edgar_cache/submissions/CIK<10>.json` (mutable class: 5m recurring TTL vs 12h interactive TTL; atomic writes).
- Table: `fact_filing_index` (`DATA_TENANT_ID`, insert-only, `no_update` trigger, `DISPLAY_ONLY_FACT_TABLES` — off detectors and replay mirror).
- Shared fan-out: Form 4/4/A, 8-K, 13D/G, split filings, `companyfacts` XBRL disk gate, `NameResult` stop/rename/succession & freeze-coverage facts.
- SEC Endpoint & Cache Key: `data.sec.gov/submissions/CIK<10>.json` · `submissions/CIK<10>.json` (mutable)
- Freshness Dials & Lanes: Recurring: 300s (`LANE_RECURRING`) · Interactive: 12h (`LANE_INTERACTIVE`) · Offline: `--no-live`
- Global SEC Budget: Postgres `sec_request_budget` (`next_slot` atomic upsert, `LANE_DEPTH = 2` fair share)
- Index Table & Archive Depth: `fact_filing_index` (insert-only, `filings.recent` ~1,000 rows) · `filings.files[]` on `--deep` only
- Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability, #7 Inverse loudness, #9 Recall is sacred, #11 Exact membership, #12 DATA tenant

## Path

- **1. Callers & CIK Lineage** (EdgarClient TTL dials · _filers · FetchAhead)
  - `T_REC` Nightly, Onboarding & Radars: Scheduled background passes, and the steward's "Extract now", build `EdgarClient(cache_ttl_s=RECURRING_CACHE_TTL_S)` so no daytime fetch leaves a company warm into the nightly run, while back-to-back reads within one pass share a single network fetch.
  - `T_INT` Workbench, CLIs & Offline Runs: Ad-hoc Workbench actions, EDGAR-first discovery, the fast-lane member load, and operator CLIs use the default 12-hour interactive TTL (`_DEFAULT_CACHE_TTL_S`, `LANE_INTERACTIVE`), or pass `allow_live=False` (`--no-live` / tests) for strict cache-only execution.
  - `E_LIN` Resolve Lineage & Fetch-Ahead: Resolves every CIK belonging to the security's lineage (current CIK first, then standing steward adopts and confirmed predecessor links).
  - `E_URL` Build URL & Mutable Cache Key: Normalizes the CIK to 10 zero-padded digits, builds the `data.sec.gov/submissions/CIK<10>.json` URL and `submissions/CIK<10>.json` cache key, and dispatches through `EdgarClient.get_json` timed under `timed('submissions')`.
- **2. Cache, SEC Budget & Body Guard** (EdgarClient.get_json · sec_request_budget · InvalidBody)
  - `C_EXIST` Cached on Disk & Usable?: Checks `data/edgar_cache/submissions/CIK<10>.json`.
  - `C_CHK` Cached Body Passes _check_body?: Every cached read passes through `_check_body` (`_error_reply` + optional caller validator) before being returned, so an error reply written to disk before the guard existed is never served as empty data.
  - `C_HIT` Serve Cached Submissions JSON: Parses and returns the cached JSON dict with zero network traffic, zero SEC budget slots consumed, and zero increments to `live_fetches` or `live_completed`.
  - `D_LIVE` Live Pulls Allowed (allow_live)?: Live network pulls require `allow_live=True` and a configured `ALPHADECK_USER_AGENT`.
  - `ERR_MISS` Raise CacheMiss / InvalidBody: Raises `CacheMiss` for an uncached CIK (or `InvalidBody` for a poisoned cached copy) without opening a network socket.
  - `B_BUDGET` Acquire Global SEC Budget & HTTP GET: Increments `live_fetches` (attempt counter) and `note('sec_live')`, verifies `ALPHADECK_USER_AGENT`, reserves a paced slot in the per-client limiter and Postgres `sec_request_budget`, and executes `polite_get` with jittered 429/5xx backoff.
  - `G_BODY` Fresh 2xx Passes _check_body?: Inspects the fresh HTTP 2xx body with `_check_body` before counting it as a completed fetch or writing it to disk.
  - `ERR_BODY` Raise InvalidBody (Uncached): Raises `InvalidBody` (a `ValueError` subclass) without writing to the disk cache and without incrementing `live_completed`.
  - `W_ATOM` Count Completion & Write Cache: Increments both global `live_completed` and per-thread `thread_completed()` (used for per-company `NameResult.edgar_completed` under `FetchAhead`), then atomically writes `submissions/CIK<10>.json` to refresh `mtime`.
- **3. filings.recent Fan-Out** (Shared cached read across legs (0 extra fetches inside 5m recurring TTL))
  - `F_RECENT` Read filings.recent Arrays & Entity Fields: Pure helpers in `ingest/edgar/submissions.py` walk the reverse-chronological parallel arrays of `filings.recent` (~1,000 newest filings / >= 1 year) and top-level issuer fields (`cik`, `name`, `tickers`, `exchanges`, `sicDescription`, `category`, `formerNames`, `addresses`).
  - `L_F4` Form 4 & 4/A Leg: Enumerates Form `4` and `4/A` across the CIK lineage (`form4_leg_filings`, windowed to `filed_since` with no 4/A during nightly onboarding).
  - `L_8K` 8-K Item-Code Leg: Matches `CORPORATE_EVENT_FORMS` (`8-K`, `8-K/A`, and succession reports `8-K12B`/`8-K12G3`/`8-K15D5`) and parses comma-joined `items` (`parse_item_codes`) with zero per-filing document fetches.
  - `L_13D` Schedule 13D/G Leg: Matches all 8 form strings in `SCHEDULE13_FORMS` across classic (`SC`) and structured-XML (`SCHEDULE`) eras (windowed by `filed_since` during onboarding) using EDGAR's subject indexing at zero extra enumeration fetches.
  - `L_SPLITS` Split Filings Enumeration: Nightly only (`pipeline/daily.py` passes a `SplitDetector`; other walks pass none).
  - `L_EXTRACT` Entity Identity & Form Readers: Powers descriptive company identity (`parse_identity`) and periodic/offering filing enumeration (`filings_of`) for Workbench enrichment, share-count & cash/burn extractors, convertible notes, corpus sections, SPAC radar, and Gardener.
- **4. Filing Index & XBRL Gate** (fact_filing_index (DATA, insert-only, display-only) · companyfacts_gate.py (disk-only))
  - `FI_LEG` Filing Index Leg (_filing_index_leg): Reads every row of `filings.recent` across the CIK lineage (`form`, `accession`, `primary_doc`, `filed`, `accepted_raw`, `is_xbrl`) in an isolated passenger transaction.
  - `FI_VALID` Valid Row & Unseen Accession?: Loads `SELECT DISTINCT accession FROM fact_filing_index` for `(tenant_id, security_id)` once, validates each row's accession, form, and ISO filing date, and skips already-stored accessions (insert-only: first sighting wins).
  - `FI_SKIP` Skip Seen or Invalid Row: Already-stored accessions quietly no-op (idempotent count-the-table re-runs append 0 rows).
  - `FI_DB` Batched Insert -> fact_filing_index: Executes one batched `INSERT INTO fact_filing_index` per filer CIK (`DATA_TENANT_ID`, `no_update` trigger, `valid_from = public_date(accepted, filed)`, `recorded_at = now()`, `source_ref = filing_index_url`).
  - `CF_GATE` Companyfacts XBRL Gate (Disk-Only): On recurring clients (`cache_ttl_s <= RECURRING_CACHE_TTL_S`), `EdgarClient._gate_due` reads `submissions/CIK<10>.json` directly from DISK (never a network fetch) to decide if `companyfacts/CIK<10>.json` or its `.404` negative marker must be re-pulled.
  - `CF_PULL` Re-pull companyfacts/: Marks the cached `companyfacts/` document (or its `.404` marker) stale so `EdgarClient.get_text` re-fetches from SEC through the global budget; a 2xx clears any stale `.404` marker, while a 404 refreshes `.404`.
  - `CF_KEEP` Reuse Cache / CachedNotFound: No qualifying XBRL filing arrived since the last fetch (within the 6.5-day backstop): serves the cached `companyfacts` JSON from disk or raises `CachedNotFound` (status 404, `note('sec_cached_404')`) with zero SEC requests.
- **5. Monitors, Deep Pages & Consumers** (NameResult stop/rename/succession · edgar_coverage · filings.files[] · Dashboards & Radars)
  - `STOP_FACTS` Stop, Rename, Deregistration & Succession Facts: Reads the current CIK's submissions (never predecessors: a predecessor's Form 15 is the succession itself) to populate `NameResult` stop/rename/deregistration/succession evidence without judging it here.
  - `COV_FLOOR` EDGAR Coverage & Freeze Detector: Tracks distinct EDGAR-eligible CIKs (`NameResult.edgar_cik`, excluding no-CIK, missing master, `lock_busy`, `onboarding_deferred`, and catch-up skipped theses) against CIKs that completed `>= 1` live 2xx SEC fetch (`NameResult.edgar_completed > 0`, unioned across theses).
  - `DEEP_PAGE` Paginated Archive Pages (Deep Repair & Disk): Normal nightly legs NEVER fetch `filings.files[]`.
  - `UI_CONS` Filings Dashboards · IPO Radar · Platform Extraction Gate · Admin Price Feed & Cron Health: Surfaces `fact_filing_index`, stop/rename/succession facts, freeze alarms, and repaired acceptances across user research pages, steward queues, and operator health panels.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Recurring vs. interactive TTL | `cache_ttl_s <= RECURRING_CACHE_TTL_S` vs. default 12h | Recurring uses 5m TTL, `LANE_RECURRING`, `companyfacts` filing gate, and `.404` negative cache; interactive uses 12h TTL and `LANE_INTERACTIVE` | `T_REC` |
| Mutable TTL freshness | Cached file exists AND (`not allow_live` OR `now - mtime <= cache_ttl_s`) | Serve disk cache (`sec_cached`) if body valid; else fetch live or raise `CacheMiss` | `C_EXIST` |
| SEC 2xx error-body guard | Top-level JSON object contains `errorType` (or caller validator fails) | Fresh: raise `InvalidBody` uncached without bumping `live_completed`; Cached: re-fetch if live, raise if offline | `G_BODY` |
| Global SEC budget & lane share | Live fetch attempt (including retries) | Reserve slot in `sec_request_budget` behind `LANE_DEPTH = 2` semaphore; DB outage falls back to local `rate / 2` | `B_BUDGET` |
| Fetch-ahead eligibility | `allow_live` AND `ingest_fetch_concurrency > 1` AND unique CIK/member, not deferred | Prefetch lineage submissions + new Form 4/4A ahead of writer; hand over via `ReplayingEdgar` | `E_LIN` |
| Filing index insert-only & passenger | Accession already in `fact_filing_index` OR row invalid OR leg raises | Seen rows no-op; bad rows counted in `filing_index_skips`; leg errors land on `filing_index_error` only | `FI_VALID` |
| Companyfacts XBRL disk gate | Recurring client AND (`>= BACKSTOP_S` OR missing index OR `XBRL_FORMS` filing accepted after `fetched_at - ACCEPTANCE_GRACE_S`) | Due -> re-pull `companyfacts/` or retry `.404`; Not due -> reuse cache or raise `CachedNotFound` | `CF_GATE` |
| EDGAR freeze coverage floor | Live pass has `live_completed == 0` OR `fresh < freeze_completed_floor * eligible` | `daily.assess_health` pages FROZEN loudly | `COV_FLOOR` |
| Deep archive page guard | `filings.files[].name` matches `^CIK\d{10}-submissions-\d{3}\.json$` | Valid names fetched on `--deep --live` (read from the cache on `--deep` alone, and disk-only in `cached_listings`); bad names skipped/refused | `DEEP_PAGE` |

## Scenarios

1. Nightly Pass Shared Read + Fan-Out: `T_REC [5m TTL · recurring] -> E_LIN -> E_URL -> C_EXIST [Miss / stale] -> D_LIVE [Yes (live)] -> B_BUDGET -> G_BODY [No errorType] -> W_ATOM [edgar_completed] -> F_RECENT [all forms (recent)] -> L_F4 -> L_8K -> L_13D -> L_SPLITS -> L_EXTRACT -> FI_LEG -> FI_VALID [New valid] -> FI_DB [fact_filing_index] -> STOP_FACTS [tape health / rename] -> COV_FLOOR [freeze alarm] -> UI_CONS`
2. Recurring Cache Hit Within 5m: `T_REC [5m TTL · recurring] -> E_LIN -> E_URL -> C_EXIST [Fresh / offline] -> C_CHK [Valid] -> C_HIT -> F_RECENT [current CIK only] -> L_8K -> L_13D -> STOP_FACTS`
3. Filing Index Insert-Only Passenger: `C_HIT -> F_RECENT [all forms (recent)] -> FI_LEG -> FI_VALID [Seen / invalid] -> FI_SKIP -> FI_DB [fact_filing_index] -> UI_CONS`
4. SEC 2xx Error-Body Guard (InvalidBody): `T_REC [5m TTL · recurring] -> E_LIN -> E_URL -> C_EXIST [Miss / stale] -> D_LIVE [Yes (live)] -> B_BUDGET -> G_BODY [Error reply] -> ERR_BODY`
5. Companyfacts Gate Disk Check: `W_ATOM [disk read (0 req)] -> CF_GATE [Due / 6.5d / missing] -> CF_PULL -> CF_KEEP`
6. Deep Backfill Older Pages (filings.files[]): `T_INT [12h TTL / offline] -> E_LIN -> E_URL -> C_EXIST [Fresh / offline] -> C_CHK [Valid] -> C_HIT -> F_RECENT [--deep / cached_listings] -> DEEP_PAGE [acceptance repairs] -> UI_CONS`
7. Offline --no-live Miss / Poisoned Guard: `T_INT [12h TTL / offline] -> E_LIN -> E_URL -> C_EXIST [Fresh / offline] -> C_CHK [InvalidBody] -> D_LIVE [No (--no-live)] -> ERR_MISS`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Cache-first client, TTL dials, InvalidBody, negative cache | `backend/ingest/edgar/client.py` | `EdgarClient, RECURRING_CACHE_TTL_S, _check_body, InvalidBody, CachedNotFound, would_fetch` | `C_EXIST` |
| Global Postgres SEC budget & lane fair share | `backend/ingest/sec_budget.py, migrations/0058` | `SecBudget, BudgetStore, LANE_RECURRING, LANE_INTERACTIVE, LANE_DEPTH` | `B_BUDGET` |
| Submissions URL, parallel-array parsers, identity, deep pages | `backend/ingest/edgar/submissions.py` | `fetch_submissions, filings_of, index_filings, parse_identity, edgar_tickers, delisting_filings, deregistration, acceptance_times_deep, listings_deep` | `F_RECENT` |
| CIK lineage resolution (current + adopts + predecessors) | `backend/securities/cik_lineage.py` | `lineage, predecessor_ciks, ciks_for, cik10` | `E_LIN` |
| Concurrent fetch-ahead & handoff replay | `backend/pipeline/fetch_ahead.py` | `FetchAhead, Handoff, ReplayingEdgar, fetch_workers, thread_completed` | `E_LIN` |
| Per-thesis ingest legs, passenger, stop facts & NameResult | `backend/pipeline/ingest_thesis.py, walk_memo.py` | `_filers, _form4_leg, _form8k_leg, _schedule13_leg, _filing_index_leg, _stop_facts, NameResult, WalkMemo` | `STOP_FACTS` |
| Filing index insert-only ingest & schema | `backend/ingest/edgar/filing_index.py, migrations/0070, 0221` | `ingest_filing_index, stored_accessions, parse_is_xbrl, fact_filing_index` | `FI_DB` |
| Display-only fact registry & public clock | `backend/db/bitemporal.py, db/public_clock.py` | `DISPLAY_ONLY_FACT_TABLES, _FACT_IDENTITY, PublicTime` | `FI_DB` |
| Companyfacts XBRL disk gate & acceptance helpers | `backend/ingest/edgar/companyfacts_gate.py, acceptance.py` | `companyfacts_due, XBRL_FORMS, request_free_acceptance, trusted_listed, cached_listings` | `CF_GATE` |
| EDGAR freeze coverage floor & nightly health | `backend/pipeline/edgar_coverage.py, pipeline/daily.py` | `EdgarCoverage, company_sets, coverage_of, assess_health` | `COV_FLOOR` |
| Split enumeration & succession evidence readers | `backend/pipeline/backfill_splits.py, detect_splits.py, ingest/edgar/succession.py` | `SecReader, succession_filings, succession_context` | `L_SPLITS` |
| Deep acceptance backfill, onboarding & downstream readers | `backend/pipeline/backfill_accepted.py, onboarding.py, dashboards/filings.py, radar/ipos.py` | `run_backfill, _edgar_client, read_filing_rows, index_fold` | `UI_CONS` |

## Who can do what

| Entry point or CLI | Who | Enforced by |
|---|---|---|
| Nightly pass (`pipeline.daily`), staged onboarding (`pipeline.onboarding`), recurring jobs (`radar.spac`, `radar.shell_sweep`, `pipeline.nightly_extraction`) | Machine (cron sidecar) | `pipeline/daily.py`, `pipeline/onboarding.py`, `db/write_lock.py`, `ingest/sec_budget.py` |
| Thesis Gardener: `python -m pipeline.gardener` or `POST /build/theses/{thesis_id}/gardener-check` (on no schedule) | Operator (CLI); any signed-in user on their own card (route, cache-only) | `app/routers/build_studio.py` (`get_thesis_or_404`), `pipeline/gardener.py` |
| Workbench enrichment, extractors, the fast-lane member load (`start_ingest_job`) | User or steward (via API) | `app/routers/workbench.py` (`require_user`, daily allowance for plain users; plain users get purity-only on `/extract`, stewards get full extraction), `workbench/ingest_jobs.py` |
| Admin "Extract now" (`POST /admin/platform-values/{id}/extract`), on the recurring dial | Steward | `app/routers/admin_platform_values.py` (`require_super_admin`), client from `app/deps.py::get_platform_sec_client` |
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

- Normal nightly legs read `filings.recent` only (~1,000 newest filings or at least one year); older `filings.files[]` archive pages are fetched only by `pipeline.backfill_accepted --deep --live` (and read from disk by `acceptance.cached_listings`), so a filing that scrolled out of `recent` before a leg read it is never stored, and nothing counts or flags the miss (the deep backfill fills acceptance times on stored Form 4 rows only; it adds no filing).
- A `fact_filing_index` row with no trusted acceptance counts on the public clock from 22:00 ET on its filing date, so a history view can show such a filing hours after it was public, never before (display only; no detector reads the table).
- Freshness is the file's age, not the pass: a fetch-ahead worker may fetch a company's index well before the writer reaches it, and any read more than `RECURRING_CACHE_TTL_S` (300 s) after that fetch goes to SEC again, so a slow walk can cost a second request for the same index.
- `filings_of`, `form8k_filings` and `schedule13_filings` index the accession and date arrays without a length check, so a `filings.recent` whose parallel arrays are shorter than `form` raises `IndexError` and fails the Form 4, 8-K or 13D/G leg (fail-visible on `leg_errors`), while the filing index, the stop facts and the companyfacts gate read the same document without error.
- `fact_filing_index` is insert-only (first sighting wins) to avoid nightly churn from SEC's drifting listed acceptance times; a later SEC correction to a filing's listed form or `primary_doc` is not re-versioned, and rows stored before migration `0221` keep `is_xbrl = NULL` (never counted as tagged).
- `fact_filing_index` is registered in `DISPLAY_ONLY_FACT_TABLES` and excluded from `SignalPointInTimeData` and replay mirrors; detectors never read it.
- A second recurring pass started within five minutes of an earlier pass hits the first pass's warm disk cache for recently fetched companies and can trigger the freeze coverage alarm once (loud, never silent).
- The Postgres `sec_request_budget` table coordinates all processes sharing one database, not separate databases sharing a host egress IP (for example, dev and prod running live SEC requests simultaneously on one host).
- `_stop_facts` inspects only the security's current CIK by design, never predecessor CIKs, so a predecessor's deregistration is never misread as a stop on the successor's tape.
- `fetch_submissions` calls `EdgarClient.get_json` with `validate=None`, so a syntactically valid 2xx JSON payload without `"errorType"` and without `"filings"` parses as an empty `filings.recent`, and a non-JSON 2xx payload without `"errorType"` (such as an HTML page) is written to disk and bumps `live_completed` before `json.loads` raises `JSONDecodeError`.

## Acceptance questions

1. A company files an 8-K at 5 PM. When tonight's pass reads its submissions index, is it fetched from SEC again or served from a copy cached earlier that day?
2. A filing appears in a company's submissions index. What row is stored for it, from what date does that row count, and can it change a call?
3. SEC later changes a stored filing's listed form or primary document in the submissions index. What happens to the stored row?
4. SEC answers a submissions request with HTTP 200 but an error body. Is it written to the cache or counted as a completed fetch, and what happens next?
5. A filing scrolled out of the newest entries in `filings.recent` before any leg read it. Does a nightly leg ever see it, and what can?
6. SEC stops answering mid-night and most companies' submissions fetches fail. How does the pass notice, and where does it say so?

## Related

- Interactive flowchart: [submissions-json.html](./submissions-json.html)
- Downstream charts: [form-4-and-4a.md](./form-4-and-4a.md) (the Form 4 and 4/A leg), [form-8k.md](./form-8k.md) (the 8-K tape and split filings), [schedule-13d-13g.md](./schedule-13d-13g.md) (the 13D/G tape), [companyfacts-xbrl.md](./companyfacts-xbrl.md) (the filing-gated companyfacts read), [periodic-filings.md](./periodic-filings.md) (the extractors and the extraction gate), [form-25-and-15.md](./form-25-and-15.md) (tape health), [daily-index.md](./daily-index.md) (the SPAC radar and shell sweep), [sec-ticker-files.md](./sec-ticker-files.md) (the ticker map)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/FILINGS.md`, `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/FEED_LOOP.md`, `docs/DASHBOARDS.md`, `docs/INVARIANTS.md`
