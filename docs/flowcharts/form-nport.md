# Form N-PORT (ETF holdings) processing flowchart

End-to-end processing of SEC Form N-PORT filings (`NPORT-P` and `NPORT-P/A`) from on-the-fly fund
series resolution (`company_tickers_mf.json`) through SEC `browse-edgar` series discovery, immutable
`primary_doc.xml` parsing, OpenFIGI CUSIP-to-ticker crosswalk, exact `security_master` overlap
partitioning, Workbench sleeve display, and Build Studio Discovery Net 3 staging. Plain users and
stewards trigger interactive pulls on ETF sleeves (bounded for plain users by own-card ownership and
daily allowances) or run multi-net discovery jobs; the cron sidecar refreshes the cached SEC fund
roster weekly. Form N-PORT is strictly discovery and dossier context and never enters `calls/` or
`signals/`. Read this companion alongside the interactive visual flowchart in
[form-nport.html](./form-nport.html) and the owning docs (`docs/DATA_SOURCES.md`,
`docs/BUILD_STUDIO.md`, `docs/AUTH.md`, `docs/FUND_RADAR.md`).

## Code

| Piece | Module and symbols |
|---|---|
| On-the-fly fund identity resolution and atomic refresh | `backend/securities/fund_tickers.py` (`resolve`, `refresh`, `FundIdentity`, `_fetch_live`) |
| Weekly company-list refresh CLI | `backend/pipeline/populate_master.py` (`run`, `_refresh`) |
| Series Atom locator, Archives fetch, pure XML parser | `backend/ingest/edgar/nport.py` (`browse_nport_url`, `latest_nport_accession`, `nport_doc_url`, `fetch_nport`, `parse_nport_holdings`, `NportFilingRef`, `Holding`, `NportReport`, `_clean`, `_HREF_CIK`) |
| Key-classed EDGAR cache and shared Postgres SEC budget | `backend/ingest/edgar/client.py` (`EdgarClient`, `_IMMUTABLE_PREFIXES`), `backend/ingest/sec_budget.py` (`sec_budget`, `LANE_INTERACTIVE`) |
| Batch OpenFIGI CUSIP-to-US-ticker crosswalk | `backend/securities/figi.py` (`map_cusip`, `_fetch_cusips_live`, `_CUSIP_RE`) |
| Exact master ticker lookup and ETF marking | `backend/securities/master.py` (`ids_for_tickers`, `mark_instrument_kind`, `resolve`) |
| Pure three-way overlap partition | `backend/workbench/etf_overlap.py` (`classify`, `effective_ticker`, `OverlapResult`) |
| Workbench route, steward ETF surface, own-card and allowance checks | `backend/app/routers/workbench.py` (`etf_holdings`, `resolve_etf`, `require_own_security`, `_holding_out`), `backend/app/allowance.py` (`charge`), `backend/app/schemas_api.py` (`EtfHoldingsOut`, `EtfHoldingOut`) |
| Build Studio Discovery Net 3, stratification, candidate staging | `backend/workbench/discovery_v2.py` (`_run_etf_net`, `stratify_tier`, `classify_inbox_sub_tier`), `backend/app/routers/build_studio.py` (`start_discovery`) |
| UI surfaces and MCP agent research view | `frontend/src/workbench/SleeveRail.tsx`, `frontend/src/api/hooks.ts` (`useEtfHoldings`), `frontend/src/build/BuildStudio.tsx`, `frontend/src/build/CandidateInspectorRail.tsx`, `backend/agent_tools/views/research/build_studio.py` (`ETF_WEIGHT_KEYS`) |
| Non-consumers of N-PORT (isolated by design) | `backend/dashboards/etfs.py` (`etf_inputs`, `etfs`), `backend/radar/funds.py` (`run_symbol_legs`, `SEC_TICKER_CACHE_KEY`), `backend/domain/thesis.py` (`voting_thesis`) |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Triggers and Fund Series Resolution"]
        T_WB(["Workbench click: GET /workbench/securities/{id}/etf-holdings"])
        T_BS(["Build Studio Net 3: POST /build/theses/{id}/discover"])
        T_REF(["Weekly cron / CLI: populate_master --live --apply"])
        G_REQ{"Card, ticker, and holdings allowance OK? (+ conn.rollback)"}
        ERR_REQ["Reject early (404 / 422 / 429; 0 SEC calls)"]
        MF_CACHE[("SEC company_tickers_mf.json (disk cache + SEC budget)")]
        D_MF{"Exact symbol in MF table? (never writes trust CIK to master)"}
        SKIP_MF["Unresolved fund (WB 404/502; Net 3 fail-open skip)"]

        T_WB --> G_REQ
        G_REQ -- "Blocked" --> ERR_REQ
        G_REQ -- "Pass + rollback()" --> D_MF
        T_BS --> D_MF
        T_REF -. "atomic refresh" .-> MF_CACHE
        MF_CACHE -. "cache-first lookup" .-> D_MF
        D_MF -- "No / fault" --> SKIP_MF
    end

    subgraph S2["2. Series Feed and Filing Discovery"]
        B_URL[("Fetch browse-edgar Atom (browse-nport/{seriesId}.atom, _ATOM_COUNT, mutable TTL)")]
        B_PARSE["Parse NPORT-P* entries; extract trust_cik from filing-href"]
        B_ASOF["Filter filed <= asof (#1); sort (filed, is_amendment, accession) DESC"]
        D_REF{"Knowable N-PORT found?"}
        SKIP_REF["No filing / feed fault (WB 404/502; Net 3 skip)"]

        D_MF -- "Found (trust_cik, series_id)" --> B_URL --> B_PARSE --> B_ASOF --> D_REF
        D_REF -- "None / error" --> SKIP_REF
    end

    subgraph S3["3. N-PORT XML Fetch and Parsing"]
        F_XML[("Fetch primary_doc.xml (immutable forms/{acc}/primary_doc.xml)")]
        P_XML["Pure XML parse: genInfo, fundInfo AUM, ALL invstOrSec rows"]
        D_SER{"report.series_id == ident.series_id?"}
        ERR_SER["Reject mismatch / parse fault (WB 502; Net 3 skip)"]

        D_REF -- "Yes (NportFilingRef)" --> F_XML --> P_XML --> D_SER
        D_SER -- "No / fault" --> ERR_SER
    end

    subgraph S4["4. Security Resolution and Overlap"]
        D_TK{"Any ticker-less holdings with CUSIP?"}
        F_FIGI[("Batch OpenFIGI CUSIP->US ticker (cusip-{CUSIP}.json incl. null)")]
        D_FIGI{"OpenFIGI request failed?"}
        ERR_FIGI["WB 502 CUSIP_UNRESOLVED / Net 3 ticker-only degrade"]
        M_LOOKUP[("Exact security_master lookup (ids_for_tickers, DATA tenant)")]
        BASKET_IN[("Thesis basket_sids (optional workspace read)")]
        P_PART["Pure 3-way partition: held, available, unresolved (#9, weight desc)"]

        D_SER -- "Verified (seriesId)" --> D_TK
        D_TK -- "Yes (CUSIPs)" --> F_FIGI --> D_FIGI
        D_TK -- "No (0 FIGI)" --> M_LOOKUP
        D_FIGI -- "No (mapped)" --> M_LOOKUP
        D_FIGI -- "Yes (fault)" --> ERR_FIGI
        ERR_FIGI -. "Net 3 fallback" .-> M_LOOKUP
        M_LOOKUP --> P_PART
        BASKET_IN -. "basket_sids" .-> P_PART
    end

    subgraph S5["5. Output, Staging, and Consumers"]
        OUT_WB["Workbench SleeveRail: response-only EtfHoldingsOut (0 writes, reversible + include)"]
        OUT_BS[("Build Studio Inbox: upsert thesis_candidate (2a ETF-only / 1a-1b corroborated / unresolved Tier 2)")]
        OUT_MCP["Build Studio UI and MCP research view (etf_weights)"]
        NO_CALL["Non-consumers: calls/ and signals/, dashboards/etfs.py, radar/funds.py"]

        P_PART -- "Workbench click" --> OUT_WB
        P_PART -- "Discovery Net 3" --> OUT_BS --> OUT_MCP
        OUT_WB -. "never enters calls/" .-> NO_CALL
        OUT_BS -. "discovery context only" .-> NO_CALL
    end
```

## Data extracted

| Source document | Raw field | Output or staging field | Rules and notes |
|---|---|---|---|
| `company_tickers_mf.json` | `cik`, `seriesId`, `classId`, `symbol` | `FundIdentity` (in-memory only) | Exact uppercase symbol match; skips rows missing `cik`, `seriesId`, or `symbol`. `trust_cik` (10-digit zero-padded) is never written to `security_master.cik`. |
| `browse-edgar` Atom (`{*}content`) | `accession-number`, `filing-date`, `filing-type` | `NportFilingRef` (in-memory) | Matches `NPORT-P` prefix (including `NPORT-P/A`). Filters `filed <= asof` (invariant #1); same-day `/A` wins ties over its original. |
| `browse-edgar` Atom (`{*}content`) | `filing-href` | `trust_cik`, `source_ref` (`index_url`) | `_HREF_CIK` extracts the parent trust CIK from `/Archives/edgar/data/<cik>/` (never uses the filing-agent CIK prefix on the accession). |
| `primary_doc.xml` (`genInfo`) | `seriesId` (fallback: `seriesClassInfo/seriesId`) | `NportReport.series_id` | Checked against `ident.series_id` before any holdings are surfaced; mismatch or absence fails visibly (invariant #6). |
| `primary_doc.xml` (`genInfo`) | `seriesName`, `repPdDate` | `series_name`, `report_date` | `repPdDate` parsed as ISO date and returned as the quarter-end holdings vintage label (~60 days lagged). |
| `primary_doc.xml` (`fundInfo`) | `netAssets`, `totAssets`, `totLiabs` | `net_assets`, `total_assets`, `total_liabs` | Coerced via `to_float` (missing or malformed becomes `None`). Displayed as sleeve AUM vitals on Workbench; never a signal. |
| `primary_doc.xml` (`invstOrSec`) | `name`, `cusip` | `Holding.name`, `Holding.cusip` | `_clean()` strips whitespace and maps empty strings or `"N/A"` to `None` so placeholder strings never cross-join. |
| `primary_doc.xml` (`invstOrSec`) | `identifiers/isin/@value`, `identifiers/ticker/@value` | `Holding.isin`, `Holding.ticker` | Filing-stamped `ticker` wins over OpenFIGI when present; `isin` rides as provenance on API responses and unresolved candidates. |
| `primary_doc.xml` (`invstOrSec`) | `valUSD`, `pctVal` | `Holding.val_usd`, `Holding.pct_val` | Coerced via `to_float` (`None` on malformed). Buckets sort by `pct_val` descending with `None` last (never hidden). |
| OpenFIGI `/v3/mapping` (`ID_CUSIP`) | `data[0].ticker` (`exchCode: US`) | `cusip_tickers[cusip]` | Cached permanently per CUSIP in `cusip-{CUSIP}.json` (including negative `null` results). Surfaced as effective ticker on matched holdings. |
| Deliberately not parsed | `balance`, `lei`, `assetCat`, derivative sub-blocks, top-N cutoffs | *(not read or filtered)* | Every `invstOrSec` entry is kept without asset-category, cash, derivative, or weight cutoffs; unmatched lines stay visible as `unresolved` (invariant #9). |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob |
|---|---|---|---|---|
| Access | Own-card ownership check | Plain user calls Workbench `/etf-holdings` for a security not on any saved card | HTTP 404 (`NOT_ON_YOUR_CARDS`) before allowance spend or I/O; steward exempt | None |
| Access | Daily holdings allowance and rollback | Plain user reaches daily limit, or passes | HTTP 429 naming midnight `market_time.market_tz()` reset on exhaustion; admitted calls read optional `basket_sids` upfront and execute `conn.rollback()` before external HTTP I/O | `Settings.allowance_holdings_per_day`, `Settings.market_tz` |
| Resolve | On-the-fly MF table lookup | Ticker absent from `company_tickers_mf.json` or missing keys | Workbench returns 404 (or 502 on fetch fault); Net 3 skips ETF fail-open; `trust_cik` never stored on `security_master` | `Settings.sec_company_tickers_mf_url` |
| Discover | No-lookahead and amendment winner | `asof` set (`filed > asof`), or same-day `NPORT-P` and `NPORT-P/A` | Keeps `filed <= asof` (invariant #1); sorts `(filed, is_amendment, accession)` descending; empty yields 404 (WB) or skip (Net 3) | `Settings.sec_browse_edgar_url` |
| Verify | Series identity guard | `report.series_id != ident.series_id` or fetch/XML parse exception | Workbench raises HTTP 502 (`N-PORT series mismatch` or `NPORT_UNREADABLE`); Net 3 skips silently on mismatch and logs a warning on fetch/parse exception | Fixed (invariant #6) |
| Crosswalk | OpenFIGI CUSIP trigger | Holdings exist with `not h.ticker and h.cusip` | Runs `figi.map_cusip()` cache-first with alphanumeric `_CUSIP_RE` allowlist; skipped (0 calls) when all holdings carry tickers | `OPENFIGI_API_KEY`, `Settings.openfigi_url` |
| Crosswalk | OpenFIGI fault policy | Live OpenFIGI POST raises an exception | Workbench raises HTTP 502 (`CUSIP_UNRESOLVED`); Net 3 logs a warning and continues with filing-stamped tickers only | Fixed (invariants #6, #9) |
| Match | Exact allowlist and three-way partition | `effective_ticker` checked in `master.ids_for_tickers(DATA_TENANT_ID)` | Structural partition into `held`, `available`, and `unresolved` (never joins `security_master.cusip`, no fuzzy matching, zero drops) | Fixed (invariants #9, #11) |
| Stage | Build Studio Inbox stratification | Discovery Net 3 produces `etf_holdings` hits | `stratify_tier` puts non-ETF hits in pre-grounding Tier 1 for enrichment/LLM grounding priority (`etf_weights[:5]`); `classify_inbox_sub_tier` persists ETF-only hits in `2a` (Tier 2) and promotes corroborated hits to `1a`/`1b` (Tier 1; `2b`/`3c` off-thesis, `3a` held ETFs); unmatched non-blank names stage as `state='unresolved'`, Tier 2 | Fixed (invariants #9, #11) |

## Trace scenarios

1. **Workbench pull (CUSIP-resolved ETF):** `T_WB -> G_REQ (Pass) -> MF_CACHE -> D_MF (Found) -> B_URL -> B_PARSE -> B_ASOF -> D_REF (Yes) -> F_XML -> P_XML -> D_SER (Verified) -> D_TK (Yes) -> F_FIGI -> D_FIGI (No) -> M_LOOKUP -> P_PART` (with `BASKET_IN`) `-> OUT_WB` (isolated from `NO_CALL`).
2. **Workbench pull (ticker-bearing ETF):** Same path through `D_SER (Verified)`, then `D_TK (No, 0 FIGI) -> M_LOOKUP -> P_PART` (with `BASKET_IN`) `-> OUT_WB`.
3. **Build Studio Discovery Net 3:** `T_BS -> MF_CACHE -> D_MF (Found) -> B_URL -> B_PARSE -> B_ASOF -> D_REF (Yes) -> F_XML -> P_XML -> D_SER (Verified) -> D_TK (Yes) -> F_FIGI -> D_FIGI (No) -> M_LOOKUP -> P_PART -> OUT_BS -> OUT_MCP` (isolated from `NO_CALL`).
4. **OpenFIGI fault (Workbench 502 vs. Net 3 fallback):** `D_TK (Yes) -> F_FIGI -> D_FIGI (Yes) -> ERR_FIGI` (Workbench returns HTTP 502; Discovery Net 3 follows `ERR_FIGI -> M_LOOKUP -> P_PART -> OUT_BS` using filing-stamped tickers only).
5. **No knowable N-PORT at `asof`:** `T_WB -> G_REQ (Pass) -> MF_CACHE -> D_MF (Found) -> B_URL -> B_PARSE -> B_ASOF -> D_REF (None) -> SKIP_REF` (Workbench HTTP 404; invariant #1).
6. **Series ID mismatch rejected:** `B_URL -> B_PARSE -> B_ASOF -> D_REF (Yes) -> F_XML -> P_XML -> D_SER (No) -> ERR_SER` (Workbench HTTP 502; Net 3 fail-open skip; invariant #6).
7. **Non-SEC fund or unrefreshed launch:** `T_WB -> G_REQ (Pass) -> MF_CACHE -> D_MF (No) -> SKIP_MF` (Workbench HTTP 404); for newly launched 1940 Act funds, Saturday's `T_REF -> MF_CACHE` atomically replaces `company_tickers_mf.json`.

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
