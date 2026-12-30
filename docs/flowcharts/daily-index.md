# SEC daily index processing flowchart

> **Verified against code, 2026-12-29.** The 32 backend files this chart cites are unchanged since that check (docstrings, comments and whitespace aside).

End-to-end processing of the EDGAR daily master filing index (`daily-index/YYYY/QTR#/master.YYYYMMDD.idx`) from scheduled and CLI triggers through finished-day cache freshness rules, stateless pipe parsing, and fan-out across all three codebase consumers: the SPAC Radar (`radar/spac.py`), the Fund Launch Radar (`radar/funds.py`), and the Business-Description Corpus daily delta (`pipeline/business_corpus.py --daily`). One HTTP fetch enumerates every filing accepted across the market on a posted day without touching EFTS full-text search, keeping whole-market radar scans decoupled from recall-sacred discovery (invariant #9). The machine runs the SPAC shell sweep (which reads no index), SPAC Radar, and Fund Launch Radar as fail-open passenger legs at the end of each live nightly pass (also triggered by steward "Run daily now" or manual live `pipeline.daily`); the operator runs the radar backfills and the corpus `--daily` CLI, which nothing schedules; signed-in users read `/radar` and the Cockpit line and trigger reversible attach or Build Studio inbox actions. Every output here is display or discovery only and never feeds a call detector or LLM decision (invariants #3, #4, #10).

Downstream work this index triggers: per-company submissions reads (`_resolve_shell`, `_items_for`, `enrich_for_ciks`, the corpus extractor), full-submission and header fetches under `forms/`, the fund ticker file read, the corpus that Build Studio Discovery Net 2 and the New IPOs tab read, and the radar matches that Discovery Net 4 and the Thesis Gardener read. The charts that own those reads are under Related. Read this companion alongside [daily-index.html](./daily-index.html) and the owning docs (`docs/FUND_RADAR.md`, `docs/DATA_SOURCES.md`, `docs/FEED_LOOP.md`, `docs/FEED_MONITORS.md`, `docs/BUILD_STUDIO.md`).

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [daily-index.html](./daily-index.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

End-to-end processing of the EDGAR daily master filing index (`daily-index/YYYY/QTR#/master.YYYYMMDD.idx`). One HTTP fetch enumerates every US SEC filing accepted that day without touching EFTS full-text search (preserving recall-sacred discovery, invariant #9). Three consumers read `fetch_daily_index`: the SPAC Radar (`radar/spac.py`), the Fund Launch Radar (`radar/funds.py`), and the Business-Description Corpus daily delta (`pipeline/business_corpus.py --daily`). The two radars run on every live nightly pass; the corpus delta runs only when the operator runs its CLI, and nothing schedules it (not `daily_cron.sh`, not the nightly pass, no route). Every output is display or discovery only and structurally isolated from the call path (invariants #3, #4, #10).

- SPAC Radar: `fact_spac_event` (`DATA_TENANT_ID`, `no_update`), `fact_spac_match` (per-card `WORKSPACE`, `no_update`), and announced-only per-workspace Slack pushes.
- Fund Launch Radar: `fact_fund_filing`, `fact_fund_series`, and `fact_fund_symbol` (`DATA_TENANT_ID`, `no_update`); stages and card matches derived purely on read.
- Business Corpus (hand-run `--daily`, unscheduled): `security_business_profile` and `security_business_chunk` (`DATA_TENANT_ID`) feeding Build Studio Discovery and the New IPOs radar tab.
- Index Source & Key: `{sec_daily_index_base}/{YYYY}/QTR{1..4}/master.{YYYYMMDD}.idx` · Cache: `daily-index/master.{YYYYMMDD}.idx`
- Finished-Day Cache Rule: Immutable forever once `day < market_today()` (ET, never UTC) AND file `mtime >= 06:00 ET` next day
- Three Index Consumers: SPAC Radar (`WATCH_FORMS`) · Fund Launch Radar (`FUND_FORMS` + ETP `S-1/F-1`) · Corpus (`CORPUS_FORMS`, operator CLI only, unscheduled)
- Call-Path Isolation: 0 imports of `calls/`, `signals/`, or `llm/`: the radar modules are subprocess-guarded, the shell sweep AST-guarded, the corpus leg unguarded; `Kind.ETF_LAUNCH` reserved & unused
- Invariants: #1 No lookahead, #3 Deterministic triggers, #4 Opinionated on timing, #6 Explainability, #7 Inverse loudness, #9 Recall is sacred, #10 Person decides, #11 Exact membership, #12 Two tenant scopes, WB#1 Reversibility

## Path

- **1. Triggers & Index Fetch** (daily.py passengers · CLIs · shell_sweep · EdgarClient (_DATED_INDEX) · dailyindex.py)
  - `T1` Triggers & Schedule: Two of the three index readers (the SPAC and fund radars) run automatically as fail-open passenger legs inside the live nightly pass (`pipeline/daily.py`); every reader also runs by hand through an operator CLI.
  - `D_CACHE` Dated-Index Cache Fresh?: `EdgarClient._is_stale` classifies `daily-index/master.{YYYYMMDD}.idx` by key class rather than a per-call flag: finished days freeze forever only after EDGAR reopens at 06:00 ET the next morning.
  - `FETCH` Live EDGAR Index Fetch: Fetches `{sec_daily_index_base}/{YYYY}/QTR{q}/master.{YYYYMMDD}.idx` through `EdgarClient.get_text` behind the per-client limiter, the Postgres-wide SEC budget, and the 2xx error-body guard.
  - `SWEEP` SPAC Shell Sweep (Pre-Leg): Runs immediately before `run_spac_radar` on nightly so newly listed SPACs with `NULL` sector get enriched to `Blank Checks` (SIC 6770) before the radar reads `known_shell_ciks`.
  - `PARSE` Stateless Pipe Parser: Parses raw `master.YYYYMMDD.idx` lines without header-line state tracking, normalizing each valid row into an immutable `IndexFiling` and fanning out to the calling consumer.
  - `SKIP_DAY` No-Index Skip / Error: Handles dates without an EDGAR daily index quietly while surfacing real fetch errors loudly per day so other days in the window still scan.
- **2. Form Filters & Enrichment** (radar/spac.py · radar/funds.py · radar/fund_header.py · corpus/extract_sections.py)
  - `SPAC_FILT` SPAC Watch Forms & Shell Set: Filters daily-index rows to `WATCH_FORMS`, loading `known_shell_ciks` (`sector = 'Blank Checks'`) unioned with `tracked_event_ciks` (prior `fact_spac_event` CIKs) at pass start.
  - `FUND_FILT` Fund Forms & ETP Name Filter: Selects 1940 Act fund registrations and 1933 Act ETP/grantor-trust filings via `keep_filing`, deduplicating co-registrant rows by accession.
  - `CORP_FILT` Corpus Forms & Master Allowlist: In `--daily` mode, `_collect_daily_ciks` collects every zero-padded CIK filing a `CORPUS_FORMS` report and binds strictly against `security_master`.
  - `SPAC_ACC` Lazy Shell Accretion & 8-K Items: Resolves unknown merger-form filers via cached `submissions/CIK<10>.json`, durably enriches confirmed shells in `security_master`, and resolves 8-K item codes.
  - `FUND_HDR` Fetch & Parse SGML Header: Fetches each kept filing's immutable `<accession>.hdr.sgml` into `forms/{accession}/hdr.sgml`, parses filers and series line-by-line, and derives its honest public date.
  - `CORP_EXT` Extract Business Profile: Deterministically extracts business overview and segment footnote text from the primary filing document (zero LLM) before the unchanged-profile diff check and optional embedding step.
- **3. Fact Storage (DATA Scope)** (fact_spac_event · fact_fund_* · security_business_profile/chunk · DATA_TENANT_ID)
  - `DB_SPAC_EV` Append fact_spac_event (DATA): Appends observed shell transition filings under `DATA_TENANT_ID` (`no_update` trigger) only when `(form, items, filed, security_id)` changed versus the latest version of that accession.
  - `DB_FUND_FIL` Append fact_fund_filing & series: Appends filing envelope rows (`fact_fund_filing`) and per-series rows (`fact_fund_series`) under `DATA_TENANT_ID` (`no_update` triggers), committing after each scanned date.
  - `D_CORP_WR` Changed -> Embed & --apply?: Compares `(filing_accession, extract_status)` against existing `security_business_profile` first (skipping `no_filing` and unchanged rows before any embedding call), embeds changed chunks, and persists only with `--apply`.
  - `D_SPAC_DA` DA-Class Event & Match On?: Routes deal-announcement filings (`DA_MATCH_FORMS` or `8-K`/`8-K/A` containing item `1.01`) to full-text term-set matching when `match=True`, while non-DA events stop at the tape.
  - `FUND_SYM` Symbol Legs -> fact_fund_symbol: Tracks ONLY `kind='new'` series with a `series_id` across two external symbol directories, appending first-seen `(series_id, class_id, symbol, source)` rows dated `night`.
  - `DB_CORP` Upsert Corpus Tables: Upserts `security_business_profile` (`ON CONFLICT (tenant_id, security_id, filing_accession)`) and replaces `security_business_chunk` rows under `DATA_TENANT_ID`, committing per CIK.
  - `SKIP_CORP` Dry-Run / Same: Leaves Postgres untouched when `--apply` is omitted (default dry-run), when the issuer has `no_filing`, when its documents are not cached on a `--no-live` run, or when `(filing_accession, extract_status)` is unchanged.
- **4. Match, Derive & Notify** (fact_spac_match (WORKSPACE) · announced push · fund_stage/match · ipos.py · FTS/vec)
  - `SPAC_MATCH` DA Match -> fact_spac_match: Fetches each DA-class filing's full submission into immutable `forms/{accession}/full.txt`, matches every live thesis's tiered term set deterministically, and appends hits into each card's own workspace.
  - `NOTIFY_SPAC` Announced-Only Workspace Push: After commits finish (nightly only), emits ONE Slack page per `(CIK, workspace)` ONLY when the shell transitioned INTO `announced` this run AND matched a live card in that workspace.
  - `FUND_STAGE` Read-Time Fund Launch Stages: Pure read-time state derivation (`radar/fund_stage.py`) over stored `fact_fund_*` rows — never stored, so stage rules can evolve with zero backfill and respect any historical `asof`.
  - `FUND_MATCH` Read-Time Theme & Name Match: Pure deterministic matching of each launch's fund name against a workspace's live cards (`fund_cards.py`) with two change-token in-process caches (`_FACTS`, `_TAPES`).
  - `CORP_IDX` Corpus FTS & Vector Index: Postgres generated `tsvector` GIN indexes and optional float16 chunk embeddings power zero-SEC-fetch thematic candidate retrieval inside Build Studio Discovery.
  - `IPO_READ` New IPOs Read-Time Filter: Pull-only, zero-SEC-fetch reader over the union of `S-1`/`F-1` rows in `security_business_profile` (the corpus this index feeds) and `fact_filing_index` (the per-company submissions ingest, not this index), newest per company, to surface genuine recent IPOs matched against the caller workspace's live cards.
- **5. UI Surfaces & Consumers** (/radar tabs · Cockpit line · reversible attach/inbox · Discovery Net 4 & Gardener)
  - `UI_RADAR` Radar Page & Cockpit Fund Line: Pull-only, workspace-scoped API routes (`require_user`, zero live SEC fetches, zero call inputs) serving the `/radar` tabs and the Cockpit's as-of Fund Launches line.
  - `UI_ACT` Reversible Attach & Inbox Actions: Explicit user clicks promote a matched radar item into a card's live basket or queue it into Build Studio Inbox, with exact reversible inverses and tenant/role boundaries.
  - `UI_STUDIO` Build Studio Discovery & Gardener: The daily-index, corpus, and radar legs of Build Studio Discovery and Thesis Gardener read persisted facts purely from Postgres (zero extra SEC fetches on these legs, fail-open; other Gardener/Discovery steps fetch EDGAR separately) to populate `thesis_candidate`.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Finished-day dated-index freeze | Key matches `_DATED_INDEX`, `day < market_today()` (ET), AND file `mtime >= 06:00 ET` on `day + 1` | Cache immutable forever; in-day copies stay mutable under `cache_ttl_s` (5 min recurring) | `D_CACHE` |
| No-index weekend / holiday | EDGAR answers HTTP 403 or 404 for `master.YYYYMMDD.idx` | Append to `dates_skipped` quietly (0 errors); other faults append to `errors` | `SKIP_DAY` |
| Weekly de-SPAC shell re-enrich | `is_first_session_of_week(asof)` is true on nightly pass (or `--reenrich` CLI) | Re-pull known `Blank Checks` shells LRU-first up to `cap` so de-SPAC SIC flips clear | `SWEEP` |
| SPAC lazy accretion vs known-only | Unknown CIK files `ACCRETE_FORMS` (425/S-4/F-4/DEFM14A/PREM14A) vs `KNOWN_ONLY_FORMS` (8-K/proxy/25) | Accrete forms fetch submissions (`Blank Checks` -> enrich; else `is_spac_name` tracks); unknown 8-Ks skipped | `SPAC_FILT` |
| Fund 1933 Act ETP screen | Form in `S1_FORMS` (`S-1`, `S-1/A`, `F-1`, `F-1/A`) | Keep only if `is_fund_or_etp_name` matches ETF/trust/fund and excludes REIT patterns | `FUND_FILT` |
| Corpus exact master allowlist | Daily-index CIK files `CORPUS_FORMS` (`10-K`, `20-F`, `40-F`, `S-1`, `F-1`) | Keep only CIKs resolving in `security_master` via `master.ids_for_ciks`; off-master dropped | `CORP_FILT` |
| Fund public date rule | `private_to_public` flag set vs normal `ACCEPTANCE-DATETIME` vs absent acceptance | Use header first-line `released_on` (raise if missing), else `edgar_night(accepted_at)`, else `filing_date` | `FUND_HDR` |
| Corpus diff, embed & --apply check | `no_filing`, identical `(filing_accession, extract_status)`, or `--apply` omitted | Skip unchanged/`no_filing` before embedding; embed changed chunks; skip DB write without `--apply` | `D_CORP_WR` |
| SPAC DA-class match & announced push | Form in `DA_MATCH_FORMS` or `8-K` item 1.01; `deal_state` transitions into `announced` AND matches live card | Fetch `full.txt`, write `fact_spac_match` (WORKSPACE), push 1 Slack alert per `(CIK, workspace)` | `D_SPAC_DA` |
| Fund private-to-public & arrival rule | `private_to_public=true` or symbol `night <= first_stored` (`first_stored`: the market date the series' `kind='new'` row was first stored) | Hold private filings out of matching unless `include_private=true`; symbol counts as activity only when `night > first_stored` | `FUND_STAGE` |
| Fund attach role boundary | Caller is plain user vs steward (`user.is_super_admin`) | Plain user: 404 unless already `instrument_kind='etf'` in `security_master`; steward: `_resolve_fund` may create master row | `UI_ACT` |

## Scenarios

1. Nightly SPAC DA Announcement & Push: `T1 [pre-SPAC leg] -> SWEEP [known shells] -> D_CACHE [miss / stale] -> FETCH [200 OK body] -> PARSE [SPAC forms] -> SPAC_FILT [shell / accrete] -> SPAC_ACC [events + master join] -> DB_SPAC_EV [committed] -> D_SPAC_DA [Yes (DA-class)] -> SPAC_MATCH [transition check] -> NOTIFY_SPAC -> UI_RADAR [attach / inbox] -> UI_ACT -> UI_STUDIO`
2. SPAC Non-DA Event (Termination / Close): `T1 [days window] -> D_CACHE [hit / final] -> PARSE [SPAC forms] -> SPAC_FILT [shell / accrete] -> SPAC_ACC [events + master join] -> DB_SPAC_EV [committed] -> D_SPAC_DA [non-DA tape] -> UI_RADAR`
3. Fund 485APOS -> Ticker -> Nasdaq Listed: `T1 [days window] -> D_CACHE [miss / stale] -> FETCH [200 OK body] -> PARSE [Fund forms] -> FUND_FILT [dedup by acc] -> FUND_HDR [filing + series rows] -> DB_FUND_FIL [kind='new' series] -> FUND_SYM [facts + symbols] -> FUND_STAGE [in-window launches] -> FUND_MATCH [fund tape / Cockpit] -> UI_RADAR [attach / inbox] -> UI_ACT -> UI_STUDIO`
4. 1933 Act ETP S-1 (Name-Only -> Inbox): `T1 [days window] -> D_CACHE [hit / final] -> PARSE [Fund forms] -> FUND_FILT [dedup by acc] -> FUND_HDR [filing + series rows] -> DB_FUND_FIL [kind='new' series] -> FUND_SYM [facts + symbols] -> FUND_STAGE [in-window launches] -> FUND_MATCH [fund tape / Cockpit] -> UI_RADAR [attach / inbox] -> UI_ACT [thesis_candidate] -> UI_STUDIO`
5. Business Corpus Daily Delta (--apply): `T1 [days window] -> D_CACHE [miss / stale] -> FETCH [200 OK body] -> PARSE [Corpus forms] -> CORP_FILT [matched CIKs] -> CORP_EXT [profile + chunks] -> D_CORP_WR [--apply] -> DB_CORP [profiles + chunks] -> CORP_IDX [FTS / semantic] -> IPO_READ [New IPOs tab] -> UI_RADAR -> UI_STUDIO`
6. Corpus Dry-Run or Unchanged Profile: `T1 [days window] -> D_CACHE [hit / final] -> PARSE [Corpus forms] -> CORP_FILT [matched CIKs] -> CORP_EXT [profile + chunks] -> D_CORP_WR [dry-run / same] -> SKIP_CORP`
7. Weekend / Holiday 403 No-Index Day: `T1 [days window] -> D_CACHE [miss / stale] -> FETCH [403/404 / err] -> SKIP_DAY`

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

## Who can do what

| Entry point, route, or CLI | Who | Enforced by |
|---|---|---|
| Nightly passenger legs (`shell_sweep`, `spac_radar`, `fund_radar`, followed by `audit_submissions`, `flag_inputs`, `platform_extraction`, `onboarding_retry`, and `vendor_share_evidence` in `pipeline/daily.py`) | Machine (cron sidecar), Steward (`POST /admin/run-daily`), or Operator (live `pipeline.daily`) | `backend/scripts/daily_cron.sh`, `require_super_admin`; fail-open on own connections while Lock ID 1 (`LOCK_ID_CALL_OF_RECORD`) is held; subprocess `sys.modules` guard in `tests/radar/test_fund_match.py::test_the_radar_never_imports_the_call_machinery` and AST guard in `tests/radar/test_shell_sweep.py::test_shell_sweep_cannot_touch_the_call_path_or_the_llm` |
| `GET /radar/spac`, `GET /radar/funds`, `GET /radar/ipos`, `GET /radar/lifecycle`, `GET /theses/{thesis_id}/fund-launches` | Anyone signed in (own workspace) | `require_user` (`app/main.py`), `get_workspace`, `get_thesis_or_404`; `tests/app/test_workspace_isolation.py` |
| `POST /radar/spac/attach`, `/detach`, `POST /radar/send-to-inbox`, `/remove-from-inbox` | Anyone signed in (own workspace) | `require_user`, `get_workspace` (`workspace_caps.check` on `POST /radar/spac/attach`); never mutates `security_master` |
| `POST /radar/funds/attach`, `/detach` | Anyone signed in (role-split on master write) | `require_user`, `silent_conflicts`, `fund_conflicts`, `workspace_caps.check`; plain user limited to existing `instrument_kind='etf'` master rows (404 otherwise), steward may `_resolve_fund` |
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
| `ALPHADECK_CRON_STATEMENT_TIMEOUT_S` | `backend/domain/settings.py` | Yes (API and cron) |
| `OPENAI_API_KEY`, `ALPHADECK_EMBEDDING_MODEL` | `backend/corpus/embedder.py` | No |
| `ALPHADECK_SEC_DAILY_INDEX_BASE`, `ALPHADECK_SEC_ARCHIVES_BASE`, `ALPHADECK_SEC_DATA_BASE`, `ALPHADECK_SEC_COMPANY_TICKERS_MF_URL` | `backend/domain/settings.py` | No |
| `ALPHADECK_EDGAR_RATE_PER_SEC`, `ALPHADECK_HTTP_TIMEOUT_S` | `backend/domain/settings.py` | No |

## Known limits

- An 8-K from a never-seen SPAC shell whose CIK is neither `Blank Checks` in `security_master` nor already in `fact_spac_event` is skipped (whole-market 8-K volume prevents per-8-K submissions lookups). The pre-radar shell sweep (only companies already in `security_master` with a units ticker or an acquisition-company name) and merger-specific `ACCRETE_FORMS` narrow this gap; they do not close it.
- An 8-K whose item codes were unknown when scanned (not yet listed in the filer's submissions, or the read failed, which Admin's Skipped filings card lists) keeps `items` NULL once it leaves the radar's window (the last three sessions), so a 1.01, 1.02 or 2.01 on it never moves `deal_state`.
- `fact_spac_match` captures matched terms at scan time (a later card term-set edit re-matches stored filings only when `pipeline.spac_radar` is re-run with a `--days` window that covers them).
- Neither `company_tickers_mf.json` nor the Nasdaq Trader symbol directories carry historical dates, so `fact_fund_symbol` dates each symbol to the night first observed and a `--since` backfill marks symbols once on the night it runs.
- Nasdaq listing sightings match only symbols already discovered via SEC's ticker file or a filing header, so an out-of-order backfill can date an older listing to the night its ticker first appeared.
- Name-only 1933 Act ETP rows (`S-1`/`F-1` without a `<SERIES>` block) carry `series_id=NULL`, so symbol legs cannot track them automatically to `ticker` or `listed` stages; they surface as `filed` and queue to Build Studio Inbox as `unresolved`.
- `pipeline.business_corpus --daily` is an operator CLI and does not run automatically inside `daily_cron.sh`; off-master CIKs in the daily index are left out by `--daily` (it prints how many) because `security_business_profile` requires a canonical `security_master` foreign key.
- A DA full-submission document exceeding `_MAX_RAW` or `_MAX_TEXT` is truncated before regex matching (marked `truncated=true` on `fact_spac_match` so the cap is visible).

## Acceptance questions

1. SEC posts a new daily index each business day. Which parts of Alpha Deck read it, and which of them run on their own each session night rather than only when someone runs a command?
2. On a session night, which days' index files do the SPAC and fund radars read, and what happens to a weekend or market-holiday date in that window?
3. A day's index was cached at 23:00 ET that same evening. Is that copy fetched again later, and from what moment is a cached day's index never fetched again?
4. A SPAC shell files an 8-K announcing a merger agreement (item 1.01). What does the radar store, in which tenant scope, and who gets a Slack message?
5. A company the platform has never seen as a SPAC shell files an 8-K. Does the SPAC radar pick it up, and what would make it pick that company up?
6. A new ETF series registers and, weeks later, shows up with a ticker in SEC's fund ticker file. What date does the fund radar give that ticker, and why that date?

## Related

- Interactive flowchart: [daily-index.html](./daily-index.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Downstream charts: [submissions-json.md](./submissions-json.md) (the submissions reads behind shell accretion, 8-K item codes and identity enrichment), [form-8k.md](./form-8k.md) (the 8-K item codes the SPAC deal state reads), [sec-ticker-files.md](./sec-ticker-files.md) (`company_tickers_mf.json`, the fund symbol leg), [periodic-filings.md](./periodic-filings.md) (the business corpus extractor), [sec-efts.md](./sec-efts.md) (Discovery Net 1, the full-text path this index stays out of)
- Owning repo docs: `docs/FUND_RADAR.md`, `docs/DATA_SOURCES.md` ("Cache freshness"), `docs/FEED_LOOP.md`, `docs/FEED_MONITORS.md`, `docs/BUILD_STUDIO.md`, `docs/CLI.md`, `docs/INVARIANTS.md`
