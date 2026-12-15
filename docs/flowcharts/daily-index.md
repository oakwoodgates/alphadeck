# SEC daily index processing flowchart

End-to-end processing of the EDGAR daily master filing index (`daily-index/YYYY/QTR#/master.YYYYMMDD.idx`) from scheduled and CLI triggers through finished-day cache freshness rules, stateless pipe parsing, and fan-out across all three codebase consumers: the SPAC Radar (`radar/spac.py`), the Fund Launch Radar (`radar/funds.py`), and the Business-Description Corpus daily delta (`pipeline/business_corpus.py --daily`). One HTTP fetch enumerates every filing accepted across the market on a posted day without touching EFTS full-text search, keeping whole-market radar scans decoupled from recall-sacred discovery (invariant #9). The machine runs the SPAC shell sweep, SPAC Radar, and Fund Launch Radar as fail-open passenger legs at the end of each live nightly pass (also triggered by steward "Run daily now" or manual live `pipeline.daily`); the operator runs backfill and corpus CLIs; signed-in users read `/radar` and the Cockpit line and trigger reversible attach or Build Studio inbox actions. Every output here is display or discovery only and never feeds a call detector or LLM decision (invariants #3, #4, #10). Read this companion alongside [daily-index.html](./daily-index.html) and the owning docs (`docs/FUND_RADAR.md`, `docs/DATA_SOURCES.md`, `docs/FEED_LOOP.md`, `docs/CRON_SIDECAR.md`, `docs/FILINGS.md`).

## Code

| Piece | Module and symbols |
|---|---|
| Daily-index URL, fetch, and stateless pipe parser | `backend/ingest/edgar/dailyindex.py` (`daily_index_url`, `parse_master_idx`, `fetch_daily_index`, `IndexFiling`) |
| Dated-index immutability, TTL, body guard, and SEC budget | `backend/ingest/edgar/client.py` (`_DATED_INDEX`, `_final_dated_index`, `_is_stale`, `RECURRING_CACHE_TTL_S`, `EdgarClient.get_text`), `backend/ingest/sec_budget.py` (`sec_budget`) |
| Nightly passenger leg orchestration | `backend/pipeline/daily.py` (`run_daily_pass`, `_WorkspaceNotifiers`, `_record_passengers`) |
| Pre-radar SPAC shell sweep and CLI | `backend/radar/shell_sweep.py` (`run_shell_sweep`, `select_unenriched_candidates`, `select_known_shells_lru`), `backend/pipeline/spac_sweep.py` |
| SPAC Radar watcher, state, matcher, repo, and CLI | `backend/radar/spac.py` (`run_spac_radar`, `ACCRETE_FORMS`, `KNOWN_ONLY_FORMS`, `DA_MATCH_FORMS`, `_resolve_shell`, `_items_for`, `_match_events`, `_notify_announced`, `announcements`), `backend/radar/state.py` (`deal_state`), `backend/radar/matcher.py` (`fetch_filing_text`, `match_term_set`), `backend/radar/repo.py`, `backend/pipeline/spac_radar.py` |
| Fund Launch Radar scan, header parser, repo, and CLI | `backend/radar/funds.py` (`run_fund_radar`, `FUND_FORMS`, `S1_FORMS`, `is_fund_or_etp_name`, `keep_filing`, `public_date_of`, `rows_from_header`, `run_symbol_legs`, `parse_sec_ticker_file`, `parse_nasdaq_etf_symbols`), `backend/radar/fund_header.py` (`parse_header`), `backend/radar/fund_repo.py`, `backend/pipeline/fund_radar.py` (`backfill`, `build_report`) |
| Fund read-time stages, matching, and card inputs | `backend/radar/fund_stage.py` (`visible_as_of`, `derive_launches`, `activity_dates`), `backend/radar/fund_match.py` (`match_launches`, `fund_wrapper_words.txt`, `fund_name_stopwords.txt`), `backend/radar/fund_cards.py` (`card_inputs`, `load_cards`) |
| Business-corpus daily delta CLI, section extractor, and hybrid search | `backend/pipeline/business_corpus.py` (`_collect_daily_ciks`, `run_corpus_ingest`, `_persist_profile_and_chunks`), `backend/corpus/extract_sections.py` (`CORPUS_FORMS`, `extract_profile_for_cik`), `backend/corpus/embedder.py` (`get_embedder`), `backend/corpus/search.py` (`hybrid_search`, `fuse_rrf`) |
| New IPOs read-time filter | `backend/radar/ipos.py` (`read_new_ipos`, `IPO_FORMS`, `PERIODIC_FORMS`) |
| Radar and Fund Launch HTTP routes | `backend/app/routers/radar.py` (`spac_tape`, `spac_attach`, `spac_detach`, `radar_send_to_inbox`, `radar_remove_from_inbox`, `ipo_tape`), `backend/app/routers/fund_radar.py` (`fund_tape`, `fund_launches`, `read_fund_launches`, `fund_attach`, `fund_detach`) |
| Build Studio Discovery and Thesis Gardener consumers | `backend/workbench/discovery_v2.py` (`_run_corpus_net`, `_run_radar_nets`, `run_multinet_discovery`), `backend/pipeline/gardener.py` (`run_gardener`) |
| Migrations | `backend/db/migrations/0030_spac_radar.sql`, `0074_fund_radar.sql`, `0220_build_studio.sql` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Triggers and Index Fetch"]
        T1(["Nightly passengers | Operator CLIs"])
        D_CACHE{"Dated-index cache fresh? (_DATED_INDEX: day < ET & mtime >= 06:00)"}
        FETCH[("Live EDGAR daily-index fetch (master.YYYYMMDD.idx, sec_request_budget)")]
        SWEEP["SPAC shell sweep pre-leg (shell_sweep.py, SIC 6770, weekly reenrich)"]
        PARSE["Stateless pipe parser (parse_master_idx -> IndexFiling)"]
        SKIP_DAY["No-index day skip / error (403/404 weekend skip | CacheMiss | errors)"]

        T1 -- "days window" --> D_CACHE
        T1 -- "pre-SPAC leg" --> SWEEP
        D_CACHE -- "hit / final" --> PARSE
        D_CACHE -- "miss / stale" --> FETCH
        D_CACHE -. "offline miss" .-> SKIP_DAY
        FETCH -- "200 OK body" --> PARSE
        FETCH -- "403/404 / err" --> SKIP_DAY
    end

    subgraph S2["2. Form Filters and Enrichment"]
        SPAC_FILT["SPAC watch forms and shell set (ACCRETE_FORMS | KNOWN_ONLY_FORMS)"]
        FUND_FILT["Fund forms and ETP name filter (FUND_FORMS | S-1/F-1 + is_fund_or_etp_name)"]
        CORP_FILT["Corpus forms and master allowlist (CORPUS_FORMS -> master.ids_for_ciks)"]
        SPAC_ACC[("Lazy shell accretion and 8-K items (_resolve_shell -> enrich_for_ciks | _items_for)")]
        FUND_HDR[("Fetch and parse SGML header (forms/acc/hdr.sgml, public_date_of)")]
        CORP_EXT[("Extract business profile (extract_profile_for_cik, zero LLM)")]

        SWEEP -. "known shells" .-> SPAC_FILT
        PARSE -- "SPAC forms" --> SPAC_FILT
        PARSE -- "Fund forms" --> FUND_FILT
        PARSE -- "Corpus forms" --> CORP_FILT
        SPAC_FILT -- "shell / accrete" --> SPAC_ACC
        FUND_FILT -- "dedup by acc" --> FUND_HDR
        CORP_FILT -- "matched CIKs" --> CORP_EXT
    end

    subgraph S3["3. Fact Storage (DATA Scope)"]
        DB_SPAC_EV[("Append fact_spac_event (DATA, record_event_if_changed, no_update)")]
        DB_FUND_FIL[("Append fact_fund_filing and fact_fund_series (DATA, no_update)")]
        D_CORP_WR{"Changed -> embed and --apply enabled? (diff accession+status)"}
        D_SPAC_DA{"DA-class event and match on? (425/S-4/F-4/DEFM14A/PREM14A or 8-K 1.01)"}
        FUND_SYM[("Symbol legs -> fact_fund_symbol (company_tickers_mf.json + Nasdaq Trader)")]
        DB_CORP[("Upsert security_business_profile and security_business_chunk (DATA)")]
        SKIP_CORP["Dry-run / unchanged skip (no DB write)"]

        SPAC_ACC -- "events + master join" --> DB_SPAC_EV
        FUND_HDR -- "filing + series rows" --> DB_FUND_FIL
        CORP_EXT -- "profile + chunks" --> D_CORP_WR
        DB_SPAC_EV -- "committed" --> D_SPAC_DA
        DB_FUND_FIL -- "kind='new' series" --> FUND_SYM
        D_CORP_WR -- "--apply" --> DB_CORP
        D_CORP_WR -- "dry-run / same" --> SKIP_CORP
    end

    subgraph S4["4. Match, Derive, and Notify"]
        SPAC_MATCH[("DA match -> fact_spac_match (full.txt 6MB cap, matcher.py, WORKSPACE)")]
        NOTIFY_SPAC["Announced-only workspace Slack push (deal_state -> announced + card match)"]
        FUND_STAGE["Read-time fund launch stages (visible_as_of: filed/effective/ticker/listed)"]
        FUND_MATCH["Read-time theme and name match (fund_match.py, wrapper/stoplists, cache)"]
        CORP_IDX["Corpus FTS and vector index (item1_tsv/chunk_tsv GIN + float16 vectors)"]
        IPO_READ["New IPOs read-time filter (radar/ipos.py: S-1/F-1, no prior periodic/SPAC/ETF)"]

        D_SPAC_DA -- "Yes (DA-class)" --> SPAC_MATCH
        FUND_SYM -- "facts + symbols" --> FUND_STAGE
        DB_CORP -- "profiles + chunks" --> CORP_IDX
        DB_CORP -. "S-1 / F-1 profiles" .-> IPO_READ
        SPAC_MATCH -- "transition check" --> NOTIFY_SPAC
        FUND_STAGE -- "in-window launches" --> FUND_MATCH
    end

    subgraph S5["5. UI Surfaces and Consumers"]
        UI_RADAR["Radar page and Cockpit fund line (/radar SPAC/Funds/IPOs, /fund-launches)"]
        UI_ACT["Reversible attach and inbox actions (/attach /detach, /send-to-inbox)"]
        UI_STUDIO["Build Studio Discovery and Thesis Gardener (Net 4 + FTS/vec, gardener.py)"]

        D_SPAC_DA -. "non-DA tape" .-> UI_RADAR
        SPAC_MATCH -- "SPAC matches" --> UI_RADAR
        SPAC_MATCH -.-> UI_STUDIO
        FUND_MATCH -- "fund tape / Cockpit" --> UI_RADAR
        FUND_MATCH -. "Net 4 / Gardener" .-> UI_STUDIO
        IPO_READ -- "New IPOs tab" --> UI_RADAR
        CORP_IDX -. "FTS / semantic" .-> UI_STUDIO
        UI_RADAR -- "attach / inbox" --> UI_ACT
        UI_ACT -. "thesis_candidate" .-> UI_STUDIO
    end
```

## Data extracted

| Source document | Raw field | Stored column or target | Rules and notes |
|---|---|---|---|
| `daily-index/YYYY/QTR#/master.YYYYMMDD.idx` | `CIK`, `Company Name`, `Form Type`, `Date Filed`, `Filename` | `IndexFiling(cik, company, form, filed, filename, accession)` | Stateless 5-field pipe parser (`parse_master_idx`); leading zeros stripped from `cik` and zero-padded to 10 digits by callers. |
| `submissions/CIK<10>.json` (SPAC sweep and accretion) | `sicDescription`, `name`, `filings.recent.items[]` | `security_master.sector`, `fact_spac_event.items` | Verbatim `Blank Checks` (SIC 6770) is the sole shell authority; `items` stays `NULL` until EDGAR classifies an 8-K, then re-versions on the next scan. |
| SPAC transition filing (daily index + submissions) | `cik`, `company_name`, `form`, `items`, `filed`, `accession` | `fact_spac_event` (`DATA_TENANT_ID`, `no_update`, `valid_from = filed`) | Stores facts only (`security_id` nullable for off-master shells, invariant #9); `deal_state` is derived on read (`radar/state.py`). |
| DA full submission (`forms/{accession}/full.txt`) | Cleaned submission and exhibit text (capped at `_MAX_RAW` / `_MAX_TEXT`) vs `thesis.term_set` | `fact_spac_match` (`WORKSPACE`, `no_update`, `matched_signal`, `matched_broad`, `truncated`) | Deterministic word-boundary regex (`radar/matcher.py`); `truncated=true` persisted whenever capped so no truncation reads as an empty match. |
| Fund SGML header (`forms/{accession}/hdr.sgml`) | `ACCESSION-NUMBER`, `TYPE`, `ACCEPTANCE-DATETIME`, `FILING-DATE`, `EFFECTIVENESS-DATE`, `PRIVATE-TO-PUBLIC`, first-line release date, `FILER` | `fact_fund_filing` (`DATA_TENANT_ID`, `no_update`, `valid_from = public_date`) | Private-to-public uses first-line release date; else `edgar_night(accepted_at)`; else `filing_date` (invariant #1). |
| Fund SGML series blocks (or S-1/F-1 filer) | `NEW-SERIES`, `NEW-CLASSES-CONTRACTS`, `EXISTING-SERIES`, `CLASS-CONTRACT-*` | `fact_fund_series` (`DATA_TENANT_ID`, `no_update`, `series_key`, `series_id`, `kind`, `classes`) | Duplicate series within one header merge strongest kind (`new > new_classes > existing`); S-1/F-1 with no series block stores `series_key='cik:<cik>'` (`series_id=NULL`). |
| SEC `company_tickers_mf.json` and Nasdaq Trader (`nasdaqtraded.txt`, `otherlisted.txt`) | `seriesId`, `classId`, `symbol`; `ETF=Y`, `Test Issue=N` across all four symbol columns | `fact_fund_symbol` (`DATA_TENANT_ID`, `no_update`, `source`, `valid_from = night`) | Tracks only `kind='new'` series with a `series_id`; first sighting only, dated by the night observed because neither file carries historical dates. |
| `10-K`, `20-F`, `40-F`, `S-1`, `F-1` primary doc | Item 1 (`10-K`), Item 4 (`20-F`), Business Overview (`40-F`), S-1/F-1 Business, segment footnote | `security_business_profile`, `security_business_chunk` (`DATA_TENANT_ID`) | Deterministic regex extraction skipping TOC and cross-references (`corpus/extract_sections.py`), GIN `tsvector`, and optional float16 embeddings. |
| Deliberately excluded | EFTS search index, LLM readings, REIT S-1/F-1 filings, unknown-filer 8-Ks | *(never read or written)* | Zero `calls/`, `signals/`, or `llm/` imports (subprocess `sys.modules` + AST guards); EFTS untouched so discovery universe cannot drift (invariants #3, #4, #9). |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob |
|---|---|---|---|---|
| Fetch | Finished-day dated-index freeze | Key matches `_DATED_INDEX`, `day < market_today()` in ET, and cached file `mtime >= 06:00 ET` on `day + 1` | Serve immutable from disk forever; in-day copies stay mutable under `cache_ttl_s` (5 min recurring) | `Settings.market_tz`; fixed (`_INDEX_FINAL_HOUR`) |
| Fetch | Weekend / holiday no-index day | EDGAR answers HTTP 403 or 404 for `master.YYYYMMDD.idx` | Quiet `dates_skipped` entry (0 errors); any other fault appends to `errors` | Fixed (invariants #7, #9) |
| Fetch | Weekly de-SPAC shell re-enrich | `is_first_session_of_week(asof)` on nightly pass (or `--reenrich` CLI) | Append known `Blank Checks` shells LRU-first up to `cap` so completed mergers flip off `Blank Checks` | CLI `--cap` (`pipeline/spac_sweep.py`) |
| Filter | SPAC lazy accretion vs known-only | Unknown CIK files `ACCRETE_FORMS` vs `KNOWN_ONLY_FORMS` | Accrete forms fetch submissions (`Blank Checks` -> enrich; else `is_spac_name` tracks); unknown 8-Ks skipped | Fixed (`radar/spac.py`) |
| Filter | Fund 1933 Act ETP screen | Form in `S1_FORMS` (`S-1`, `S-1/A`, `F-1`, `F-1/A`) | Keep only when `is_fund_or_etp_name` matches ETF/trust/fund and excludes REIT terms | Fixed (`radar/funds.py`) |
| Filter | Corpus exact master allowlist | Daily-index CIK files `CORPUS_FORMS` (`10-K`, `20-F`, `40-F`, `S-1`, `F-1`) | Keep only CIKs resolving in `security_master` via `master.ids_for_ciks`; off-master CIKs dropped | Fixed (invariant #11) |
| Store | Fund public date rule | `private_to_public` flag set vs `ACCEPTANCE-DATETIME` vs absent acceptance | Use header first-line `released_on` (raise if missing), else `edgar_night(accepted_at)`, else `filing_date` | Fixed (invariant #1) |
| Store | Corpus diff, embed, and `--apply` check | `no_filing`, identical `(filing_accession, extract_status)`, or `--apply` omitted | Skip unchanged/`no_filing` before embedding; embed changed chunks; skip DB write without `--apply` (`SKIP_CORP`) | CLI `--apply` (`pipeline/business_corpus.py`) |
| Derive | SPAC DA match and announced push | Form in `DA_MATCH_FORMS` or `8-K` item 1.01; `deal_state` transitions into `announced` and matches a live card | Fetch `full.txt`, append `fact_spac_match` (WORKSPACE), push one Slack alert per `(CIK, workspace)` | Fixed (invariants #7, #12) |
| Derive | Fund private-to-public and arrival rule | `private_to_public=true` or symbol `night <= first_stored` | Hold private filings out of matching unless `include_private=true` (also skipped by Build Studio Net 4 `_run_radar_nets`); symbol counts as activity only when `night > first_stored` | Query `include_private` |
| Surfaces | Fund attach role boundary | Caller is plain user vs steward (`user.is_super_admin`) | Plain user gets 404 unless symbol is already `instrument_kind='etf'` in `security_master`; steward runs `resolve_etf` | Fixed (`app/routers/fund_radar.py`, invariant #12) |

## Trace scenarios

1. **Nightly SPAC DA announcement and push:** `T1 -> SWEEP -> SPAC_FILT` and `T1 -> D_CACHE (miss) -> FETCH -> PARSE -> SPAC_FILT -> SPAC_ACC -> DB_SPAC_EV -> D_SPAC_DA (Yes) -> SPAC_MATCH -> NOTIFY_SPAC` (one Slack push per matched workspace), plus `SPAC_MATCH -> UI_RADAR -> UI_ACT` and `SPAC_MATCH -> UI_STUDIO`.
2. **SPAC non-DA event (termination or completion):** `T1 -> D_CACHE (hit) -> PARSE -> SPAC_FILT -> SPAC_ACC (_items_for) -> DB_SPAC_EV -> D_SPAC_DA (non-DA) -> UI_RADAR` (updates read-time `deal_state` to `terminated` or `completed`; zero `full.txt` fetch and zero Slack push).
3. **Fund launch 485APOS through Nasdaq listing:** `T1 -> D_CACHE -> FETCH -> PARSE -> FUND_FILT -> FUND_HDR -> DB_FUND_FIL -> FUND_SYM -> FUND_STAGE -> FUND_MATCH -> UI_RADAR -> UI_ACT` and `FUND_MATCH -> UI_STUDIO`.
4. **1933 Act ETP S-1 name-only filing to Build Studio Inbox:** `T1 -> D_CACHE -> PARSE -> FUND_FILT (is_fund_or_etp_name) -> FUND_HDR (cik:<cik>, series_id=None) -> DB_FUND_FIL -> FUND_SYM (skips name-only) -> FUND_STAGE -> FUND_MATCH -> UI_RADAR -> UI_ACT (send-to-inbox Tier 3A unresolved) -> UI_STUDIO`.
5. **Business-corpus daily delta (`--daily --apply`):** `T1 -> D_CACHE -> FETCH -> PARSE -> CORP_FILT -> CORP_EXT -> D_CORP_WR (--apply) -> DB_CORP -> CORP_IDX -> UI_STUDIO` and `DB_CORP -> IPO_READ -> UI_RADAR`.
6. **Corpus dry-run or unchanged profile skip:** `T1 -> D_CACHE -> PARSE -> CORP_FILT -> CORP_EXT -> D_CORP_WR (dry-run / same) -> SKIP_CORP` with zero Postgres writes.
7. **Weekend or holiday 403 no-index day:** `T1 -> D_CACHE (miss) -> FETCH (HTTP 403) -> SKIP_DAY` recorded quietly in `dates_skipped` with zero errors.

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

- An 8-K from a never-seen SPAC shell whose CIK is neither `Blank Checks` in `security_master` nor already in `fact_spac_event` is skipped on demand (whole-market 8-K volume prevents per-8-K submissions lookups); the pre-radar shell sweep and merger-specific `ACCRETE_FORMS` close this gap.
- `fact_spac_match` captures matched terms at scan time (a later card term-set edit does not retroactively re-match stored filings without re-running `pipeline.spac_radar`).
- Neither `company_tickers_mf.json` nor the Nasdaq Trader symbol directories carry historical dates, so `fact_fund_symbol` dates each symbol to the night first observed and a `--since` backfill marks symbols once on the night it runs.
- Nasdaq listing sightings match only symbols already discovered via SEC's ticker file or a filing header, so an out-of-order backfill can date an older listing to the night its ticker first appeared.
- Name-only 1933 Act ETP rows (`S-1`/`F-1` without a `<SERIES>` block) carry `series_id=NULL`, so symbol legs cannot track them automatically to `ticker` or `listed` stages; they surface as `filed` and queue to Build Studio Inbox as `unresolved`.
- `pipeline.business_corpus --daily` is an operator CLI and does not run automatically inside `daily_cron.sh`; off-master CIKs in the daily index are ignored by `--daily` because `security_business_profile` requires a canonical `security_master` foreign key.
- A DA full-submission document exceeding `_MAX_RAW` or `_MAX_TEXT` is truncated before regex matching (marked `truncated=true` on `fact_spac_match` so the cap is visible).

## Related

- Interactive flowchart: [daily-index.html](./daily-index.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/FUND_RADAR.md`, `docs/DATA_SOURCES.md`, `docs/FEED_LOOP.md`, `docs/CRON_SIDECAR.md`, `docs/FILINGS.md`, `docs/INVARIANTS.md`
