# Form 4 and Form 4/A processing flowchart

End-to-end processing of SEC Section 16 insider ownership filings (`Form 4` originals and `Form 4/A` amendments) for every resolved basket member's CIK lineage, from submissions enumeration and fetch-ahead XML parsing through `fact_insider_txn`, `insider_txn_hold`, and `insider_amendment` storage, the shared read-time seam (`ResolutionInputs.resolve`), buy conviction and sell risk detection, call assembly, and UI displays. The machine runs the ingest leg, pre-loop amendment sweep, and nightly scans; the steward reviews held rows, ambiguous amendments, and history cutoff flags in Admin; the operator runs dry-run-first repair and backfill CLIs; users see results through calls, Cockpit insider flow, Insider Buying, Filings, Ticker Lookup, and Scoreboard overlays. Read this companion alongside the interactive visual flowchart in [form-4-and-4a.html](./form-4-and-4a.html) and the owning docs (`docs/FILINGS.md`, `docs/DETECTORS.md`, `docs/DISPLAY_SIGNALS.md`, `docs/DATA_SOURCES.md`).

Generated from the data block of [form-4-and-4a.html](./form-4-and-4a.html) by `python scripts/flowcharts.py --write`: edit the data, never this file. CI runs `--check`.

## Overview

Section 16 insider ownership filings (`Form 4` originals and `Form 4/A` amendments) for every resolved basket member's CIK lineage. Originals append into `fact_insider_txn` (with impossible dates held in `insider_txn_hold`), amendments store separately in `insider_amendment` + `insider_amendment_link` + `insider_amendment_decision`, and every Postgres and replay read passes through ONE pure seam (`ResolutionInputs.resolve`) before reaching detectors, calls, and displays.

- Tables (DATA tenant, `no_update`): `fact_insider_txn`, `insider_txn_hold`, `insider_txn_hold_decision`, `insider_amendment`, `insider_amendment_link`, `insider_amendment_decision`.
- Entry trigger: `SignalEvent(role=ENTRY_TRIGGER, kind=INSIDER, grade=CORE|FLIP)` (`signals/insider_conviction.py`).
- Risk signal: `SignalEvent(role=RISK_SIGNAL, kind=INSIDER_SELL, grade=None)` (`signals/insider_sell.py`, capped below arm-withhold).
- Cross-signal & displays: 13D `holder_screen` (`reads_insider_roles`), Cockpit 30d/90d flow (`insider_flow_90d`), Insider Buying, Filings Ledger, Scoreboard overlays, Replay mirror.
- Forms Matched: `4` (originals -> `fact_insider_txn` / `insider_txn_hold`) · `4/A` (amendments -> `insider_amendment*`)
- Primary Fact Natural Key: `(tenant_id, security_id, accession, insider_name, valid_from, txn_seq, recorded_at)`
- Shared Read-Time Seam: `ResolutionInputs.resolve()`: 4/A compose -> holds (6-step) -> joint collapse -> internal-transfer tag
- Public & Signal Clocks: History read: `accepted` (`db/public_clock.py`) · Buy cluster clock: latest filing night (`_public_night`)
- Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability, #7 Inverse loudness, #9 Recall is sacred, #10 Person decides, #11 Exact membership, #12 DATA tenant, WB#1 Reversibility, WB#2 Keep it visible

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Ingest leg, CIK lineage, per-filing tolerance | `backend/pipeline/ingest_thesis.py` | `_form4_leg, _form4_filer, _filers, _tolerable_filing_error` | `T1` |
| Concurrent prefetch pool & replay handoff | `backend/pipeline/fetch_ahead.py` | `FetchAhead, ReplayingEdgar, Handoff, fetch_workers` | `E2` |
| Submissions enumeration & Form 4/4A filter | `backend/ingest/edgar/submissions.py, form4a.py` | `form4_filings, form4_leg_filings, form4_doc_url, filed_on_or_after` | `E3` |
| Onboarding window, nightly plan & fast-lane job | `backend/domain/onboarding.py, pipeline/onboarding.py, pipeline/daily.py, workbench/ingest_jobs.py` | `OnboardingWindow, HISTORY_LEGS, plan_promote, _OnboardingPlan, start_ingest_job` | `D_ONB` |
| Form 4 XML parser, sanity bound, fact & hold writers | `backend/ingest/edgar/form4.py` | `parse_form4, ingest_form4, implausible_txn_date_code, filing_held_rows, write_hold, other_issuer_cik, existing_accessions` | `F_XML` |
| Acceptance clock trust test, header fetch & bound | `backend/ingest/edgar/acceptance.py` | `resolve_acceptance, listed_is_trusted, read_header_acceptance, filing_date_bound, trusted_listed` | `D_ACC` |
| Form 4/A ingest, linking persistence & system decisions | `backend/ingest/edgar/form4a.py` | `ingest_amendments, ingest_form4a, parse_form4a, stored_rows_by_accession, write_link, write_pick` | `A1` |
| Pure 4/A rules, linker, row match, composition & seam | `backend/domain/insider_amendments.py` | `link_amendment, _cascade, classify, match_rows, void_reading, sole_match, compose_statements, ResolutionInputs.resolve, review_line` | `R_AMEND` |
| Pure held-row 6-step ladder & deterministic suggestions | `backend/domain/insider_holds.py` | `resolve_holds, hold_state, placement_night, suggest, peer_matches` | `R_HOLD` |
| Joint-report collapse & internal-transfer screen | `backend/domain/insider_joint_reports.py, insider_internal_transfers.py` | `collapse_joint_reports, filing_links, screen_internal_transfers, names_owner` | `R_JOINT` |
| Non-common instrument screen & private-purchase note | `backend/domain/insider_instrument.py, insider_private_purchases.py` | `is_other_security, is_non_common_title, private_purchase_note` | `R_INST` |
| Dual-engine PIT loaders & public clock | `backend/db/insider_resolution.py, db/public_clock.py, replay/pit.py` | `load_inputs, aux_public_sql, hold_accepted_sql, _resolution_inputs` | `R_LOAD` |
| Nightly scans, pre-loop sweep & steward Admin APIs | `backend/pipeline/insider_*_scan.py, app/routers/admin_insider_*.py` | `run_amendment_sweep, run_amendment_scan, run_hold_scan, /admin/insider-amendments, /admin/insider-holds, /admin/insider-history-flags` | `A_ADM` |
| Detectors, display flow, overlays, dashboards & export | `backend/signals/, dashboards/, scoreboard/, replay/` | `insider_conviction, insider_sell, activist_stake, insider_flow, episode_insider_overlays, insider_tracker, export` | `DET_BUY` |
| Operator repair & backfill CLIs | `backend/pipeline/` | `backfill_accepted, backfill_predecessor_filings, relink_amendments, rederive_amendment_matches, repair_insider_*, backfill_aff10b5_1, backfill_insider_holds, repair_impossible_txn_dates` | `REPAIR` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Triggers, Lineage & Form 4 Parse"]
        T1(["Ingest Entry Points: Nightly #124; Onboarding #124; Promote #124; Backfill"])
        E1["Resolve CIK Lineage: _filers(conn, sec) -#gt; current + pred."]
        E2[["Submissions & FetchAhead: CIK{10}.json + FetchAhead XML pool"]]
        E3["Enumerate Form 4 & 4/A: form4_leg_filings(subs, filed_since)"]
        D_ONB{"Onboarding Window Active?: filed_since set? (defer past cap; no 4/A)"}
        P_ONB["Filter Form 4s; Skip 4/A: filed_on_or_after() · amendments = []"]
        D_SEEN{"Form 4 Accession Already Seen?: existing_accessions (facts UNION form '4' holds)"}
        SKIP_SEEN("Skip Already Handled: 0 SEC fetches · 0 rows written")
        F_XML[["Fetch & Parse Form 4 XML: forms/{acc}/{doc} · parse_form4() (Table I)"]]
        D_OTHER{"Other Issuer or Parse Error?: other_issuer_cik != own #124; tolerable err"}
        SKIP_F4("Skip Filing (Logged): other_issuer / unparseable")
    end
    subgraph S2["2. Acceptance Clock, Holds & Storage"]
        D_ACC{"Listed Acceptance Trusted?: listed_is_trusted: ET date == filed & 06:00-22:00"}
        F_HDR[["Header Fetch -#gt; Date Bound: read_header_acceptance() -#gt; 23:59:59 ET"]]
        D_DATE{"Implausible Transaction Date?: implausible_txn_date_code (#lt;1934 #124; #gt;yr #124; #gt;acc&sig)"}
        DB_F4[("Append to fact_insider_txn: DATA tenant · no_update · txn_seq · 0054/0055/0224")]
        DB_HOLD[("Write to insider_txn_hold: form='4' · ON CONFLICT DO NOTHING · verbatim evidence")]
        HOLD_SCAN["Nightly Hold Scan & Page-Once: insider_hold_scan.py · PAGED_BUCKETS -#gt; notify"]
        HOLD_ADM[/"Steward Holds (/admin/insider-holds): suggest() · approve / dismiss / revoke -#gt; 0083"/]
    end
    subgraph S3["3. Form 4/A Ingest & Linking"]
        A1[["Fetch & Parse Unseen 4/A: reversed(todo) · parse_form4a() · forms/ cache"]]
        A2["Screen, Hold 4/A & Store: other-issuer · 4/A holds -#gt; insider_amendment"]
        A3["Link 4/A to Original Form 4: orig_date -#gt; txn_date · made_public_after · tie_break"]
        A4["Classify, Match & Void Read: classify() · match_rows() · void_reading()"]
        D_RES{"Needs Steward Review?: ambiguous #124; unresolved #124; void system:held"}
        DB_AM[("Write Link & System Decision: insider_amendment_link + _decision (no_update)")]
        A_REV{"Inside Review Line (Owed)?: changed signal rows vs review_line() / pinned dial"}
        A_SWEEP(["Nightly Pre-Loop Sweep: daily.py -#gt; run_amendment_sweep() (idempotent)"])
        A_ADM[/"Steward Panel (/admin/insider-amendments): apply / keep / add / link / undo-pick / revoke"/]
        A_HIST("Unresolved — Historical (Quiet): no live call / edition reads · originals stand")
    end
    subgraph S4["4. Read-Time Resolution Seam"]
        R_LOAD["PIT Load (Postgres / Mirror): load_inputs() / _resolution_inputs()"]
        R_AMEND["1. Compose Form 4/As: resolve_insider_rows() · compose_statements()"]
        R_HOLD["2. Resolve Held Rows: resolve_holds() (6-step · filing_night)"]
        R_JOINT["3. Collapse Joint Reports: collapse_joint_reports() (0054 evidence)"]
        R_XFER["4. Tag Internal Transfers: screen_internal_transfers() (0055 text)"]
        R_INST["Non-Common Instrument Screen: domain/insider_instrument.py::is_other_security() · keep-when-ambiguous"]
        R_PRIV["Private-Purchase Display Note: domain/insider_private_purchases.py::private_purchase_note() · txn_footnotes"]
    end
    subgraph S5["5. Detectors, Calls & Consumers"]
        DET_BUY(["Insider Conviction (Buy, Code P): signals/insider_conviction.py · CORE / FLIP"])
        DET_SELL(["Insider Sell Risk (Code S): signals/insider_sell.py · RISK_SIGNAL (grade=None)"])
        DET_ACT["13D Holder Screen (Roles): signals/activist_stake.py · reads_insider_roles"]
        DISP_FLOW[/"Display Insider Flow (30d/90d): signals/display/insider_flow.py · Cockpit Ins"/]
        ASM["Call Assembler (Key 1 + Risk): WARMS alone · ARMS w/ Key-2 · risk haircut"]
        UI_CALLS[/"Board, Cockpit, Editions, Notify & Replay: CallCard · key1='insider' (#1 precedence) · health pages"/]
        UI_TAPE[/"Scoreboard, Insider Buying, Filings & Ticker: overlays.py · insider_tracker · filings.py · insider_history_flag"/]
        REPAIR(["Repair & Backfill CLIs: backfill_accepted (--deep/--drift) · relink/rederive_amendments · repair_insider_{ownership,filer_text,trading_symbol,adr} · backfill_{aff10b5_1,insider_holds} · repair_impossible_txn_dates"])
    end

    T1 --> E1
    E1 --> E2
    E2 --> E3
    E3 --> D_ONB
    D_ONB -->|"Yes (windowed)"| P_ONB
    D_ONB -->|"No (full recent)"| D_SEEN
    P_ONB --> D_SEEN
    D_SEEN -->|"Yes"| SKIP_SEEN
    D_SEEN -->|"No (new)"| F_XML
    F_XML --> D_OTHER
    D_OTHER -->|"Yes (skip)"| SKIP_F4
    D_OTHER -->|"No (keep)"| D_ACC
    D_ACC -->|"No (drifted)"| F_HDR
    D_ACC -->|"Yes (trusted)"| D_DATE
    F_HDR --> D_DATE
    D_DATE -->|"No (plausible)"| DB_F4
    D_DATE -->|"Yes (held #3)"| DB_HOLD
    DB_HOLD --> HOLD_SCAN
    DB_HOLD --> HOLD_ADM
    DB_F4 -->|"after originals (full walk)"| A1
    DB_HOLD -.->|"held Form 4 rows"| A3
    A1 --> A2
    A2 --> A3
    A3 --> A4
    A4 --> DB_AM
    DB_AM -->|"link + sys"| D_RES
    D_RES -->|"Yes (review)"| A_REV
    D_RES -.->|"No (auto/inert)"| R_AMEND
    A_REV -->|"Yes (owed)"| A_ADM
    A_REV -->|"No (outside)"| A_HIST
    A_SWEEP -.->|"sweep"| DB_AM
    A_ADM -.->|"verdict / undo"| DB_AM
    DB_F4 --> R_LOAD
    DB_AM --> R_AMEND
    HOLD_ADM -.->|"holds + steward decisions"| R_HOLD
    R_LOAD --> R_AMEND
    R_AMEND --> R_HOLD
    R_HOLD --> R_JOINT
    R_JOINT --> R_XFER
    R_XFER --> R_INST
    R_XFER -.-> R_PRIV
    R_INST --> DET_BUY
    R_INST --> DET_SELL
    R_INST --> DISP_FLOW
    R_XFER -.->|"all-code roles"| DET_ACT
    R_PRIV -.-> UI_TAPE
    DET_BUY --> ASM
    DET_SELL --> ASM
    DET_ACT -.-> ASM
    ASM --> UI_CALLS
    DISP_FLOW --> UI_TAPE
    REPAIR -.-> DB_F4
```

## Steps

### 1. Triggers, Lineage & Form 4 Parse

Stage `S1`: pipeline/ingest_thesis.py::_form4_leg · fetch_ahead.py · ingest/edgar/form4.py

- `T1` Ingest Entry Points (Nightly | Onboarding | Promote | Backfill), trigger.
  Invokes `_form4_leg` per resolved basket member under the per-company advisory lock (`db/write_lock.py`), writing to shared `DATA_TENANT_ID` so multi-workspace companies ingest once.
  - Nightly pass (`pipeline/daily.py` -> `ingest_thesis.py`) runs Form 4 (originals + 4/A) first in its own isolated transaction; under `nightly_walk_once`, `WalkMemo` reuses a clean company walk across theses.
  - Cold-name onboarding (`pipeline/onboarding.py`) runs `form4` as one of the three `HISTORY_LEGS` (`form4`, `form8k`, `schedule13`) that gate `done`.
  - Fast-lane Workbench promote (`onboarding.plan_promote` + `routers/workbench.py`) launches `workbench/ingest_jobs.py::start_ingest_job` outside the nightly window when cold names `<= onboard_fast_lane_max`, `ingest_jobs.has_room`, and within user allowance (stewards exempt).
  - Predecessor backfill CLI (`pipeline/backfill_predecessor_filings.py`) runs `_form4_leg` under `repair_lock_or_exit` when `--apply` is passed.
  - Code: `backend/pipeline/ingest_thesis.py::_form4_leg`, `backend/pipeline/onboarding.py::HISTORY_LEGS`, `backend/db/write_lock.py::acquire_company_lock`, `backend/workbench/ingest_jobs.py::start_ingest_job`
  - Invariants: #11 Exact membership, #12 DATA tenant
- `E1` Resolve CIK Lineage (_filers(conn, sec) -> current + pred.), process.
  Enumerates every CIK in the security's lineage (current `security_master.cik` first, then standing successor-CIK adopts and confirmed predecessor links). Empty CIK returns `()` with zero fetches.
  - Builds `own = frozenset(cik10(x) for x in filers)` so a Form 4 filed about any CIK in the lineage is treated as this security's own history rather than an other-issuer filing.
  - Shares one `seen` accession set across all lineage CIKs so a filing listed under two CIKs stores once.
  - Code: `backend/pipeline/ingest_thesis.py::_filers`, `backend/securities/cik_lineage.py::predecessor_ciks`
  - Invariants: #9 Recall is sacred, #11 Exact membership
- `E2` Submissions & FetchAhead (CIK{10}.json + FetchAhead XML pool), external.
  Fetches `submissions/CIK{10}.json` (reused by 8-K, 13D/G, and filing-index legs). On live walks (`ingest_fetch_concurrency > 1`), `FetchAhead` prefetches submissions and unseen Form 4 / 4/A XML concurrently ahead of the serial writer.
  - `FetchAhead` plans up to `2 * workers` companies ahead on the writer connection, fans out each unseen XML document into its own thread-pool task, and hands outcomes via `ReplayingEdgar` (bytes up to 8 MiB in memory, overflow served from immutable `forms/` disk cache).
  - Every SEC HTTP call draws from the shared Postgres SEC budget (`ingest/sec_budget.py`). `ingest_fetch_concurrency = 1` or `--no-live` disables fetch-ahead (pure serial walk).
  - Reads `filings.recent` (~1,000 newest filings of all forms); older `filings.files[]` archive pages are only walked by `backfill_accepted --deep`.
  - Code: `backend/pipeline/fetch_ahead.py::FetchAhead`, `backend/ingest/edgar/submissions.py::fetch_submissions`, `backend/ingest/sec_budget.py`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `E3` Enumerate Form 4 & 4/A (form4_leg_filings(subs, filed_since)), process.
  Single enumeration helper shared verbatim by `_form4_filer` and `FetchAhead` so prefetch and serial ingest always read the exact same filing set.
  - Originals: exact form string `'4'` (`submissions.form4_filings`).
  - Amendments: exact form string `'4/A'` (`filings_of(subs, '4/A')`).
  - Extracts parallel arrays `{accession, primary_doc, filed, report_date, accepted}` from `filings.recent`.
  - Code: `backend/ingest/edgar/form4a.py::form4_leg_filings`, `backend/ingest/edgar/submissions.py::form4_filings`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `D_ONB` Onboarding Window Active? (filed_since set? (defer past cap; no 4/A)), decision.
  During a nightly pass, a cold name still queued, in progress, or failed in `security_onboarding` is either windowed (`filed_since` set, up to `onboard_nightly_max_names`) or deferred completely (`OnboardingWindow.defer=True` before the leg runs).
  - Deferred names past the nightly cap skip the lock, fetch-ahead, and every leg tonight; `pipeline/onboarding.py` loads full history outside the nightly window.
  - Windowed names read only recent Form 4s and skip Form 4/A completely until the full onboarding walk runs.
  - Code: `backend/domain/onboarding.py::OnboardingWindow`, `backend/pipeline/daily.py::_OnboardingPlan`, `backend/ingest/edgar/form4a.py::form4_leg_filings`
  - Invariants: #1 No lookahead
- `P_ONB` Filter Form 4s; Skip 4/A (filed_on_or_after() · amendments = []), process.
  Keeps Form 4s filed on or after `filed_since` (unparseable `filed` strings kept for recall #9) and returns `amendments = []` because a 4/A's original may predate the window and not be stored yet.
  - Once `pipeline/onboarding.py` completes the full walk, all historical originals land first, followed by all 4/As linked against them in order.
  - The thesis records `ingest_fresh = false` until onboarding finishes.
  - Code: `backend/ingest/edgar/submissions.py::filed_on_or_after`, `backend/ingest/edgar/form4a.py::form4_leg_filings`
  - Invariants: #9 Recall is sacred
- `D_SEEN` Form 4 Accession Already Seen? (existing_accessions (facts UNION form '4' holds)), decision.
  Checks `(tenant_id, security_id)` against `existing_accessions`, which unions stored `fact_insider_txn` accessions with `insider_txn_hold` (`form='4'`) accessions so a filing whose every row is held is read once, not every night.
  - Unseen accessions proceed to XML fetch and parse; seen accessions skip with 0 fetches and 0 appends.
  - Form 4/A holds (`form='4/A'`) are excluded here because 4/A uses its own `existing_amendment_accessions` set.
  - Code: `backend/ingest/edgar/form4.py::existing_accessions`
  - Invariants: #12 DATA tenant
- `SKIP_SEEN` Skip Already Handled (0 SEC fetches · 0 rows written), skip.
  Accession is already present in `fact_insider_txn` or `insider_txn_hold` (`form='4'`) for this `(tenant_id, security_id)`. Append-only tables never grow on re-runs.
  - Code: `backend/pipeline/ingest_thesis.py::_form4_filer`
- `F_XML` Fetch & Parse Form 4 XML (forms/{acc}/{doc} · parse_form4() (Table I)), external.
  Strips the `xsl.../` stylesheet prefix (`form4_doc_url`) to fetch raw XML into the immutable `forms/` cache and parses every `nonDerivativeTable/nonDerivativeTransaction` row under the first `<reportingOwner>` only.
  - Table I non-derivative transactions only (Table II derivatives ignored here); first `<reportingOwner>` only so joint filings never double-count inside one document.
  - Date prefix regex (`_ISO_DATE_PREFIX`) strips spurious trailing timezone/time suffixes (for example `2026-05-13-05:00`) while raising `ValueError` on genuinely malformed dates.
  - Tri-state `aff_10b5_1` (`True`/`False`/`None`, document-level; absence never coerces to `False`), issuer + owner CIK/name, per-txn `security_title`, `issuer_foreign_symbol`, and verbatim `issuer_trading_symbol`.
  - Ownership evidence (`direct_indirect`, `shares_owned_after`) for joint-report collapse, plus filer text (`ownership_nature`, `txn_footnotes`, `filing_natures` across Table I txns and holdings) for internal transfers and private-purchase notes.
  - Code: `backend/ingest/edgar/form4.py::parse_form4`, `backend/ingest/edgar/submissions.py::form4_doc_url`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `D_OTHER` Other Issuer or Parse Error? (other_issuer_cik != own | tolerable err), decision.
  Screens out filings where the basket member is the reporting owner of another company's stock (`other_issuer_cik` outside the lineage `own` set) and isolates per-filing fetch/parse faults (`ET.ParseError`, `ValueError`, `httpx.HTTPError`).
  - If `other_issuer_cik(xml, filer)` is in `own` (a predecessor/successor CIK in this security's lineage), it is kept as this security's own history.
  - Keep-when-unknown (invariant #9): missing member CIK or missing `issuerCik` keeps the filing.
  - Systemic faults (`CacheMiss` with live off, DB errors, missing User-Agent) are NOT tolerable and abort the leg cleanly.
  - Code: `backend/ingest/edgar/form4.py::other_issuer_cik`, `backend/pipeline/ingest_thesis.py::_tolerable_filing_error`
  - Invariants: #9 Recall is sacred
- `SKIP_F4` Skip Filing (Logged) (other_issuer / unparseable), skip.
  Records an `IngestSkip` (`FORM4_OTHER_ISSUER` or `FORM4_UNPARSEABLE`) and stores nothing. `known_skips` prints each `(kind, accession)` once while keeping counts.
  - An unparseable filing (for example pre-2004-06-30 SGML Form 4 or 404) is never marked seen, so future passes retry rather than silently dropping it.
  - Because `parse_form4` parses the entire XML before any insert, a failed filing leaves zero partial rows.
  - Code: `backend/ingest/skips.py`, `backend/pipeline/ingest_thesis.py::_form4_filer`
  - Invariants: #6 Explainability, #9 Recall is sacred

### 2. Acceptance Clock, Holds & Storage

Stage `S2`: ingest/edgar/acceptance.py · insider_txn_hold · fact_insider_txn

- `D_ACC` Listed Acceptance Trusted? (listed_is_trusted: ET date == filed & 06:00-22:00), decision.
  Validates EDGAR's listed `acceptanceDateTime` via `resolve_acceptance`. Form 3/4/5 filings have a 22:00 ET cutoff (Regulation S-T Rule 13(a)(4)), so a true Form 4 acceptance falls on `filed` within 06:00-22:00 ET.
  - No listed time -> stores `accepted = None` (`SOURCE_MISSING`, recall-safe #9; repaired by `backfill_accepted`).
  - Listed time with no `filed` date -> `SOURCE_UNCHECKED` (kept as given).
  - Listed time passing `listed_is_trusted` -> `SOURCE_LISTED`, 0 extra SEC fetches.
  - Code: `backend/ingest/edgar/acceptance.py::resolve_acceptance`, `backend/ingest/edgar/acceptance.py::listed_is_trusted`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `F_HDR` Header Fetch -> Date Bound (read_header_acceptance() -> 23:59:59 ET), external.
  When SEC's listed time drifts outside EDGAR hours or onto another day, fetches `<accession>-index-headers.html` into immutable `forms/` cache (`ACCEPTANCE-DATETIME` ET -> UTC), falling back to `filing_date_bound` (23:59:59 ET) if unreadable.
  - `SOURCE_HEADER`: parsed `ACCEPTANCE-DATETIME` from the filing's own header page via `EdgarClient` (global SEC budget, cached forever).
  - `SOURCE_BOUND`: `23:59:59 ET` on `filed` as UTC — never early, always on the filing's own night, and counted on `AcceptanceTally` (`acceptance_header` / `acceptance_bounded`).
  - Code: `backend/ingest/edgar/acceptance.py::read_header_acceptance`, `backend/ingest/edgar/acceptance.py::filing_date_bound`
  - Invariants: #1 No lookahead
- `D_DATE` Implausible Transaction Date? (implausible_txn_date_code (<1934 | >yr | >acc&sig)), decision.
  Evaluates each parsed non-derivative row (skipping rows with `txn_date is None`) via `filing_held_rows` -> `implausible_txn_date_code`. Rejection is per-row so one filer typo never blanks the filing's valid rows (invariant #9).
  - 1. `year_before_1934`: year < 1934 (Securities Exchange Act epoch; catches `0023`/`0024` typos while keeping valid 1993-2002 dates).
  - 2. `year_after_filing_year`: year > filing year encoded in accession `NNNNNNNNNN-YY-NNNNNN`.
  - 3. `after_filing`: `accepted` known AND `txn_date > market_date_of(accepted)` AND (`signature_date` absent OR `txn_date > last <signatureDate>` — honors filers in time zones ahead of New York).
  - Code: `backend/ingest/edgar/form4.py::implausible_txn_date_code`, `backend/ingest/edgar/form4.py::filing_held_rows`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `DB_F4` Append to fact_insider_txn (DATA tenant · no_update · txn_seq · 0054/0055/0224), store.
  Appends each plausible non-derivative transaction to `fact_insider_txn` (`valid_from = txn_date`, `recorded_at = now()`, filing-level `accepted`), protected by Postgres `BEFORE UPDATE` trigger `no_update`.
  - Natural key constraint: `(tenant_id, security_id, accession, insider_name, valid_from, txn_seq, recorded_at)` so dual-listed securities of one CIK store independently.
  - Columns include `aff_10b5_1`, `issuer_cik`, `issuer_name`, `rpt_owner_cik`, `security_title`, `issuer_foreign_symbol`, `issuer_trading_symbol`, `direct_indirect`, `shares_owned_after`, `ownership_nature`, `txn_footnotes`, `filing_natures`.
  - Public clock (`db/public_clock.py`): on history views, every version of a fact shares the newest non-null `accepted` across its versions (fallback `min(recorded_at)` on serve; excluded and counted on public backtest export).
  - Code: `backend/ingest/edgar/form4.py::ingest_form4`, `backend/db/migrations/0037_insider_natural_key_security_id.sql`, `backend/db/public_clock.py`
  - Invariants: #1 No lookahead, #6 Explainability, #12 DATA tenant
- `DB_HOLD` Write to insider_txn_hold (form='4' · ON CONFLICT DO NOTHING · verbatim evidence), store.
  Writes each refused transaction once into `insider_txn_hold` (`no_update`, unique on `(tenant_id, security_id, accession, txn_seq, form)`) in the same transaction as the filing's good rows. No corrected date is invented (invariant #3).
  - Stores full parsed `row` JSON plus `txn_date_as_filed`, `period_of_report_as_filed`, last `signature_date_as_filed`, `filed`, `accepted`, and `reason` code.
  - Prints one full diagnostic line and increments `form4_txn_rejected` only when the insert is new (`RETURNING id`).
  - Wait-free idempotency: `existing_accessions` includes `form='4'` holds so an all-held filing is read once.
  - Code: `backend/ingest/edgar/form4.py::write_hold`, `backend/db/migrations/0082_insider_txn_hold.sql`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #12 DATA tenant
- `HOLD_SCAN` Nightly Hold Scan & Page-Once (insider_hold_scan.py · PAGED_BUCKETS -> notify), process.
  Reads `insider_txn_hold` whole on a read-only connection after the thesis loop, classifies every row with the read's own `hold_state` ladder, and pages ONCE per new uncounted row (`owed` or `amendment_row`).
  - Diffs full inventory keys against the newest live, finished pass's `insider_holds.keys` baseline.
  - New rows placed by rule (`placed_by_rule`) or corrected by a Form 4/A (`filer_corrected`) stay quiet counts (invariant #7).
  - Data flag `INSIDER_HOLD_OWED` (wire kind `'insider_row_held'`) is derived on read by `pipeline/data_flags.py::held_rows_flag` from `domain.insider_holds.hold_states` — `run_hold_scan` is strictly read-only and never writes flags.
  - Code: `backend/pipeline/insider_hold_scan.py::run_hold_scan`, `backend/domain/insider_holds.py::PAGED_BUCKETS`, `backend/pipeline/data_flags.py::held_rows_flag`
  - Invariants: #6 Explainability, #7 Inverse loudness
- `HOLD_ADM` Steward Holds (/admin/insider-holds) (suggest() · approve / dismiss / revoke -> 0083), ui.
  Steward-only queue (`require_super_admin`, DATA tenant) showing all 6 hold buckets, deterministic date suggestions (`suggest`: footnote, sibling row, `periodOfReport`, balance chain, arithmetic, peer filings), and append-only decisions in `insider_txn_hold_decision`.
  - Routes: `GET /admin/insider-holds`, `POST /{hold_id}/approve` (ratifies a valid date <= filing market date), `POST /{hold_id}/dismiss`, `POST /decisions/{decision_id}/revoke` (exact Undo, WB#1).
  - Suggestions never apply automatically (invariant #10); omitting `ratified_date` on approve works only when `suggestion.agrees` is true (`ALPHADECK_INSIDER_HOLD_ONE_ROW_POR_AGREES` controls whether a single-row `period_of_report_one_row` fallback counts as `agrees=True`).
  - Every decision is append-only (`no_update`, single-revoke trigger) and counts from `recorded_at` on the public clock (never rewrites past nights).
  - Code: `backend/app/routers/admin_insider_holds.py`, `backend/domain/insider_holds.py::suggest`, `backend/db/migrations/0083_insider_txn_hold_decision.sql`
  - Invariants: #1 No lookahead, #10 Person decides, WB#1 Reversibility

### 3. Form 4/A Ingest & Linking

Stage `S3`: ingest/edgar/form4a.py · domain/insider_amendments.py · daily.py sweep

- `A1` Fetch & Parse Unseen 4/A (reversed(todo) · parse_form4a() · forms/ cache), external.
  Runs in `_form4_filer` right after the Form 4 originals loop (skipped while `filed_since` onboarding window is active) so same-night originals and amendments link immediately.
  - Skips accessions already in `insider_amendment` (`existing_amendment_accessions`), walks oldest-first (`reversed(todo)`) so amendments of amendments link in filing order.
  - `parse_form4a` reuses `parse_form4` for Table I rows and adds EVERY `<reportingOwner>`, `dateOfOriginalSubmission`, `periodOfReport`, `remarks`, `footnotes`, and `derivative_count` (Table II count, display only).
  - Resolves 4/A acceptance through the same `resolve_filing_acceptance` clock (listed -> header -> bound).
  - Code: `backend/ingest/edgar/form4a.py::ingest_amendments`, `backend/ingest/edgar/form4a.py::parse_form4a`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `A2` Screen, Hold 4/A & Store (other-issuer · 4/A holds -> insider_amendment), process.
  Applies the other-issuer screen (against the current loop's single `filer` CIK rather than the full `own` lineage set) and per-row sanity bound (`filing_held_rows`) before storing good rows as filed in `insider_amendment` — never in `fact_insider_txn`.
  - Never writes to `fact_insider_txn` because `accession` is in its natural key: storing there would double-count clerical 4/As and leave zero-row voids powerless.
  - Refused 4/A rows stay out of `insider_amendment.rows` and write once to `insider_txn_hold` with `form='4/A'` (bucket `amendment_row`; applying held 4/A rows is not built, paged once).
  - Code: `backend/ingest/edgar/form4a.py::ingest_form4a`, `backend/db/migrations/0050_insider_amendments.sql`
  - Invariants: #3 Deterministic triggers, #12 DATA tenant
- `A3` Link 4/A to Original Form 4 (orig_date -> txn_date · made_public_after · tie_break), process.
  Deterministic 2-step cascade (`_cascade`) over full stored Form 4 rows PLUS held Form 4 rows (`stored_rows_by_accession` -> `with_held_rows`), refusing any candidate made public after the amendment.
  - Step 1 (`orig_date_owner`): owner's Form 4 filed on `dateOfOriginalSubmission` (1 -> link; >1 identical Table I -> `DUPLICATES`, earliest kept, rest voided; >1 differing -> tie-break).
  - Step 2 (`owner_txn_date`): fallback to same owner's Form 4 sharing the most transaction dates.
  - Guards: `made_public_after` (using `trusted_listed` from the same submissions index, fallback filing dates) rejects future candidates; `row_tie_break` settles ambiguous sets when exactly one candidate holds an exact-shape match; else `AMBIGUOUS` or `NO_ROWS` / `UNLINKED`.
  - Code: `backend/domain/insider_amendments.py::_cascade`, `backend/domain/insider_amendments.py::made_public_after`, `backend/domain/insider_amendments.py::row_tie_break`, `backend/ingest/edgar/form4a.py::stored_rows_by_accession`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #9 Recall is sacred
- `A4` Classify, Match & Void Read (classify() · match_rows() · void_reading()), process.
  Classifies Table I diffs into 12 dispositions (`no_rows`, `clerical`, `field_change`, `unlinked`, `correction`, `void`, `duplicates`, `partial`, `consolidation`, `addition`, `restatement`, `ambiguous`) and computes row-level replacement keys.
  - `match_rows` (for `partial`, `consolidation`, `addition`, `restatement`, `field_change`): pairs held original rows first (no date), then exact shapes (identical, price fix, recode, date fix), subset sums (consolidation/split), then share fix. Leftovers of same owner+code use `FIX_PHRASES` vs `ADD_PHRASES` (else unresolved).
  - `void_reading` (zero-row 4/A): `RETRACTION_PHRASES` + single signal-code original -> `retract` (apply); no retraction words -> `no_retraction` (`keep`, original stands); retraction + multiple rows (or a single non-signal row such as code `A`) -> `held` (`system:held` `keep`, routed to `owed` or `historical`).
  - Rule 2b (`sole_match` / `system_pick`): for an `AMBIGUOUS` link, if every 4/A row matches 1:1 by shares+price (same owner) on exactly one candidate, produces a `SystemPick`.
  - Code: `backend/domain/insider_amendments.py::classify`, `backend/domain/insider_amendments.py::match_rows`, `backend/domain/insider_amendments.py::void_reading`, `backend/domain/insider_amendments.py::system_pick`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `D_RES` Needs Steward Review? (ambiguous | unresolved | void system:held), decision.
  After `DB_AM` stores `insider_amendment_link` (and any `system:*` decision, including `system:held`), checks whether the amendment is settled/inert or requires steward review (`review_bucket`).
  - Settled or inert (`auto / inert`): definite original with settled `match_rows` or `void_reading` (`retract` / `no_retraction`), ambiguous link settled by `system_pick` (`system:sole-match`), or inert disposition (`no_rows`, `clerical`, `unlinked`).
  - Needs review (`Yes`): unsettled `AMBIGUOUS` link, `match_rows` with signal-code conflicts (`unresolved`), or `void_reading == held` (which already wrote a `system:held` `keep` decision in `DB_AM`).
  - Code: `backend/domain/insider_amendments.py::system_resolution`, `backend/domain/insider_amendments.py::review_bucket`, `backend/ingest/edgar/form4a.py::write_link`
  - Invariants: #3 Deterministic triggers, #10 Person decides
- `DB_AM` Write Link & System Decision (insider_amendment_link + _decision (no_update)), store.
  Every linked 4/A (auto-resolved, inert, ambiguous, unresolved, or held void) appends `insider_amendment_link` at ingest; resolvable 4/As and `system:held` voids also append `insider_amendment_decision` at the same `recorded_at` with `replaced_rows`.
  - System bases: `system:filer-correction`, `system:no-signal-effect`, `system:no-retraction`, `system:held`, and `system:sole-match` (`write_pick` writes both `link` and resolution decisions).
  - Every system decision is undoable: a steward verdict stands over it without deleting it, and revoking the steward verdict restores the system decision (WB#1).
  - Public clock (`db/public_clock.py`): amendment, link, and `system:*` decisions count from the 4/A's SEC `accepted`; steward decisions count from `recorded_at`.
  - Code: `backend/ingest/edgar/form4a.py::write_link`, `backend/db/migrations/0050_insider_amendments.sql`, `backend/db/migrations/0053_insider_amendment_replaced_rows.sql`
  - Invariants: #1 No lookahead, #12 DATA tenant, WB#1 Reversibility
- `A_REV` Inside Review Line (Owed)? (changed signal rows vs review_line() / pinned dial), decision.
  Checks whether an unresolvable amendment (`ambiguous`, `unresolved`, or `held` void) touches a buy/sell row that a live call or published edition page can still read (`review_line`).
  - Derived per signal code from `min(asof, first_edition_night) - horizons[code]` (using `signals.horizons.insider_signal_codes`, or flat `asof - insider_amendment_review_horizon_days` when pinned).
  - Inside the line (or already steward-linked / steward-undone, stored under `operator:*` basis strings) -> `owed` (loud, urgency-sorted with in-window items first).
  - Outside the line -> `historical` (quiet, never paged, originals stand).
  - Code: `backend/domain/insider_amendments.py::review_line`, `backend/domain/insider_amendments.py::review_bucket`
  - Invariants: #7 Inverse loudness, #9 Recall is sacred
- `A_SWEEP` Nightly Pre-Loop Sweep (daily.py -> run_amendment_sweep() (idempotent)), trigger.
  Runs in `pipeline/daily.py` BEFORE the per-thesis loop on live passes (`insider_amendment_repo.sweep`) to resolve any legacy undecided pending links or sole-match picks before tonight's calls compute.
  - Acts ONLY on amendments with zero decision history (`ever_decided` is false): never overwrites a steward verdict, link, or Undo.
  - Stamps `recorded_at = now()`; fails open on error (logged loud, pass continues); skipped on `--no-live`.
  - Code: `backend/pipeline/insider_amendment_scan.py::run_amendment_sweep`, `backend/repositories/insider_amendment_repo.py::sweep`
  - Invariants: #1 No lookahead, #10 Person decides
- `A_ADM` Steward Panel (/admin/insider-amendments) (apply / keep / add / link / undo-pick / revoke), ui.
  Mounted with `require_super_admin`. Nightly `run_amendment_scan` pages ONCE per newly owed item (always naming every in-window item). Steward actions append decisions in `insider_amendment_decision` with exact Undo.
  - Routes: `GET /admin/insider-amendments`, `POST /{sid}/{acc}/apply` (whole replace), `/keep` (original stands; Undo of system apply), `/add` (`replaced_rows=[]`, `operator:add`), `/link` (pick candidate), `/undo-pick` (revoke rule 2b pick + verdict), `POST /decisions/{id}/revoke`.
  - Pending `void` / `duplicates` suppress their targets while awaiting decision; pending `partial` / `addition` / `consolidation` / `restatement` / `field_change` carry no provisional suppression.
  - Code: `backend/app/routers/admin_insider_amendments.py`, `backend/pipeline/insider_amendment_scan.py::run_amendment_scan`
  - Invariants: #7 Inverse loudness, #10 Person decides, WB#1 Reversibility
- `A_HIST` Unresolved — Historical (Quiet) (no live call / edition reads · originals stand), skip.
  Kept visible and grayed in the Admin panel's `historical` list (still linkable/decidable by a steward) without paging the nightly report.
  - Originals remain untouched on the tape; a historical backtest still sees the honest unresolved state.
  - Code: `backend/domain/insider_amendments.py::review_bucket`
  - Invariants: #7 Inverse loudness, WB#2 Keep it visible

### 4. Read-Time Resolution Seam

Stage `S4`: ResolutionInputs.resolve (Postgres & Replay parity) · instrument & private notes

- `R_LOAD` PIT Load (Postgres / Mirror) (load_inputs() / _resolution_inputs()), process.
  Both Postgres (`db/insider_resolution.py::load_inputs`) and the DuckDB replay mirror (`replay/pit.py::_resolution_inputs`) load the exact same 6 DATA-tenant inputs gated by `known_at` (`record` clock live; `public` clock on history/replay).
  - Loads: `insider_amendment`, `insider_amendment_link`, `insider_amendment_decision`, CIK lineage (`security_master.cik` UNION `STANDING_PREDECESSOR_SQL`), `insider_txn_hold` (`form='4'`, with resolved filing acceptance via `hold_accepted_sql`), and `insider_txn_hold_decision` (`form='4'`).
  - Hands them with raw as-of `fact_insider_txn` rows into ONE pure seam: `ResolutionInputs.resolve(sid, rows, asof=..., lower=...)`.
  - Code: `backend/db/insider_resolution.py::load_inputs`, `backend/replay/pit.py::_resolution_inputs`, `backend/domain/insider_amendments.py::ResolutionInputs.resolve`
  - Invariants: #1 No lookahead, #12 DATA tenant, #13 Pure & deterministic
- `R_AMEND` 1. Compose Form 4/As (resolve_insider_rows() · compose_statements()), process.
  Computes `effective_states` from newest links and standing decisions, suppresses withdrawn accessions and matched `replaced_rows`, composes emitting 4/As per original in SEC-acceptance order (`statement_order`), and screens legacy other-issuer rows.
  - `compose_statements`: a whole replacement supersedes the original and all earlier 4/As; a row-level 4/A drops earlier 4/As named by `SUPERSEDE_PHRASES` and replaces earlier 4/A rows sharing replaced originals via `match_rows`.
  - Emitted 4/A rows carry `amends_accession` provenance and obey the caller's `[lower, asof]` bounds.
  - Read-time other-issuer screen drops legacy rows whose `issuer_cik` is outside `own_ciks` (undone CIK adopts leave the read automatically).
  - Code: `backend/domain/insider_amendments.py::resolve_insider_rows`, `backend/domain/insider_amendments.py::compose_statements`
  - Invariants: #1 No lookahead, #6 Explainability, #13 Pure & deterministic
- `R_HOLD` 2. Resolve Held Rows (resolve_holds() (6-step · filing_night)), process.
  Resolves every visible Form 4 hold (`form='4'`) through the 6-step priority ladder (`hold_state`) so on-time held rows count from their filing night, steward decisions take precedence, and filer amendments never double-count.
  - 1. Drop any legacy stored `fact_insider_txn` row that now has a Form 4 hold (same security, accession, `txn_seq`).
  - 2. Filing withdrawn/duplicate or row key in `suppression_of(states)` -> suppressed (`filer_corrected`).
  - 3. Visible applied 4/A emitting for that filing carries the same `(owner, txn_code, shares, price)` -> suppressed (`filer_corrected`).
  - 4. Newest standing steward decision: `approve` emits at `ratified_date` (`date_basis='ratified'`); `dismiss` omits.
  - 5. Placement rule: known resolved `accepted` + readable possible `periodOfReport` with `0 <= lag <= insider_hold_on_time_days` -> emits at `edgar_night(accepted)` (`date_basis='filing_night'`; trade-day price screens skip it).
  - 6. Otherwise late/unplaceable -> omitted (`owed`, waits for steward).
  - Code: `backend/domain/insider_holds.py::resolve_holds`, `backend/domain/insider_holds.py::hold_state`, `backend/domain/insider_holds.py::placement_night`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability
- `R_JOINT` 3. Collapse Joint Reports (collapse_joint_reports() (0054 evidence)), process.
  Counts a single trade reported across separate Form 4s (fund/partner, spouse, family trust) once, using `direct_indirect` and `shares_owned_after` ownership evidence.
  - Groups identical `(valid_from, txn_code, shares, price, shares_owned_after)` across `>= 2` owners and `>= 2` filings; NEVER merges two `D` (direct) owners.
  - Union-find links filings via non-trivial post-trade balance fingerprints (`after != 0` and `after != shares`); zero/exact-share balances collapse only if already linked.
  - Survivor: the `D` row if present, else earliest `accepted` indirect owner per owner-set. Attaches `joint_reporters`, `joint_accessions`, and `joint_roles` (so seniority is preserved). Missing evidence -> never collapses (invariant #9).
  - Code: `backend/domain/insider_joint_reports.py::collapse_joint_reports`, `backend/domain/insider_joint_reports.py::filing_links`
  - Invariants: #6 Explainability, #9 Recall is sacred, #13 Pure & deterministic
- `R_XFER` 4. Tag Internal Transfers (screen_internal_transfers() (0055 text)), process.
  Detects code-`P` and code-`S` pairs sharing `(valid_from, shares, price)` between linked filers using pre-collapse evidence and TAGS them (`INTERNAL_TRANSFER`) without dropping them (WB#2).
  - 3 deterministic link proofs (pair-local filings only): `same_filer` (shared owner CIK/name), `shared_holding` (joint-report union-find fingerprint), `named_holding` (`filing_natures` names the counterparty owner).
  - Maximum bipartite matching pairs each linked buy with one sale (direct legs first); indirect leftovers holding-linked to a paired leg tag as `co_report=True`.
  - Unrelated private purchases (for example director buying from founder) are NOT linked and stay real conviction.
  - Code: `backend/domain/insider_internal_transfers.py::screen_internal_transfers`, `backend/domain/insider_internal_transfers.py::names_owner`
  - Invariants: #6 Explainability, #9 Recall is sacred, WB#2 Keep it visible
- `R_INST` Non-Common Instrument Screen (domain/insider_instrument.py::is_other_security() · keep-when-ambiguous), process.
  Pure domain predicate shared by `insider_conviction`, `insider_sell`, `insider_flow_90d`, and Scoreboard overlays to exclude preferred stock, notes, debentures, bonds, warrants, rights, and SPAC units from common-stock totals while keeping rows visible (WB#2).
  - Parses `security_title` head (lowercased, parentheses removed, cut at connectives like `'convertible into'`, `'representing'`, `'with'`).
  - Screens only on positive non-common match with no common word; depositary heads check full title; SPAC units require warrant/right in full title.
  - NULL or ambiguous titles (`Common Stock Warrants`, `Class A Common Stock`, `Ordinary Shares`) stay kept (invariant #9).
  - Code: `backend/domain/insider_instrument.py::is_other_security`, `backend/domain/insider_instrument.py::is_non_common_title`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred, WB#2 Keep it visible
- `R_PRIV` Private-Purchase Display Note (domain/insider_private_purchases.py::private_purchase_note() · txn_footnotes), process.
  Reads `txn_footnotes` on non-transfer code-`P` buys for Scoreboard Event Ledger display ONLY (never screens calls or changes scores).
  - Matches `PRIVATE_PHRASES` (`private purchase`, `privately negotiated`, `stock purchase agreement`, `purchased ... from <party>`) while excluding `NOT_PRIVATE` (`open market`, `public offering`, `IPO`, `ESPP`, `dividend reinvestment`, `401(k)`).
  - Grounds counterparty only when named AND matching a same-day seller on the tape or `'the issuer'`; ships verbatim located passage (invariant #6).
  - Code: `backend/domain/insider_private_purchases.py::private_purchase_note`
  - Invariants: #3 Deterministic triggers, #6 Explainability

### 5. Detectors, Calls & Consumers

Stage `S5`: insider_conviction · insider_sell · activist_stake · display · repair CLIs

- `DET_BUY` Insider Conviction (Buy, Code P) (signals/insider_conviction.py · CORE / FLIP), event.
  Detects open-market code-`P` purchase clusters (`ENTRY_TRIGGER`, `Kind.INSIDER`). Walks distinct buy anchors newest-to-oldest, picking CORE over FLIP then newest anchor, and stamps the event clock at the latest filing's public night (`_public_night`).
  - Screens out: `is_internal_transfer`, `is_other_security`, `_is_issuer_self`, `_is_foreign_ordinary`, `usd > insider_max_plausible_txn_usd`, split-scaled price below day low (`insider_offmarket_below_low_frac`) or above day high (`insider_offmarket_above_high_frac`), and planned buys if `insider_10b5_1_buy_weight == 0` (scales $ otherwise).
  - Trade-day low/high screens skip `is_filing_night` held rows so filing-night rows are not judged against the wrong day's bar.
  - CORE requires senior role (`roles_of` incl. joint co-reporters) plus either `>= insider_core_min_distinct` & `>= insider_core_min_usd` or single buy `>= insider_strong_single_usd`. Names every set-aside, joint report, and filing-night row in label & provenance (invariant #6).
  - Code: `backend/signals/insider_conviction.py::detect`, `backend/signals/insider_conviction.py::score`, `backend/signals/insider_conviction.py::_public_night`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability
- `DET_SELL` Insider Sell Risk (Code S) (signals/insider_sell.py · RISK_SIGNAL (grade=None)), event.
  Detects clustered discretionary code-`S` sales (`RISK_SIGNAL`, `Kind.INSIDER_SELL`, gated by `insider_sell_enabled`). Score is capped at `insider_sell_max_score` (below `risk_block_severity`), so it haircuts setup strength and feeds the counter-case without ever withholding an arm.
  - Ordered deterministic screens (`_screen`): `implausible` -> `foreign` -> `other_security` -> `self` -> `internal_transfer` -> split-scaled `below_low` (skipped for `is_filing_night` rows) -> `planned` (`aff_10b5_1 is True`; `None` unknown is kept).
  - Walks distinct kept-sale anchors newest-to-oldest within `insider_sell_liveness_days`, requiring `insider_sell_min_usd`, `insider_sell_min_distinct`, and `insider_sell_require_senior` (`roles_of`).
  - Names every screened bucket and joint report in label and provenance detail (invariant #6).
  - Code: `backend/signals/insider_sell.py::detect`, `backend/signals/insider_sell.py::score`, `backend/signals/insider_sell.py::_screen`
  - Invariants: #3 Deterministic triggers, #5 Advisory only, #6 Explainability
- `DET_ACT` 13D Holder Screen (Roles) (signals/activist_stake.py · reads_insider_roles), process.
  When `activist_affiliate_screen` is on, `signals/activist_stake.py` reads resolved Form 4 rows across ALL transaction codes (`reads_insider_roles=True`) to label officer/director 13D filers as `'insider'` instead of outside activists.
  - Matches 13D `filer_cik` against Form 4 `rpt_owner_cik` whose `insider_role` matches `activist_insider_role_keywords` within `activist_insider_lookback_days` prior (or after, once public).
  - Bare `'10% owner'` roles do not trigger the screen; screened 13Ds stay visible and grayed (WB#2).
  - Code: `backend/signals/activist_stake.py::holder_screen`, `backend/signals/activist_stake.py::DETECTOR`
  - Invariants: #1 No lookahead, #9 Recall is sacred, WB#2 Keep it visible
- `DISP_FLOW` Display Insider Flow (30d/90d) (signals/display/insider_flow.py · Cockpit Ins), ui.
  Computes trailing 90-day open-market buy/sell flow and 30-day buy sub-window (`insider_flow_90d`) for Cockpit `Ins 30d / Ins 90d` columns, plus per-buy `character` attribution (`BUY_SCREEN_CHARACTERS`) for Scoreboard overlays.
  - Sets aside `internal_transfer`, `other_security` (both sides), and off-market buys (`implausible`, split-scaled `below_low`, `above_high`); deliberately leaves `self_filing` and `foreign_ordinary` counted in flow totals while labeling their character.
  - Declares unbounded `fact_insider_txn: None` horizon so zero-ingested renders absent rather than zero.
  - Code: `backend/signals/display/insider_flow.py::compute`, `backend/signals/display/insider_flow.py::_screen`
  - Invariants: #6 Explainability, #9 Recall is sacred
- `ASM` Call Assembler (Key 1 + Risk) (WARMS alone · ARMS w/ Key-2 · risk haircut), process.
  Pure, deterministic call assembly (invariant #13). `Kind.INSIDER` is in `conviction_kinds` and `own_conviction_kinds` (WARMS alone, ARMS with Key-2 breakout); `Kind.INSIDER_SELL` feeds the counter-case and setup-strength haircut.
  - Advisory only (invariant #5): `INSIDER_SELL` score ceiling sits below `risk_block_severity`, so discretionary selling never withholds an arm.
  - `exit_by` and liveness anchor on `event_date` (the buy cluster's latest filing night).
  - Code: `backend/calls/assembler.py`, `backend/domain/config.py::CallConfig.conviction_kinds`
  - Invariants: #4 Opinionated on timing, #5 Advisory only, #7 Inverse loudness, #13 Pure & deterministic
- `UI_CALLS` Board, Cockpit, Editions, Notify & Replay (CallCard · key1='insider' (#1 precedence) · health pages), ui.
  Surfaces live and edition CallCards, armed-name notifications (`'insider buy'`), benign health pages for newly owed 4/As and newly held uncounted rows, and backtest Key-1 attribution (`replay/key1.py`, `'insider'` has #1 precedence).
  - Notifications (`notify/__init__.py`) formats armed labels plus page-once lines for `insider_amendments_new` and `insider_holds_new`.
  - Replay export (`replay/export.py`) exports `fact_insider_txn` (ordered by `(recorded_at, id)` on `clock='record'` and by partition + public clock on `clock='public'`) plus all 6 aux tables (`insider_amendment*`, `insider_txn_hold*` in `(recorded_at, id)` order, and `security_cik` in `ORDER BY 1, 2`).
  - Code: `backend/replay/key1.py::trigger_source`, `backend/notify/__init__.py`, `backend/replay/export.py`
  - Invariants: #6 Explainability, #7 Inverse loudness
- `UI_TAPE` Scoreboard, Insider Buying, Filings & Ticker (overlays.py · insider_tracker · filings.py · insider_history_flag), ui.
  Reads the resolved Form 4/4A tape directly for charts, ledgers, and research pages — showing screened rows grayed and labeled (WB#2) alongside private-purchase notes and steward history flags.
  - Scoreboard overlays (`scoreboard/overlays.py::episode_insider_overlays` -> `episode_insider_buys`/`sells`): tags buy/sell characters (`BUY_SCREEN_CHARACTERS`, `SELL_SCREEN_BUCKETS`), `transfer_with`, `disclosed`, `ingested`, and buy-side `private_passage`/`private_counterparty` (does not emit `date_basis`).
  - Filings reader (`dashboards/filings.py`) & Insider Buying (`dashboards/insider_tracker.py`): groups Form 4s by accession, folds 4/As, applies steward tracking-stock cutoff flag (`domain/insider_history_flag.py`, `/admin/insider-history-flags`).
  - Code: `backend/scoreboard/overlays.py::episode_insider_overlays`, `backend/dashboards/filings.py`, `backend/dashboards/insider_tracker.py`, `backend/domain/insider_history_flag.py`
  - Invariants: #6 Explainability, #9 Recall is sacred, WB#2 Keep it visible
- `REPAIR` Repair & Backfill CLIs (backfill_accepted (--deep/--drift) · relink/rederive_amendments · repair_insider_{ownership,filer_text,trading_symbol,adr} · backfill_{aff10b5_1,insider_holds} · repair_impossible_txn_dates), trigger.
  Operator-run maintenance CLIs. Every CLI is dry-run by default; `--apply` (or `--execute` on `backfill_accepted` and `backfill_aff10b5_1`) takes the repair lock (`pipeline/run_lock.py`, exit 75 if busy), writes a `data_repair` journal row, and stamps `security_change` where reads shift.
  - Append-only re-version CLIs (re-parse cached `forms/` XML or submissions JSON, never `UPDATE`): `backfill_accepted` (`--execute`, `--deep`, `--drift`), `backfill_aff10b5_1` (`--execute`), `repair_adr_insider_misattribution`, `repair_insider_ownership` (0054), `repair_insider_filer_text` (0055), `repair_insider_trading_symbol` (narrow backfill of missing `security_title` 0041 where a title screen fires, carrying `issuer_trading_symbol` 0224 along).
  - Amendment & hold maintenance: `relink_amendments` (3 rules: `made-public-after`, `row-tie-break`, `sees-held-rows`), `rederive_amendment_matches` (row-level `replaced_rows`), `backfill_insider_holds` (cache-only hold backfill into `insider_txn_hold`), `backfill_predecessor_filings`.
  - Hard-delete exception: `repair_impossible_txn_dates` (requires explicit `DATABASE_URL`) deletes legacy pre-0082 `<1934` / `>filing_year` rows from `fact_insider_txn` (never deletes after-filing rows).
  - Code: `backend/pipeline/backfill_accepted.py`, `backend/pipeline/relink_amendments.py`, `backend/pipeline/rederive_amendment_matches.py`, `backend/pipeline/repair_insider_ownership.py`, `backend/pipeline/repair_insider_filer_text.py`, `backend/pipeline/repair_insider_trading_symbol.py`, `backend/pipeline/backfill_aff10b5_1.py`, `backend/pipeline/backfill_insider_holds.py`, `backend/pipeline/repair_impossible_txn_dates.py`, `backend/pipeline/repair_adr_insider_misattribution.py`
  - Invariants: #1 No lookahead, #3 Deterministic triggers

## Data extracted

| Source | Raw field | Stored column | Rules and notes | Node |
|---|---|---|---|---|
| submissions/CIK<10>.json | form, accessionNumber, primaryDocument, filingDate | accession (key); filed (holds/4/A) | Exact matches `'4'` and `'4/A'`. `filed` is hold/4/A evidence and acceptance-clock check (not a column on `fact_insider_txn`). | `E3` |
| submissions JSON / *-index-headers.html | acceptanceDateTime / ACCEPTANCE-DATETIME | accepted (timestamptz) | Validated via `resolve_acceptance` (06:00-22:00 ET on `filed`, else cached header, else 23:59:59 ET bound). Public clock for history views and buy-cluster `_public_night`. | `D_ACC` |
| Form 4 XML (first reportingOwner) | rptOwnerName, rptOwnerCik, reportingOwnerRelationship | insider_name, rpt_owner_cik, insider_role | First `<reportingOwner>` only on Form 4 (all owners stored on `insider_amendment.owners`). Role prefers `officerTitle`, else flags (`Director`, `Officer`, `10% owner`). | `F_XML` |
| Form 4 XML (issuer) | issuerCik, issuerName, issuerForeignTradingSymbol, issuerTradingSymbol | issuer_cik, issuer_name, issuer_foreign_symbol, issuer_trading_symbol | Powers other-issuer screen, issuer-self screen, ADR foreign-ordinary screen; `issuer_trading_symbol` recorded verbatim (not screened). | `F_XML` |
| Form 4 XML (document root) | aff10b5One | aff_10b5_1 (tri-state bool) | `True` = planned, `False` = clear, `None` = absent/unknown (never coerced to `False`). Screened on sell side; optional weight on buy side. | `F_XML` |
| Form 4 XML (Table I nonDerivativeTransaction) | transactionCode, transactionDate, transactionShares, transactionPricePerShare, securityTitle | txn_code, valid_from, shares, price, usd, txn_seq, security_title | Table I only; `txn_seq` = 0-based position in filing. `_ISO_DATE_PREFIX` strips trailing tz offsets; `security_title` powers non-common and ADR screens. | `F_XML` |
| Form 4 XML (ownership evidence) | directOrIndirectOwnership, sharesOwnedFollowingTransaction | direct_indirect ('D'/'I'), shares_owned_after | Required evidence for `collapse_joint_reports`; malformed or missing values stay `None` (never merge). | `R_JOINT` |
| Form 4 XML (filer text) | natureOfOwnership, cited footnoteId texts, all Table I indirect natures | ownership_nature, txn_footnotes, filing_natures | `filing_natures` spans Table I transactions AND holdings for internal-transfer linking; `txn_footnotes` feeds `private_purchase_note`. | `R_XFER` |
| Form 4 / 4/A XML (held rows) | transactionDate text, periodOfReport, last signatureDate | insider_txn_hold (row JSON, *_as_filed, reason) | Written verbatim when `implausible_txn_date_code` fires; no date is invented (invariant #3). | `DB_HOLD` |
| Form 4/A XML | dateOfOriginalSubmission, periodOfReport, remarks, footnotes, all owners, derivativeTable count | insider_amendment.* | Stored separately as filed; drives 2-step linker, `FIX`/`ADD`/`RETRACTION`/`SUPERSEDE` phrase readings, and steward evidence. | `A1` |
| Deliberately excluded from facts | derivativeTable (Table II) on Form 4; co-owners on Form 4 | (not stored in fact_insider_txn) | Ignored. Options/RSUs/derivatives are excluded from Table I conviction totals; co-owners are omitted on Form 4 to avoid intra-filing double-counting. | `F_XML` |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob | Node |
|---|---|---|---|---|---|
| Ingest | Onboarding window / defer | Cold name onboarding during nightly pass | Windowed to `filed_since` with 4/A skipped, or deferred completely past cap | Settings.onboard_nightly_window_days, onboard_nightly_max_names | `D_ONB` |
| Ingest | Incremental accession skip | Accession in `fact_insider_txn` or `insider_txn_hold` (`form='4'`) | Skip with 0 fetches and 0 writes (`existing_amendment_accessions` for 4/A) | — | `D_SEEN` |
| Ingest | Other-issuer & fault isolation | `issuerCik` outside lineage `own`, or tolerable fetch/parse error | Skip filing (`FORM4_OTHER_ISSUER` / `FORM4_UNPARSEABLE`, deduped log); systemic errors abort leg | — | `D_OTHER` |
| Clock | Acceptance trust & fallback | ET date == `filed` and 06:00-22:00 ET | Trust listed time; else fetch cached header; else bound to 23:59:59 ET | Fixed (Reg S-T 13(a)(4)) | `D_ACC` |
| Holds | Implausible transaction date | Year `< 1934`, `> accession filing year`, or `> accepted market date` (and `> last signatureDate`) | Hold row in `insider_txn_hold` (never `fact_insider_txn`); keep valid sibling rows (invariant #9) | Fixed (invariant #3) | `D_DATE` |
| 4/A | 2-step linker & tie-breaks | `orig_date_owner` -> `owner_txn_date`, excluding `made_public_after` | Link definite original, `DUPLICATES`, `row_tie_break`, rule 2b `sole_match`, or `AMBIGUOUS` | — | `A3` |
| 4/A | Row match & void reading | Matched disposition (`match_rows`) or zero-row `void` (`void_reading`) | Compute `replaced_rows` (exact shapes -> sums -> `FIX`/`ADD` words) or `retract`/`no_retraction`/`held` | — | `A4` |
| 4/A | Review line (owed vs historical) | Unresolvable 4/A changes a signal row vs `review_line` | Inside line -> `owed` (pages once); outside -> `historical` (quiet, originals stand) | Settings.insider_amendment_review_horizon_days | `A_REV` |
| Resolve | 6-step held-row ladder | Visible Form 4 hold at read time | Drop legacy fact -> 4/A withdrawn/replaced -> 4/A same trade -> steward decision -> on-time `filing_night` -> omitted | CallConfig.insider_hold_on_time_days | `R_HOLD` |
| Resolve | Joint-report collapse | `>= 2` owners/filings match `(date, code, shares, price, after)`, not 2 direct, fingerprint linked | Keep direct (else earliest indirect) survivor with `joint_reporters`/`joint_roles`/`joint_accessions` | — | `R_JOINT` |
| Resolve | Internal-transfer tag | Same `(date, shares, price)` P+S linked by `same_filer` / `shared_holding` / `named_holding` | Tag `INTERNAL_TRANSFER` (never drop); detectors exclude and name it (WB#2) | — | `R_XFER` |
| Detect | Buy conviction screens & grade | Code-`P` cluster clears floors, screens (`non-common`, `self`, `foreign`, price bounds), and filing-night liveness | Emit Key-1 `INSIDER` (`CORE` or `FLIP`), prefer CORE then newest anchor | CallConfig.insider_* (cluster, min_usd, liveness, offmarket, 10b5_1_buy_weight) | `DET_BUY` |
| Detect | Sell risk screens & cap | `insider_sell_enabled` and code-`S` discretionary cluster clears floors (10b5-1 `True` screened) | Emit `INSIDER_SELL` `RISK_SIGNAL` capped at `insider_sell_max_score` (never withholds arm) | CallConfig.insider_sell_* | `DET_SELL` |

## Trace scenarios

1. Open-Market Buy -> Key-1 Call (good): An executive files a Form 4 reporting an open-market code-P buy. Prefetched, parsed, acceptance-trusted, appended to `fact_insider_txn`, resolved through the shared seam, and fired as a Key-1 conviction signal dated at its filing night.
   Path: `T1 -> E1 -> E2 -> E3 -> D_ONB [No (full recent)] -> D_SEEN [No (new)] -> F_XML -> D_OTHER [No (keep)] -> D_ACC [Yes (trusted)] -> D_DATE [No (plausible)] -> DB_F4 -> R_LOAD -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_BUY -> ASM -> UI_CALLS`
2. Discretionary Sell Risk (Code S) (warn): Multiple insiders report discretionary code-S sales (`aff_10b5_1` is `False` or `None`; `True` planned sales are screened out and named). Emits a capped `RISK_SIGNAL` that feeds the counter-case without withholding an arm.
   Path: `DB_F4 -> R_LOAD -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_SELL -> ASM -> UI_CALLS`
3. Impossible Date -> Hold -> Filing Night (warn): A filer keys an impossible transaction date (`<1934`, `>filing_year`, or after acceptance+signature). Held in `insider_txn_hold` (never `fact_insider_txn`), scanned nightly, and resolved at read time via the 6-step ladder (`filing_night` if on-time, or steward ratification).
   Path: `F_XML -> D_OTHER [No (keep)] -> D_ACC [Yes (trusted)] -> D_DATE [Yes (held #3)] -> DB_HOLD -> HOLD_SCAN -> HOLD_ADM [holds + steward decisions] -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_BUY`
4. Form 4/A Auto-Applied Correction (good): After tonight's originals land, a Form 4/A links to its original (seeing held rows too), computes its row-level `replaced_rows`, writes link + append-only system decision into `DB_AM` in one transaction, needs no steward review, and composes at read time in SEC-acceptance order.
   Path: `DB_F4 [after originals (full walk)] -> A1 -> A2 -> A3 -> A4 -> DB_AM [link + sys] -> D_RES [No (auto/inert)] -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_BUY`
5. Ambiguous 4/A -> Steward Review (warn): An ambiguous link (unsettled by `row_tie_break` and `sole_match`), unresolved row match, or held retraction void writes its link (and `system:held` keep if held) in `DB_AM`, then routes through `review_line` to the steward panel and pages once until decided.
   Path: `A1 -> A2 -> A3 -> A4 -> DB_AM [link + sys] -> D_RES [Yes (review)] -> A_REV [Yes (owed)] -> A_ADM [verdict / undo] -> R_AMEND`
6. Joint Collapse & Internal Transfer (warn): Separate filings of one indirect trade collapse once via `direct_indirect` + `shares_owned_after`, then paired buy/sell legs between linked filers are tagged `INTERNAL_TRANSFER` (kept on tape, excluded from signal totals, grayed in UI).
   Path: `DB_F4 -> R_LOAD -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> R_PRIV -> DISP_FLOW -> UI_TAPE`
7. Other-Issuer Filing Skipped (drop): A basket member filed a Form 4 as the reporting owner of another company's stock (`issuerCik` outside the member's CIK lineage). Dropped at ingest (`FORM4_OTHER_ISSUER`) with zero rows stored.
   Path: `T1 -> E1 -> E2 -> E3 -> D_ONB [No (full recent)] -> D_SEEN [No (new)] -> F_XML -> D_OTHER [Yes (skip)] -> SKIP_F4`
8. Onboarding Window + Header Fallback (warn): A cold name inside the nightly onboarding cap reads only Form 4s filed on or after `filed_since` and skips Form 4/A completely. A drifted SEC listed acceptance triggers a cached header read (`ACCEPTANCE-DATETIME`) or 23:59:59 ET bound.
   Path: `T1 -> E1 -> E2 -> E3 -> D_ONB [Yes (windowed)] -> P_ONB -> D_SEEN [No (new)] -> F_XML -> D_OTHER [No (keep)] -> D_ACC [No (drifted)] -> F_HDR -> D_DATE [No (plausible)] -> DB_F4`

## Who can do what

| Entry point, route, or CLI | Who | Enforced by |
|---|---|---|
| Nightly `_form4_leg`, `run_amendment_sweep`, `run_amendment_scan`, `run_hold_scan`, onboarding `HISTORY_LEGS`, fast-lane promote (`start_ingest_job`) | Machine (cron sidecar, background thread) | `pipeline/daily.py`, `pipeline/onboarding.py`, `db/write_lock.py`, `routers/workbench.py` (`require_user`, daily allowance for plain users; stewards exempt) |
| `GET/POST /admin/insider-holds` (`approve`, `dismiss`, `decisions/{id}/revoke`) | Steward | `require_super_admin` (`backend/app/routers/admin_insider_holds.py`); append-only `insider_txn_hold_decision` with single-revoke trigger |
| `GET/POST /admin/insider-amendments` (`apply`, `keep`, `add`, `link`, `undo-pick`, `decisions/{id}/revoke`) | Steward | `require_super_admin` (`backend/app/routers/admin_insider_amendments.py`); append-only `insider_amendment_decision` |
| `GET/POST /admin/insider-history-flags` (set and undo tracking-stock cutoff flags) | Steward | `require_super_admin` (`backend/app/routers/admin_insider_history.py`) |
| `python -m pipeline.backfill_predecessor_filings`, `relink_amendments`, `rederive_amendment_matches`, `repair_insider_ownership`, `repair_insider_filer_text`, `repair_insider_trading_symbol`, `repair_adr_insider_misattribution`, `backfill_insider_holds` | Operator | Dry run by default; `--apply` takes the global repair lock (`repair_lock_or_exit` or `acquire_repair_lock`, exit 75 if busy), writes a `data_repair` journal row, and stamps `security_change` where reads shift |
| `python -m pipeline.backfill_accepted`, `python -m pipeline.backfill_aff10b5_1` | Operator | Dry run by default; `--execute` takes `repair_lock_or_exit` (exit 75 if busy), appends re-versioned rows from cache/submissions, writes `data_repair` journal |
| `python -m pipeline.repair_impossible_txn_dates` | Operator | Dry run by default; requires explicit `DATABASE_URL`; `--apply` takes `repair_lock_or_exit` (exit 75 if busy), executes hard `DELETE` on legacy pre-hold `<1934` / `>filing_year` rows (never deletes after-filing rows), writes `data_repair` journal |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `insider_cluster_window_days`, `insider_min_usd`, `insider_core_min_distinct`, `insider_core_min_usd`, `insider_strong_single_usd`, `insider_senior_role_keywords`, `insider_offmarket_below_low_frac`, `insider_offmarket_above_high_frac`, `insider_max_plausible_txn_usd`, `insider_hold_on_time_days`, `insider_core_alpha_liveness_days`, `insider_flip_alpha_liveness_days`, `insider_10b5_1_buy_weight` | `backend/domain/config.py` (`CallConfig`) | No (config, not environment) |
| `insider_sell_enabled`, `insider_sell_cluster_window_days`, `insider_sell_min_usd`, `insider_sell_min_distinct`, `insider_sell_require_senior`, `insider_sell_liveness_days`, `insider_sell_max_score` | `backend/domain/config.py` (`CallConfig`) | No (config, not environment) |
| `activist_affiliate_screen`, `activist_insider_lookback_days`, `activist_insider_role_keywords` | `backend/domain/config.py` (`CallConfig`) | No (config, not environment) |
| `ALPHADECK_INSIDER_HOLD_ONE_ROW_POR_AGREES` | `backend/domain/settings.py` | Yes (API and cron) |
| `ALPHADECK_INSIDER_AMENDMENT_REVIEW_HORIZON_DAYS` | `backend/domain/settings.py` | No |
| `ALPHADECK_INGEST_FETCH_CONCURRENCY`, `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_USER_AGENT`, `ALPHADECK_NIGHTLY_WALK_ONCE` | `backend/domain/settings.py` | Yes (backend and cron) |
| `ALPHADECK_ONBOARD_NIGHTLY_WINDOW_DAYS`, `ALPHADECK_ONBOARD_NIGHTLY_MAX_NAMES`, `ALPHADECK_ONBOARD_FAST_LANE_MAX` | `backend/domain/settings.py` | No |

## Known limits

- Nightly and onboarding walks enumerate only `filings.recent` (~1,000 newest filings of all forms); older `filings.files[]` archive pages are walked only by `python -m pipeline.backfill_accepted --deep`.
- Form 4 XML parses only Table I (`nonDerivativeTransaction`) under the first `reportingOwner`; Table II derivatives are ignored in `fact_insider_txn` (counted for display only on Form 4/A), and co-owners inside a single Form 4 document are omitted to prevent intra-filing double counting.
- Held Form 4/A rows (`form='4/A'` in `insider_txn_hold`, bucket `amendment_row`) are paged once; automatic or steward application of held Form 4/A rows is not built.
- A forward split missing from the company's split list leaves pre-split price bars restated downward against an unscaled as-traded buy price, which can cause a genuine pre-split buy to trip `insider_offmarket_above_high_frac`; the stale-split monitors guard split-list completeness.
- Legacy pre-XML SGML Form 4 filings fail XML parsing (`FORM4_UNPARSEABLE`), are logged once per pass, and are never marked seen so future passes retry them.
- A filer whose Form 4 rows collapse into a co-reporter via `collapse_joint_reports` retains its role in `joint_roles` for buy/sell seniority checks, while `activist_stake.holder_screen` checks `rpt_owner_cik` on surviving rows.
- `private_purchase_note` is display-only (Scoreboard Event Ledger overlays) and never screens calls or alters detector scores.

## Related

- Interactive flowchart: [form-4-and-4a.html](./form-4-and-4a.html)
- Sibling flowcharts: [submissions-json.md](./submissions-json.md) · [schedule-13d-13g.md](./schedule-13d-13g.md) · [form-8k.md](./form-8k.md) · [form-25-and-15.md](./form-25-and-15.md)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/FILINGS.md`, `docs/DETECTORS.md`, `docs/DISPLAY_SIGNALS.md`, `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/CALL_LOGIC.md`, `docs/CLI.md`, `docs/INVARIANTS.md`
