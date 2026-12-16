# SEC daily index processing flowchart

End-to-end processing of the EDGAR daily master filing index (`daily-index/YYYY/QTR#/master.YYYYMMDD.idx`) from scheduled and CLI triggers through finished-day cache freshness rules, stateless pipe parsing, and fan-out across all three codebase consumers: the SPAC Radar (`radar/spac.py`), the Fund Launch Radar (`radar/funds.py`), and the Business-Description Corpus daily delta (`pipeline/business_corpus.py --daily`). One HTTP fetch enumerates every filing accepted across the market on a posted day without touching EFTS full-text search, keeping whole-market radar scans decoupled from recall-sacred discovery (invariant #9). The machine runs the SPAC shell sweep (which reads no index), SPAC Radar, and Fund Launch Radar as fail-open passenger legs at the end of each live nightly pass (also triggered by steward "Run daily now" or manual live `pipeline.daily`); the operator runs the radar backfills and the corpus `--daily` CLI, which nothing schedules; signed-in users read `/radar` and the Cockpit line and trigger reversible attach or Build Studio inbox actions. Every output here is display or discovery only and never feeds a call detector or LLM decision (invariants #3, #4, #10).

Downstream work this index triggers: per-company submissions reads (`_resolve_shell`, `_items_for`, `enrich_for_ciks`, the corpus extractor), full-submission and header fetches under `forms/`, the fund ticker file read, the corpus that Build Studio Discovery Net 2 and the New IPOs tab read, and the radar matches that Discovery Net 4 and the Thesis Gardener read. The charts that own those reads are under Related. Read this companion alongside [daily-index.html](./daily-index.html) and the owning docs (`docs/FUND_RADAR.md`, `docs/DATA_SOURCES.md`, `docs/FEED_LOOP.md`, `docs/FEED_MONITORS.md`, `docs/BUILD_STUDIO.md`).

Generated from the data block of [daily-index.html](./daily-index.html) by `python scripts/flowcharts.py --write`: edit the data, never this file. CI runs `--check`.

## Overview

End-to-end processing of the EDGAR daily master filing index (`daily-index/YYYY/QTR#/master.YYYYMMDD.idx`). One HTTP fetch enumerates every US SEC filing accepted that day without touching EFTS full-text search (preserving recall-sacred discovery, invariant #9). Three consumers read `fetch_daily_index`: the SPAC Radar (`radar/spac.py`), the Fund Launch Radar (`radar/funds.py`), and the Business-Description Corpus daily delta (`pipeline/business_corpus.py --daily`). Every output is display or discovery only and structurally isolated from the call path (invariants #3, #4, #10).

- SPAC Radar: `fact_spac_event` (`DATA_TENANT_ID`, `no_update`), `fact_spac_match` (per-card `WORKSPACE`, `no_update`), and announced-only per-workspace Slack pushes.
- Fund Launch Radar: `fact_fund_filing`, `fact_fund_series`, and `fact_fund_symbol` (`DATA_TENANT_ID`, `no_update`); stages and card matches derived purely on read.
- Business Corpus: `security_business_profile` and `security_business_chunk` (`DATA_TENANT_ID`) feeding Build Studio Discovery and the New IPOs radar tab.
- Index Source & Key: `{sec_daily_index_base}/{YYYY}/QTR{1..4}/master.{YYYYMMDD}.idx` · Cache: `daily-index/master.{YYYYMMDD}.idx`
- Finished-Day Cache Rule: Immutable forever once `day < market_today()` (ET, never UTC) AND file `mtime >= 06:00 ET` next day
- Three Index Consumers: SPAC Radar (`WATCH_FORMS`) · Fund Launch Radar (`FUND_FORMS` + ETP `S-1/F-1`) · Corpus (`CORPUS_FORMS`)
- Call-Path Isolation: 0 imports of `calls/`, `signals/`, or `llm/`: the radar modules are subprocess-guarded, the shell sweep AST-guarded, the corpus leg unguarded; `Kind.ETF_LAUNCH` reserved & unused
- Invariants: #1 No lookahead, #3 Deterministic triggers, #4 Opinionated on timing, #6 Explainability, #7 Inverse loudness, #9 Recall is sacred, #10 Person decides, #11 Exact membership, #12 Two tenant scopes, WB#1 Reversibility

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| EDGAR daily-index URL, fetch & stateless pipe parser | `backend/ingest/edgar/dailyindex.py` | `daily_index_url, parse_master_idx, fetch_daily_index, IndexFiling` | `PARSE` |
| Dated-index immutability, TTL, error-body guard & SEC budget | `backend/ingest/edgar/client.py, backend/ingest/sec_budget.py` | `_DATED_INDEX, _final_dated_index, RECURRING_CACHE_TTL_S, EdgarClient.get_text, sec_budget` | `D_CACHE` |
| Nightly passenger scheduling & pass ordering | `backend/pipeline/daily.py` | `run_daily_pass, _WorkspaceNotifiers, _record_passengers` | `T1` |
| Pre-radar SPAC shell sweep & CLI | `backend/radar/shell_sweep.py, backend/pipeline/spac_sweep.py` | `run_shell_sweep, select_unenriched_candidates, select_known_shells_lru` | `SWEEP` |
| SPAC Radar watcher, state machine, matcher, repo & CLI | `backend/radar/spac.py, state.py, matcher.py, repo.py, backend/pipeline/spac_radar.py` | `run_spac_radar, _resolve_shell, _match_events, _notify_announced, deal_state, match_term_set` | `SPAC_FILT` |
| Fund Launch Radar scan, SGML header parser & CLI | `backend/radar/funds.py, fund_header.py, fund_repo.py, backend/pipeline/fund_radar.py` | `run_fund_radar, keep_filing, parse_header, public_date_of, run_symbol_legs, backfill` | `FUND_FILT` |
| Fund read-time stages, theme/name matcher & card inputs | `backend/radar/fund_stage.py, fund_match.py, fund_cards.py` | `visible_as_of, derive_launches, activity_dates, match_launches, card_inputs` | `FUND_STAGE` |
| Business-corpus daily delta CLI, extractor & hybrid search | `backend/pipeline/business_corpus.py, backend/corpus/extract_sections.py, embedder.py, search.py` | `_collect_daily_ciks, run_corpus_ingest, extract_profile_for_cik, hybrid_search, CORPUS_FORMS` | `CORP_FILT` |
| New IPOs read-time filter | `backend/radar/ipos.py` | `read_new_ipos, IPO_FORMS, PERIODIC_FORMS` | `IPO_READ` |
| Radar & Fund Launch HTTP routes (read + reversible attach/inbox) | `backend/app/routers/radar.py, backend/app/routers/fund_radar.py` | `spac_tape, spac_attach, radar_send_to_inbox, ipo_tape, fund_tape, fund_launches, fund_attach` | `UI_RADAR` |
| Build Studio Discovery Net 2/4 & Thesis Gardener consumers | `backend/workbench/discovery_v2.py, backend/pipeline/gardener.py` | `_run_corpus_net, _run_radar_nets, run_gardener` | `UI_STUDIO` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Triggers & Index Fetch"]
        T1(["Triggers & Schedule: Nightly passengers #124; Operator CLIs"])
        D_CACHE{"Dated-Index Cache Fresh?: _DATED_INDEX · day #lt; ET & mtime #gt;= 06:00"}
        FETCH[["Live EDGAR Index Fetch: master.YYYYMMDD.idx · sec_request_budget"]]
        SWEEP["SPAC Shell Sweep (Pre-Leg): shell_sweep.py · SIC 6770 · weekly reenrich"]
        PARSE["Stateless Pipe Parser: parse_master_idx -#gt; IndexFiling(cik, form, acc)"]
        SKIP_DAY("No-Index Skip / Error: 403/404 weekend skip #124; CacheMiss #124; errors[]")
    end
    subgraph S2["2. Form Filters & Enrichment"]
        SPAC_FILT["SPAC Watch Forms & Shell Set: ACCRETE_FORMS #124; KNOWN_ONLY_FORMS"]
        FUND_FILT["Fund Forms & ETP Name Filter: FUND_FORMS #124; S-1/F-1 + is_fund_or_etp_name"]
        CORP_FILT["Corpus Forms & Master Allowlist: CORPUS_FORMS -#gt; master.ids_for_ciks (#11)"]
        SPAC_ACC[["Lazy Shell Accretion & 8-K Items: _resolve_shell -#gt; enrich_for_ciks #124; _items_for"]]
        FUND_HDR[["Fetch & Parse SGML Header: forms/{acc}/hdr.sgml · public_date_of (#1)"]]
        CORP_EXT[["Extract Business Profile: extract_profile_for_cik (zero LLM)"]]
    end
    subgraph S3["3. Fact Storage (DATA Scope)"]
        DB_SPAC_EV[("Append fact_spac_event (DATA): record_event_if_changed · no_update · facts only")]
        DB_FUND_FIL[("Append fact_fund_filing & series: record_*_if_changed · DATA · no_update")]
        D_CORP_WR{"Changed -#gt; Embed & --apply?: diff accession+status -#gt; embed -#gt; --apply"}
        D_SPAC_DA{"DA-Class Event & Match On?: 425/S-4/F-4/DEFM14A/PREM14A or 8-K 1.01"}
        FUND_SYM[["Symbol Legs -#gt; fact_fund_symbol: company_tickers_mf.json + Nasdaq Trader · DATA"]]
        DB_CORP[("Upsert Corpus Tables: business_profile + chunk")]
        SKIP_CORP("Dry-Run / Same: no DB write")
    end
    subgraph S4["4. Match, Derive & Notify"]
        SPAC_MATCH[("DA Match -#gt; fact_spac_match: full.txt (6MB cap) · matcher.py · WORKSPACE")]
        NOTIFY_SPAC["Announced-Only Workspace Push: deal_state -#gt; announced + match · per-WS (#7)"]
        FUND_STAGE["Read-Time Fund Launch Stages: visible_as_of · filed/effective/ticker/listed"]
        FUND_MATCH["Read-Time Theme & Name Match: fund_match.py · wrapper/stoplists · cache"]
        CORP_IDX["Corpus FTS & Vector Index: item1_tsv / chunk_tsv (GIN) + float16 vectors"]
        IPO_READ["New IPOs Read-Time Filter: radar/ipos.py · S-1/F-1 · no prior periodic"]
    end
    subgraph S5["5. UI Surfaces & Consumers"]
        UI_RADAR[/"Radar Page & Cockpit Fund Line: /radar (SPAC, Funds, IPOs) · /fund-launches"/]
        UI_ACT[/"Reversible Attach & Inbox Actions: /attach /detach · /send-to-inbox (WB#1)"/]
        UI_STUDIO[/"Build Studio Discovery & Gardener: discovery_v2 Net 2/4 · gardener.py (radar/corpus)"/]
    end

    T1 -->|"days window"| D_CACHE
    T1 -->|"pre-SPAC leg"| SWEEP
    D_CACHE -->|"hit / final"| PARSE
    D_CACHE -->|"miss / stale"| FETCH
    D_CACHE -.->|"offline miss"| SKIP_DAY
    FETCH -->|"200 OK body"| PARSE
    FETCH -->|"403/404 / err"| SKIP_DAY
    SWEEP -.->|"known shells"| SPAC_FILT
    PARSE -->|"SPAC forms"| SPAC_FILT
    PARSE -->|"Fund forms"| FUND_FILT
    PARSE -->|"Corpus forms"| CORP_FILT
    SPAC_FILT -->|"shell / accrete"| SPAC_ACC
    FUND_FILT -->|"dedup by acc"| FUND_HDR
    CORP_FILT -->|"matched CIKs"| CORP_EXT
    SPAC_ACC -->|"events + master join"| DB_SPAC_EV
    FUND_HDR -->|"filing + series rows"| DB_FUND_FIL
    CORP_EXT -->|"profile + chunks"| D_CORP_WR
    DB_SPAC_EV -->|"committed"| D_SPAC_DA
    DB_FUND_FIL -->|"kind='new' series"| FUND_SYM
    D_CORP_WR -->|"--apply"| DB_CORP
    D_CORP_WR -->|"dry-run / same"| SKIP_CORP
    D_SPAC_DA -->|"Yes (DA-class)"| SPAC_MATCH
    D_SPAC_DA -.->|"non-DA tape"| UI_RADAR
    FUND_SYM -->|"facts + symbols"| FUND_STAGE
    DB_CORP -->|"profiles + chunks"| CORP_IDX
    DB_CORP -.->|"S-1 / F-1 profiles"| IPO_READ
    SPAC_MATCH -->|"transition check"| NOTIFY_SPAC
    FUND_STAGE -->|"in-window launches"| FUND_MATCH
    SPAC_MATCH -->|"SPAC matches"| UI_RADAR
    SPAC_MATCH -.-> UI_STUDIO
    FUND_MATCH -->|"fund tape / Cockpit"| UI_RADAR
    FUND_MATCH -.->|"Net 4 / Gardener"| UI_STUDIO
    IPO_READ -->|"New IPOs tab"| UI_RADAR
    CORP_IDX -.->|"FTS / semantic"| UI_STUDIO
    UI_RADAR -->|"attach / inbox"| UI_ACT
    UI_ACT -.->|"thesis_candidate"| UI_STUDIO
```

## Steps

### 1. Triggers & Index Fetch

Stage `S1`: daily.py passengers · CLIs · shell_sweep · EdgarClient (_DATED_INDEX) · dailyindex.py

- `T1` Triggers & Schedule (Nightly passengers | Operator CLIs), trigger.
  Two of the three index readers (the SPAC and fund radars) run automatically as fail-open passenger legs inside the live nightly pass (`pipeline/daily.py`); every reader also runs by hand through an operator CLI. The business corpus's `--daily` mode runs only by hand.
  - Nightly pass (`pipeline/daily.py`, live passes only — run by cron, steward `POST /admin/run-daily`, or operator live CLI — after calls commit and the health page sends): runs `shell_sweep`, then `spac_radar` (`until=asof`, `days=3`, `WORKSPACE_ANY`, per-workspace `notifier_for`), then `fund_radar` (`until=asof`, `days=3`), each on its own DB connection (`_pass_connect`), timed and fail-open so a passenger fault never fails the call cron or touches per-thesis freeze counters. The pass then runs `audit_submissions`, `platform_extraction` and `vendor_share_evidence`, which read no daily index.
  - Leg failures (a raise, or per-item errors) go on the finished artifact's `passenger_failures` block (`_record_passengers`; `vendor_share_evidence` is not in it). A leg that raised on this pass and on the previous finished live pass posts one plain line to `SLACK_WEBHOOK_URL`, once; per-item errors never page.
  - Operator CLIs: `python -m pipeline.spac_sweep` (`--live` opt-in, `--reenrich`, `--cap`), `python -m pipeline.spac_radar` (`--days`, `--until`, `--no-live`, `--no-match`, no notifier), `python -m pipeline.fund_radar` (`--days`, `--until`, `--since` weekday backfill, `--no-live`, read-only `--report`), and `python -m pipeline.business_corpus --daily` (dry-run by default; `--apply` writes; not in `daily_cron.sh` or the nightly pass).
  - None of the four CLIs takes an advisory lock, so a hand run can overlap the nightly legs. Inside `run_daily_pass` the legs run while the pass still holds lock 1 (`LOCK_ID_CALL_OF_RECORD`, released in `finally:` after the late legs).
  - Code: `backend/pipeline/daily.py::run_daily_pass`, `backend/pipeline/spac_radar.py`, `backend/pipeline/fund_radar.py`, `backend/pipeline/spac_sweep.py`, `backend/pipeline/business_corpus.py`
  - Invariants: #3 Deterministic triggers, #4 Opinionated on timing
- `D_CACHE` Dated-Index Cache Fresh? (_DATED_INDEX · day < ET & mtime >= 06:00), decision.
  `EdgarClient._is_stale` classifies `daily-index/master.{YYYYMMDD}.idx` by key class rather than a per-call flag: finished days freeze forever only after EDGAR reopens at 06:00 ET the next morning.
  - `_final_dated_index` matches `_DATED_INDEX` (`daily-index/` or `full-index/` ending in `YYYYMMDD.idx`) and requires BOTH: (1) `day < market_today()` in `ALPHADECK_MARKET_TZ` (never UTC, because at 22:30 ET UTC is already tomorrow while tonight's index still grows), AND (2) cached file `mtime >= 06:00 market time` on `day + 1` (`_INDEX_FINAL_HOUR = 6`).
  - A copy cached mid-day or during the 22:30 ET nightly pass is refreshed once more after 06:00 ET the next morning so late-evening filings are never frozen out.
  - Today's and future dates stay mutable under `cache_ttl_s`: all three recurring consumers pass `RECURRING_CACHE_TTL_S` (5 min) so daytime runs never blind the nightly pass while back-to-back passenger legs (SPAC -> Fund) share the same fresh file.
  - Offline (`allow_live=False`): any existing cached copy is served (even stale); a missing file raises `CacheMiss`.
  - Code: `backend/ingest/edgar/client.py::_DATED_INDEX`, `backend/ingest/edgar/client.py::_final_dated_index`, `backend/ingest/edgar/client.py::_is_stale`, `backend/ingest/edgar/client.py::RECURRING_CACHE_TTL_S`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `FETCH` Live EDGAR Index Fetch (master.YYYYMMDD.idx · sec_request_budget), external.
  Fetches `{sec_daily_index_base}/{YYYY}/QTR{q}/master.{YYYYMMDD}.idx` through `EdgarClient.get_text` behind the per-client limiter, the Postgres-wide SEC budget, and the 2xx error-body guard.
  - Requires `ALPHADECK_USER_AGENT` (SEC fair-access rule; raises if unset on live fetch).
  - Reserves a slot in `sec_request_budget` (`ingest/sec_budget.py`, `LANE_RECURRING` when `cache_ttl_s <= RECURRING_CACHE_TTL_S`, else `LANE_INTERACTIVE`) after the local `RateLimiter` (`edgar_rate_per_sec`). Any 429/503 pushes back the global slot for every process (`on_throttle`).
  - `_check_body` inspects every fresh and cached body for SEC's 2xx-wrapped JSON error replies (`{"errorType": ...}`), raising `InvalidBody` before caching or incrementing `live_completed`.
  - Writes atomically (`write_atomic`) into `data/edgar_cache/daily-index/master.{YYYYMMDD}.idx` (`appdata` volume).
  - Code: `backend/ingest/edgar/dailyindex.py::daily_index_url`, `backend/ingest/edgar/dailyindex.py::fetch_daily_index`, `backend/ingest/edgar/client.py::EdgarClient.get_text`, `backend/ingest/sec_budget.py`
  - Invariants: #6 Explainability
- `SWEEP` SPAC Shell Sweep (Pre-Leg) (shell_sweep.py · SIC 6770 · weekly reenrich), process.
  Runs immediately before `run_spac_radar` on nightly so newly listed SPACs with `NULL` sector get enriched to `Blank Checks` (SIC 6770) before the radar reads `known_shell_ciks`.
  - Liberal selector (`select_unenriched_candidates`): selects `security_master` CIKs with `NULL` sector that have a units-`U` ticker sibling (`ticker || 'U'`) or name matching `acquisition (corp|holdings|company)`.
  - Facts-only rule (invariant #3): the name/units pattern only selects fetch candidates; `enrich_for_ciks` writes SEC's verbatim `sicDescription` from `submissions/CIK<10>.json`. Operating companies enrich to their real sector and never flag.
  - Weekly de-SPAC refresh: on `is_first_session_of_week(asof)` (first trading session of the week, handling Monday holidays) passes `reenrich=True`, appending known `Blank Checks` shells ordered least-recently-enriched first (`select_known_shells_lru`) up to `cap` so completed mergers flip off `Blank Checks`.
  - Commits per CIK; AST-tested never to import `calls/`, `signals/`, or `llm/`.
  - Code: `backend/radar/shell_sweep.py::run_shell_sweep`, `backend/radar/shell_sweep.py::select_unenriched_candidates`, `backend/radar/shell_sweep.py::select_known_shells_lru`, `backend/pipeline/spac_sweep.py`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred, #12 Two tenant scopes
- `PARSE` Stateless Pipe Parser (parse_master_idx -> IndexFiling(cik, form, acc)), process.
  Parses raw `master.YYYYMMDD.idx` lines without header-line state tracking, normalizing each valid row into an immutable `IndexFiling` and fanning out to the calling consumer.
  - Splits each line on `|` expecting 5 fields (`CIK|Company Name|Form Type|Date Filed|Filename`), rejecting header banners, dashed dividers, non-digit CIKs, blank filenames, and invalid ISO dates naturally so preamble quirks never desync the parser.
  - Normalizes `cik = str(int(cik))` (leading zeros stripped; downstream consumers pad with `.zfill(10)` for `security_master` and submissions keys).
  - Extracts dashed `accession` from `filename` (`rsplit('/', 1)[-1].removesuffix('.txt')`).
  - Each consumer walks its `days` window oldest-to-newest, ending at `until` (the radars: `range(days - 1, -1, -1)`, so `days=0` scans nothing; the corpus: `range(max(1, days) - 1, -1, -1)`). SPAC and Fund radars deduplicate accessions (`seen_accessions`), while `business_corpus._collect_daily_ciks` deduplicates zero-padded CIKs (`set[str]`).
  - Code: `backend/ingest/edgar/dailyindex.py::parse_master_idx`, `backend/ingest/edgar/dailyindex.py::IndexFiling`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `SKIP_DAY` No-Index Skip / Error (403/404 weekend skip | CacheMiss | errors[]), skip.
  Handles dates without an EDGAR daily index quietly while surfacing real fetch errors loudly per day so other days in the window still scan.
  - Weekends and market holidays: EDGAR's edge returns HTTP **403 Forbidden** (not 404) for an absent `master.YYYYMMDD.idx`. `_is_no_index_day` treats both 403 and 404 as a quiet `dates_skipped` entry (never an error; invariant #7).
  - Offline `--no-live` cache miss (`CacheMiss`): appends `<date> (not cached)` to `dates_skipped` (SPAC and Fund radars) or skips silently (Corpus daily).
  - Any other HTTP/network/parse exception (5xx, timeout, `InvalidBody`, missing User-Agent) is appended to `result.errors` (fail-visible, invariant #9; CLIs exit 1 when errors are non-empty).
  - Code: `backend/radar/spac.py::_is_no_index_day`, `backend/radar/funds.py::_is_no_index_day`, `backend/pipeline/business_corpus.py::_is_no_index_day`
  - Invariants: #7 Inverse loudness, #9 Recall is sacred

### 2. Form Filters & Enrichment

Stage `S2`: radar/spac.py · radar/funds.py · radar/fund_header.py · corpus/extract_sections.py

- `SPAC_FILT` SPAC Watch Forms & Shell Set (ACCRETE_FORMS | KNOWN_ONLY_FORMS), process.
  Filters daily-index rows to `WATCH_FORMS`, loading `known_shell_ciks` (`sector = 'Blank Checks'`) unioned with `tracked_event_ciks` (prior `fact_spac_event` CIKs) at pass start.
  - `ACCRETE_FORMS`: `425`, `S-4`, `S-4/A`, `F-4`, `F-4/A`, `DEFM14A`, `PREM14A`. Low-volume merger forms; an unknown CIK earns an on-demand submissions lookup.
  - `KNOWN_ONLY_FORMS`: `8-K`, `8-K/A`, `DEF 14A`, `DEFA14A`, `25`, `25-NSE`. Recorded ONLY for CIKs already in `tracked` (avoids fetching submissions for hundreds of daily operating-company 8-Ks).
  - Deduplicates by accession across the multi-day scan window; rows outside `WATCH_FORMS` or unknown CIKs filing `KNOWN_ONLY_FORMS` are skipped.
  - Code: `backend/radar/spac.py::ACCRETE_FORMS`, `backend/radar/spac.py::KNOWN_ONLY_FORMS`, `backend/radar/repo.py::known_shell_ciks`, `backend/radar/repo.py::tracked_event_ciks`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `FUND_FILT` Fund Forms & ETP Name Filter (FUND_FORMS | S-1/F-1 + is_fund_or_etp_name), process.
  Selects 1940 Act fund registrations and 1933 Act ETP/grantor-trust filings via `keep_filing`, deduplicating co-registrant rows by accession.
  - `FUND_FORMS` (always kept): `485APOS` (new fund in existing trust), `485BPOS` (effective filing), `N-1A`, `N-1A/A` (new trust).
  - `S1_FORMS` (`S-1`, `S-1/A`, `F-1`, `F-1/A`): kept ONLY when `is_fund_or_etp_name(f.company)` matches `\bETF\b` or `\b(trust|fund)\b` while explicitly excluding REITs (real estate investment, mortgage, property, equity, realty, and real-estate income trusts).
  - Because `master.idx` emits one row per co-registrant trust/issuer, `seen_accessions` deduplicates by accession before fetching any header.
  - Code: `backend/radar/funds.py::FUND_FORMS`, `backend/radar/funds.py::S1_FORMS`, `backend/radar/funds.py::is_fund_or_etp_name`, `backend/radar/funds.py::keep_filing`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `CORP_FILT` Corpus Forms & Master Allowlist (CORPUS_FORMS -> master.ids_for_ciks (invariant #11)), process.
  In `--daily` mode, `_collect_daily_ciks` collects every zero-padded CIK filing a `CORPUS_FORMS` report and binds strictly against `security_master`.
  - `CORPUS_FORMS` (`corpus/extract_sections.py`): `10-K`, `20-F`, `40-F` (`ANNUAL_FORMS`) plus `S-1`, `F-1` (`IPO_FORMS`).
  - Resolves CIKs strictly via `master.ids_for_ciks(conn, daily_ciks, tenant_id=DATA_TENANT_ID)` (exact allowlist, invariant #11); off-master CIKs are ignored and optional `--max-names` caps the batch.
  - Releases the read transaction (`conn.rollback()`) before entering outbound EDGAR and embedding HTTP loops.
  - Code: `backend/pipeline/business_corpus.py::_collect_daily_ciks`, `backend/pipeline/business_corpus.py::run_corpus_ingest`, `backend/corpus/extract_sections.py::CORPUS_FORMS`
  - Invariants: #11 Exact membership, #12 Two tenant scopes
- `SPAC_ACC` Lazy Shell Accretion & 8-K Items (_resolve_shell -> enrich_for_ciks | _items_for), external.
  Resolves unknown merger-form filers via cached `submissions/CIK<10>.json`, durably enriches confirmed shells in `security_master`, and resolves 8-K item codes.
  - `_resolve_shell`: fetches `submissions/CIK<10>.json` (memoized per CIK for the run); if `parse_identity(subs).sector == 'Blank Checks'`, admits CIK to `shells` and durably enriches its canonical `security_master` row via `enrich_for_ciks`.
  - Non-6770 fallback: if SIC is not `Blank Checks` but `is_spac_name` matches the company or submissions name (`Acquisition Corp/Holdings/Company` or `SPAC`), tracks the CIK for events without mutating `security_master.sector`.
  - `_items_for`: for every collected `8-K`/`8-K/A`, reads the parallel `items` array from `submissions` (`parse_item_codes`); returns `None` if the accession is not listed yet or the submissions read failed (that failure is swallowed, not put on `errors`). `None` contributes nothing to state; only a re-scan while the filing is still inside the `days` window re-versions it.
  - Canonical master join (`master.ids_for_ciks`): sets `security_id` when present, `NULL` for off-master shells (never dropped, invariant #9).
  - Code: `backend/radar/spac.py::_resolve_shell`, `backend/radar/spac.py::is_spac_name`, `backend/radar/spac.py::_items_for`, `backend/workbench/enrichment.py::enrich_for_ciks`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred, #11 Exact membership
- `FUND_HDR` Fetch & Parse SGML Header (forms/{acc}/hdr.sgml · public_date_of (invariant #1)), external.
  Fetches each kept filing's immutable `<accession>.hdr.sgml` into `forms/{accession}/hdr.sgml`, parses filers and series line-by-line, and derives its honest public date.
  - `radar/fund_header.py::parse_header` (pure, no HTML unescaping): extracts accession, form, `ACCEPTANCE-DATETIME`, `FILING-DATE`, `EFFECTIVENESS-DATE`, `<PRIVATE-TO-PUBLIC>`, first-line release date, co-registrant `<FILER>` blocks, and `<NEW-SERIES>` / `<NEW-CLASSES-CONTRACTS>` / `<EXISTING-SERIES-...>` blocks.
  - Public date (`public_date_of`, invariant #1): `private_to_public` counts from `released_on` (never old acceptance; raises `HeaderParseError` if absent); else `edgar_night(accepted_at)` (18:00 ET counts that evening); else `filing_date` / `index_filed`.
  - Merges duplicate series within one header by strongest kind (`new > new_classes > existing`) with unioned classes. An `S-1`/`F-1` with no `<SERIES>` block yields a name-only `kind='new'` row keyed `cik:<filer_cik>` (`series_id=None`).
  - Per-filing isolation: an unreadable or malformed header appends to `result.errors` and writes nothing so the next night retries it.
  - Code: `backend/radar/funds.py::header_url`, `backend/radar/funds.py::header_cache_key`, `backend/radar/funds.py::public_date_of`, `backend/radar/funds.py::rows_from_header`, `backend/radar/fund_header.py::parse_header`
  - Invariants: #1 No lookahead, #6 Explainability, #9 Recall is sacred
- `CORP_EXT` Extract Business Profile (extract_profile_for_cik (zero LLM)), external.
  Deterministically extracts business overview and segment footnote text from the primary filing document (zero LLM) before the unchanged-profile diff check and optional embedding step.
  - `corpus/extract_sections.py::extract_profile_for_cik`: reads `submissions/CIK<10>.json` and primary doc under immutable `forms/`; prefers newest annual (`10-K` Item 1, `20-F` Item 4, `40-F` Business Overview) over `S-1`/`F-1` unless annual is >365 days older; skips TOC and inline cross-references; caps at `MAX_SECTION_CHARS`.
  - Honest statuses: `no_filing` (skipped before embedding), `section_not_found` (recorded with empty text), or `ok` with sentence-aware chunks (`item1` + `segment`).
  - Embedding (`corpus/embedder.py`: Voyage -> OpenAI -> fail-open `NoOpEmbedder`) runs only AFTER `D_CORP_WR` confirms the profile is new or changed (unchanged and `no_filing` issuers incur zero embedding calls).
  - Code: `backend/corpus/extract_sections.py::extract_profile_for_cik`, `backend/corpus/embedder.py::get_embedder`
  - Invariants: #3 Deterministic triggers, #6 Explainability

### 3. Fact Storage (DATA Scope)

Stage `S3`: fact_spac_event · fact_fund_* · security_business_profile/chunk · DATA_TENANT_ID

- `DB_SPAC_EV` Append fact_spac_event (DATA) (record_event_if_changed · no_update · facts only), store.
  Appends observed shell transition filings under `DATA_TENANT_ID` (`no_update` trigger) only when `(form, items, filed, security_id)` changed versus the latest version of that accession.
  - Natural key: `(tenant_id, accession, recorded_at)` with `valid_from = filed`, `source_ref` = EDGAR filing index URL, `security_id` nullable for off-master shells.
  - Stores facts ONLY — deal state (`searching`/`announced`/`terminated`/`completed`) is never stored so state rules can change with zero backfill.
  - Before appending (when a notifier is listening), reads `prior_by_cik` across full stored history via `repo.events_for_ciks` as the idempotent transition baseline, then commits events before matching or pushing.
  - Code: `backend/db/migrations/0030_spac_radar.sql`, `backend/radar/repo.py::record_event_if_changed`, `backend/radar/repo.py::events_for_ciks`
  - Invariants: #1 No lookahead, #6 Explainability, #12 Two tenant scopes
- `DB_FUND_FIL` Append fact_fund_filing & series (record_*_if_changed · DATA · no_update), store.
  Appends filing envelope rows (`fact_fund_filing`) and per-series rows (`fact_fund_series`) under `DATA_TENANT_ID` (`no_update` triggers), committing after each scanned date.
  - `fact_fund_filing`: natural key `(tenant_id, accession, recorded_at)`; holds `form`, `filer_ciks`, `filer_name`, `accepted_at`, `filing_date`, `effectiveness_date`, `private_to_public`, `released_on`, `public_date`, `valid_from = public_date`, `source_ref`.
  - `fact_fund_series`: natural key `(tenant_id, accession, series_key, recorded_at)`; holds `series_id` (NULL for name-only S-1/F-1), `series_name`, `kind` (`new`/`new_classes`/`existing`), `classes` JSONB, `valid_from = public_date`.
  - Idempotent append-if-changed: re-scanning the same 3-day window grows zero rows.
  - Code: `backend/db/migrations/0074_fund_radar.sql`, `backend/radar/fund_repo.py::record_filing_if_changed`, `backend/radar/fund_repo.py::record_series_if_changed`
  - Invariants: #1 No lookahead, #6 Explainability, #12 Two tenant scopes
- `D_CORP_WR` Changed -> Embed & --apply? (diff accession+status -> embed -> --apply), decision.
  Compares `(filing_accession, extract_status)` against existing `security_business_profile` first (skipping `no_filing` and unchanged rows before any embedding call), embeds changed chunks, and persists only with `--apply`.
  - Skips BEFORE embedding when `profile.extract_status == 'no_filing'` or when `_get_existing_profile` already holds the same `(filing_accession, extract_status)` (`profiles_unchanged`).
  - For new or changed profiles, calls `active_embedder.embed_documents(chunk_texts)` (in both dry-run and `--apply` modes), then writes to Postgres strictly when `--apply` is passed.
  - Code: `backend/pipeline/business_corpus.py::run_corpus_ingest`, `backend/pipeline/business_corpus.py::_get_existing_profile`, `backend/corpus/embedder.py::get_embedder`
  - Invariants: #6 Explainability
- `D_SPAC_DA` DA-Class Event & Match On? (425/S-4/F-4/DEFM14A/PREM14A or 8-K 1.01), decision.
  Routes deal-announcement filings (`DA_MATCH_FORMS` or `8-K`/`8-K/A` containing item `1.01`) to full-text term-set matching when `match=True`, while non-DA events stop at the tape.
  - `DA_MATCH_FORMS`: `425`, `S-4`, `S-4/A`, `F-4`, `F-4/A`, `DEFM14A`, `PREM14A`, plus `8-K`/`8-K/A` with `'1.01' in (ev.items or [])`.
  - Non-DA events (extension proxies `DEF 14A`/`DEFA14A`, `8-K` 1.02 terminations, `8-K` 2.01 completions, Form `25`/`25-NSE` delistings) or `--no-match` CLI runs skip full-submission text fetches and surface directly on `/radar` with updated read-time `deal_state`.
  - Code: `backend/radar/spac.py::DA_MATCH_FORMS`, `backend/radar/spac.py::_match_events`
  - Invariants: #3 Deterministic triggers, #7 Inverse loudness
- `FUND_SYM` Symbol Legs -> fact_fund_symbol (company_tickers_mf.json + Nasdaq Trader · DATA), external.
  Tracks ONLY `kind='new'` series with a `series_id` across two external symbol directories, appending first-seen `(series_id, class_id, symbol, source)` rows dated `night`.
  - 1. SEC `company_tickers_mf.json` (mutable cache key `fund-tickers/company_tickers_mf.json` via `EdgarClient`, global SEC budget): records first sighting (`source='sec_ticker_file'`, `valid_from=night`).
  - 2. Nasdaq Trader `nasdaqtraded.txt` + `otherlisted.txt` (polite GET with generic non-SEC UA; keeps `ETF=Y` and `Test Issue=N` across all four symbol columns): checks SEC-sighted and header-listed symbols and records first sighting (`source='nasdaq_directory'`, `valid_from=night`).
  - Fail-open per source (one file down never blocks the other; offline runs list `symbols_skipped`). During `--since` backfill, runs with `symbol_files=False` per day and calls `run_symbol_legs` ONCE at the end dated `market_today()` because neither file carries history dates.
  - Code: `backend/radar/funds.py::run_symbol_legs`, `backend/radar/funds.py::parse_sec_ticker_file`, `backend/radar/funds.py::parse_nasdaq_etf_symbols`, `backend/radar/fund_repo.py::record_symbol_if_new`
  - Invariants: #1 No lookahead, #11 Exact membership, #12 Two tenant scopes
- `DB_CORP` Upsert Corpus Tables (business_profile + chunk), store.
  Upserts `security_business_profile` (`ON CONFLICT (tenant_id, security_id, filing_accession)`) and replaces `security_business_chunk` rows under `DATA_TENANT_ID`, committing per CIK.
  - Stores `form`, `filing_accession`, `filing_date`, `accepted_at`, `source_url`, `item1_text`, `segment_text`, and `extract_status`.
  - Replaces `security_business_chunk` rows (`section` in `item1`/`segment`, `chunk_idx`, `chunk_text`, optional `embedding` float16 BYTEA, `embedding_model`, `embedding_dim`).
  - Per-CIK DB fault isolation: rolls back the failed CIK and records it in `result.errors`.
  - Code: `backend/db/migrations/0220_build_studio.sql`, `backend/pipeline/business_corpus.py::_persist_profile_and_chunks`, `backend/repositories/corpus_repo.py`
  - Invariants: #6 Explainability, #12 Two tenant scopes
- `SKIP_CORP` Dry-Run / Same (no DB write), skip.
  Leaves Postgres untouched when `--apply` is omitted (default dry-run), when the issuer has `no_filing`, when its documents are not cached on a `--no-live` run, or when `(filing_accession, extract_status)` is unchanged.
  - Counts `profiles_unchanged`, `profiles_no_filing` and `skipped_cache_miss` in `CorpusRunResult.summary`. A `section_not_found` profile is not skipped: it is counted (`profiles_section_not_found`) and, with `--apply`, written like any other changed profile.
  - A dry run still embeds every new or changed profile's chunks (the embedder is called before the `--apply` check).
  - Code: `backend/pipeline/business_corpus.py::CorpusRunResult`, `backend/pipeline/business_corpus.py::run_corpus_ingest`

### 4. Match, Derive & Notify

Stage `S4`: fact_spac_match (WORKSPACE) · announced push · fund_stage/match · ipos.py · FTS/vec

- `SPAC_MATCH` DA Match -> fact_spac_match (full.txt (6MB cap) · matcher.py · WORKSPACE), store.
  Fetches each DA-class filing's full submission into immutable `forms/{accession}/full.txt`, matches every live thesis's tiered term set deterministically, and appends hits into each card's own workspace.
  - `radar/matcher.py::fetch_filing_text`: fetches full submission `.txt` (press-release exhibits carry theme language), cleans HTML/SGML, caps at `_MAX_RAW` (6 MB) / `_MAX_TEXT` (2 MB) and persists `truncated=true` whenever capped (no silent caps).
  - `match_term_set`: word-boundary matching; all-caps acronym tokens (`[A-Z][A-Z0-9]{1,9}`) match case-sensitively, phrases case-insensitively with flexible whitespace; zero LLM.
  - Appends to `fact_spac_match` (`no_update`) under `tenant_id = t.tenant_id` (`Scope.WORKSPACE`, invariant #12) only when >=1 SIGNAL or BROAD term hits and hits changed versus the prior version.
  - Code: `backend/radar/spac.py::_match_events`, `backend/radar/matcher.py::fetch_filing_text`, `backend/radar/matcher.py::match_term_set`, `backend/radar/repo.py::record_match_if_changed`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #12 Two tenant scopes
- `NOTIFY_SPAC` Announced-Only Workspace Push (deal_state -> announced + match · per-WS (invariant #7)), process.
  After commits finish (nightly only), emits ONE Slack page per `(CIK, workspace)` ONLY when the shell transitioned INTO `announced` this run AND matched a live card in that workspace.
  - Compares `deal_state(prior_by_cik)` against `deal_state(merged_new)` (`radar/state.py`): re-scans over stored events see `prior == new` and page nothing (naturally idempotent).
  - `announcements(transitioned, matches)` collapses multiple DA filings per `(CIK, thesis)` to the richest hit and groups by `thesis.tenant_id`; a page names only its own workspace's cards. The destination is that workspace's own (`_WorkspaceNotifiers.for_workspace`): its users' saved webhooks, else the env `SLACK_WEBHOOK_URL` only for a workspace holding an enabled super admin, else the log.
  - Terminated, completed, searching, and unmatched transitions stay silent (invariant #7). Enrichment reads commit before any HTTP POST; faults are redacted and appended to `result.errors` (fail-open).
  - Code: `backend/radar/spac.py::_notify_announced`, `backend/radar/spac.py::announcements`, `backend/radar/state.py::deal_state`
  - Invariants: #3 Deterministic triggers, #7 Inverse loudness, #12 Two tenant scopes
- `FUND_STAGE` Read-Time Fund Launch Stages (visible_as_of · filed/effective/ticker/listed), process.
  Pure read-time state derivation (`radar/fund_stage.py`) over stored `fact_fund_*` rows — never stored, so stage rules can evolve with zero backfill and respect any historical `asof`.
  - Four stages per `kind='new'` series: `filed` (first public date as `new`), `effective` (first `485BPOS` public date >= `filed`), `ticker` (first `sec_ticker_file` night), `listed` (first `nasdaq_directory` ETF night).
  - `visible_as_of(views, symbols, asof)` enforces the public clock (invariant #1): filters `public_date <= asof` and `symbol.night <= asof` so later effective filings or listings never leak into history views.
  - `activity_dates`: counts a ticker or listing as in-window activity only when strictly later than `first_stored` (prevents backfilled already-trading funds from looking like brand-new ticker arrivals; `recorded_at` is bookkeeping only, never a replay axis).
  - Code: `backend/radar/fund_stage.py::visible_as_of`, `backend/radar/fund_stage.py::derive_launches`, `backend/radar/fund_stage.py::activity_dates`
  - Invariants: #1 No lookahead, #3 Deterministic triggers
- `FUND_MATCH` Read-Time Theme & Name Match (fund_match.py · wrapper/stoplists · cache), process.
  Pure deterministic matching of each launch's fund name against a workspace's live cards (`fund_cards.py`) with two change-token in-process caches (`_FACTS`, `_TAPES`).
  - Theme read: matches fund name against card `term_set` via `radar.matcher` word-boundary rules; any SIGNAL or BROAD hit matches (`tier='signal'` if any SIGNAL hit, else `'broad'`).
  - Name read (single-stock wrappers like `2X Long <TICKER>`): matches card non-ETF company members; 3+ char tickers match alone (case-sensitive), 1-2 char tickers require a wrapper word (`fund_wrapper_words.txt`), distinctive cleaned company names match as phrases excluding `fund_name_stopwords.txt` and trademark marks.
  - Private-to-public filings are stored and counted (`private_held_back_*`) but excluded from matching on the tape unless `include_private=true`; the Cockpit line (`read_fund_launches`) always leaves them out.
  - In-process caches `_FACTS` and `_TAPES` invalidate on DB change tokens (`max(recorded_at)`, card/candidate timestamps, market day) — never on a wall clock.
  - Code: `backend/radar/fund_match.py::match_launches`, `backend/radar/fund_cards.py::card_inputs`, `backend/app/routers/fund_radar.py::_facts`, `backend/app/routers/fund_radar.py::_tape`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #9 Recall is sacred
- `CORP_IDX` Corpus FTS & Vector Index (item1_tsv / chunk_tsv (GIN) + float16 vectors), process.
  Postgres generated `tsvector` GIN indexes and optional float16 chunk embeddings power zero-SEC-fetch thematic candidate retrieval inside Build Studio Discovery.
  - `security_business_profile.item1_tsv` and `security_business_chunk.chunk_tsv` are Postgres `GENERATED ALWAYS ... STORED` English `tsvector` columns with GIN indexes.
  - Hybrid retrieval (`corpus/search.py::hybrid_search`, `fuse_rrf`, `_EMBEDDING_CACHE` keyed by `CorpusWatermark`) fuses FTS and float16 cosine vectors when populated, falling back cleanly to FTS-only when `NoOpEmbedder` is active.
  - Code: `backend/db/migrations/0220_build_studio.sql`, `backend/corpus/search.py::hybrid_search`, `backend/repositories/corpus_repo.py`
  - Invariants: #9 Recall is sacred, #12 Two tenant scopes
- `IPO_READ` New IPOs Read-Time Filter (radar/ipos.py · S-1/F-1 · no prior periodic), process.
  Pull-only, zero-SEC-fetch reader over the union of `S-1`/`F-1` rows in `security_business_profile` (the corpus this index feeds) and `fact_filing_index` (the per-company submissions ingest, not this index), newest per company, to surface genuine recent IPOs matched against the caller workspace's live cards.
  - Only companies with a `security_master` row. Suppresses secondary offerings (`NOT EXISTS` a prior `10-K`/`20-F`/`40-F`/`10-Q`, amendments included, in either table strictly before `filed`), blank-check shells (`sector == 'Blank Checks'` or `is_spac_name`), and ETF/ETP funds (`instrument_kind == 'etf'` or `is_fund_or_etp_name`).
  - Matches company name, sector, `item1_text`, and `segment_text` against workspace live cards via `radar.matcher.match_term_set`, returning whole-window counts even when `matched_only=true`.
  - Code: `backend/radar/ipos.py::read_new_ipos`, `backend/app/routers/radar.py::ipo_tape`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred

### 5. UI Surfaces & Consumers

Stage `S5`: /radar tabs · Cockpit line · reversible attach/inbox · Discovery Net 4 & Gardener

- `UI_RADAR` Radar Page & Cockpit Fund Line (/radar (SPAC, Funds, IPOs) · /fund-launches), ui.
  Pull-only, workspace-scoped API routes (`require_user`, zero live SEC fetches, zero call inputs) serving the `/radar` tabs and the Cockpit's as-of Fund Launches line.
  - `GET /radar/spac`: latest version of each transition filing in window + full-history read-time `deal_state` + caller workspace's `fact_spac_match` hits + live `in_basket_of` / `in_inbox_of` flags.
  - `GET /radar/funds`: filing-grouped tape with whole-window counts (`matched_only` trims rows only, WB#2); `GET /theses/{id}/fund-launches`: card's matches as of `asof` (collapsed Cockpit line, hidden at count 0, invariant #7).
  - `GET /radar/ipos`: genuine recent IPOs matched against caller workspace's live cards. Radar modules are guarded against importing `calls/`, `signals/`, or `llm/` (subprocess `sys.modules` guard on `radar/fund_match.py`; AST guard on `radar/shell_sweep.py`).
  - Code: `backend/app/routers/radar.py::spac_tape`, `backend/app/routers/radar.py::ipo_tape`, `backend/app/routers/fund_radar.py::fund_tape`, `backend/app/routers/fund_radar.py::fund_launches`
  - Invariants: #1 No lookahead, #4 Opinionated on timing, #7 Inverse loudness, #12 Two tenant scopes
- `UI_ACT` Reversible Attach & Inbox Actions (/attach /detach · /send-to-inbox (WB#1)), ui.
  Explicit user clicks promote a matched radar item into a card's live basket or queue it into Build Studio Inbox, with exact reversible inverses and tenant/role boundaries.
  - `POST /radar/spac/attach` & `/detach`: requires canonical `security_master` row + listed ticker (422 otherwise), freezes `surfaced_terms` from stored matches, checks `workspace_caps` (409 on cap), mirrors into `thesis_candidate`, and kicks off `start_member_load`.
  - `POST /radar/funds/attach` & `/detach`: places fund strictly in the silent `ETFs` link (`silent_conflicts` / `fund_conflicts`, `workspace_caps`, `start_member_load`). Role split: plain users may ONLY attach an ETF already in `security_master` (`instrument_kind='etf'`, else 404); stewards call `resolve_etf` (lookup-or-create in `DATA`).
  - `POST /radar/send-to-inbox` & `/remove-from-inbox`: queues SPAC DA (Tier 2A), New IPO (Tier 2B), or Fund Launch (Tier 3A) into `thesis_candidate` (`inbox`, or `unresolved` if pre-ticker/off-master) without mutating `security_master` or live baskets; removal strips only that radar source's provenance.
  - Code: `backend/app/routers/radar.py::spac_attach`, `backend/app/routers/radar.py::radar_send_to_inbox`, `backend/app/routers/fund_radar.py::fund_attach`
  - Invariants: #10 Person decides, #11 Exact membership, #12 Two tenant scopes, WB#1 Reversibility
- `UI_STUDIO` Build Studio Discovery & Gardener (discovery_v2 Net 2/4 · gardener.py (radar/corpus)), ui.
  The daily-index, corpus, and radar legs of Build Studio Discovery and Thesis Gardener read persisted facts purely from Postgres (zero extra SEC fetches on these legs, fail-open; other Gardener/Discovery steps fetch EDGAR separately) to populate `thesis_candidate`.
  - `workbench/discovery_v2.py`: Net 2 (`_run_corpus_net`, via `corpus/search.py`) queries `security_business_profile`/`security_business_chunk`; Net 4 (`_run_radar_nets`) reads `fact_spac_match` (caller workspace) and `fund_repo.series_views`/`symbol_rows` (`DATA`, skipping `private_to_public` launches), binding strictly by exact CIK/ticker against `security_master` (invariant #11).
  - `pipeline/gardener.py`: scans recent `security_business_profile`, `fact_spac_event`, `fact_spac_match`, and `fund_stage.derive_launches` / `fund_match.match_launches` across workspaces to populate Build Studio Inbox candidates without mutating live baskets or touching the call path.
  - Neither runs on the nightly pass. Discovery runs as a job a user starts from Build Studio (`POST /build/theses/{thesis_id}/discover`); the Gardener runs by hand (`python -m pipeline.gardener`, dry-run by default) or per card from Build Studio (`POST /build/theses/{thesis_id}/gardener-check`, cache-only, writes).
  - Code: `backend/workbench/discovery_v2.py`, `backend/pipeline/gardener.py`
  - Invariants: #4 Opinionated on timing, #9 Recall is sacred, #11 Exact membership, #12 Two tenant scopes

## Data extracted

| Source | Raw field | Stored column or target | Rules and notes | Node |
|---|---|---|---|---|
| daily-index/.../master.YYYYMMDD.idx | CIK \| Company Name \| Form Type \| Date Filed \| Filename | IndexFiling(cik, company, form, filed, filename, accession) | Stateless 5-field pipe parser (`parse_master_idx`); normalizes `cik` (stripped leading zeros; callers pad to 10 digits). | `PARSE` |
| submissions/CIK<10>.json (SPAC) | sicDescription, name, filings.recent.items[] | security_master.sector, fact_spac_event.items | `sicDescription == 'Blank Checks'` is the sole authority for `security_master.sector`; `items` NULL when the accession is not listed yet or the read failed (re-versioned only by a re-scan inside the `days` window). | `SPAC_ACC` |
| SPAC transition filing (index + subs) | cik, company_name, form, items, filed, accession | fact_spac_event (DATA, no_update, valid_from=filed) | Facts only (`security_id` nullable for off-master shells); `deal_state` derived on read (`radar/state.py`). | `DB_SPAC_EV` |
| DA full submission (forms/{acc}/full.txt) | Cleaned text (<= 6 MB raw / 2 MB clean) vs thesis.term_set | fact_spac_match (WORKSPACE, no_update, matched_signal/broad, truncated) | Deterministic word-boundary regex (`radar/matcher.py`); `truncated=true` persisted whenever capped. | `SPAC_MATCH` |
| Fund filing header (forms/{acc}/hdr.sgml) | ACCESSION-NUMBER, TYPE, ACCEPTANCE-DATETIME, FILING/EFFECTIVENESS-DATE, PRIVATE-TO-PUBLIC, first-line release date, FILER | fact_fund_filing (DATA, no_update, valid_from=public_date) | Private-to-public uses release date; else `edgar_night(accepted_at)`; else filing date (invariant #1). | `DB_FUND_FIL` |
| Fund SGML series blocks (or S-1 filer) | NEW-SERIES, NEW-CLASSES-CONTRACTS, EXISTING-SERIES, CLASS-CONTRACT-* | fact_fund_series (DATA, no_update, series_key, kind, classes JSONB) | Duplicate series merge strongest kind (`new > new_classes > existing`); S-1/F-1 name-only row uses `cik:<cik>`. | `DB_FUND_FIL` |
| SEC company_tickers_mf.json & Nasdaq Trader | seriesId, classId, symbol; ETF=Y, Test Issue=N (4 symbol columns) | fact_fund_symbol (DATA, no_update, source, valid_from=night) | First sighting only for `kind='new'` series with `series_id`; neither file carries historical dates. | `FUND_SYM` |
| 10-K / 20-F / 40-F / S-1 / F-1 primary doc | Item 1 (10-K), Item 4 (20-F), Business Overview (40-F), S-1/F-1 Business + segment footnote | security_business_profile, security_business_chunk (DATA) | Deterministic regex extraction skipping TOC/cross-refs; GIN `tsvector` + optional float16 embeddings. | `DB_CORP` |
| Deliberately excluded | EFTS full-text index, LLM classification, REIT S-1/F-1 filings, non-shell 8-Ks | (never read or written by daily-index legs) | Ignored. Zero `calls/`, `signals/`, or `llm/` imports (subprocess `sys.modules` + AST guards); EFTS untouched so discovery universe cannot drift (#3, #4, #9). | `UI_RADAR` |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob | Node |
|---|---|---|---|---|---|
| Fetch | Finished-day dated-index freeze | Key matches `_DATED_INDEX`, `day < market_today()` (ET), AND file `mtime >= 06:00 ET` on `day + 1` | Cache immutable forever; in-day copies stay mutable under `cache_ttl_s` (5 min recurring) | ALPHADECK_MARKET_TZ; Fixed (_INDEX_FINAL_HOUR = 6) | `D_CACHE` |
| Fetch | No-index weekend / holiday | EDGAR answers HTTP 403 or 404 for `master.YYYYMMDD.idx` | Append to `dates_skipped` quietly (0 errors); other faults append to `errors` | Fixed (invariant #7, #9) | `SKIP_DAY` |
| Fetch | Weekly de-SPAC shell re-enrich | `is_first_session_of_week(asof)` is true on nightly pass (or `--reenrich` CLI) | Re-pull known `Blank Checks` shells LRU-first up to `cap` so de-SPAC SIC flips clear | Fixed (`pipeline/spac_sweep.py --cap`) | `SWEEP` |
| Filter | SPAC lazy accretion vs known-only | Unknown CIK files `ACCRETE_FORMS` (425/S-4/F-4/DEFM14A/PREM14A) vs `KNOWN_ONLY_FORMS` (8-K/proxy/25) | Accrete forms fetch submissions (`Blank Checks` -> enrich; else `is_spac_name` tracks); unknown 8-Ks skipped | Fixed (`radar/spac.py`) | `SPAC_FILT` |
| Filter | Fund 1933 Act ETP screen | Form in `S1_FORMS` (`S-1`, `S-1/A`, `F-1`, `F-1/A`) | Keep only if `is_fund_or_etp_name` matches ETF/trust/fund and excludes REIT patterns | Fixed (`radar/funds.py`) | `FUND_FILT` |
| Filter | Corpus exact master allowlist | Daily-index CIK files `CORPUS_FORMS` (`10-K`, `20-F`, `40-F`, `S-1`, `F-1`) | Keep only CIKs resolving in `security_master` via `master.ids_for_ciks`; off-master dropped | Fixed (invariant #11) | `CORP_FILT` |
| Store | Fund public date rule | `private_to_public` flag set vs normal `ACCEPTANCE-DATETIME` vs absent acceptance | Use header first-line `released_on` (raise if missing), else `edgar_night(accepted_at)`, else `filing_date` | Fixed (invariant #1) | `FUND_HDR` |
| Store | Corpus diff, embed & --apply check | `no_filing`, identical `(filing_accession, extract_status)`, or `--apply` omitted | Skip unchanged/`no_filing` before embedding; embed changed chunks; skip DB write without `--apply` | CLI flag `--apply` | `D_CORP_WR` |
| Derive | SPAC DA-class match & announced push | Form in `DA_MATCH_FORMS` or `8-K` item 1.01; `deal_state` transitions into `announced` AND matches live card | Fetch `full.txt`, write `fact_spac_match` (WORKSPACE), push 1 Slack alert per `(CIK, workspace)` | Fixed (invariant #7, #12) | `D_SPAC_DA` |
| Derive | Fund private-to-public & arrival rule | `private_to_public=true` or symbol `night <= first_stored` | Hold private filings out of matching unless `include_private=true`; symbol counts as activity only when `night > first_stored` | Query param `include_private` | `FUND_STAGE` |
| Surfaces | Fund attach role boundary | Caller is plain user vs steward (`user.is_super_admin`) | Plain user: 404 unless already `instrument_kind='etf'` in `security_master`; steward: `resolve_etf` may create master row | Fixed (`app/routers/fund_radar.py`, invariant #12) | `UI_ACT` |

## Trace scenarios

1. Nightly SPAC DA Announcement & Push (good): The nightly pass runs `shell_sweep` first, then `spac_radar` fetches today's `master.idx`, accretes or recognizes a blank-check shell filing Form `425`/`S-4` (or `8-K` 1.01), appends `fact_spac_event` (`DATA`), matches `full.txt` into `fact_spac_match` (`WORKSPACE`), fires ONE announced-only Slack push per matched workspace, and surfaces the match on `/radar` and Discovery Net 4.
   Path: `T1 [pre-SPAC leg] -> SWEEP [known shells] -> D_CACHE [miss / stale] -> FETCH [200 OK body] -> PARSE [SPAC forms] -> SPAC_FILT [shell / accrete] -> SPAC_ACC [events + master join] -> DB_SPAC_EV [committed] -> D_SPAC_DA [Yes (DA-class)] -> SPAC_MATCH [transition check] -> NOTIFY_SPAC -> UI_RADAR [attach / inbox] -> UI_ACT -> UI_STUDIO`
2. SPAC Non-DA Event (Termination / Close) (warn): A known or tracked shell files an `8-K` Item 1.02 (termination), Item 2.01 (merger completion), extension proxy, or Form `25`. On a finished cached day, `D_CACHE` hits disk, `_items_for` resolves the item code, `DB_SPAC_EV` appends the event, and `D_SPAC_DA` bypasses `full.txt` matching and notifications — `deal_state` updates on read on `/radar`.
   Path: `T1 [days window] -> D_CACHE [hit / final] -> PARSE [SPAC forms] -> SPAC_FILT [shell / accrete] -> SPAC_ACC [events + master join] -> DB_SPAC_EV [committed] -> D_SPAC_DA [non-DA tape] -> UI_RADAR`
3. Fund 485APOS -> Ticker -> Nasdaq Listed (good): A `485APOS` registers a new ETF series. `FUND_HDR` parses `<NEW-SERIES>` from immutable `hdr.sgml`, stores `fact_fund_filing` and `fact_fund_series` (`DATA`), symbol legs append first-seen SEC and Nasdaq listings to `fact_fund_symbol`, and read-time `FUND_STAGE`/`FUND_MATCH` surface the launch on `/radar`, the Cockpit line, and Discovery Net 4.
   Path: `T1 [days window] -> D_CACHE [miss / stale] -> FETCH [200 OK body] -> PARSE [Fund forms] -> FUND_FILT [dedup by acc] -> FUND_HDR [filing + series rows] -> DB_FUND_FIL [kind='new' series] -> FUND_SYM [facts + symbols] -> FUND_STAGE [in-window launches] -> FUND_MATCH [fund tape / Cockpit] -> UI_RADAR [attach / inbox] -> UI_ACT -> UI_STUDIO`
4. 1933 Act ETP S-1 (Name-Only -> Inbox) (good): A spot crypto/commodity trust files an `S-1` matching `is_fund_or_etp_name` (excluding REITs). Its header carries no `<SERIES>` block, so `FUND_HDR` creates a name-only `kind='new'` row (`series_key='cik:<cik>'`, `series_id=None`). Symbol legs skip it, read-time matching fits it to cards, and the user clicks Send to Inbox (Tier 3A `unresolved` in `thesis_candidate`).
   Path: `T1 [days window] -> D_CACHE [hit / final] -> PARSE [Fund forms] -> FUND_FILT [dedup by acc] -> FUND_HDR [filing + series rows] -> DB_FUND_FIL [kind='new' series] -> FUND_SYM [facts + symbols] -> FUND_STAGE [in-window launches] -> FUND_MATCH [fund tape / Cockpit] -> UI_RADAR [attach / inbox] -> UI_ACT [thesis_candidate] -> UI_STUDIO`
5. Business Corpus Daily Delta (--apply) (good): `python -m pipeline.business_corpus --daily --apply` scans `master.idx` for `10-K`/`20-F`/`40-F`/`S-1`/`F-1` filers present in `security_master`, extracts business overview + segment footnotes deterministically, embeds chunks, upserts `security_business_profile` / `security_business_chunk`, and feeds both Discovery FTS/semantic search and the New IPOs radar tab.
   Path: `T1 [days window] -> D_CACHE [miss / stale] -> FETCH [200 OK body] -> PARSE [Corpus forms] -> CORP_FILT [matched CIKs] -> CORP_EXT [profile + chunks] -> D_CORP_WR [--apply] -> DB_CORP [profiles + chunks] -> CORP_IDX [FTS / semantic] -> IPO_READ [New IPOs tab] -> UI_RADAR -> UI_STUDIO`
6. Corpus Dry-Run or Unchanged Profile (drop): When `business_corpus --daily` runs without `--apply` (default dry-run) or encounters a filing whose `(filing_accession, extract_status)` is already stored, `D_CORP_WR` routes to `SKIP_CORP` with zero Postgres writes.
   Path: `T1 [days window] -> D_CACHE [hit / final] -> PARSE [Corpus forms] -> CORP_FILT [matched CIKs] -> CORP_EXT [profile + chunks] -> D_CORP_WR [dry-run / same] -> SKIP_CORP`
7. Weekend / Holiday 403 No-Index Day (drop): Scanning a 3-day window across a weekend or market holiday misses cache and gets HTTP 403 Forbidden from EDGAR. `_is_no_index_day` records the date quietly under `dates_skipped` with zero errors and zero downstream work.
   Path: `T1 [days window] -> D_CACHE [miss / stale] -> FETCH [403/404 / err] -> SKIP_DAY`

## Who can do what

| Entry point, route, or CLI | Who | Enforced by |
|---|---|---|
| Nightly passenger legs (`shell_sweep`, `spac_radar`, `fund_radar`, followed by `audit_submissions`, `platform_extraction`, and `vendor_share_evidence` in `pipeline/daily.py`) | Machine (cron sidecar), Steward (`POST /admin/run-daily`), or Operator (live `pipeline.daily`) | `backend/scripts/daily_cron.sh`, `require_super_admin`; fail-open on own connections while Lock ID 1 (`LOCK_ID_CALL_OF_RECORD`) is held; subprocess `sys.modules` guard in `tests/radar/test_fund_match.py::test_the_radar_never_imports_the_call_machinery` and AST guard in `tests/radar/test_shell_sweep.py::test_shell_sweep_cannot_touch_the_call_path_or_the_llm` |
| `GET /radar/spac`, `GET /radar/funds`, `GET /radar/ipos`, `GET /radar/lifecycle`, `GET /theses/{thesis_id}/fund-launches` | Anyone signed in (own workspace) | `require_user` (`app/main.py`), `get_workspace`, `get_thesis_or_404`; `tests/app/test_workspace_isolation.py` |
| `POST /radar/spac/attach`, `/detach`, `POST /radar/send-to-inbox`, `/remove-from-inbox` | Anyone signed in (own workspace) | `require_user`, `get_workspace` (`workspace_caps.check` on `POST /radar/spac/attach`); never mutates `security_master` |
| `POST /radar/funds/attach`, `/detach` | Anyone signed in (role-split on master write) | `require_user`, `silent_conflicts`, `fund_conflicts`, `workspace_caps.check`; plain user limited to existing `instrument_kind='etf'` master rows (404 otherwise), steward may `resolve_etf` |
| `python -m pipeline.spac_radar`, `python -m pipeline.fund_radar` (`--since`, `--report`) | Operator | Shell access; live by default (`--no-live` cache-only; `--report` read-only); exit 1 on errors |
| `python -m pipeline.spac_sweep` | Operator | Shell access; cache-only by default (`--live` opt-in); exit 1 when `--live` enriches 0 of >0 attempted |
| `python -m pipeline.business_corpus --daily` | Operator | Shell access; dry-run by default (`--apply` writes under `DATA_TENANT_ID`, exit 1 on errors); not scheduled by `daily_cron.sh` |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_USER_AGENT` | `backend/domain/settings.py` | Yes (API and cron) |
| `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC` | `backend/domain/settings.py` | Yes (API and cron) |
| `ALPHADECK_MARKET_TZ` | `backend/domain/settings.py` | Yes (API and cron) |
| `ALPHADECK_EMBEDDING_PROVIDER`, `VOYAGE_API_KEY` | `backend/domain/settings.py` | Yes (API and cron) |
| `SLACK_WEBHOOK_URL` | `backend/domain/settings.py` | Yes (API and cron; super-admin workspace fallback for SPAC pushes and ops repeat-failure alerts in `_record_passengers`) |
| `OPENAI_API_KEY`, `ALPHADECK_EMBEDDING_MODEL`, `ALPHADECK_CRON_STATEMENT_TIMEOUT_S` | `backend/corpus/embedder.py`, `backend/domain/settings.py` | No |
| `ALPHADECK_SEC_DAILY_INDEX_BASE`, `ALPHADECK_SEC_ARCHIVES_BASE`, `ALPHADECK_SEC_DATA_BASE`, `ALPHADECK_SEC_COMPANY_TICKERS_MF_URL` | `backend/domain/settings.py` | No |
| `ALPHADECK_EDGAR_RATE_PER_SEC`, `ALPHADECK_HTTP_TIMEOUT_S` | `backend/domain/settings.py` | No |

## Known limits

- An 8-K from a never-seen SPAC shell whose CIK is neither `Blank Checks` in `security_master` nor already in `fact_spac_event` is skipped (whole-market 8-K volume prevents per-8-K submissions lookups). The pre-radar shell sweep (only companies already in `security_master` with a units ticker or an acquisition-company name) and merger-specific `ACCRETE_FORMS` narrow this gap; they do not close it.
- An 8-K whose item codes were unknown when scanned (not yet listed in the filer's submissions, or the read failed silently) keeps `items` NULL once it leaves the 3-day window, so a 1.01, 1.02 or 2.01 on it never moves `deal_state`.
- `fact_spac_match` captures matched terms at scan time (a later card term-set edit re-matches stored filings only when `pipeline.spac_radar` is re-run with a `--days` window that covers them).
- Neither `company_tickers_mf.json` nor the Nasdaq Trader symbol directories carry historical dates, so `fact_fund_symbol` dates each symbol to the night first observed and a `--since` backfill marks symbols once on the night it runs.
- Nasdaq listing sightings match only symbols already discovered via SEC's ticker file or a filing header, so an out-of-order backfill can date an older listing to the night its ticker first appeared.
- Name-only 1933 Act ETP rows (`S-1`/`F-1` without a `<SERIES>` block) carry `series_id=NULL`, so symbol legs cannot track them automatically to `ticker` or `listed` stages; they surface as `filed` and queue to Build Studio Inbox as `unresolved`.
- `pipeline.business_corpus --daily` is an operator CLI and does not run automatically inside `daily_cron.sh`; off-master CIKs in the daily index are ignored by `--daily` because `security_business_profile` requires a canonical `security_master` foreign key.
- A DA full-submission document exceeding `_MAX_RAW` or `_MAX_TEXT` is truncated before regex matching (marked `truncated=true` on `fact_spac_match` so the cap is visible).

## Related

- Interactive flowchart: [daily-index.html](./daily-index.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Downstream charts: [submissions-json.md](./submissions-json.md) (the submissions reads behind shell accretion, 8-K item codes and identity enrichment), [form-8k.md](./form-8k.md) (the 8-K item codes the SPAC deal state reads), [sec-ticker-files.md](./sec-ticker-files.md) (`company_tickers_mf.json`, the fund symbol leg), [periodic-filings.md](./periodic-filings.md) (the business corpus extractor), [sec-efts.md](./sec-efts.md) (Discovery Net 1, the full-text path this index stays out of)
- Owning repo docs: `docs/FUND_RADAR.md`, `docs/DATA_SOURCES.md` ("Cache freshness"), `docs/FEED_LOOP.md`, `docs/FEED_MONITORS.md`, `docs/BUILD_STUDIO.md`, `docs/CLI.md`, `docs/INVARIANTS.md`
