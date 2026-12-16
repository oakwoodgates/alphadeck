# SEC Submissions JSON processing flowchart

End-to-end handling of SEC per-company submissions documents (`data.sec.gov/submissions/CIK<10>.json` and, on deep repairs, older archive pages in `filings.files[]`) from caller TTL selection and CIK lineage resolution through disk caching, global SEC request pacing, 2xx error-body rejection, shared `filings.recent` fan-out, `fact_filing_index` storage, the disk-only `companyfacts` XBRL gate, and nightly health monitors. The machine fetches and fans out submissions during the nightly pass, cold-name onboarding, recurring radars, and interactive Workbench flows; the operator runs deep acceptance and predecessor backfill CLIs; users see the resulting index rows and monitor summaries across filings dashboards, Ticker Lookup, and Admin panels. Read this companion alongside the interactive visual flowchart in [submissions-json.html](./submissions-json.html) and the owning docs (`docs/FILINGS.md`, `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/FEED_LOOP.md`).

Who depends on this file, and the chart that owns each reader: the Form 4 and 4/A leg ([form-4-and-4a.md](./form-4-and-4a.md)); the 8-K item tape and the split filings ([form-8k.md](./form-8k.md)); the 13D/G tape ([schedule-13d-13g.md](./schedule-13d-13g.md)); the companyfacts filing gate ([companyfacts-xbrl.md](./companyfacts-xbrl.md)); the share-count, cash and annual extractors and the platform extraction gate ([periodic-filings.md](./periodic-filings.md)); the delisting, deregistration, rename and succession evidence on the tape monitor ([form-25-and-15.md](./form-25-and-15.md)); the SPAC radar and shell sweep ([daily-index.md](./daily-index.md)); and the ticker map the stop facts read beside it ([sec-ticker-files.md](./sec-ticker-files.md)). This chart owns the read itself, the cache and budget rules, `fact_filing_index` and the freeze floor. Nothing here sources a call input on its own: `fact_filing_index` is display only, and the legs that reach a call are described in their own charts.

Generated from the data block of [submissions-json.html](./submissions-json.html) by `python scripts/flowcharts.py --write`: edit the data, never this file. CI runs `--check`.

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

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Callers & CIK Lineage"]
        T_REC(["Nightly, Onboarding & Radars: RECURRING_CACHE_TTL_S (300s) · LANE_RECURRING"])
        T_INT(["Workbench, CLIs & Offline Runs: 12h default TTL (LANE_INTERACTIVE) · --no-live"])
        E_LIN["Resolve Lineage & Fetch-Ahead: _filers(conn, sec) · FetchAhead -#gt; ReplayingEdgar"]
        E_URL["Build URL & Mutable Cache Key: submissions_url() -#gt; submissions/CIK{10}.json"]
    end
    subgraph S2["2. Cache, SEC Budget & Body Guard"]
        C_EXIST{"Cached on Disk & Usable?: exists AND (not allow_live OR age #lt;= ttl)"}
        C_CHK{"Cached Body Passes _check_body?: Rejects SEC 2xx errorType replies on disk"}
        C_HIT["Serve Cached Submissions JSON: note('sec_cached') · 0 live_fetches / completed"]
        D_LIVE{"Live Pulls Allowed (allow_live)?: Explicit opt-in; tests & --no-live stay offline"}
        ERR_MISS("Raise CacheMiss / InvalidBody: 0 network requests · fail-visible")
        B_BUDGET[["Acquire Global SEC Budget & HTTP GET: sec_request_budget upsert · LANE_DEPTH=2 · polite_get"]]
        G_BODY{"Fresh 2xx Passes _check_body?: Checked BEFORE live_completed & cache write"}
        ERR_BODY("Raise InvalidBody (Uncached): live_fetches kept · live_completed NOT bumped")
        W_ATOM[("Count Completion & Write Cache: live_completed++ · thread_completed++ · write_atomic")]
    end
    subgraph S3["3. filings.recent Fan-Out"]
        F_RECENT["Read filings.recent Arrays & Entity Fields: form, accession, filingDate, reportDate, primaryDocument, acceptanceDateTime, items, isXBRL"]
        L_F4["Form 4 & 4/A Leg: form4_leg_filings -#gt; fact_insider_txn"]
        L_8K["8-K Item-Code Leg: form8k_filings -#gt; fact_corporate_event"]
        L_13D["Schedule 13D/G Leg: schedule13_filings -#gt; fact_activist_stake"]
        L_SPLITS["Split Filings Enumeration: SecReader.index -#gt; 6-K, Reg A & wide forms"]
        L_EXTRACT["Entity Identity & Form Readers: parse_identity · filings_of · SPAC & Gardener"]
    end
    subgraph S4["4. Filing Index & XBRL Gate"]
        FI_LEG["Filing Index Leg (_filing_index_leg): index_filings() · all forms · never windowed"]
        FI_VALID{"Valid Row & Unseen Accession?: stored_accessions check · per-row validation"}
        FI_SKIP("Skip Seen or Invalid Row: First sighting wins · bad rows counted")
        FI_DB[("Batched Insert -#gt; fact_filing_index: executemany · valid_from = filed · no_update")]
        CF_GATE{"Companyfacts XBRL Gate (Disk-Only): companyfacts_due() · 6.5d backstop · XBRL_FORMS + 24h grace"}
        CF_PULL[["Re-pull companyfacts/: Fetch XBRL JSON or retry .404"]]
        CF_KEEP("Reuse Cache / CachedNotFound: 0 requests · note('sec_cached') or note('sec_cached_404')")
    end
    subgraph S5["5. Monitors, Deep Pages & Consumers"]
        STOP_FACTS["Stop, Rename, Deregistration & Succession Facts: _stop_facts() -#gt; NameResult (runs even on lock_busy)"]
        COV_FLOOR["EDGAR Coverage & Freeze Detector: NameResult.edgar_cik / edgar_completed -#gt; edgar_coverage.py"]
        DEEP_PAGE[["Paginated Archive Pages (Deep Repair & Disk): CIK{10}-submissions-{3}.json · _PAGE_NAME regex guard"]]
        UI_CONS[/"Filings Dashboards · IPO Radar · Platform Extraction Gate · Admin Price Feed & Cron Health: dashboards/filings.py (deduped + folded) · radar/ipos.py · platform_values/extraction.py · tape_health / rename_probe / Admin"/]
    end

    T_REC -->|"5m TTL · recurring"| E_LIN
    T_INT -->|"12h TTL / offline"| E_LIN
    E_LIN --> E_URL
    E_URL --> C_EXIST
    C_EXIST -->|"Fresh / offline"| C_CHK
    C_EXIST -->|"Miss / stale"| D_LIVE
    C_CHK -->|"InvalidBody"| D_LIVE
    C_CHK -->|"Valid"| C_HIT
    D_LIVE -->|"No (--no-live)"| ERR_MISS
    D_LIVE -->|"Yes (live)"| B_BUDGET
    B_BUDGET --> G_BODY
    G_BODY -->|"Error reply"| ERR_BODY
    G_BODY -->|"No errorType"| W_ATOM
    C_HIT --> F_RECENT
    W_ATOM --> F_RECENT
    F_RECENT --> L_F4
    F_RECENT --> L_8K
    F_RECENT --> L_13D
    F_RECENT --> L_SPLITS
    F_RECENT --> L_EXTRACT
    F_RECENT -->|"all forms (recent)"| FI_LEG
    W_ATOM -.->|"disk read (0 req)"| CF_GATE
    FI_LEG --> FI_VALID
    FI_VALID -->|"Seen / invalid"| FI_SKIP
    FI_VALID -->|"New valid"| FI_DB
    CF_GATE -->|"Due / 6.5d / missing"| CF_PULL
    CF_GATE -->|"Not due"| CF_KEEP
    F_RECENT -->|"current CIK only"| STOP_FACTS
    FI_DB -->|"fact_filing_index"| UI_CONS
    W_ATOM -.->|"edgar_completed"| COV_FLOOR
    F_RECENT -.->|"--deep / cached_listings"| DEEP_PAGE
    STOP_FACTS -->|"tape health / rename"| UI_CONS
    COV_FLOOR -->|"freeze alarm"| UI_CONS
    DEEP_PAGE -.->|"acceptance repairs"| UI_CONS
```

## Steps

### 1. Callers & CIK Lineage

Stage `S1`: EdgarClient TTL dials · _filers · FetchAhead

- `T_REC` Nightly, Onboarding & Radars (RECURRING_CACHE_TTL_S (300s) · LANE_RECURRING), trigger.
  Scheduled background passes, and the steward's "Extract now", build `EdgarClient(cache_ttl_s=RECURRING_CACHE_TTL_S)` so no daytime fetch leaves a company warm into the nightly run, while back-to-back reads within one pass share a single network fetch.
  - Nightly pass (`pipeline/daily.py` -> `ingest_thesis.py`) builds one recurring client per thesis and skips repeat company walks across theses when `nightly_walk_once` is enabled (`pipeline/walk_memo.py`).
  - Staged cold-name onboarding (`pipeline/onboarding.py`) builds a single recurring client (`_edgar_client`), runs serially outside the nightly window, and so draws from `LANE_RECURRING` (the lane follows the dial) while interactive Workbench traffic keeps its fair share.
  - Recurring jobs and monitors (`radar/spac.py`, `radar/shell_sweep.py`, `pipeline/gardener.py`, `pipeline/successor_cik.py`, `pipeline/ingest_fundamentals.py`, `pipeline/nightly_extraction.py`, `pipeline/extract_values.py`; `git grep RECURRING_CACHE_TTL_S` lists the rest) also use the recurring dial; the dial itself (`cache_ttl_s <= RECURRING_CACHE_TTL_S`) turns on the filing-gated `companyfacts` check, the `.404` negative cache and the recurring budget lane.
  - Not only scheduled work: the steward's "Extract now" (`POST /admin/platform-values/{id}/extract`) gets its client from `app/deps.py::get_platform_sec_client`, also on the recurring dial.
  - Code: `backend/ingest/edgar/client.py::RECURRING_CACHE_TTL_S`, `backend/pipeline/daily.py`, `backend/pipeline/onboarding.py::_edgar_client`, `backend/pipeline/walk_memo.py`, `backend/app/deps.py::get_platform_sec_client`
  - Invariants: #1 No lookahead, #12 DATA tenant
- `T_INT` Workbench, CLIs & Offline Runs (12h default TTL (LANE_INTERACTIVE) · --no-live), trigger.
  Ad-hoc Workbench actions, EDGAR-first discovery, fast-lane promote, and operator CLIs use the default 12-hour interactive TTL (`_DEFAULT_CACHE_TTL_S`, `LANE_INTERACTIVE`), or pass `allow_live=False` (`--no-live` / tests) for strict cache-only execution.
  - Interactive callers: `workbench/enrichment.py`, fast-lane promote (`app/routers/workbench.py` calls `ingest_thesis` with no client, so it builds a 12h one), discovery and the chain draft (`app/deps.py::get_edgar_client`), and Workbench extraction (`app/routers/workbench.py::extract_scoring_facts`, which builds its own `EdgarClient(allow_live=True)`).
  - The extractors (`extract.py`, `annual_shares.py`, `annual_runway.py`, `converts.py`, `corpus/extract_sections.py`) take the caller's client: interactive from the Workbench, recurring from the nightly extraction.
  - Operator CLIs: `pipeline.ingest_thesis` (live on the 12h dial, or `--no-live`), `pipeline.backfill_accepted` (cache-only by default, `--live` refills under 12h TTL), `pipeline.backfill_predecessor_filings`, `pipeline.backfill_splits`, `pipeline.relink_amendments` (cache-only).
  - Interactive clients never consult the recurring `.404` negative cache or the filing-gated `companyfacts` rule (any client may still write a `.404` marker).
  - Code: `backend/ingest/edgar/client.py::_DEFAULT_CACHE_TTL_S`, `backend/workbench/enrichment.py`, `backend/pipeline/backfill_accepted.py`, `backend/pipeline/backfill_predecessor_filings.py`
  - Invariants: #11 Exact membership
- `E_LIN` Resolve Lineage & Fetch-Ahead (_filers(conn, sec) · FetchAhead -> ReplayingEdgar), process.
  Resolves every CIK belonging to the security's lineage (current CIK first, then standing steward adopts and confirmed predecessor links). On live thesis walks, `FetchAhead` overlaps submissions and Form 4 pulls ahead of the serial company-locked writer.
  - `_filers` calls `securities/cik_lineage.py` (`security_master.cik`, standing `security_cik_change` adopts, standing `security_predecessor` links). Returns `()` (0 fetches) when `sec.cik` is empty.
  - When `allow_live=True` and `Settings.ingest_fetch_concurrency > 1`, `FetchAhead` plans up to `2 * workers` companies ahead (skipping deferred onboarding names, duplicate basket rows, and CIKs already fetched this walk) and prefetches the submissions of every lineage CIK, the new Form 4 and 4/A documents and the price pull.
  - Worker results (the parsed document or the exception) hand over via `Handoff` / `ReplayingEdgar` to the writer's FIRST read of that key only (the Form 4 leg); every later leg reads through the real client, from disk, while all DB writes stay serialized under the company advisory lock (`db/write_lock.py`).
  - Code: `backend/securities/cik_lineage.py`, `backend/pipeline/ingest_thesis.py::_filers`, `backend/pipeline/fetch_ahead.py::FetchAhead`
  - Invariants: #9 Recall is sacred, #11 Exact membership
- `E_URL` Build URL & Mutable Cache Key (submissions_url() -> submissions/CIK{10}.json), process.
  Normalizes the CIK to 10 zero-padded digits, builds the `data.sec.gov/submissions/CIK<10>.json` URL and `submissions/CIK<10>.json` cache key, and dispatches through `EdgarClient.get_json` timed under `timed('submissions')`.
  - Base URL comes from `Settings.sec_data_base` (`https://data.sec.gov`).
  - Because `submissions/` is NOT in `_IMMUTABLE_PREFIXES` (`('forms/',)`) and not a finished dated index or `companyfacts/`, `_is_stale` treats it as a plain mutable key (default-refresh policy: safe against silent staleness).
  - `get_json` wraps `submissions/` calls with `timed('submissions')` on metered passes (`ingest/instrument.py`).
  - Code: `backend/ingest/edgar/submissions.py::fetch_submissions`, `backend/ingest/edgar/submissions.py::submissions_url`, `backend/ingest/edgar/client.py::EdgarClient.get_json`
  - Invariants: #1 No lookahead

### 2. Cache, SEC Budget & Body Guard

Stage `S2`: EdgarClient.get_json · sec_request_budget · InvalidBody

- `C_EXIST` Cached on Disk & Usable? (exists AND (not allow_live OR age <= ttl)), decision.
  Checks `data/edgar_cache/submissions/CIK<10>.json`. With `allow_live=False`, any existing cached file is served even if older than the TTL (preferring stale disk data over `CacheMiss`); with `allow_live=True`, age must satisfy `now - mtime <= cache_ttl_s`.
  - Within one nightly pass (`RECURRING_CACHE_TTL_S = 300s`), the first leg (or `FetchAhead`) refreshes a stale file; Form 8-K, Schedule 13D/G, Filing Index, the split check, and `_stop_facts` read soon after and hit the fresh disk file.
  - The rule is the file's age, not the pass: a read more than 300 s after the fetch (a fetch-ahead worker that ran far ahead of the writer, or a slow name) is stale and fetches again.
  - Across passes (5m TTL), no daytime warmth survives into the nightly run, closing stale-index blind spots.
  - Code: `backend/ingest/edgar/client.py::EdgarClient.get_text`, `backend/ingest/edgar/client.py::EdgarClient._is_stale`
  - Invariants: #1 No lookahead
- `C_CHK` Cached Body Passes _check_body? (Rejects SEC 2xx errorType replies on disk), decision.
  Every cached read passes through `_check_body` (`_error_reply` + optional caller validator) before being returned, so an error reply written to disk before the guard existed is never served as empty data.
  - Fast path: `_error_reply` checks `lstrip().startswith('{')` and `'"errorType"' in text` before calling `json.loads`, costing one prefix check and substring scan on real documents.
  - If `InvalidBody` fires on a cached file and `allow_live=True`, `get_text` sets `cached = False` and falls through to re-fetch and overwrite the poisoned copy.
  - If `allow_live=False`, `InvalidBody` re-raises directly (never served and never disguised as a silent `CacheMiss`).
  - Code: `backend/ingest/edgar/client.py::_check_body`, `backend/ingest/edgar/client.py::_error_reply`, `backend/ingest/edgar/client.py::InvalidBody`
  - Invariants: #9 Recall is sacred
- `C_HIT` Serve Cached Submissions JSON (note('sec_cached') · 0 live_fetches / completed), process.
  Parses and returns the cached JSON dict with zero network traffic, zero SEC budget slots consumed, and zero increments to `live_fetches` or `live_completed`.
  - Records `note('sec_cached')` on the pass timing meter.
  - Used by the 2nd and later reads of the same CIK in a company walk (8-K, 13D/G, filing index, the nightly's split check, `_stop_facts`), plus offline `--no-live` and pytest runs.
  - Code: `backend/ingest/edgar/client.py::EdgarClient.get_text`, `backend/ingest/instrument.py::note`
- `D_LIVE` Live Pulls Allowed (allow_live)? (Explicit opt-in; tests & --no-live stay offline), decision.
  Live network pulls require `allow_live=True` and a configured `ALPHADECK_USER_AGENT`. Cache-only clients never open the Postgres SEC budget connection or touch the network.
  - When `allow_live=False`, an uncached key raises `CacheMiss` (and a poisoned cached key re-raises `InvalidBody` directly from `C_CHK`).
  - Tests keep `allow_live=False` against fixture caches so the suite never contacts SEC.
  - Code: `backend/ingest/edgar/client.py::EdgarClient.get_text`, `backend/ingest/__init__.py::CacheMiss`
- `ERR_MISS` Raise CacheMiss / InvalidBody (0 network requests · fail-visible), skip.
  Raises `CacheMiss` for an uncached CIK (or `InvalidBody` for a poisoned cached copy) without opening a network socket. Callers either record the leg error or leave optional monitor/backfill scopes empty and counted.
  - In `ingest_thesis`, an unhandled `CacheMiss` rolls back only that leg and records it on `NameResult.leg_errors` (or `filing_index_error` for the passenger).
  - In `backfill_accepted`, `CacheMiss` leaves the scope NULL and increments `scopes_no_submissions`.
  - Code: `backend/ingest/__init__.py::CacheMiss`, `backend/ingest/edgar/client.py::InvalidBody`
  - Invariants: #9 Recall is sacred
- `B_BUDGET` Acquire Global SEC Budget & HTTP GET (sec_request_budget upsert · LANE_DEPTH=2 · polite_get), external.
  Increments `live_fetches` (attempt counter) and `note('sec_live')`, verifies `ALPHADECK_USER_AGENT`, reserves a paced slot in the per-client limiter and Postgres `sec_request_budget`, and executes `polite_get` with jittered 429/5xx backoff.
  - Global budget (`ingest/sec_budget.py`, migration `0058`): one dedicated autocommit connection executes `INSERT ... ON CONFLICT (id) DO UPDATE SET next_slot = GREATEST(b.next_slot, now()) + 1/rate RETURNING slot, now()`, then sleeps outside Postgres.
  - Lane fairness: each `(process, lane)` holds a `BoundedSemaphore(LANE_DEPTH)` (`recurring` vs `interactive`) so busy lanes alternate and neither starves the other; a single busy lane takes the full budget.
  - Fail-safe politeness: if Postgres is unreachable or times out (`_STATEMENT_TIMEOUT_MS`), falls back to a local `RateLimiter(rate / 2)` (`sec_budget_fallback`), retrying Postgres after `FALLBACK_RETRY_S`.
  - Reactive throttle: on HTTP `429` or `503`, `polite_get` jitters exponential backoff and calls `_throttled()` to push `next_slot` out globally for every process.
  - Code: `backend/ingest/sec_budget.py::SecBudget`, `backend/db/migrations/0058_sec_request_budget.sql`, `backend/ingest/http.py::polite_get`, `backend/ingest/edgar/client.py::EdgarClient._fetch`
  - Invariants: #9 Recall is sacred
- `G_BODY` Fresh 2xx Passes _check_body? (Checked BEFORE live_completed & cache write), decision.
  Inspects the fresh HTTP 2xx body with `_check_body` before counting it as a completed fetch or writing it to disk. Prevents SEC 2xx-wrapped error replies (`{"errorType": ...}`) from poisoning the cache or fooling the freeze detector.
  - HTTP 4xx/5xx errors already raised inside `polite_get` (never reaching here, never incrementing `live_completed`).
  - A 2xx body carrying top-level `errorType` raises `InvalidBody` here.
  - The guard does not check that the body is JSON: `fetch_submissions` passes no `validate`, so a non-JSON 2xx body (an HTML page) passes, is counted in `live_completed` and cached, and only then raises `json.JSONDecodeError` in `get_json` (Known limits).
  - Code: `backend/ingest/edgar/client.py::EdgarClient.get_text`, `backend/ingest/edgar/client.py::_check_body`
  - Invariants: #9 Recall is sacred
- `ERR_BODY` Raise InvalidBody (Uncached) (live_fetches kept · live_completed NOT bumped), skip.
  Raises `InvalidBody` (a `ValueError` subclass) without writing to the disk cache and without incrementing `live_completed`. The attempt remains in `live_fetches` so failed attempts never mask a frozen feed.
  - Because `live_completed` is unchanged, `pipeline/edgar_coverage.py` does not credit this company with fresh SEC data.
  - Because nothing is written to `data/edgar_cache/`, the next read of the key goes to SEC again instead of serving a poisoned body for the TTL.
  - Code: `backend/ingest/edgar/client.py::InvalidBody`, `backend/ingest/edgar/client.py::EdgarClient.get_text`
  - Invariants: #9 Recall is sacred
- `W_ATOM` Count Completion & Write Cache (live_completed++ · thread_completed++ · write_atomic), store.
  Increments both global `live_completed` and per-thread `thread_completed()` (used for per-company `NameResult.edgar_completed` under `FetchAhead`), then atomically writes `submissions/CIK<10>.json` to refresh `mtime`.
  - `write_atomic` writes to a temp file and renames so concurrent threads or processes never read a half-written JSON document.
  - Refreshing `mtime` makes all subsequent legs of the same company walk free cache hits inside `RECURRING_CACHE_TTL_S`.
  - Code: `backend/ingest/edgar/client.py::EdgarClient.get_text`, `backend/ingest/__init__.py::write_atomic`
  - Invariants: #1 No lookahead

### 3. filings.recent Fan-Out

Stage `S3`: Shared cached read across legs (0 extra fetches inside 5m recurring TTL)

- `F_RECENT` Read filings.recent Arrays & Entity Fields (form, accession, filingDate, reportDate, primaryDocument, acceptanceDateTime, items, isXBRL), process.
  Pure helpers in `ingest/edgar/submissions.py` walk the reverse-chronological parallel arrays of `filings.recent` (~1,000 newest filings / >= 1 year) and top-level issuer fields (`cik`, `name`, `tickers`, `exchanges`, `sicDescription`, `category`, `formerNames`, `addresses`).
  - Missing keys read as empty everywhere. Short parallel arrays are another matter: `index_filings`, `delisting_filings`, `deregistration` and the companyfacts gate guard every index, but `filings_of`, `form8k_filings` and `schedule13_filings` index the accession and date arrays unguarded, so a short array raises `IndexError` and fails that leg (Known limits).
  - Preserves both `filingDate` and `reportDate` (`filings_of`) so downstream share-count staleness gates compare cover dates against period end rather than filing date.
  - Top-level identity fields are treated as descriptive identity, never as call-triggering facts (invariant #3).
  - Code: `backend/ingest/edgar/submissions.py::filings_of`, `backend/ingest/edgar/submissions.py::index_filings`, `backend/ingest/edgar/submissions.py::parse_identity`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #9 Recall is sacred
- `L_F4` Form 4 & 4/A Leg (form4_leg_filings -> fact_insider_txn), process.
  Enumerates Form `4` and `4/A` across the CIK lineage (`form4_leg_filings`, windowed to `filed_since` with no 4/A during nightly onboarding). Fetches unseen XMLs into immutable `forms/` cache and resolves `acceptanceDateTime` via `resolve_filing_acceptance`.
  - Skips already-stored accessions (`existing_accessions`, including held filings) and filters other-issuer reporting-owner filings outside the security's CIK lineage.
  - Untrusted listed `acceptanceDateTime` (outside 06:00-22:00 ET or wrong ET date) falls back to the filing's immutable header, then to the ET end of `filingDate`.
  - Code: `backend/pipeline/ingest_thesis.py::_form4_leg`, `backend/ingest/edgar/form4a.py::form4_leg_filings`, `backend/ingest/edgar/acceptance.py::resolve_filing_acceptance`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `L_8K` 8-K Item-Code Leg (form8k_filings -> fact_corporate_event), process.
  Matches `CORPORATE_EVENT_FORMS` (`8-K`, `8-K/A`, and succession reports `8-K12B`/`8-K12G3`/`8-K15D5`) and parses comma-joined `items` (`parse_item_codes`) with zero per-filing document fetches.
  - Blank `items` parses to `None` (unresolved), never `[]`; resolving items later appends a new version on `fact_corporate_event`.
  - Dates `valid_from` via `resolve_public_acceptance` (rolled 17:30-22:00 ET prior-business-day trust + cache-only header fallback).
  - Code: `backend/pipeline/ingest_thesis.py::_form8k_leg`, `backend/ingest/edgar/submissions.py::form8k_filings`, `backend/ingest/edgar/form8k.py::ingest_form8k`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #9 Recall is sacred
- `L_13D` Schedule 13D/G Leg (schedule13_filings -> fact_activist_stake), process.
  Matches all 8 form strings in `SCHEDULE13_FORMS` across classic (`SC`) and structured-XML (`SCHEDULE`) eras (windowed by `filed_since` during onboarding) using EDGAR's subject indexing at zero extra enumeration fetches.
  - Fetches structured `.xml` covers and non-XML 13D SGML headers inline (non-XML 13G skips document fetch by design), screens outbound 13D-family stakes (`subject_cik != owner_cik`; a 13G is not screened), and appends to `fact_activist_stake`.
  - Code: `backend/pipeline/ingest_thesis.py::_schedule13_leg`, `backend/ingest/edgar/submissions.py::schedule13_filings`, `backend/ingest/edgar/schedule13.py`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #9 Recall is sacred
- `L_SPLITS` Split Filings Enumeration (SecReader.index -> 6-K, Reg A & wide forms), process.
  Nightly only (`pipeline/daily.py` passes a `SplitDetector`; other walks pass none). Runs in `_ingest_one` right after the filing-index leg and BEFORE the price leg so a split confirmed today is in force before EOD bars normalize. `SecReader.index` reads the current CIK's submissions once per company check; predecessor CIKs are not read here.
  - Enumerates `SEC_FORMS` from `filings.recent` (`6-K`, `6-K/A`, Reg A `1-A`/`1-A/A`/`1-A POS`/`1-U`, and `8-K`/`8-K/A` with a split item or unresolved items) alongside the stored 8-Ks with a split item (`SPLIT_8K_ITEMS`).
  - The targeted wide forms (`WIDE_FORMS`: periodic reports, ADR registrations, prospectuses) are read only for a split whose window holds no agreeing filing, never for every company.
  - Also shared with `pipeline/backfill_splits.py` and call-off filing detection.
  - Code: `backend/pipeline/backfill_splits.py::SecReader`, `backend/pipeline/detect_splits.py`, `backend/pipeline/ingest_thesis.py::_ingest_one`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `L_EXTRACT` Entity Identity & Form Readers (parse_identity · filings_of · SPAC & Gardener), process.
  Powers descriptive company identity (`parse_identity`) and periodic/offering filing enumeration (`filings_of`) for Workbench enrichment, share-count & cash/burn extractors, convertible notes, corpus sections, SPAC radar, and Gardener.
  - `parse_identity` extracts sector (`sicDescription`), primary exchange, active/inactive heuristic, HTML-stripped `category`, `formerNames`, origin locators, and `20-F`/`40-F` vs `10-K`/`10-Q` foreign-filer tells.
  - `filings_of` (exact form match) locates `10-K`, `10-Q`, `20-F`, `40-F` for `extract.py`, `annual_shares.py`, `annual_runway.py` and `10-K`, `20-F`, `40-F`, `S-1`, `F-1` for `corpus/extract_sections.py`. Other readers walk `index_filings` (`platform_values/extraction.py`, `interim_6k.py`), `filings.recent` directly (`converts.py` for `8-K`, `radar/spac.py`), or `delisting_filings`/`deregistration`/`form8k_filings` (`gardener/detectors.py`).
  - `pipeline/successor_cik.py` reads a candidate successor CIK's submissions live (recurring dial) for its name, tickers, former names, succession filings and identity, and the old CIK's from the cache only.
  - Code: `backend/ingest/edgar/submissions.py::parse_identity`, `backend/workbench/enrichment.py`, `backend/ingest/edgar/extract.py`, `backend/radar/spac.py`
  - Invariants: #3 Deterministic triggers, #6 Explainability

### 4. Filing Index & XBRL Gate

Stage `S4`: fact_filing_index (DATA, insert-only, display-only) · companyfacts_gate.py (disk-only)

- `FI_LEG` Filing Index Leg (_filing_index_leg) (index_filings() · all forms · never windowed), process.
  Reads every row of `filings.recent` across the CIK lineage (`form`, `accession`, `primary_doc`, `filed`, `accepted_raw`, `is_xbrl`) in an isolated passenger transaction. Never windowed by onboarding `filed_since` because the read is free and one batched insert is cheap.
  - Passenger isolation: any failure rolls back only this leg and records on `NameResult.filing_index_error` — NEVER on `error` / `leg_errors` (so a display table can never fail a name's ingest, flip `ingest_fresh`, or block a call).
  - In `pipeline/onboarding.py`, `filing_index` is in `TAIL_LEGS` (runs for completeness; never blocks `done`).
  - Parses `isXBRL` (`parse_is_xbrl`: `1`/`true` -> True, `0`/`false` -> False, missing -> NULL) so the extraction gate spots tagged foreign 6-Ks without extra requests.
  - Code: `backend/pipeline/ingest_thesis.py::_filing_index_leg`, `backend/ingest/edgar/submissions.py::index_filings`, `backend/ingest/edgar/filing_index.py::ingest_filing_index`
  - Invariants: #6 Explainability, #9 Recall is sacred, #12 DATA tenant
- `FI_VALID` Valid Row & Unseen Accession? (stored_accessions check · per-row validation), decision.
  Loads `SELECT DISTINCT accession FROM fact_filing_index` for `(tenant_id, security_id)` once, validates each row's accession, form, and ISO filing date, and skips already-stored accessions (insert-only: first sighting wins).
  - Insert-only policy avoids nightly table churn from SEC's drifting listed `acceptanceDateTime` values (residual: a later correction of a listed form or primary_doc is not re-versioned).
  - Checks listed `accepted_raw` via request-free `trusted_listed(raw, filed)` (06:00-22:00 ET on `filed` day); untrusted times store NULL and increment `accepted_set_aside`.
  - Code: `backend/ingest/edgar/filing_index.py::ingest_filing_index`, `backend/ingest/edgar/filing_index.py::stored_accessions`, `backend/ingest/edgar/acceptance.py::trusted_listed`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `FI_SKIP` Skip Seen or Invalid Row (First sighting wins · bad rows counted), skip.
  Already-stored accessions quietly no-op (idempotent count-the-table re-runs append 0 rows). Missing accession, missing form, bad date, or duplicate accession within the batch are skipped and counted in `filing_index_skips`.
  - Explicit skip reasons: `SKIP_NO_ACCESSION`, `SKIP_NO_FORM`, `SKIP_BAD_DATE`, `SKIP_LISTED_TWICE`.
  - One malformed row never aborts the rest of the company's filing index (invariant #9).
  - Code: `backend/ingest/edgar/filing_index.py::SKIP_REASONS`
  - Invariants: #9 Recall is sacred
- `FI_DB` Batched Insert -> fact_filing_index (executemany · valid_from = filed · no_update), store.
  Executes one batched `INSERT INTO fact_filing_index` per filer CIK (`DATA_TENANT_ID`, `no_update` trigger, `valid_from = filed`, `recorded_at = now()`, `source_ref = filing_index_url`). Registered in `DISPLAY_ONLY_FACT_TABLES` so detectors and replay mirrors never read it.
  - Columns (migrations `0070` + `0221`): `id`, `tenant_id`, `security_id`, `form`, `accession`, `filed`, `primary_doc`, `accepted`, `is_xbrl`, `source_ref`, `valid_from`, `valid_to`, `recorded_at`.
  - Unique constraint: `(tenant_id, security_id, accession, recorded_at)` — serves both the as-of read and `stored_accessions` without a separate as-of index.
  - Public clock (`db/public_clock.py`): `PublicTime('date', 'filed')`. Excluded from `replay.export.FACT_TABLES` via `DISPLAY_ONLY_FACT_TABLES`.
  - Code: `backend/db/migrations/0070_fact_filing_index.sql`, `backend/db/migrations/0221_filing_index_is_xbrl.sql`, `backend/db/bitemporal.py::DISPLAY_ONLY_FACT_TABLES`
  - Invariants: #1 No lookahead, #6 Explainability, #12 DATA tenant
- `CF_GATE` Companyfacts XBRL Gate (Disk-Only) (companyfacts_due() · 6.5d backstop · XBRL_FORMS + 24h grace), decision.
  On recurring clients (`cache_ttl_s <= RECURRING_CACHE_TTL_S`), `EdgarClient._gate_due` reads `submissions/CIK<10>.json` directly from DISK (never a network fetch) to decide if `companyfacts/CIK<10>.json` or its `.404` negative marker must be re-pulled.
  - Order of checks in `companyfacts_due`: (1) `now - fetched_at >= BACKSTOP_S` (6.5 days) -> DUE; (2) missing/unreadable submissions file on disk -> DUE (fail toward recall #9); (3) any row in `XBRL_FORMS` (measured 51 forms + `/A` amendments) with `request_free_acceptance > fetched_at - ACCEPTANCE_GRACE_S` (24h) or unreadable date -> DUE.
  - `request_free_acceptance` takes the earlier of the listed acceptance and the end of the filing date in ET (`filing_date_bound`), with 0 requests: a filing accepted after 17:30 ET carries the next business day's filing date, so the bound alone would date it a day late.
  - Interactive clients (12h TTL) bypass this gate and treat `companyfacts/` as plain mutable.
  - Code: `backend/ingest/edgar/companyfacts_gate.py::companyfacts_due`, `backend/ingest/edgar/client.py::EdgarClient._gate_due`, `backend/ingest/edgar/acceptance.py::request_free_acceptance`
  - Invariants: #9 Recall is sacred
- `CF_PULL` Re-pull companyfacts/ (Fetch XBRL JSON or retry .404), external.
  Marks the cached `companyfacts/` document (or its `.404` marker) stale so `EdgarClient.get_text` re-fetches from SEC through the global budget; a 2xx clears any stale `.404` marker, while a 404 refreshes `.404`.
  - Also queried without network side effects by `EdgarClient.would_fetch` for `pipeline/ingest_fundamentals.py` prefetch planning.
  - Code: `backend/ingest/edgar/client.py::EdgarClient.would_fetch`, `backend/pipeline/ingest_fundamentals.py`
  - Invariants: #9 Recall is sacred
- `CF_KEEP` Reuse Cache / CachedNotFound (0 requests · note('sec_cached') or note('sec_cached_404')), skip.
  No qualifying XBRL filing arrived since the last fetch (within the 6.5-day backstop): serves the cached `companyfacts` JSON from disk or raises `CachedNotFound` (status 404, `note('sec_cached_404')`) with zero SEC requests.
  - `CachedNotFound` carries `response.status_code == 404` so callers handle it identically to a live 404.
  - Code: `backend/ingest/edgar/client.py::CachedNotFound`, `backend/ingest/edgar/companyfacts_gate.py::companyfacts_due`

### 5. Monitors, Deep Pages & Consumers

Stage `S5`: NameResult stop/rename/succession · edgar_coverage · filings.files[] · Dashboards & Radars

- `STOP_FACTS` Stop, Rename, Deregistration & Succession Facts (_stop_facts() -> NameResult (runs even on lock_busy)), process.
  Reads the current CIK's submissions (never predecessors: a predecessor's Form 15 is the succession itself) to populate `NameResult` stop/rename/deregistration/succession evidence without judging it here. After the legs it is a cache hit; on the `lock_busy` path no leg read the key first, so a stale copy is fetched.
  - Also reads the company's tickers from SEC's cached ticker map (`sec_tickers.cached_tickers_for_cik`, `sec_map_tickers`; see the SEC ticker files chart).
  - `delisting_filings` (`25`, `25-NSE`, `15-12B`, `15-12G`), `edgar_tickers` (uppercased symbol membership list; `()` when delisted, `None` when unreadable), `entity_name`, `former_names`, `name_change_filings` (ordinary 8-K item 5.03).
  - `deregistration` (newest Form 15/15F + 8-K items `1.03`/`2.01`/`3.03`/`5.01` or `8-K15D5` within 45 days) and `succession_filings` / `succession_context` (checks `bool(filings.get('files'))` to verify whether `recent` reaches before the succession).
  - Runs in its own fail-soft try (and even inside `_held_result` when `lock_busy`): missing evidence defaults to loud stale-repair rather than quiet closed (#7/#9).
  - Code: `backend/pipeline/ingest_thesis.py::_stop_facts`, `backend/ingest/edgar/submissions.py::delisting_filings`, `backend/ingest/edgar/submissions.py::edgar_tickers`, `backend/ingest/edgar/succession.py`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #7 Inverse loudness, #9 Recall is sacred
- `COV_FLOOR` EDGAR Coverage & Freeze Detector (NameResult.edgar_cik / edgar_completed -> edgar_coverage.py), process.
  Tracks distinct EDGAR-eligible CIKs (`NameResult.edgar_cik`, excluding no-CIK, missing master, `lock_busy`, `onboarding_deferred`, and catch-up skipped theses) against CIKs that completed `>= 1` live 2xx SEC fetch (`NameResult.edgar_completed > 0`, unioned across theses).
  - `daily.assess_health` pages FROZEN on a live pass when total completed fetches == 0 OR `fresh < Settings.freeze_completed_floor * eligible` (strictly less; exact equality passes).
  - Uses per-thread `thread_completed()` plus `handoff.completed` (and deferred worker completions) so concurrent `FetchAhead` never cross-contaminates companies.
  - Both counts and the floor used are saved on the run artifact (`cron_run_log.py`) so later setting edits never recolor historical passes.
  - Code: `backend/pipeline/edgar_coverage.py::coverage_of`, `backend/pipeline/daily.py::assess_health`, `backend/pipeline/ingest_thesis.py::NameResult`
  - Invariants: #7 Inverse loudness, #9 Recall is sacred
- `DEEP_PAGE` Paginated Archive Pages (Deep Repair & Disk) (CIK{10}-submissions-{3}.json · _PAGE_NAME regex guard), external.
  Normal nightly legs NEVER fetch `filings.files[]`. Only `pipeline.backfill_accepted --deep --live` fetches older archive pages (without `--live` it reads the cached ones and counts the rest as failed pages), while `acceptance.cached_listings` reads whatever older pages already sit on disk with zero requests.
  - `submissions_page_names` validates every filename against `^CIK\d{10}-submissions-\d{3}\.json$` (`_PAGE_NAME`) before building URLs or cache paths (preventing path traversal); `fetch_submissions_page` repeats the guard.
  - `_walk_deep` (`acceptance_times_deep`, `listings_deep`) walks older pages through the same polite `EdgarClient` (key `submissions/<name>`), counts tolerable per-page failures (`CacheMiss`, `JSONDecodeError`, `InvalidBody`, `HTTPError`) in `pages_failed`, and merges `filings.recent` last so `recent` wins overlaps.
  - `cached_listings(cache_dir, cik)` (disk-only, 0 fetches) is called by `pipeline/repair_filing_dates.py`, `ingest/shares.py` and `ingest/edgar/lineage_facts.py` (whose `lineage_listings` `ingest/fundamentals.py` reads).
  - Code: `backend/ingest/edgar/submissions.py::acceptance_times_deep`, `backend/ingest/edgar/submissions.py::listings_deep`, `backend/ingest/edgar/acceptance.py::cached_listings`, `backend/pipeline/backfill_accepted.py`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `UI_CONS` Filings Dashboards · IPO Radar · Platform Extraction Gate · Admin Price Feed & Cron Health (dashboards/filings.py (deduped + folded) · radar/ipos.py · platform_values/extraction.py · tape_health / rename_probe / Admin), ui.
  Surfaces `fact_filing_index`, stop/rename/succession facts, freeze alarms, and repaired acceptances across user research pages, steward queues, and operator health panels.
  - Filings reader (`dashboards/filings.py`): reads `pit.filing_index` for Evidence Ledger, Filing Stream, Read-Throughs, Chain Map (`last_filing`), and Ticker Lookup; drops any index row whose accession a richer row of the page already shows (8-K, stake, Form 4/4A, revenue, split, dilution, catalyst, ratified) and folds routine prospectus rows (`424B*`/`424H*`/`424I*`/`497*`/`FWP`) and ownership rows (`3`/`4`/`5` and amendments, plus `144`/`144/A` while `FOLD_FORM_144`) (#7, WB#3).
  - IPO Radar (`radar/ipos.py`) reads `S-1`/`S-1/A`/`F-1`/`F-1/A` from `fact_filing_index`; the platform extraction gate (`platform_values/extraction.py` through `repositories/platform_extraction_repo.py::periodic_filings`, including `is_xbrl` on 6-Ks) and the stale-company scan (`platform_values/stale.py` through `repositories/stale_company_repo.py::ending_filings`) read it with zero SEC requests.
  - Other `fact_filing_index` readers: the call cache's change token (`app/call_cache.py`) and the insider-hold backfill's filing dates (`pipeline/backfill_insider_holds.py`). No detector reads it (`DISPLAY_ONLY_FACT_TABLES`).
  - Monitors & Admin: `tape_health.classify_stop` and `rename_probe` consume the `NameResult` stop/rename/deregistration/succession facts; `successor_cik` reads submissions itself (Stage 3); Admin Cron Health surfaces `edgar_coverage` freeze status.
  - Code: `backend/dashboards/filings.py`, `backend/radar/ipos.py`, `backend/repositories/platform_extraction_repo.py::periodic_filings`, `backend/repositories/stale_company_repo.py::ending_filings`, `backend/pipeline/tape_health.py`, `backend/pipeline/rename_probe.py`
  - Invariants: #6 Explainability, #7 Inverse loudness, WB#3 Honest loudness

## Data extracted

| Source | Raw field | Destination or consumer | Rules and notes | Node |
|---|---|---|---|---|
| submissions/CIK<10>.json (filings.recent) | form, accessionNumber, filingDate, primaryDocument | fact_filing_index + all filing legs | Parallel reverse-chronological arrays (~1,000 newest filings / >= 1 year); walked once per leg off the same disk cache. | `F_RECENT` |
| submissions/CIK<10>.json (filings.recent) | reportDate | filings_of()['report_date'] | Period-of-report date distinct from `filingDate`; used by share-count cover staleness checks. | `F_RECENT` |
| submissions/CIK<10>.json (filings.recent) | acceptanceDateTime | accepted & valid_from (per leg trust rule) | Validated before storage: `resolve_filing_acceptance` (Form 4/4A), `resolve_public_acceptance` (8-K, 13D/G), request-free `trusted_listed` (`fact_filing_index`), and `request_free_acceptance` (`companyfacts_gate`). | `FI_VALID` |
| submissions/CIK<10>.json (filings.recent) | items | fact_corporate_event.items + deregistration / rename | Comma-joined 8-K item codes parsed via `parse_item_codes` (`None` when unresolved, never `[]`). | `L_8K` |
| submissions/CIK<10>.json (filings.recent) | isXBRL | fact_filing_index.is_xbrl (migration 0221) | Boolean (`1`/`true` -> True, `0`/`false` -> False, blank -> NULL); lets the extraction gate identify tagged foreign 6-Ks without extra fetches. | `FI_DB` |
| submissions/CIK<10>.json (top-level) | cik, name, tickers, exchanges, sicDescription, category, formerNames, addresses.business, stateOfIncorporationDescription | SecurityIdentity & NameResult monitor fields | Descriptive identity and stop/rename/deregistration evidence (`parse_identity`, `_stop_facts`); HTML `<br>` stripped from `category`; never a call-triggering number (invariant #3). | `STOP_FACTS` |
| submissions/CIK<10>.json (filings.files[]) | files[].name (CIK<10>-submissions-<3>.json) | acceptance_times_deep / listings_deep / cached_listings | Validated against `_PAGE_NAME` regex; fetched ONLY by `backfill_accepted --deep --live`, read disk-only by `cached_listings`, and checked for presence (`bool(files)`) by `succession_context`. | `DEEP_PAGE` |
| Postgres sec_request_budget | id = 1, next_slot (timestamptz) | Operational pacing slot (not a fact) | Shared across every process on the deployment database; no `tenant_id` because egress IP rate limits are shared. | `B_BUDGET` |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob | Node |
|---|---|---|---|---|---|
| Callers | Recurring vs. interactive TTL | `cache_ttl_s <= RECURRING_CACHE_TTL_S` vs. default 12h | Recurring uses 5m TTL, `LANE_RECURRING`, `companyfacts` filing gate, and `.404` negative cache; interactive uses 12h TTL and `LANE_INTERACTIVE` | RECURRING_CACHE_TTL_S, _DEFAULT_CACHE_TTL_S | `T_REC` |
| Cache | Mutable TTL freshness | Cached file exists AND (`not allow_live` OR `now - mtime <= cache_ttl_s`) | Serve disk cache (`sec_cached`) if body valid; else fetch live or raise `CacheMiss` | RECURRING_CACHE_TTL_S / _DEFAULT_CACHE_TTL_S | `C_EXIST` |
| Guard | SEC 2xx error-body guard | Top-level JSON object contains `errorType` (or caller validator fails) | Fresh: raise `InvalidBody` uncached without bumping `live_completed`; Cached: re-fetch if live, raise if offline | Fixed (`_error_reply`) | `G_BODY` |
| Budget | Global SEC budget & lane share | Live fetch attempt (including retries) | Reserve slot in `sec_request_budget` behind `LANE_DEPTH = 2` semaphore; DB outage falls back to local `rate / 2` | Settings.sec_global_rate_per_sec, edgar_rate_per_sec | `B_BUDGET` |
| Prefetch | Fetch-ahead eligibility | `allow_live` AND `ingest_fetch_concurrency > 1` AND unique CIK/member, not deferred | Prefetch lineage submissions + new Form 4/4A ahead of writer; hand over via `ReplayingEdgar` | Settings.ingest_fetch_concurrency | `E_LIN` |
| Index | Filing index insert-only & passenger | Accession already in `fact_filing_index` OR row invalid OR leg raises | Seen rows no-op; bad rows counted in `filing_index_skips`; leg errors land on `filing_index_error` only | Fixed by design | `FI_VALID` |
| Gate | Companyfacts XBRL disk gate | Recurring client AND (`>= BACKSTOP_S` OR missing index OR `XBRL_FORMS` filing accepted after `fetched_at - ACCEPTANCE_GRACE_S`) | Due -> re-pull `companyfacts/` or retry `.404`; Not due -> reuse cache or raise `CachedNotFound` | BACKSTOP_S, ACCEPTANCE_GRACE_S, XBRL_FORMS | `CF_GATE` |
| Health | EDGAR freeze coverage floor | Live pass has `live_completed == 0` OR `fresh < freeze_completed_floor * eligible` | `daily.assess_health` pages FROZEN loudly | Settings.freeze_completed_floor | `COV_FLOOR` |
| Archive | Deep archive page guard | `filings.files[].name` matches `^CIK\d{10}-submissions-\d{3}\.json$` | Valid names fetched on `--deep --live` (read from the cache on `--deep` alone, and disk-only in `cached_listings`); bad names skipped/refused | CLI `--deep` / `_PAGE_NAME` | `DEEP_PAGE` |

## Trace scenarios

1. Nightly Pass Shared Read + Fan-Out (good): Nightly pass runs with the 5m recurring TTL. Yesterday's cached submissions file is stale, so FetchAhead or the Form 4 leg fetches once through the global SEC budget, writes atomically, bumps `edgar_completed`, and fans out to every leg, `fact_filing_index`, stop monitors, and freeze coverage.
   Path: `T_REC [5m TTL · recurring] -> E_LIN -> E_URL -> C_EXIST [Miss / stale] -> D_LIVE [Yes (live)] -> B_BUDGET -> G_BODY [No errorType] -> W_ATOM [edgar_completed] -> F_RECENT [all forms (recent)] -> L_F4 -> L_8K -> L_13D -> L_SPLITS -> L_EXTRACT -> FI_LEG -> FI_VALID [New valid] -> FI_DB [fact_filing_index] -> STOP_FACTS [tape health / rename] -> COV_FLOOR [freeze alarm] -> UI_CONS`
2. Recurring Cache Hit Within 5m (good): Milliseconds after `_form4_leg` refreshes `submissions/CIK<10>.json`, `_form8k_leg`, `_schedule13_leg`, and `_stop_facts` hit the warm disk file (`age <= 300s`), pass `_check_body`, and read at zero SEC request cost.
   Path: `T_REC [5m TTL · recurring] -> E_LIN -> E_URL -> C_EXIST [Fresh / offline] -> C_CHK [Valid] -> C_HIT -> F_RECENT [current CIK only] -> L_8K -> L_13D -> STOP_FACTS`
3. Filing Index Insert-Only Passenger (good): `_filing_index_leg` reads every form in `filings.recent` from the warm cache in an isolated passenger transaction. Already-stored accessions and malformed rows skip cleanly; unseen rows land in `fact_filing_index` in one batched insert to feed Filing Stream, IPO Radar, and the extraction gate.
   Path: `C_HIT -> F_RECENT [all forms (recent)] -> FI_LEG -> FI_VALID [Seen / invalid] -> FI_SKIP -> FI_DB [fact_filing_index] -> UI_CONS`
4. SEC 2xx Error-Body Guard (InvalidBody) (drop): SEC returns HTTP 200 carrying `{"errorType": "ConnectionError"}`. `_check_body` raises `InvalidBody` BEFORE `live_completed` and BEFORE `write_atomic`, preventing cache poisoning and keeping the freeze detector honest.
   Path: `T_REC [5m TTL · recurring] -> E_LIN -> E_URL -> C_EXIST [Miss / stale] -> D_LIVE [Yes (live)] -> B_BUDGET -> G_BODY [Error reply] -> ERR_BODY`
5. Companyfacts Gate Disk Check (warn): On a recurring client, `EdgarClient._gate_due` inspects `submissions/CIK<10>.json` directly from disk (0 SEC requests) to decide whether `companyfacts/` or its `.404` negative marker is due (`CF_PULL`) or stays cached (`CF_KEEP`).
   Path: `W_ATOM [disk read (0 req)] -> CF_GATE [Due / 6.5d / missing] -> CF_PULL -> CF_KEEP`
6. Deep Backfill Older Pages (filings.files[]) (warn): `pipeline.backfill_accepted --deep --live` validates archive page filenames against `_PAGE_NAME` and pulls older `CIK<10>-submissions-<3>.json` pages into the cache so stored Form 4 accessions beyond the `recent` window resolve (`recent` wins overlap).
   Path: `T_INT [12h TTL / offline] -> E_LIN -> E_URL -> C_EXIST [Fresh / offline] -> C_CHK [Valid] -> C_HIT -> F_RECENT [--deep / cached_listings] -> DEEP_PAGE [acceptance repairs] -> UI_CONS`
7. Offline --no-live Miss / Poisoned Guard (drop): Under `allow_live=False`, an uncached CIK raises `CacheMiss` with zero network traffic, and a poisoned cached copy failing `_check_body` re-raises `InvalidBody` directly instead of silently serving bad data.
   Path: `T_INT [12h TTL / offline] -> E_LIN -> E_URL -> C_EXIST [Fresh / offline] -> C_CHK [InvalidBody] -> D_LIVE [No (--no-live)] -> ERR_MISS`

## Who can do what

| Entry point or CLI | Who | Enforced by |
|---|---|---|
| Nightly pass (`pipeline.daily`), staged onboarding (`pipeline.onboarding`), recurring jobs (`radar.spac`, `radar.shell_sweep`, `pipeline.gardener`, `pipeline.nightly_extraction`) | Machine (cron sidecar) | `pipeline/daily.py`, `pipeline/onboarding.py`, `db/write_lock.py`, `ingest/sec_budget.py` |
| Workbench enrichment, extractors, fast-lane promote (`start_ingest_job`) | User or steward (via API) | `app/routers/workbench.py` (`require_user`, daily allowance for plain users; plain users get purity-only on `/extract`, stewards get full extraction), `workbench/ingest_jobs.py` |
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

- Normal nightly legs read `filings.recent` only (~1,000 newest filings or at least one year); older `filings.files[]` archive pages are fetched only by `pipeline.backfill_accepted --deep --live` (and read from disk by `acceptance.cached_listings`), so a filing that scrolled out of `recent` before a leg read it is never stored.
- Freshness is the file's age, not the pass: a fetch-ahead worker may fetch a company's index well before the writer reaches it, and any read more than `RECURRING_CACHE_TTL_S` (300 s) after that fetch goes to SEC again, so a slow walk can cost a second request for the same index.
- `filings_of`, `form8k_filings` and `schedule13_filings` index the accession and date arrays without a length check, so a `filings.recent` whose parallel arrays are shorter than `form` raises `IndexError` and fails the Form 4, 8-K or 13D/G leg (fail-visible on `leg_errors`), while the filing index, the stop facts and the companyfacts gate read the same document without error.
- `fact_filing_index` is insert-only (first sighting wins) to avoid nightly churn from SEC's drifting listed acceptance times; a later SEC correction to a filing's listed form or `primary_doc` is not re-versioned, and rows stored before migration `0221` keep `is_xbrl = NULL` (never counted as tagged).
- `fact_filing_index` is registered in `DISPLAY_ONLY_FACT_TABLES` and excluded from `SignalPointInTimeData` and replay mirrors; detectors never read it.
- A second recurring pass started within five minutes of an earlier pass hits the first pass's warm disk cache for recently fetched companies and can trigger the freeze coverage alarm once (loud, never silent).
- The Postgres `sec_request_budget` table coordinates all processes sharing one database, not separate databases sharing a host egress IP (for example, dev and prod running live SEC requests simultaneously on one host).
- `_stop_facts` inspects only the security's current CIK by design, never predecessor CIKs, so a predecessor's deregistration is never misread as a stop on the successor's tape.
- `fetch_submissions` calls `EdgarClient.get_json` with `validate=None`, so a syntactically valid 2xx JSON payload without `"errorType"` and without `"filings"` parses as an empty `filings.recent`, and a non-JSON 2xx payload without `"errorType"` (such as an HTML page) is written to disk and bumps `live_completed` before `json.loads` raises `JSONDecodeError`.

## Related

- Interactive flowchart: [submissions-json.html](./submissions-json.html)
- Downstream charts: [form-4-and-4a.md](./form-4-and-4a.md) (the Form 4 and 4/A leg), [form-8k.md](./form-8k.md) (the 8-K tape and split filings), [schedule-13d-13g.md](./schedule-13d-13g.md) (the 13D/G tape), [companyfacts-xbrl.md](./companyfacts-xbrl.md) (the filing-gated companyfacts read), [periodic-filings.md](./periodic-filings.md) (the extractors and the extraction gate), [form-25-and-15.md](./form-25-and-15.md) (tape health), [daily-index.md](./daily-index.md) (the SPAC radar and shell sweep), [sec-ticker-files.md](./sec-ticker-files.md) (the ticker map)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/FILINGS.md`, `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/FEED_LOOP.md`, `docs/DASHBOARDS.md`, `docs/INVARIANTS.md`
