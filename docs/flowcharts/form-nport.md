# Form N-PORT (ETF holdings) processing flowchart

End-to-end processing of SEC Form N-PORT filings (`NPORT-P` and `NPORT-P/A`) from on-the-fly fund series resolution (`company_tickers_mf.json`) through SEC `browse-edgar` series discovery, immutable `primary_doc.xml` parsing, OpenFIGI CUSIP-to-ticker crosswalk, exact `security_master` overlap partitioning, Workbench sleeve display, and Build Studio Discovery Net 3 staging. Plain users and stewards trigger interactive pulls on ETF sleeves (bounded for plain users by own-card ownership and daily allowances) or run multi-net discovery jobs; the cron sidecar refreshes the cached SEC fund roster weekly. Form N-PORT is strictly discovery and dossier context and never enters `calls/` or `signals/`. Read this companion alongside the interactive visual flowchart in [form-nport.html](./form-nport.html) and the owning docs (`docs/DATA_SOURCES.md`, `docs/BUILD_STUDIO.md`, `docs/AUTH.md`, `docs/FUND_RADAR.md`).

Generated from the data block of [form-nport.html](./form-nport.html) by `python scripts/flowcharts.py --write`: edit the data, never this file. CI runs `--check`.

## Overview

Quarterly portfolio holdings filed by registered investment companies per fund series (`NPORT-P` and `NPORT-P/A`, ~60 days lagged). Alpha Deck resolves an ETF ticker on the fly via `company_tickers_mf.json` (never writing the parent trust CIK into `security_master`), locates the series' latest filing via SEC `browse-edgar`, parses every holding and fund-level AUM figure from `primary_doc.xml`, and maps positions via exact identifiers (filing ticker or OpenFIGI CUSIP crosswalk) for Workbench sleeve overlap and Build Studio Discovery Net 3.

- Workbench Sleeve Rail (`GET /workbench/securities/{id}/etf-holdings`): response-only `EtfHoldingsOut` (0 DB writes) with `report_date`, `source_ref`, AUM (`net_assets`, `total_assets`, `total_liabs`), and weight-sorted `held` / `available` / `unresolved` buckets.
- Build Studio Discovery Net 3 (`POST /build/theses/{id}/discover`): merges `etf_holdings` + `etf_weights` into `thesis_candidate` (`stratify_tier` Tier 1 for enrichment/LLM grounding priority; persists `2a` Tier 2 when ETF-only or `1a`/`1b` Tier 1 when corroborated; `state='unresolved'`, Tier 2 for unmatched positions).
- Call-path isolation: N-PORT holdings and fund AUM never enter `calls/`, `signals/`, or `dashboards/etfs.py`.
- Forms Matched (Prefix): `NPORT-P` and `NPORT-P/A` via `browse-edgar` (`type=NPORT-P`, `count=40`)
- Storage Model: No `fact_*` table: Workbench is response-only; Discovery Net 3 stages into `thesis_candidate`
- Disk Cache Classes: `company_tickers_mf.json` (weekly atomic refresh) · `browse-nport/{seriesId}.atom` (mutable) · `forms/{acc}/primary_doc.xml` (immutable) · `cusip-{CUSIP}.json` (permanent)
- Public Clock: `filed <= asof` (filing knowability date); `repPdDate` shown as holdings vintage label
- Invariants: #1 No lookahead, #2 Attaches to a thesis, #3 Deterministic triggers, #4 Deferential on thesis, #6 Explainability, #9 Recall is sacred, #11 Exact membership, #12 DATA & WORKSPACE scopes, WB#1 Reversibility

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Fund ticker resolution & weekly atomic refresh | `backend/securities/fund_tickers.py` | `resolve, refresh, FundIdentity, _fetch_live` | `D_MF` |
| Weekly company-list CLI (refreshes MF table fail-open) | `backend/pipeline/populate_master.py` | `run, _refresh` | `T_REF` |
| browse-edgar Atom locator, immutable fetch, pure XML parser | `backend/ingest/edgar/nport.py` | `browse_nport_url, latest_nport_accession, nport_doc_url, fetch_nport, parse_nport_holdings, NportFilingRef, Holding, NportReport` | `P_XML` |
| Key-classed EDGAR disk cache & global Postgres SEC budget | `backend/ingest/edgar/client.py, ingest/sec_budget.py` | `EdgarClient, _IMMUTABLE_PREFIXES, sec_budget, LANE_INTERACTIVE` | `B_URL` |
| OpenFIGI CUSIP-to-US-ticker batch crosswalk & cache | `backend/securities/figi.py` | `map_cusip, _fetch_cusips_live, _CUSIP_RE` | `F_FIGI` |
| Exact ticker-to-security_id lookup & ETF kind marking | `backend/securities/master.py` | `ids_for_tickers, mark_instrument_kind, resolve` | `M_LOOKUP` |
| Pure three-way overlap partition | `backend/workbench/etf_overlap.py` | `classify, effective_ticker, OverlapResult` | `P_PART` |
| Workbench ETF holdings route, resolve-ETF, own-card & allowance checks | `backend/app/routers/workbench.py, app/allowance.py` | `etf_holdings, resolve_etf, require_own_security, _holding_out, charge` | `T_WB` |
| Build Studio Discovery Net 3, stratification & candidate staging | `backend/workbench/discovery_v2.py, app/routers/build_studio.py` | `_run_etf_net, stratify_tier, classify_inbox_sub_tier, start_discovery` | `OUT_BS` |
| UI sleeve rail, Build Studio Inspector & MCP research view | `frontend/src/workbench/SleeveRail.tsx, frontend/src/build/, backend/agent_tools/views/research/build_studio.py` | `SleeveRail, useEtfHoldings, ETF_WEIGHT_KEYS` | `OUT_MCP` |
| Isolated non-consumers (ETFs dashboard & Fund Launch Radar) | `backend/dashboards/etfs.py, backend/radar/funds.py` | `etf_inputs, etfs, run_symbol_legs, SEC_TICKER_CACHE_KEY` | `NO_CALL` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Triggers & Fund Series Resolution"]
        T_WB(["Workbench Sleeve Pull: GET /workbench/securities/{id}/etf-holdings"])
        T_BS(["Build Studio Discovery Net 3: POST /build/theses/{id}/discover -#gt; _run_etf_net"])
        T_REF(["Weekly Fund-File Refresh: pipeline.populate_master --live --apply"])
        G_REQ{"Card, Ticker & Allowance OK?: require_own_security · holdings allowance · rollback"}
        ERR_REQ("Reject (404 / 422 / 429): 0 SEC or OpenFIGI requests")
        MF_CACHE[["SEC company_tickers_mf.json: data/sec_cache/company_tickers_mf.json"]]
        D_MF{"Exact Symbol in MF Table?: symbol.upper() == ticker -#gt; FundIdentity"}
        SKIP_MF("Unresolved Fund (404 / Skip): Not in MF table (or 502 on fetch fault)")
    end
    subgraph S2["2. Series Feed & Filing Discovery"]
        B_URL[["Fetch Series Atom Feed: browse-nport/{seriesId}.atom · count=40 · 12h TTL"]]
        B_PARSE["Parse Entries & Extract Trust CIK: NPORT-P* prefix · _HREF_CIK from filing-href"]
        B_ASOF["Filter filed #lt;= asof & Pick Latest: Sort (filed, is_amendment, accession) DESC"]
        D_REF{"Knowable N-PORT Found?: ref is not None & Atom fetch succeeded"}
        SKIP_REF("No Filing / Feed Fault: Workbench 404/502 · Net 3 fail-open skip")
    end
    subgraph S3["3. N-PORT XML Fetch & Parsing"]
        F_XML[["Fetch primary_doc.xml: forms/{accession}/primary_doc.xml (cached forever)"]]
        P_XML["Parse Header, Financials & Holdings: genInfo · fundInfo (AUM) · ALL invstOrSec rows"]
        D_SER{"Series ID Matches Request?: report.series_id == ident.series_id"}
        ERR_SER("Reject Mismatch / Parse Fault: Workbench 502 · Net 3 fail-open skip")
    end
    subgraph S4["4. Security Resolution & Overlap"]
        D_TK{"Ticker-Less Holdings w/ CUSIP?: [h.cusip for h in holdings if not h.ticker and h.cusip]"}
        F_FIGI[["Batch OpenFIGI CUSIP Crosswalk: figi.map_cusip() · cusip-{CUSIP}.json (incl. null)"]]
        D_FIGI{"OpenFIGI Request Failed?: Workbench fails loud · Net 3 degrades"}
        ERR_FIGI("WB 502 / Net 3 Degrade: WB: CUSIP_UNRESOLVED · Net 3: ticker-only")
        M_LOOKUP[("Exact security_master Lookup: master.ids_for_tickers(DATA_TENANT_ID)")]
        BASKET_IN[("Thesis Basket IDs: basket_member (optional)")]
        P_PART["Three-Way Overlap Partition: etf_overlap.classify(): held · available · unresolved"]
    end
    subgraph S5["5. Output, Staging & Consumers"]
        OUT_WB[/"Workbench Sleeve Rail (EtfHoldingsOut): AUM vitals · overlap buckets · reversible + include"/]
        OUT_BS[("Build Studio Inbox (thesis_candidate): etf_holdings · etf_weights[:5] · 2a ETF-only / 1a-1b corroborated")]
        OUT_MCP[/"Build Studio UI & MCP Research: BuildStudio · CandidateInspectorRail · agent_tools"/]
        NO_CALL("Non-Consumers of Form N-PORT: calls/ & signals/ (never a signal) · dashboards/etfs.py (pure DB/PIT: pit.fund_shares * close) · radar/funds.py (MF table only)")
    end

    T_WB --> G_REQ
    G_REQ -->|"Blocked"| ERR_REQ
    G_REQ -->|"Pass + rollback()"| D_MF
    T_BS --> D_MF
    T_REF -.->|"atomic refresh"| MF_CACHE
    MF_CACHE -.->|"cache-first lookup"| D_MF
    D_MF -->|"No / fault"| SKIP_MF
    D_MF -->|"Found (trust_cik, series_id)"| B_URL
    B_URL --> B_PARSE
    B_PARSE --> B_ASOF
    B_ASOF --> D_REF
    D_REF -->|"None / error"| SKIP_REF
    D_REF -->|"Yes (NportFilingRef)"| F_XML
    F_XML --> P_XML
    P_XML --> D_SER
    D_SER -->|"No / fault"| ERR_SER
    D_SER -->|"Verified (seriesId)"| D_TK
    D_TK -->|"Yes (CUSIPs)"| F_FIGI
    D_TK -->|"No (0 FIGI)"| M_LOOKUP
    F_FIGI --> D_FIGI
    D_FIGI -->|"No (mapped)"| M_LOOKUP
    D_FIGI -->|"Yes (fault)"| ERR_FIGI
    ERR_FIGI -.->|"Net 3 fallback"| M_LOOKUP
    M_LOOKUP --> P_PART
    BASKET_IN -.->|"basket_sids"| P_PART
    P_PART -->|"Workbench click"| OUT_WB
    P_PART -->|"Discovery Net 3"| OUT_BS
    OUT_BS --> OUT_MCP
    OUT_WB -.->|"never enters calls/"| NO_CALL
    OUT_BS -.->|"discovery context only"| NO_CALL
```

## Steps

### 1. Triggers & Fund Series Resolution

Stage `S1`: routers/workbench.py · build_studio.py · securities/fund_tickers.py

- `T_WB` Workbench Sleeve Pull (GET /workbench/securities/{id}/etf-holdings), trigger.
  Explicit user click in `SleeveRail.tsx` (`useEtfHoldings` with `enabled: false`, `refetch()` on button click). Optional `thesis_id` overlaps against that basket; optional `asof` enforces no-lookahead.
  - ETFs enter `security_master` (`DATA_TENANT_ID`, `instrument_kind='etf'`) via steward-only `POST /workbench/securities/resolve-etf` (marks existing row in place, or creates with `cik=None` for fund-trust series absent from `company_tickers_exchange.json`) or via steward calls to `POST /radar/funds/attach` (plain users require an already-listed `instrument_kind='etf'` row; Add-a-name `GET /workbench/securities` is read-only).
  - When `thesis_id` is omitted, every matched holding lands in `available` (holdings-only mode).
  - Code: `backend/app/routers/workbench.py::etf_holdings`, `backend/app/routers/workbench.py::resolve_etf`, `frontend/src/workbench/SleeveRail.tsx`
  - Invariants: #1 No lookahead, #2 Attaches to a thesis, #12 DATA & WORKSPACE scopes
- `T_BS` Build Studio Discovery Net 3 (POST /build/theses/{id}/discover -> _run_etf_net), trigger.
  Durable Postgres-backed discovery job (`draft_job_repo`, 202) passes every resolved member in the thesis's `ETFs` segment (`ETFS_LABEL`) to `discovery_v2._run_etf_net`.
  - Gated by `get_thesis_or_404`, `_require_discovery_slot` (409 if thesis job active; 429 at `draft_jobs_max_running`), and `allowance.charge('chain_draft')` (steward exempt).
  - Runs fail-open per ETF with `asof=None` (latest N-PORT on file): fetch/parse exceptions log a warning and continue; missing MF identity, empty Atom ref, or series mismatch skips silently (`continue`).
  - Code: `backend/app/routers/build_studio.py::start_discovery`, `backend/workbench/discovery_v2.py::_run_etf_net`
  - Invariants: #2 Attaches to a thesis, #9 Recall is sacred
- `T_REF` Weekly Fund-File Refresh (pipeline.populate_master --live --apply), trigger.
  Saturday cron (`master_refresh_loop`, plus boot catch-up `--if-stale-days 7`) calls `fund_tickers.refresh()` fail-open after applying `company_tickers_exchange.json`.
  - Validates `{fields, data}` JSON shape and atomically swaps `company_tickers_mf.json.tmp` via `os.replace` so concurrent readers never see a half-written file (on fault, keeps the previous copy).
  - The `fund_tickers.refresh()` tail step writes nothing into `security_master` (operating companies enter via `company_tickers_exchange.json`, while ETFs enter via steward `resolve-etf` or steward `POST /radar/funds/attach`).
  - Code: `backend/pipeline/populate_master.py::_refresh`, `backend/securities/fund_tickers.py::refresh`
  - Invariants: #11 Exact membership
- `G_REQ` Card, Ticker & Allowance OK? (require_own_security · holdings allowance · rollback), decision.
  Enforces workspace card ownership, daily plain-user allowance, security/ticker presence, and optional thesis visibility BEFORE opening any external HTTP request.
  - 1. `require_own_security`: plain user must have `security_id` in `basket_member` on one of their own saved cards (else 404 `NOT_ON_YOUR_CARDS`, spending 0 allowance); steward exempt.
  - 2. `allowance.charge('holdings')`: atomic upsert on `user_action_count` against `Settings.allowance_holdings_per_day` (else 429 naming midnight `market_time.market_tz()` reset; steward exempt; spent on admission even if SEC or 422/404 thesis checks later reject).
  - 3. Checks `security_master` row exists (404), `sec.ticker` non-empty (422), and reads optional `thesis_id` basket (`basket_sids`, 404 if absent) upfront before calling `conn.rollback()` so no DB transaction idles across the network.
  - Code: `backend/app/routers/workbench.py::require_own_security`, `backend/app/allowance.py::charge`, `backend/app/routers/workbench.py::etf_holdings`
  - Invariants: #12 DATA & WORKSPACE scopes
- `ERR_REQ` Reject (404 / 422 / 429) (0 SEC or OpenFIGI requests), skip.
  Stops invalid, unauthorized, or over-allowance Workbench requests before touching SEC or OpenFIGI.
  - 404: security not on user's cards, unknown security, or unknown `thesis_id`.
  - 422: security has no ticker.
  - 429: plain user reached daily `holdings` allowance.
  - Code: `backend/app/routers/workbench.py::etf_holdings`, `backend/app/allowance.py::over_message`
- `MF_CACHE` SEC company_tickers_mf.json (data/sec_cache/company_tickers_mf.json), external.
  Raw SEC mutual-fund and ETF roster (`{cik, seriesId, classId, symbol}` rows). Cache-first on disk; fetched once via `sec_budget(LANE_INTERACTIVE)` if missing and `allow_live=True`.
  - Endpoint: `Settings.sec_company_tickers_mf_url` (`https://www.sec.gov/files/company_tickers_mf.json`), requiring `ALPHADECK_USER_AGENT`.
  - Raises `CacheMiss` when uncached with `allow_live=False` (tests never hit the network).
  - A newly launched fund resolves once the weekly refresh replaces this file (or after deleting the cached file).
  - Code: `backend/securities/fund_tickers.py::resolve`, `backend/securities/fund_tickers.py::_fetch_live`, `backend/ingest/sec_budget.py`
  - Invariants: #3 Deterministic triggers
- `D_MF` Exact Symbol in MF Table? (symbol.upper() == ticker -> FundIdentity), decision.
  Maps ticker to `FundIdentity(trust_cik, series_id, class_id)` on the fly by exact case-insensitive symbol match, skipping any row missing `cik`, `seriesId`, or `symbol`.
  - CRITICAL: `trust_cik` is NEVER written into `security_master.cik`. Operating-company extraction and `companyfacts` key on `cik`, and multiple ETFs share one parent trust CIK (e.g., LIT and URA share Global X Funds trust CIK `0001432353`); only `series_id` separates them.
  - Exact allowlist only (invariant #11): never guesses a fund identity from name similarity.
  - Code: `backend/securities/fund_tickers.py::resolve`, `backend/securities/fund_tickers.py::FundIdentity`
  - Invariants: #3 Deterministic triggers, #11 Exact membership
- `SKIP_MF` Unresolved Fund (404 / Skip) (Not in MF table (or 502 on fetch fault)), skip.
  Non-1940-Act vehicles (such as 1933 Act spot commodity/crypto grantor trusts) and brand-new unrefreshed funds have no row in `company_tickers_mf.json`.
  - Workbench: returns 404 (`<ticker> is not in the SEC fund file`) when absent, or 502 `FUND_FILE_UNREADABLE` on network/User-Agent failure.
  - Build Studio Net 3: skips this ETF fail-open and proceeds to remaining attached ETFs.
  - Code: `backend/app/routers/workbench.py::etf_holdings`, `backend/workbench/discovery_v2.py::_run_etf_net`
  - Invariants: #11 Exact membership

### 2. Series Feed & Filing Discovery

Stage `S2`: ingest/edgar/nport.py::browse_nport_url / latest_nport_accession

- `B_URL` Fetch Series Atom Feed (browse-nport/{seriesId}.atom · count=40 · 12h TTL), external.
  Calls `browse-edgar?action=getcompany&CIK={seriesId}&type=NPORT-P&dateb=&owner=include&count=40&output=atom` through `EdgarClient`.
  - Why `browse-edgar`: trust-level `submissions/CIK<10>.json` mixes all ~100/yr N-PORT filings across every series of a trust; `browse-edgar` is the only EDGAR surface that filters by `seriesId`.
  - `dateb` stays blank so one cached 40-entry window (~10 years) serves every `asof` via client-side filtering.
  - Mutable cache class (non-`forms/` prefix, interactive TTL), atomic disk write, per-client `RateLimiter` + shared Postgres `sec_budget(LANE_INTERACTIVE)`, and 2xx-error-reply guard.
  - Code: `backend/ingest/edgar/nport.py::browse_nport_url`, `backend/ingest/edgar/client.py::EdgarClient`, `backend/ingest/sec_budget.py`
  - Invariants: #1 No lookahead, #3 Deterministic triggers
- `B_PARSE` Parse Entries & Extract Trust CIK (NPORT-P* prefix · _HREF_CIK from filing-href), process.
  Walks `{*}entry/{*}content` defensively, keeping entries with `filing-type` starting with `NPORT-P` (matching both `NPORT-P` and `NPORT-P/A`) and valid ISO `filing-date`.
  - Extracts `trust_cik` (zero-padded 10 digits) from `filing-href` via `/Archives/edgar/data/(\d+)/` (`_HREF_CIK`).
  - NEVER uses the accession prefix as the Archives CIK: N-PORT accessions carry the filing agent's CIK, which 404s on EDGAR Archives.
  - Malformed entries or entries missing an Archives CIK in `filing-href` are skipped defensively rather than guessed.
  - Code: `backend/ingest/edgar/nport.py::latest_nport_accession`, `backend/ingest/edgar/nport.py::_HREF_CIK`
  - Invariants: #6 Explainability, #9 Recall is sacred
- `B_ASOF` Filter filed <= asof & Pick Latest (Sort (filed, is_amendment, accession) DESC), process.
  Applies point-in-time knowability (`filed <= asof`) and picks the winning filing deterministically so same-day amendments beat their originals.
  - No-lookahead (invariant #1): when `asof` is set, discards entries with `filed > asof`. Filtering on `filed` is stronger than report-period date (`repPdDate`) because a period ends ~60 days before filing.
  - Tie-breaking: newest `filed` first; on a same-day tie, `NPORT-P/A` (`is_amendment=True`) wins over `NPORT-P` (it amends the same period); `accession` breaks any remaining tie.
  - Returns `NportFilingRef(accession, filed, trust_cik, is_amendment, index_url)`.
  - Code: `backend/ingest/edgar/nport.py::latest_nport_accession`, `backend/ingest/edgar/nport.py::NportFilingRef`
  - Invariants: #1 No lookahead, #3 Deterministic triggers
- `D_REF` Knowable N-PORT Found? (ref is not None & Atom fetch succeeded), decision.
  Checks whether at least one valid, knowable `NPORT-P` or `NPORT-P/A` entry survived filtering within the 40-entry Atom window.
  - An `asof` predating the fund's first filing (or older than the 40-entry window) honestly yields `None`.
  - Code: `backend/ingest/edgar/nport.py::latest_nport_accession`
  - Invariants: #1 No lookahead
- `SKIP_REF` No Filing / Feed Fault (Workbench 404/502 · Net 3 fail-open skip), skip.
  Stops cleanly when no N-PORT is knowable at `asof` or when SEC `browse-edgar` returns an error.
  - Workbench: 404 (`no N-PORT on file for series <seriesId> [as of <asof>]`) on `None`; 502 `NPORT_UNREADABLE` on HTTP/XML exception.
  - Build Studio Net 3: logs warning (if exception) and skips this ETF fail-open.
  - Code: `backend/app/routers/workbench.py::etf_holdings`, `backend/workbench/discovery_v2.py::_run_etf_net`
  - Invariants: #6 Explainability

### 3. N-PORT XML Fetch & Parsing

Stage `S3`: ingest/edgar/nport.py::fetch_nport / parse_nport_holdings

- `F_XML` Fetch primary_doc.xml (forms/{accession}/primary_doc.xml (cached forever)), external.
  Builds `{sec_archives_base}/{int(trust_cik)}/{accession_no_dashes}/primary_doc.xml` and fetches through `EdgarClient` under the immutable `forms/` cache prefix.
  - Every electronic N-PORT names its primary XML document `primary_doc.xml`.
  - Under `_IMMUTABLE_PREFIXES = ('forms/',)`, once fetched and written atomically to disk, the file never expires and costs 0 repeat SEC requests.
  - Live miss draws from `EdgarClient`'s per-client `RateLimiter` and shared Postgres `sec_budget(LANE_INTERACTIVE)`.
  - Code: `backend/ingest/edgar/nport.py::nport_doc_url`, `backend/ingest/edgar/nport.py::fetch_nport`, `backend/ingest/edgar/client.py::_IMMUTABLE_PREFIXES`
  - Invariants: #6 Explainability
- `P_XML` Parse Header, Financials & Holdings (genInfo · fundInfo (AUM) · ALL invstOrSec rows), process.
  Pure function (`parse_nport_holdings`, no I/O) using `{*}` local-name matching over `http://www.sec.gov/edgar/nport`. Parses every `invstOrSec` position with zero asset-category, cash, derivative, or top-N filtering (invariant #9).
  - Header (`genInfo`): `seriesId` (fallback `seriesClassInfo/seriesId`), `seriesName`, `repPdDate` -> `report_date` (quarter-end vintage label).
  - Fund internals (`fundInfo`): `netAssets` (AUM), `totAssets`, `totLiabs` (coerced via `to_float`; missing/malformed -> `None`).
  - Each `invstOrSec`: `name`, `cusip`, `identifiers/isin/@value`, `identifiers/ticker/@value`, `valUSD`, `pctVal`. `_clean()` maps empty strings and `'N/A'` -> `None` so placeholder values never cross-join.
  - Not parsed: share `balance`, `lei`, `assetCat`, or derivative sub-blocks; non-equity/cash/foreign rows stay visible as `unresolved`.
  - Code: `backend/ingest/edgar/nport.py::parse_nport_holdings`, `backend/ingest/edgar/nport.py::_clean`, `backend/ingest/edgar/nport.py::NportReport`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #9 Recall is sacred
- `D_SER` Series ID Matches Request? (report.series_id == ident.series_id), decision.
  Verifies that the parsed XML's embedded `seriesId` matches the exact series requested from `company_tickers_mf.json` before surfacing any holdings.
  - Prevents a wrong-series or unverifiable document from ever rendering under a sleeve's ticker (invariant #6).
  - Enforced in both `workbench.py::etf_holdings` and `discovery_v2.py::_run_etf_net`.
  - Code: `backend/app/routers/workbench.py::etf_holdings`, `backend/workbench/discovery_v2.py::_run_etf_net`
  - Invariants: #6 Explainability, #11 Exact membership
- `ERR_SER` Reject Mismatch / Parse Fault (Workbench 502 · Net 3 fail-open skip), skip.
  Aborts processing of this filing if `primary_doc.xml` fails to fetch/parse or carries a mismatched or missing `seriesId`.
  - Workbench: raises HTTP 502 (`N-PORT series mismatch: wanted ..., document carries ...` or `NPORT_UNREADABLE`).
  - Build Studio Net 3: skips the ETF fail-open without tainting other discovery nets.
  - Code: `backend/app/routers/workbench.py::etf_holdings`, `backend/workbench/discovery_v2.py::_run_etf_net`
  - Invariants: #6 Explainability

### 4. Security Resolution & Overlap

Stage `S4`: securities/figi.py · master.py · workbench/etf_overlap.py

- `D_TK` Ticker-Less Holdings w/ CUSIP? ([h.cusip for h in holdings if not h.ticker and h.cusip]), decision.
  Checks whether any parsed position lacks a filing-stamped ticker but carries a CUSIP. The filer's own `h.ticker` always wins when present.
  - Real identifier coverage varies sharply by filing agent: some funds (e.g., ARK) stamp tickers on almost every equity line, while many others (e.g., Global X, VanEck) stamp zero tickers and rely on CUSIPs.
  - When empty, skips OpenFIGI completely (0 HTTP calls).
  - Code: `backend/app/routers/workbench.py::etf_holdings`, `backend/workbench/discovery_v2.py::_run_etf_net`
  - Invariants: #3 Deterministic triggers, #11 Exact membership
- `F_FIGI` Batch OpenFIGI CUSIP Crosswalk (figi.map_cusip() · cusip-{CUSIP}.json (incl. null)), external.
  Batch-maps ticker-less CUSIPs to US tickers (`idType: ID_CUSIP`, `exchCode: US`) via OpenFIGI `/v3/mapping`, cache-first per CUSIP.
  - Strict alphanumeric allowlist `_CUSIP_RE = ^[A-Z0-9]{1,20}$` rejects malformed/path-traversal inputs.
  - Caches BOTH positive matches AND negative no-match answers (`ticker: null`) in `data/figi_cache/cusip-{CUSIP}.json` so repeat clicks resolve offline.
  - Live misses batch-POST with adaptive rate/chunking: 100 jobs @ 4.0 req/s with `OPENFIGI_API_KEY`, or 10 jobs @ 0.4 req/s keyless.
  - Unmapped CUSIPs (foreign locals, cash/repo lines) are simply omitted -> land in `unresolved` (invariant #9).
  - Code: `backend/securities/figi.py::map_cusip`, `backend/securities/figi.py::_fetch_cusips_live`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred, #11 Exact membership
- `D_FIGI` OpenFIGI Request Failed? (Workbench fails loud · Net 3 degrades), decision.
  Applies caller-appropriate fault handling when OpenFIGI cannot be reached for uncached CUSIPs.
  - On success: passes `{cusip: ticker}` crosswalk to `master.ids_for_tickers` and `etf_overlap.classify`.
  - On exception: routes to `ERR_FIGI`.
  - Code: `backend/app/routers/workbench.py::etf_holdings`, `backend/workbench/discovery_v2.py::_run_etf_net`
  - Invariants: #6 Explainability
- `ERR_FIGI` WB 502 / Net 3 Degrade (WB: CUSIP_UNRESOLVED · Net 3: ticker-only), skip.
  Prevents a silently empty Workbench overlap while allowing multi-net discovery to preserve filing-stamped tickers.
  - Workbench: raises HTTP 502 `CUSIP_UNRESOLVED` so a ticker-less ETF never renders as 100% unresolved due to a transient OpenFIGI outage.
  - Build Studio Net 3: logs a warning and continues into `M_LOOKUP` with `cusip_tickers = {}` (keeping any holdings that carried `h.ticker`).
  - Code: `backend/app/routers/workbench.py::etf_holdings`, `backend/workbench/discovery_v2.py::_run_etf_net`
  - Invariants: #6 Explainability, #9 Recall is sacred
- `M_LOOKUP` Exact security_master Lookup (master.ids_for_tickers(DATA_TENANT_ID)), store.
  Resolves collected effective tickers (`h.ticker` + OpenFIGI-mapped tickers) against `security_master` under `DATA_TENANT_ID` using exact uppercase ticker equality.
  - Query: `SELECT DISTINCT ON (ticker) ticker, id FROM security_master WHERE tenant_id = DATA_TENANT_ID AND ticker = ANY(...) ORDER BY ticker, recorded_at DESC, id`.
  - NEVER joins `security_master.cusip` (effectively always NULL — would silently drop every match) and NEVER performs fuzzy name matching (invariant #11).
  - Discovery Net 3 wraps the query in a savepoint (`_savepoint(conn)`).
  - Code: `backend/securities/master.py::ids_for_tickers`
  - Invariants: #11 Exact membership, #12 DATA & WORKSPACE scopes
- `BASKET_IN` Thesis Basket IDs (basket_member (optional)), store.
  Supplies the thesis's bound `security_id` set (`basket_sids`) to split matched holdings into `held` vs. `available`.
  - Workbench with `thesis_id`: reads `thesis.basket` in caller's workspace upfront in Stage 1 (before `conn.rollback()` and external I/O).
  - Workbench without `thesis_id` OR Build Studio Net 3: passes empty `set()` so every master match lands in `available`.
  - Code: `backend/app/routers/workbench.py::etf_holdings`, `backend/workbench/discovery_v2.py::_run_etf_net`
  - Invariants: #12 DATA & WORKSPACE scopes
- `P_PART` Three-Way Overlap Partition (etf_overlap.classify(): held · available · unresolved), process.
  Pure function partitioning every holding into exactly one bucket using `effective_ticker(h, cusip_tickers)` and structurally asserting `len(held) + len(available) + len(unresolved) == len(holdings)` (invariant #9).
  - `held`: exact `security_id` match AND present in `basket_sids`.
  - `available`: exact `security_id` match NOT in `basket_sids` (missing discovery candidate).
  - `unresolved`: no effective ticker OR ticker absent from `security_master` (foreign locals, cash/repo, derivatives) — always kept visible, never dropped.
  - Each bucket sorted by `pct_val` descending (`None` weights sort last, never hidden).
  - Code: `backend/workbench/etf_overlap.py::classify`, `backend/workbench/etf_overlap.py::effective_ticker`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred, #11 Exact membership

### 5. Output, Staging & Consumers

Stage `S5`: SleeveRail · thesis_candidate · Build Studio & MCP · isolation boundaries

- `OUT_WB` Workbench Sleeve Rail (EtfHoldingsOut) (AUM vitals · overlap buckets · reversible + include), ui.
  Returns `EtfHoldingsOut` directly without persisting any fact or basket row. `SleeveRail.tsx` renders AUM/assets/liabilities, bucket counts, EDGAR provenance link, and one-click reversible `+ include` / `included` controls (WB#1).
  - Surfaces `h.ticker or resolved_ticker` on matched rows (with `cusip`/`isin` on the wire in `EtfHoldingOut`; `SleeveRail.tsx` renders `CUSIP`/`ISIN` provenance on unresolved rows where `!h.ticker`).
  - Clicking `+ include` adds the `available` security to the live thesis basket through the normal promote/member path without re-fetching N-PORT; clicking `included` removes it (WB#1).
  - Code: `backend/app/schemas_api.py::EtfHoldingsOut`, `backend/app/routers/workbench.py::_holding_out`, `frontend/src/workbench/SleeveRail.tsx`
  - Invariants: #6 Explainability, #9 Recall is sacred, WB#1 Reversibility
- `OUT_BS` Build Studio Inbox (thesis_candidate) (etf_holdings · etf_weights[:5] · 2a ETF-only / 1a-1b corroborated), store.
  Merges matched ETF holdings into discovery accumulators and stages unmatched positions as visible unresolved candidates, upserted into workspace-scoped `thesis_candidate`.
  - Matched (`held` + `available`): adds `'etf_holdings'` to `discovery_sources` and appends `{etf_ticker, pct_val, report_date, source_ref}` to `etf_weights` (up to 5 stored in `evidence_json`). `stratify_tier` puts non-ETF hits in pre-grounding Tier 1 for enrichment and bounded LLM grounding priority; `classify_inbox_sub_tier` persists ETF-only hits in `2a` (coarse Tier 2) and promotes them to `1a`/`1b` (Tier 1) when corroborated by a second independent net or corpus core / `>= 2` SIGNAL operating hits (`off_thesis=True` -> `2b`/`3c`; held ETFs/ETPs -> `3a`).
  - Unmatched (`unresolved`, skipping blank `name` and deduped case-insensitively by `name`): staged as `CandidatePayload(security_id=None, state='unresolved', triage_tier=2, discovery_sources=['etf_holdings'])` with `cusip`/`isin`/`source_ref` in `evidence_json['etf_weights'][0]` (#9, #11).
  - Human-decided states (`voting`, `silent`, `excluded`, `retired`) are never overwritten.
  - Code: `backend/workbench/discovery_v2.py::_run_etf_net`, `backend/workbench/discovery_v2.py::stratify_tier`, `backend/workbench/discovery_v2.py::classify_inbox_sub_tier`, `backend/app/routers/build_studio.py::start_discovery`
  - Invariants: #6 Explainability, #9 Recall is sacred, #11 Exact membership, #12 DATA & WORKSPACE scopes
- `OUT_MCP` Build Studio UI & MCP Research (BuildStudio · CandidateInspectorRail · agent_tools), ui.
  Surfaces ETF discovery provenance across Build Studio Inbox rows, the candidate inspector rail, and read-only MCP candidate research views.
  - `BuildStudio.tsx`: displays an `ETF-only` badge on Inbox rows whose sole discovery source is `etf_holdings`.
  - `CandidateInspectorRail.tsx`: renders `etf_weights` chips (`etf_ticker`, `pct_val`, `source_ref` link; `report_date` rides on `EtfWeightOut`) and comma-joined `discovery_sources`.
  - `agent_tools/views/research/build_studio.py`: projects full `etf_weights` (`ETF_WEIGHT_KEYS`, including `report_date`) on `section='candidate'` (`_candidate_full`).
  - Code: `frontend/src/build/BuildStudio.tsx`, `frontend/src/build/CandidateInspectorRail.tsx`, `backend/agent_tools/views/research/build_studio.py`
  - Invariants: #6 Explainability
- `NO_CALL` Non-Consumers of Form N-PORT (calls/ & signals/ (never a signal) · dashboards/etfs.py (pure DB/PIT: pit.fund_shares * close) · radar/funds.py (MF table only)), skip.
  Form N-PORT is strictly discovery and dossier context. Neither the call path, the ETFs cross-card dashboard, nor the Fund Launch Radar reads N-PORT XML filings.
  - Call path (`calls/`, `signals/`): N-PORT holdings and fund AUM never fire, warm, arm, grade, or veto any call (#4, #6); ETF sleeves sit in the silent `ETFs` link (`voting_thesis` excludes them).
  - ETFs Dashboard (`dashboards/etfs.py`): pure DB/PIT with zero EDGAR/OpenFIGI imports; computes approximate fund size from `pit.fund_shares * close` (not N-PORT `net_assets`) and flows from `etf_flow`.
  - Fund Launch Radar (`radar/funds.py`): scans daily index `485APOS`/`485BPOS`/`N-1A`/`S-1`/`F-1` headers and reads `company_tickers_mf.json` under its own recurring `EdgarClient` key (`fund-tickers/company_tickers_mf.json`), never N-PORT.
  - Code: `backend/dashboards/etfs.py`, `backend/radar/funds.py`, `backend/domain/thesis.py`
  - Invariants: #4 Deferential on thesis, #6 Explainability

## Data extracted

| Source | Raw field | Output or staging field | Rules and notes | Node |
|---|---|---|---|---|
| company_tickers_mf.json | cik, seriesId, classId, symbol | FundIdentity (in-memory only) | Exact uppercase symbol match; zero-padded 10-digit `trust_cik` is NEVER written to `security_master.cik`. | `D_MF` |
| browse-edgar Atom ({*}content) | accession-number, filing-date, filing-type | NportFilingRef (in-memory) | Prefix-matches `NPORT-P` and `NPORT-P/A`; `filed <= asof` enforces no-lookahead (invariant #1); same-day `/A` wins tie. | `B_ASOF` |
| browse-edgar Atom ({*}content) | filing-href | trust_cik, source_ref (index_url) | `_HREF_CIK` extracts parent trust CIK from `/Archives/edgar/data/<cik>/` (never uses filing-agent accession prefix). | `B_PARSE` |
| primary_doc.xml (genInfo) | seriesId (fallback: seriesClassInfo/seriesId) | NportReport.series_id | Verified equal to `ident.series_id` before any holdings are surfaced (else 502 / skip). | `D_SER` |
| primary_doc.xml (genInfo) | seriesName, repPdDate | series_name, report_date | `repPdDate` parsed as ISO date -> quarter-end vintage label (~60 days lagged). | `P_XML` |
| primary_doc.xml (fundInfo) | netAssets, totAssets, totLiabs | net_assets, total_assets, total_liabs | Fund AUM and gross/liability composition; coerced via `to_float` (malformed -> `None`). Display-only sleeve vitals. | `OUT_WB` |
| primary_doc.xml (invstOrSec) | name, cusip | Holding.name, Holding.cusip | `_clean()` coerces empty or `'N/A'` -> `None`. `cusip` drives OpenFIGI crosswalk when `ticker` is absent. | `P_XML` |
| primary_doc.xml (invstOrSec) | identifiers/isin/@value, identifiers/ticker/@value | Holding.isin, Holding.ticker | Filing's own `ticker` wins over OpenFIGI when present; `isin` rides as provenance on responses and unresolved candidates. | `P_XML` |
| primary_doc.xml (invstOrSec) | valUSD, pctVal | Holding.val_usd, Holding.pct_val | Coerced via `to_float` (`None` on malformed). Sorts overlap buckets descending (`None` sorted last, never dropped). | `P_PART` |
| OpenFIGI /v3/mapping (ID_CUSIP) | data[0].ticker (exchCode: US) | cusip_tickers[cusip] | Cached permanently per CUSIP in `cusip-{CUSIP}.json` (including negative `null`). Surfaced as effective ticker on matched rows. | `F_FIGI` |
| Deliberately not parsed | balance, lei, assetCat, derivative sub-blocks, top-N cutoffs | (not read / not filtered) | Ignored. Every `invstOrSec` row is retained without asset-category or weight cutoffs; non-equity/cash/foreign lines stay visible as `unresolved` (invariant #9). | `P_XML` |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob | Node |
|---|---|---|---|---|---|
| Access | Own-card & daily allowance checks | Plain user calling Workbench `/etf-holdings` | 404 if security not on user's cards (0 spend); 429 if daily holdings allowance spent; steward exempt; `conn.rollback()` before I/O | Settings.allowance_holdings_per_day | `G_REQ` |
| Resolve | Exact MF table symbol match | Symbol absent from cached `company_tickers_mf.json` or missing keys | Workbench 404 (or 502 on fetch fault); Net 3 fail-open skip; `trust_cik` never written to `security_master` | Settings.sec_company_tickers_mf_url | `D_MF` |
| Discover | No-lookahead & amendment winner | `asof` set (`filed > asof` dropped); same-day `NPORT-P` vs `NPORT-P/A` | Only `filed <= asof` eligible; newest `(filed, is_amendment, accession)` wins; empty -> 404 (WB) or skip (Net 3) | Settings.sec_browse_edgar_url | `D_REF` |
| Verify | Series ID verification | `report.series_id != ident.series_id` or fetch/XML parse error | Workbench raises 502 (`N-PORT series mismatch` / `NPORT_UNREADABLE`); Net 3 silently skips on mismatch (logs warning on fetch/parse exception) | Fixed (#6, #11) | `D_SER` |
| Crosswalk | CUSIP-to-ticker OpenFIGI leg | Holdings exist with `not h.ticker and h.cusip` | Batch `figi.map_cusip()` cache-first (incl. negative cache); skipped (0 calls) when all holdings carry tickers | OPENFIGI_API_KEY, Settings.openfigi_url | `D_TK` |
| Crosswalk | OpenFIGI fault policy | Exception during live OpenFIGI POST | Workbench raises 502 `CUSIP_UNRESOLVED`; Net 3 logs warning and degrades to filing-stamped tickers only | Fixed (#6, #9) | `D_FIGI` |
| Match | Exact master allowlist & partition | `effective_ticker` in `master.ids_for_tickers(DATA_TENANT_ID)` | Exact partition into `held`, `available`, and `unresolved` (never joins `master.cusip`, zero fuzzy name guesses, zero drops) | Fixed (#9, #11) | `P_PART` |
| Stage | Build Studio stratification | Discovery Net 3 hit (`etf_holdings`) | `stratify_tier` Tier 1 for enrichment/LLM grounding; persists `2a` (Tier 2) if ETF-only or `1a`/`1b` (Tier 1) if corroborated (`2b`/`3c` off-thesis, `3a` ETFs); unmatched -> `state='unresolved'`, Tier 2 | Fixed (#9, #11) | `OUT_BS` |

## Trace scenarios

1. Workbench Pull (CUSIP ETF) (good): User clicks Pull Holdings on a ticker-less ETF sleeve (e.g., LIT or SMH). Passes card/allowance checks, resolves `FundIdentity` on the fly, pulls series Atom + immutable `primary_doc.xml`, batch-maps CUSIPs via OpenFIGI, matches `security_master`, and returns response-only `EtfHoldingsOut`.
   Path: `T_WB -> G_REQ [Pass + rollback()] -> MF_CACHE [cache-first lookup] -> D_MF [Found (trust_cik, series_id)] -> B_URL -> B_PARSE -> B_ASOF -> D_REF [Yes (NportFilingRef)] -> F_XML -> P_XML -> D_SER [Verified (seriesId)] -> D_TK [Yes (CUSIPs)] -> F_FIGI -> D_FIGI [No (mapped)] -> M_LOOKUP -> BASKET_IN [basket_sids] -> P_PART [Workbench click] -> OUT_WB [never enters calls/] -> NO_CALL`
2. Workbench Pull (Tickered ETF) (good): An ETF whose filing agent already stamps tickers on equity holdings (or has no ticker-less CUSIPs) skips OpenFIGI completely (0 FIGI calls) and resolves directly against `security_master`.
   Path: `T_WB -> G_REQ [Pass + rollback()] -> MF_CACHE [cache-first lookup] -> D_MF [Found (trust_cik, series_id)] -> B_URL -> B_PARSE -> B_ASOF -> D_REF [Yes (NportFilingRef)] -> F_XML -> P_XML -> D_SER [Verified (seriesId)] -> D_TK [No (0 FIGI)] -> M_LOOKUP -> BASKET_IN [basket_sids] -> P_PART [Workbench click] -> OUT_WB`
3. Build Studio Discovery Net 3 (good): `POST /build/theses/{id}/discover` walks attached `ETFs`-link members fail-open, merges resolved holdings (`etf_holdings`, `etf_weights`, pre-grounding Tier 1 -> persisted `2a` Tier 2 if ETF-only or `1a`/`1b` Tier 1 if corroborated) and unmatched names (`state='unresolved'`, Tier 2) into `thesis_candidate`, and surfaces them in Build Studio UI and MCP research views.
   Path: `T_BS -> MF_CACHE [cache-first lookup] -> D_MF [Found (trust_cik, series_id)] -> B_URL -> B_PARSE -> B_ASOF -> D_REF [Yes (NportFilingRef)] -> F_XML -> P_XML -> D_SER [Verified (seriesId)] -> D_TK [Yes (CUSIPs)] -> F_FIGI -> D_FIGI [No (mapped)] -> M_LOOKUP -> P_PART [Discovery Net 3] -> OUT_BS [discovery context only] -> OUT_MCP -> NO_CALL`
4. OpenFIGI Fault (Net 3 Fallback) (warn): When OpenFIGI fails on uncached CUSIPs, Workbench returns HTTP 502 `CUSIP_UNRESOLVED` (never a silently empty overlap), whereas Discovery Net 3 logs a warning and continues with filing-stamped tickers only.
   Path: `D_TK [Yes (CUSIPs)] -> F_FIGI -> D_FIGI [Yes (fault)] -> ERR_FIGI [Net 3 fallback] -> M_LOOKUP -> P_PART [Discovery Net 3] -> OUT_BS`
5. No Knowable N-PORT at asof (warn): An `asof` predating every filing in the Atom window (`_ATOM_COUNT`) filters `filed <= asof` to empty (invariant #1), returning HTTP 404 on Workbench (Discovery Net 3 always calls with `asof=None`).
   Path: `T_WB -> G_REQ [Pass + rollback()] -> MF_CACHE [cache-first lookup] -> D_MF [Found (trust_cik, series_id)] -> B_URL -> B_PARSE -> B_ASOF -> D_REF [None / error] -> SKIP_REF`
6. Series ID Mismatch Rejected (drop): If `primary_doc.xml` carries a different or missing `seriesId` than `ident.series_id`, `D_SER` fails visibly (Workbench 502; Net 3 skip) so wrong-series holdings never render under the sleeve (invariant #6).
   Path: `B_URL -> B_PARSE -> B_ASOF -> D_REF [Yes (NportFilingRef)] -> F_XML -> P_XML -> D_SER [No / fault] -> ERR_SER`
7. Missing MF Row / Weekly Refresh (drop): A non-1940-Act grantor trust (or a brand-new ETF not yet in the cached `company_tickers_mf.json`) misses `D_MF` -> `SKIP_MF` (404 / skip). Saturday's `populate_master --live --apply` atomically refreshes `MF_CACHE` for newly launched funds.
   Path: `T_REF [atomic refresh] -> MF_CACHE [cache-first lookup] -> T_WB -> G_REQ [Pass + rollback()] -> D_MF [No / fault] -> SKIP_MF`

## Who can do what

| Entry point or CLI | Who | Enforced by |
|---|---|---|
| `GET /workbench/securities/{security_id}/etf-holdings` | Anyone signed in (plain user bounded; steward unbounded) | `require_user`, `require_own_security` (404 if not on caller's cards), `allowance.charge("holdings")` (429 over daily limit); pinned by `tests/app/test_user_fetches.py` |
| `POST /workbench/securities/resolve-etf` | Steward only | `require_super_admin` (403 for plain users); marks existing `security_master` row `instrument_kind='etf'` in place, or creates under `DATA_TENANT_ID` with `cik=None` when absent from `company_tickers_exchange.json` |
| `POST /radar/funds/attach` | Anyone signed in (role-split) | Stewards may create/mark `security_master` via `resolve_etf`; plain users require an already-listed `instrument_kind='etf'` row (`_listed_fund`, else 404) |
| `POST /build/theses/{thesis_id}/discover` (runs Net 3 `_run_etf_net`) | Anyone signed in (plain user bounded; steward unbounded) | `require_user`, `get_thesis_or_404`, `_require_discovery_slot` (409/429), `allowance.charge("chain_draft")` |
| `python -m pipeline.populate_master --live --apply` (refreshes `company_tickers_mf.json`) | Machine (Saturday cron sidecar and boot catch-up) or Operator | Dry-run by default; `--apply` refuses inside the nightly window or while lock 5 / call-of-record lock is held (exit 75); its `fund_tickers.refresh()` tail step writes nothing to `security_master` |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_SEC_COMPANY_TICKERS_MF_URL`, `ALPHADECK_SEC_BROWSE_EDGAR_URL`, `ALPHADECK_SEC_ARCHIVES_BASE`, `ALPHADECK_OPENFIGI_URL` | `backend/domain/settings.py` (`Settings`) | No |
| `OPENFIGI_API_KEY` | `backend/domain/settings.py` (`Settings.openfigi_api_key`) | No |
| `ALPHADECK_USER_AGENT`, `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_MARKET_TZ` | `backend/domain/settings.py` (`Settings`) | Yes |
| `ALPHADECK_EDGAR_RATE_PER_SEC`, `ALPHADECK_HTTP_TIMEOUT_S` | `backend/domain/settings.py` (`Settings`) | No |
| `ALPHADECK_ALLOWANCE_HOLDINGS_PER_DAY`, `ALPHADECK_ALLOWANCE_CHAIN_DRAFT_PER_DAY`, `ALPHADECK_DRAFT_JOBS_MAX_RUNNING` | `backend/domain/settings.py` (`Settings`) | Yes |

## Known limits

- Holdings are ~60 days lagged quarter-end snapshots (`repPdDate`); they serve discovery and sleeve context, not real-time portfolio weights or trading signals.
- `browse-edgar` fetches the newest `_ATOM_COUNT` entries per series; an `asof` older than that window resolves to `None` (no knowable filing).
- Non-1940-Act vehicles (such as 1933 Act spot commodity or crypto grantor trusts filing on Form S-1/F-1) do not appear in `company_tickers_mf.json` and do not file Form N-PORT.
- A newly launched 1940 Act ETF cannot resolve until `data/sec_cache/company_tickers_mf.json` is replaced by the weekly `populate_master --live --apply` refresh (or manual cache deletion).
- OpenFIGI maps only US-exchange listings (`exchCode: US`); foreign-local equities, cash, repos, swaps, and futures remain in `unresolved` (kept visible under invariant #9).
- Per-CUSIP negative OpenFIGI caches (`cusip-{CUSIP}.json` with `ticker: null`) never expire automatically; if a foreign issuer later gains a US listing under the same CUSIP, its cache file must be cleared to re-query.
- `parse_nport_holdings` does not read share `balance`, `lei`, `assetCat`, or derivative sub-blocks, and does not filter out cash or derivative lines.
- `dashboards/etfs.py` does not consume N-PORT filings (it computes approximate fund size from `pit.fund_shares * close` and flows from `etf_flow`), and `calls/` never reads N-PORT data.

## Related

- Interactive flowchart: [form-nport.html](./form-nport.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/DATA_SOURCES.md`, `docs/BUILD_STUDIO.md`, `docs/AUTH.md`, `docs/FUND_RADAR.md`, `docs/INVARIANTS.md`, `docs/dashboards/etfs.md`
