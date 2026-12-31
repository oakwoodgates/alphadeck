# Form N-PORT (ETF holdings) processing flowchart

> **Code changed since last check** (verified 2026-12-29). Changed since then: `backend/domain/thesis.py`, `backend/ingest/edgar/nport.py`, `backend/securities/master.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

End-to-end processing of SEC Form N-PORT filings (`NPORT-P` and `NPORT-P/A`) from on-the-fly fund series resolution (`company_tickers_mf.json`) through SEC `browse-edgar` series discovery, immutable `primary_doc.xml` parsing, OpenFIGI CUSIP-to-ticker crosswalk, exact `security_master` overlap partitioning, and Build Studio Discovery Net 3 staging. Plain users and stewards run multi-net discovery jobs (bounded for plain users by the daily allowance); the cron sidecar refreshes the cached SEC fund roster weekly. Every N-PORT number is display and discovery context: none enters `calls/` or `signals/`. A holding reaches a call only when a person adds the company to a voting link (`CALL_GATE`), and then only through that company's own signals. Read this companion alongside the interactive visual flowchart in [form-nport.html](./form-nport.html) and the owning docs (`docs/DATA_SOURCES.md`, `docs/BUILD_STUDIO.md`, `docs/AUTH.md`, `docs/FUND_RADAR.md`).

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [form-nport.html](./form-nport.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

Quarterly portfolio holdings filed by registered investment companies per fund series (`NPORT-P` and `NPORT-P/A`, ~60 days lagged). Alpha Deck resolves an ETF ticker on the fly via `company_tickers_mf.json` (never writing the parent trust CIK into `security_master`), locates the series' latest filing via SEC `browse-edgar`, parses every holding and fund-level AUM figure from `primary_doc.xml`, and maps positions via exact identifiers (filing ticker or OpenFIGI CUSIP crosswalk) for Build Studio Discovery Net 3.

- Build Studio Discovery Net 3 (`POST /build/theses/{id}/discover`): merges `etf_holdings` + `etf_weights` into `thesis_candidate` (`stratify_tier` Tier 1 for enrichment/LLM grounding priority; stored sub-tier `2a` when ETF-only or `1a` when corroborated, the Inbox read splitting `1b` off by market cap; `state='unresolved'`, Tier 2 for unmatched positions).
- Call boundary: N-PORT numbers (weights, values, AUM) never enter `calls/`, `signals/` or `dashboards/etfs.py`. A holding reaches a call only when a person adds it to a voting link (accepting the Inbox candidate in Build Studio); from then the call reads that company's own signals, never its N-PORT weight.
- Forms Matched (Prefix): `NPORT-P` and `NPORT-P/A` via `browse-edgar` (`type=NPORT-P`, `count=40`)
- Storage Model: No `fact_*` table: Discovery Net 3 stages into `thesis_candidate`
- Disk Cache Classes: `company_tickers_mf.json` (weekly atomic refresh) · `browse-nport/{seriesId}.atom` (mutable) · `forms/{acc}/primary_doc.xml` (immutable) · `cusip-{CUSIP}.json` (permanent)
- Public Clock: Net 3 reads the latest filing (no `asof`); the locator still filters `filed <= asof` on the entry's `filing-date` when a caller passes one. `repPdDate` is the holdings vintage label
- Invariants: #1 No lookahead, #2 Attaches to a thesis, #3 Deterministic triggers, #4 Deferential on thesis, #6 Explainability, #9 Recall is sacred, #10 A person decides, #11 Exact membership, #12 DATA & WORKSPACE scopes

## Path

- **1. Triggers & Fund Series Resolution** (build_studio.py · securities/fund_tickers.py)
  - `T_BS` Build Studio Discovery Net 3: Durable Postgres-backed discovery job (`draft_job_repo`, 202) passes every resolved member in the thesis's `ETFs` link (`ETFS_LABEL`) to `discovery_v2._run_etf_net`, whatever `scope_segment` the run names.
  - `T_REF` Weekly Fund-File Refresh: Saturday cron (`master_refresh_loop`, plus boot catch-up `--if-stale-days 7`; prod only) calls `fund_tickers.refresh()` fail-open after applying `company_tickers_exchange.json`.
  - `MF_CACHE` SEC company_tickers_mf.json: Raw SEC mutual-fund and ETF roster (`{cik, seriesId, classId, symbol}` rows).
  - `D_MF` Exact Symbol in MF Table?: Maps ticker to `FundIdentity(trust_cik, series_id, class_id)` on the fly by exact case-insensitive symbol match, skipping any row missing `cik`, `seriesId`, or `symbol`.
  - `SKIP_MF` Unresolved Fund (Skip): Non-1940-Act vehicles (such as 1933 Act spot commodity/crypto grantor trusts) and brand-new unrefreshed funds have no row in `company_tickers_mf.json`.
- **2. Series Feed & Filing Discovery** (ingest/edgar/nport.py::browse_nport_url / listed_nports / latest_nport_holdings)
  - `B_URL` Fetch Series Atom Feed: Calls `browse-edgar?action=getcompany&CIK={seriesId}&type=NPORT-P&dateb=&owner=include&count=40&output=atom` through `EdgarClient`.
  - `B_PARSE` Parse Entries & Extract Trust CIK: Walks `{*}entry/{*}content` defensively, keeping entries with `filing-type` starting with `NPORT-P` (matching both `NPORT-P` and `NPORT-P/A`) and valid ISO `filing-date`.
  - `B_ASOF` Filter filed <= asof & Pick Latest: Applies point-in-time knowability (`filed <= asof`) and picks the winning filing deterministically so same-day amendments beat their originals.
  - `D_REF` Knowable N-PORT Found?: Checks whether at least one valid, knowable `NPORT-P` or `NPORT-P/A` entry survived filtering within the 40-entry Atom window.
  - `SKIP_REF` No Filing / Feed Fault: Stops cleanly when no N-PORT is on file or when SEC `browse-edgar` returns an error.
- **3. N-PORT XML Fetch & Parsing** (ingest/edgar/nport.py::fetch_nport / parse_nport_holdings)
  - `F_XML` Fetch primary_doc.xml: Builds `{sec_archives_base}/{int(trust_cik)}/{accession_no_dashes}/primary_doc.xml` and fetches through `EdgarClient` under the immutable `forms/` cache prefix.
  - `P_XML` Parse Header, Financials & Holdings: Pure function (`parse_nport_holdings`, no I/O) using `{*}` local-name matching over `http://www.sec.gov/edgar/nport`.
  - `D_SER` Series ID Matches Request?: Verifies that the parsed XML's embedded `seriesId` matches the exact series requested from `company_tickers_mf.json` before surfacing any holdings.
  - `ERR_SER` Reject Mismatch / Parse Fault: Aborts processing of this filing if `primary_doc.xml` fails to fetch/parse or carries a mismatched or missing `seriesId`.
- **4. Security Resolution & Partition** (securities/figi.py · master.py · workbench/etf_overlap.py)
  - `D_TK` Ticker-Less Holdings w/ CUSIP?: Checks whether any parsed position lacks a filing-stamped ticker but carries a CUSIP.
  - `F_FIGI` Batch OpenFIGI CUSIP Crosswalk: Batch-maps ticker-less CUSIPs to US tickers (`idType: ID_CUSIP`, `exchCode: US`) via OpenFIGI `/v3/mapping`, cache-first per CUSIP.
  - `D_FIGI` OpenFIGI Request Failed?: Decides what Net 3 does when OpenFIGI cannot be reached for uncached CUSIPs.
  - `ERR_FIGI` Net 3 Degrades: Lets multi-net discovery keep the filing-stamped tickers.
  - `M_LOOKUP` Exact security_master Lookup: Resolves collected effective tickers (`h.ticker` + OpenFIGI-mapped tickers) against `security_master` under `DATA_TENANT_ID` using exact uppercase ticker equality.
  - `P_PART` Three-Way Holdings Partition: Pure function partitioning every holding into exactly one bucket using `effective_ticker(h, cusip_tickers)` and structurally asserting `len(held) + len(available) + len(unresolved) == len(holdings)` (invariant #9).
- **5. Output, Staging & Consumers** (thesis_candidate · Build Studio & MCP · isolation boundaries)
  - `OUT_BS` Build Studio Inbox (thesis_candidate): Merges matched ETF holdings into discovery accumulators and stages unmatched positions as visible unresolved candidates, upserted into workspace-scoped `thesis_candidate`.
  - `OUT_MCP` Build Studio UI & MCP Research: Surfaces ETF discovery provenance across Build Studio Inbox rows, the candidate inspector rail, and read-only MCP candidate research views.
  - `NO_CALL` Non-Consumers of Form N-PORT: No N-PORT number (weight, value, AUM) is read by the call path, the ETFs cross-card dashboard or the fund launch radar.
  - `CALL_GATE` Holding Becomes a Voting Member: A holding reaches the call only when a person adds the company to the card outside the silent links.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Exact MF table symbol match | Symbol absent from cached `company_tickers_mf.json` or missing keys | Net 3 fail-open skip; `trust_cik` never written to `security_master` | `D_MF` |
| No-lookahead & amendment winner | `asof` set (`filed > asof` dropped); same-day `NPORT-P` vs `NPORT-P/A` | Only `filed <= asof` eligible; listed newest `(filed, is_amendment, accession)` first; the newest report period wins, then the first listed for it; none usable -> skip (Net 3) | `D_REF` |
| Series ID verification | `report.series_id != ident.series_id` or fetch/XML parse error | Net 3 skips the fund (logs a warning on a fetch or parse exception) | `D_SER` |
| CUSIP-to-ticker OpenFIGI leg | Holdings exist with `not h.ticker and h.cusip` | Batch `figi.map_cusip()` cache-first (incl. negative cache); skipped (0 calls) when all holdings carry tickers | `D_TK` |
| OpenFIGI fault policy | Exception during live OpenFIGI POST | Net 3 names the ETF in `etf_lookup_failed` and degrades to filing-stamped tickers plus the answers received before the fault | `D_FIGI` |
| Exact master allowlist & partition | `effective_ticker` in `master.ids_for_tickers(DATA_TENANT_ID)` | Exact partition into `held`, `available`, and `unresolved` (never joins `master.cusip`, zero fuzzy name guesses, zero drops) | `P_PART` |
| Build Studio stratification | Discovery Net 3 hit (`etf_holdings`) | `stratify_tier` Tier 1 for enrichment/LLM grounding; stores `2a` (Tier 2) if ETF-only or `1a` (Tier 1) if corroborated (`2b`/`3c` off-thesis, `3a` funds, `3b` inactive or shells); the Inbox read shows `1b` for a large cap; unmatched -> `state='unresolved'`, Tier 2 | `OUT_BS` |
| A person's placement | Accept to `voting` (a real link) | The company votes through its own signals; a `silent` placement or no click leaves the call untouched | `CALL_GATE` |

## Scenarios

1. Build Studio Discovery Net 3: `T_BS -> MF_CACHE [cache-first lookup] -> D_MF [Found (trust_cik, series_id)] -> B_URL -> B_PARSE -> B_ASOF -> D_REF [Yes (NportFilingRef)] -> F_XML -> P_XML -> D_SER [Verified (seriesId)] -> D_TK [Yes (CUSIPs)] -> F_FIGI -> D_FIGI [No (mapped)] -> M_LOOKUP -> P_PART [Discovery Net 3] -> OUT_BS [never read by] -> OUT_MCP -> NO_CALL`
2. OpenFIGI Fault (Net 3 Fallback): `D_TK [Yes (CUSIPs)] -> F_FIGI -> D_FIGI [Yes (fault)] -> ERR_FIGI [Net 3 fallback] -> M_LOOKUP -> P_PART [Discovery Net 3] -> OUT_BS`
3. Series ID Mismatch Rejected: `B_URL -> B_PARSE -> B_ASOF -> D_REF [Yes (NportFilingRef)] -> F_XML -> P_XML -> D_SER [No / fault] -> ERR_SER`
4. Missing MF Row / Weekly Refresh: `T_REF [atomic refresh] -> MF_CACHE [cache-first lookup] -> T_BS -> D_MF [No / fault] -> SKIP_MF`
5. A Person Adds a Holding (Reaches the Call): `OUT_BS -> OUT_MCP [person: accept] -> CALL_GATE`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Fund ticker resolution & weekly atomic refresh | `backend/securities/fund_tickers.py` | `resolve, refresh, FundIdentity, _fetch_live` | `D_MF` |
| Weekly company-list CLI (refreshes MF table fail-open) | `backend/pipeline/populate_master.py` | `run, _refresh` | `T_REF` |
| browse-edgar Atom locator, immutable fetch, pure XML parser | `backend/ingest/edgar/nport.py` | `browse_nport_url, listed_nports, latest_nport_holdings, nport_doc_url, fetch_nport, parse_nport_holdings, NportFilingRef, Holding, NportReport` | `P_XML` |
| Key-classed EDGAR disk cache & global Postgres SEC budget | `backend/ingest/edgar/client.py, ingest/sec_budget.py` | `EdgarClient, _IMMUTABLE_PREFIXES, sec_budget, LANE_INTERACTIVE` | `B_URL` |
| OpenFIGI CUSIP-to-US-ticker batch crosswalk & cache | `backend/securities/figi.py` | `map_cusip, _fetch_cusips_live, _CUSIP_RE` | `F_FIGI` |
| Exact ticker-to-security_id lookup & ETF kind marking | `backend/securities/master.py` | `ids_for_tickers, mark_instrument_kind, resolve` | `M_LOOKUP` |
| Pure three-way overlap partition | `backend/workbench/etf_overlap.py` | `classify, effective_ticker, OverlapResult` | `P_PART` |
| Build Studio Discovery Net 3, stratification & candidate staging | `backend/workbench/discovery_v2.py, app/routers/build_studio.py` | `_run_etf_net, stratify_tier, classify_inbox_sub_tier, start_discovery` | `OUT_BS` |
| Build Studio Inspector & MCP research view | `frontend/src/build/, backend/agent_tools/views/research/build_studio.py` | `ETF_WEIGHT_KEYS` | `OUT_MCP` |
| Isolated non-consumers (ETFs dashboard & Fund Launch Radar) | `backend/dashboards/etfs.py, backend/radar/funds.py` | `etf_inputs, etfs, run_symbol_legs, SEC_TICKER_CACHE_KEY` | `NO_CALL` |
| The call seam and a person's placement | `backend/domain/thesis.py, backend/repositories/candidate_repo.py` | `voting_thesis, ETFS_LABEL, transition_candidate` | `CALL_GATE` |

## Who can do what

| Entry point or CLI | Who | Enforced by |
|---|---|---|
| `POST /radar/funds/attach` | Anyone signed in (role-split) | Stewards may create/mark `security_master` via `_resolve_fund`; plain users require an already-listed `instrument_kind='etf'` row (`_listed_fund`, else 404) |
| `POST /build/theses/{thesis_id}/discover` (runs Net 3 `_run_etf_net`) | Anyone signed in (plain user bounded; steward unbounded) | `require_user`, `get_thesis_or_404`, `_require_discovery_slot` (409/429), `allowance.charge("chain_draft")` |
| `python -m pipeline.populate_master --live --apply` (refreshes `company_tickers_mf.json`) | Machine (Saturday cron sidecar and boot catch-up) or Operator | Dry-run by default; `--apply` refuses inside the nightly window or while lock 5 / call-of-record lock is held (exit 75); its `fund_tickers.refresh()` tail step writes nothing to `security_master` |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_SEC_COMPANY_TICKERS_MF_URL`, `ALPHADECK_SEC_BROWSE_EDGAR_URL`, `ALPHADECK_SEC_ARCHIVES_BASE`, `ALPHADECK_OPENFIGI_URL` | `backend/domain/settings.py` (`Settings`) | No |
| `OPENFIGI_API_KEY` | `backend/domain/settings.py` (`Settings.openfigi_api_key`) | Yes (API) |
| `ALPHADECK_USER_AGENT`, `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_MARKET_TZ` | `backend/domain/settings.py` (`Settings`) | Yes |
| `ALPHADECK_EDGAR_RATE_PER_SEC`, `ALPHADECK_HTTP_TIMEOUT_S` | `backend/domain/settings.py` (`Settings`) | No |
| `ALPHADECK_ALLOWANCE_CHAIN_DRAFT_PER_DAY`, `ALPHADECK_DRAFT_JOBS_MAX_RUNNING` | `backend/domain/settings.py` (`Settings`) | Yes |

## Known limits

- Holdings are ~60 days lagged quarter-end snapshots (`repPdDate`); they serve discovery context, not real-time portfolio weights or trading signals.
- `browse-edgar` fetches the newest `_ATOM_COUNT` (40) entries per series; an `asof` older than that window would resolve to `None` (no caller passes one today).
- Non-1940-Act vehicles (such as 1933 Act spot commodity or crypto grantor trusts filing on Form S-1/F-1) do not appear in `company_tickers_mf.json` and do not file Form N-PORT.
- A newly launched 1940 Act ETF cannot resolve until `data/sec_cache/company_tickers_mf.json` is replaced by the weekly `populate_master --live --apply` refresh (or manual cache deletion).
- OpenFIGI maps only US-exchange listings (`exchCode: US`); foreign-local equities, cash, repos, swaps, and futures remain in `unresolved` (kept visible under invariant #9).
- Per-CUSIP negative OpenFIGI caches (`cusip-{CUSIP}.json` with `ticker: null`) never expire automatically; if a foreign issuer later gains a US listing under the same CUSIP, its cache file must be cleared to re-query.
- `parse_nport_holdings` does not read share `balance`, `lei`, `assetCat`, or derivative sub-blocks, and does not filter out cash or derivative lines.
- `dashboards/etfs.py` does not consume N-PORT filings (it computes approximate fund size from `pit.fund_shares * close` and flows from `etf_flow`), and `calls/` never reads N-PORT data.
- Fund flow is not signed off as a call input: `etf_flow` is a display member, and reading the ETFs link as a theme-level signal is a rule not yet made (`domain/thesis.py`).
- With no `OPENFIGI_API_KEY` set, OpenFIGI runs keyless: 10 CUSIPs per request at 0.4 requests a second, so a first pull of a large ticker-less fund waits on OpenFIGI.
- Build Studio stores an unresolved holding's CUSIP and ISIN but its API (`EtfWeightOut`) does not serve them, so the Inbox cannot show them.
- Net 3 takes no as-of: it always reads each fund's latest filing on file, so its evidence is today's holdings, not a point-in-time view.

## Acceptance questions

1. An ETF's newest N-PORT has an amendment filed the same day as the original. Which filing does Discovery Net 3 read?
2. Build Studio's Discovery Net 3 reads an ETF in the card's ETFs link. Does it read the holdings as of a past date or the latest filing?
3. A holding has no ticker in the filing, only a CUSIP, and OpenFIGI cannot be reached. What does Discovery Net 3 do?
4. A holding cannot be matched to any company on the platform. Is it dropped, and where does it show?
5. What does an N-PORT pull store in a discovery run?
6. An ETF holds 8% of its assets in a company on the card. Can that weight change the card's call, and what would?

## Related

- Interactive flowchart: [form-nport.html](./form-nport.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Neighboring charts: [sec-ticker-files.md](./sec-ticker-files.md) (the weekly refresh that leaves `company_tickers_mf.json`), [sec-efts.md](./sec-efts.md) (Discovery Net 1, the other half of a Build Studio run), [daily-index.md](./daily-index.md) (the fund launch radar, which reads the fund file but never N-PORT)
- Owning repo docs: `docs/DATA_SOURCES.md`, `docs/BUILD_STUDIO.md`, `docs/AUTH.md`, `docs/CALL_LOGIC.md` (section 1, the voting roster), `docs/DISPLAY_SIGNALS.md` (`etf_flow`), `docs/FUND_RADAR.md`, `docs/INVARIANTS.md`, `docs/dashboards/etfs.md`
