# Form 4 and Form 4/A processing flowchart

How a Form 4 or Form 4/A moves through the platform: enumeration from each lineage CIK's submissions JSON, the XML parse, storage in `fact_insider_txn` (a row whose date cannot be true is held in `insider_txn_hold`), the 4/A's storage, link and system decision, the one read seam (`ResolutionInputs.resolve`), the detectors and the pages. The machine runs the legs, the pre-loop 4/A sweep and the nightly scans; the steward decides held rows, owed 4/As and history flags on Admin; the operator runs the repair CLIs.

Where it reaches a call and where it is display only: the Overview's first bullets. A Key-1 insider conviction arms its member only with a Key-2 confirmation; the sell risk never withholds an arm. Neighboring steps: the submissions read in [submissions-json.md](./submissions-json.md), the 13D tape in [schedule-13d-13g.md](./schedule-13d-13g.md), the call rules in `docs/CALL_LOGIC.md`.

Generated from the data block of [form-4-and-4a.html](./form-4-and-4a.html) by `python scripts/flowcharts.py --write`: edit the data, never this file. CI runs `--check`.

## Overview

Section 16 insider filings (`Form 4` originals and `Form 4/A` amendments) for every CIK in a basket member's lineage. Originals append to `fact_insider_txn` (a row whose date cannot be true is held in `insider_txn_hold`); amendments are stored apart in `insider_amendment` with an append-only link and decisions. Every Postgres and replay read passes through one pure seam (`ResolutionInputs.resolve`) before any detector or page sees a row.

- Tables (DATA tenant, `no_update`): `fact_insider_txn`, `insider_txn_hold`, `insider_txn_hold_decision`, `insider_amendment`, `insider_amendment_link`, `insider_amendment_decision`.
- Call inputs (through the seam only): `insider_conviction` (code P, `ENTRY_TRIGGER`, `Kind.INSIDER`, CORE or FLIP), `insider_sell` (code S, `RISK_SIGNAL`, capped below `risk_block_severity`), and `activist_stake`'s holder screen (roles on any code; it can keep a 13D from firing). The 4/A sweep and the steward's decisions change what the seam returns.
- Display only: Cockpit `Ins 30d` / `Ins 90d` (`insider_flow_90d`), Scoreboard overlays and the private-purchase note, the Filings reader, Insider Buying, Ticker Lookup, the insider history flag and the held-row data flag.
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
        ASM["Call Assembler (Key 1 + Risk): Key 1 live trigger · arms with Key 2 · risk haircut"]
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
  Each entry runs `_form4_leg` for one security in the DATA tenant, so a company several workspaces hold ingests once. The nightly, onboarding and promote walks hold the per-company write lock (`db/write_lock.py`); the backfill CLI holds the repair lock.
  - Nightly pass (`pipeline/daily.py` -> `ingest_thesis.py`): the Form 4 leg (originals, then 4/As) is each company's first leg, in its own transaction; under `nightly_walk_once` a clean company walk is reused across theses (`WalkMemo`).
  - Onboarding (`pipeline/onboarding.py`): `form4` is one of the three `HISTORY_LEGS` (`form4`, `form8k`, `schedule13`) that decide `done`.
  - Workbench promote (`pipeline/onboarding.py::plan_promote`, `routers/workbench.py`): at most `onboard_fast_lane_max` cold names, outside the nightly window, with a free ingest slot (`ingest_jobs.has_room`) and the user's `price_pull` allowance (stewards exempt), ingest at once (`start_ingest_job`); otherwise they wait for onboarding.
  - `pipeline.backfill_predecessor_filings --apply` runs `_form4_leg` under `repair_lock_or_exit`.
  - Code: `backend/pipeline/ingest_thesis.py::_form4_leg`, `backend/pipeline/onboarding.py::HISTORY_LEGS`, `backend/db/write_lock.py::acquire_company_lock`, `backend/workbench/ingest_jobs.py::start_ingest_job`
  - Invariants: #11 Exact membership, #12 DATA tenant
- `E1` Resolve CIK Lineage (_filers(conn, sec) -> current + pred.), process.
  The lineage: the master's current CIK first, then the prior CIK of each standing successor-CIK adopt and each standing confirmed predecessor link (`securities/cik_lineage.py`). No CIK: no filings, zero fetches.
  - `own` (the lineage as 10-digit CIKs) is the Form 4 other-issuer screen's set: a filing about any lineage CIK is this security's history.
  - One `seen` accession set spans the lineage, so a filing two CIKs list is stored once (the first walk's).
  - Code: `backend/pipeline/ingest_thesis.py::_filers`, `backend/securities/cik_lineage.py::predecessor_ciks`
  - Invariants: #9 Recall is sacred, #11 Exact membership
- `E2` Submissions & FetchAhead (CIK{10}.json + FetchAhead XML pool), external.
  Reads `submissions/CIK{10}.json` per lineage CIK (the 8-K, 13D/G and filing-index legs reuse the cached copy). On a live walk `FetchAhead` fetches the submissions and each unseen Form 4 / 4/A document ahead of the one serial writer.
  - `FetchAhead` plans up to `2 * workers` companies ahead and hands each read over through `ReplayingEdgar` (up to 8 MiB of documents in memory, the rest from the immutable `forms/` cache). One worker (`ingest_fetch_concurrency = 1`) or `--no-live` is the plain serial walk.
  - Every SEC request draws from the shared SEC budget (`ingest/sec_budget.py`).
  - Only `filings.recent` (about the 1,000 newest filings of all forms) is read. A Form 4 listed only on an older `filings.files[]` page is never ingested; `backfill_accepted --deep` reads those pages only to date rows already stored.
  - Code: `backend/pipeline/fetch_ahead.py::FetchAhead`, `backend/ingest/edgar/submissions.py::fetch_submissions`, `backend/ingest/sec_budget.py`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `E3` Enumerate Form 4 & 4/A (form4_leg_filings(subs, filed_since)), process.
  One rule for which documents the leg reads, shared by `_form4_filer` and `FetchAhead`, so the prefetch and the writer read the same set.
  - Originals: form exactly `'4'`; amendments: exactly `'4/A'` (`filings_of`). Each row: `{accession, primary_doc, filed, report_date, accepted}`.
  - Code: `backend/ingest/edgar/form4a.py::form4_leg_filings`, `backend/ingest/edgar/submissions.py::form4_filings`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `D_ONB` Onboarding Window Active? (filed_since set? (defer past cap; no 4/A)), decision.
  In a nightly pass, a name still queued, in progress or failed in `security_onboarding` is windowed (`filed_since` = asof minus `onboard_nightly_window_days`) for the first `onboard_nightly_max_names` such names, and deferred after that (`OnboardingWindow.defer`: no lock, no fetch, no leg tonight). Every other name gets the full walk.
  - The onboarding job (`pipeline/onboarding.py`) loads the full history outside the nightly window.
  - Code: `backend/domain/onboarding.py::OnboardingWindow`, `backend/pipeline/daily.py::_OnboardingPlan`, `backend/ingest/edgar/form4a.py::form4_leg_filings`
  - Invariants: #1 No lookahead
- `P_ONB` Filter Form 4s; Skip 4/A (filed_on_or_after() · amendments = []), process.
  Keeps Form 4s filed on or after `filed_since` (an unreadable `filed` is kept, #9) and reads no 4/A, since its original may predate the window and not be stored yet.
  - The onboarding job's full walk stores the originals, then links every 4/A against them. Until it finishes the card records `ingest_fresh = false`.
  - Code: `backend/ingest/edgar/submissions.py::filed_on_or_after`, `backend/ingest/edgar/form4a.py::form4_leg_filings`
  - Invariants: #9 Recall is sacred
- `D_SEEN` Form 4 Accession Already Seen? (existing_accessions (facts UNION form '4' holds)), decision.
  `existing_accessions`: the security's accessions in `fact_insider_txn` plus its Form 4 holds (`form='4'`), so a filing whose every row is held is read once.
  - A filing that stored no row and held none (no Table I row, or every row undated) is not in the set: each walk re-reads it from the `forms/` cache.
  - 4/As use their own set (`existing_amendment_accessions`).
  - Code: `backend/ingest/edgar/form4.py::existing_accessions`
  - Invariants: #12 DATA tenant
- `SKIP_SEEN` Skip Already Handled (0 SEC fetches · 0 rows written), skip.
  The accession is already stored or held for this security: no fetch, no row, so a re-run never grows the tables.
  - Code: `backend/pipeline/ingest_thesis.py::_form4_filer`
- `F_XML` Fetch & Parse Form 4 XML (forms/{acc}/{doc} · parse_form4() (Table I)), external.
  Fetches the raw XML (`form4_doc_url` drops the `xsl.../` folder) into the immutable `forms/` cache. `parse_form4`: one row per Table I `nonDerivativeTransaction`, all under the first `<reportingOwner>`, so a joint filing never double-counts inside one document. Table II is not read.
  - `_ISO_DATE_PREFIX` drops a trailing offset or time on a transaction date; a date with no ISO prefix raises `ValueError` (the filing is skipped).
  - Per row: code, shares, price, `usd`, date, role, owner and issuer CIK and name, `security_title`, `issuer_foreign_symbol`, `issuer_trading_symbol`, the filing's tri-state `aff_10b5_1` (absent is `None`, never `False`), ownership evidence (`direct_indirect`, `shares_owned_after`) and filer text (`ownership_nature`, `txn_footnotes`, `filing_natures`).
  - A row with no `transactionDate` is neither stored nor held (`ingest_form4` skips it).
  - Code: `backend/ingest/edgar/form4.py::parse_form4`, `backend/ingest/edgar/submissions.py::form4_doc_url`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `D_OTHER` Other Issuer or Parse Error? (other_issuer_cik != own | tolerable err), decision.
  Skips a filing whose `issuerCik` is outside the lineage `own` set (the member was the reporting owner of another company's stock), and one whose fetch or parse fails with a tolerable error (`ET.ParseError`, `ValueError`, `httpx.HTTPError`).
  - Keep-when-unknown (invariant #9): no member CIK or no `issuerCik` keeps the filing.
  - Any other error (a `CacheMiss` with live off, a database error) raises: the leg's transaction rolls back and the name records a `form4` error.
  - Code: `backend/ingest/edgar/form4.py::other_issuer_cik`, `backend/pipeline/ingest_thesis.py::_tolerable_filing_error`
  - Invariants: #9 Recall is sacred
- `SKIP_F4` Skip Filing (Logged) (other_issuer / unparseable), skip.
  Records an `IngestSkip` (`FORM4_OTHER_ISSUER` or `FORM4_UNPARSEABLE`) and stores nothing. A skip already known (`known_skips`) is counted, not printed again.
  - Never marked seen, so every walk retries it (a pre-XML-era text filing, a fetch that still fails). `parse_form4` reads the whole document before any insert, so a skipped filing leaves no partial rows.
  - Code: `backend/ingest/skips.py`, `backend/pipeline/ingest_thesis.py::_form4_filer`
  - Invariants: #6 Explainability, #9 Recall is sacred

### 2. Acceptance Clock, Holds & Storage

Stage `S2`: ingest/edgar/acceptance.py · insider_txn_hold · fact_insider_txn

- `D_ACC` Listed Acceptance Trusted? (listed_is_trusted: ET date == filed & 06:00-22:00), decision.
  `resolve_filing_acceptance` -> `resolve_acceptance`: the listed `acceptanceDateTime` is trusted when its ET date is the filing date and its ET time is within EDGAR's hours, 06:00-22:00 inclusive (`listed_is_trusted`). Trusted: `SOURCE_LISTED`, no extra request.
  - No listed time: `accepted` stays NULL (`SOURCE_MISSING`; `backfill_accepted` fills it later). A listed time with no filing date is kept as given (`SOURCE_UNCHECKED`).
  - Code: `backend/ingest/edgar/acceptance.py::resolve_acceptance`, `backend/ingest/edgar/acceptance.py::listed_is_trusted`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `F_HDR` Header Fetch -> Date Bound (read_header_acceptance() -> 23:59:59 ET), external.
  A listed time that fails the test is set aside. The filing's `<accession>-index-headers.html` is read (cache-first under `forms/`; a live read spends the SEC budget) and its `ACCEPTANCE-DATETIME` stored (`SOURCE_HEADER`); unreadable, `filing_date_bound`, 23:59:59 ET of the filing date (`SOURCE_BOUND`: never early, on the filing's own night).
  - Both count on the pass's `AcceptanceTally` (`acceptance_header`, `acceptance_bounded`) once the filing is stored.
  - Code: `backend/ingest/edgar/acceptance.py::read_header_acceptance`, `backend/ingest/edgar/acceptance.py::filing_date_bound`
  - Invariants: #1 No lookahead
- `D_DATE` Implausible Transaction Date? (implausible_txn_date_code (<1934 | >yr | >acc&sig)), decision.
  Per dated row (`filing_held_rows` -> `implausible_txn_date_code`), so one filer typo never costs the filing its good rows (invariant #9). The first rule that fires is the hold's `reason`.
  - 1. `year_before_1934`: before the Securities Exchange Act (catches a `0023` typo).
  - 2. `year_after_filing_year`: after the year in the accession (`NNNNNNNNNN-YY-NNNNNN`).
  - 3. `after_filing`: the acceptance is known, the date is after its market date, and after the filing's last readable `signatureDate` when it has one (a filer in a time zone ahead of New York).
  - Code: `backend/ingest/edgar/form4.py::implausible_txn_date_code`, `backend/ingest/edgar/form4.py::filing_held_rows`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `DB_F4` Append to fact_insider_txn (DATA tenant · no_update · txn_seq · 0054/0055/0224), store.
  Each plausible row appends (`append_fact`): `valid_from` = the transaction date, `txn_seq` = its position in the filing, the filing's `accepted` on every row, `recorded_at = now()`. The `no_update` trigger refuses an UPDATE.
  - Natural key (0037): `(tenant_id, security_id, accession, insider_name, valid_from, txn_seq, recorded_at)`, so two securities of one CIK each store the filing.
  - Public clock (`db/public_clock.py`): every version of a row counts from the newest non-null `accepted` across its versions; with none, a history view uses its first `recorded_at` and the public backtest export leaves the row out and counts it.
  - Code: `backend/ingest/edgar/form4.py::ingest_form4`, `backend/db/migrations/0037_insider_natural_key_security_id.sql`, `backend/db/public_clock.py`
  - Invariants: #1 No lookahead, #6 Explainability, #12 DATA tenant
- `DB_HOLD` Write to insider_txn_hold (form='4' · ON CONFLICT DO NOTHING · verbatim evidence), store.
  Each refused row is written once to `insider_txn_hold` (0082, `no_update`, `ON CONFLICT DO NOTHING` on `(tenant_id, security_id, accession, txn_seq, form)`) in the transaction that stores the filing's good rows. No date is invented (invariant #3).
  - Stores the parsed `row` (with `txn_date_as_filed`), `period_of_report_as_filed`, the last `signature_date_as_filed`, `filed`, `accepted` and `reason`.
  - Only a new hold prints its line and counts in `form4_txn_rejected`.
  - Code: `backend/ingest/edgar/form4.py::write_hold`, `backend/db/migrations/0082_insider_txn_hold.sql`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #12 DATA tenant
- `HOLD_SCAN` Nightly Hold Scan & Page-Once (insider_hold_scan.py · PAGED_BUCKETS -> notify), process.
  After the thesis loop, on a read-only connection, `run_hold_scan` reads the whole table, buckets each row as the read would (`insider_hold_repo.items` -> `hold_state`) and diffs the keys against the last evaluated pass. A new row in `PAGED_BUCKETS` (`owed`, `amendment_row`) pages once; other new rows are one quiet count (invariant #7).
  - The data flag `insider_row_held` (`INSIDER_HOLD_OWED`) is derived on read by `pipeline/data_flags.py::held_rows_flag`; the scan writes nothing. Display only.
  - Code: `backend/pipeline/insider_hold_scan.py::run_hold_scan`, `backend/domain/insider_holds.py::PAGED_BUCKETS`, `backend/pipeline/data_flags.py::held_rows_flag`
  - Invariants: #6 Explainability, #7 Inverse loudness
- `HOLD_ADM` Steward Holds (/admin/insider-holds) (suggest() · approve / dismiss / revoke -> 0083), ui.
  The steward's queue (`require_super_admin`): every hold with its bucket and a suggested date (`suggest`: a cited footnote, a sibling row, the period of report, the month/day arithmetic, a one-row filing's period of report, peer filings; bounded by the balance chain). Decisions append to `insider_txn_hold_decision` (0083).
  - `GET /admin/insider-holds`; `POST /{hold_id}/approve` (a date passing the year rule, on or before the filing's market date), `POST /{hold_id}/dismiss`, `POST /decisions/{decision_id}/revoke` (the Undo, WB#1).
  - A suggestion never applies itself (invariant #10): approve without a date ratifies it only when it `agrees`. `ALPHADECK_INSIDER_HOLD_ONE_ROW_POR_AGREES` lets the one-row period-of-report fallback agree.
  - A decision counts from its `recorded_at`, so past nights are never rewritten.
  - Code: `backend/app/routers/admin_insider_holds.py`, `backend/domain/insider_holds.py::suggest`, `backend/db/migrations/0083_insider_txn_hold_decision.sql`
  - Invariants: #1 No lookahead, #10 Person decides, WB#1 Reversibility

### 3. Form 4/A Ingest & Linking

Stage `S3`: ingest/edgar/form4a.py · domain/insider_amendments.py · daily.py sweep

- `A1` Fetch & Parse Unseen 4/A (reversed(todo) · parse_form4a() · forms/ cache), external.
  `ingest_amendments` runs in `_form4_filer` after that lineage CIK's originals, from the same submissions document (never on a windowed walk), so an original and its 4/A arriving together link. Each 4/A not yet in `insider_amendment` is read oldest first.
  - `parse_form4a`: the `parse_form4` rows plus every `<reportingOwner>`, `dateOfOriginalSubmission`, `periodOfReport`, `remarks`, `footnotes` and the Table II count (`derivative_count`, display only).
  - Its acceptance comes from the same clock as an original's (listed, header, bound).
  - Code: `backend/ingest/edgar/form4a.py::ingest_amendments`, `backend/ingest/edgar/form4a.py::parse_form4a`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `A2` Screen, Hold 4/A & Store (other-issuer · 4/A holds -> insider_amendment), process.
  `ingest_form4a` skips a 4/A whose issuer CIK is not the CIK being walked (only that one CIK, not the lineage `own` set), then stores it as filed in `insider_amendment` with the rows the date rule accepts. Never in `fact_insider_txn`: its key carries the accession, so a clerical 4/A would double-count and a zero-row void would remove nothing.
  - A refused row is held once with `form='4/A'` (bucket `amendment_row`): paged once, never applied (not built).
  - Code: `backend/ingest/edgar/form4a.py::ingest_form4a`, `backend/db/migrations/0050_insider_amendments.sql`
  - Invariants: #3 Deterministic triggers, #12 DATA tenant
- `A3` Link 4/A to Original Form 4 (orig_date -> txn_date · made_public_after · tie_break), process.
  `_cascade` over the security's stored Form 4 rows plus its held Form 4 rows, undated (`stored_rows_by_accession` -> `with_held_rows`). A candidate made public after the 4/A is refused (`made_public_after`: trusted listed times from the same submissions index, else filing dates).
  - Step 1 (`orig_date_owner`): an owner's Form 4 filed on `dateOfOriginalSubmission`. One links; several with identical Table I are `duplicates` (earliest kept, rest voided); several that differ go to the tie-break.
  - Step 2 (`owner_txn_date`): the owner's Form 4 sharing the most transaction dates; a tie goes to the tie-break.
  - Tie-break (`row_tie_break`): the one candidate holding a row the 4/A accounts for by exact shape; else `ambiguous`. No candidate: `unlinked`, or `no_rows` for a zero-row 4/A.
  - Code: `backend/domain/insider_amendments.py::_cascade`, `backend/domain/insider_amendments.py::made_public_after`, `backend/domain/insider_amendments.py::row_tie_break`, `backend/ingest/edgar/form4a.py::stored_rows_by_accession`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #9 Recall is sacred
- `A4` Classify, Match & Void Read (classify() · match_rows() · void_reading()), process.
  `classify` compares the 4/A's rows with the linked original's: `no_rows`, `void` (zero rows), `addition`, `clerical`, `field_change`, `correction`, `restatement`, `consolidation` or `partial`. With the cascade's `duplicates`, `ambiguous` and `unlinked`, 12 dispositions.
  - `match_rows` (partial, consolidation, addition, restatement, field change): same owner always; held originals first, then exact shapes (identical, price fix, recode, date fix), same-day sums, then a share fix. Leftovers of one owner and code: FIX words replace, ADD words keep and add; neither is unresolved for a signal code (P, S), an addition otherwise.
  - `void_reading` (zero-row 4/A): retraction words and a single-row original of a signal code -> `retract` (apply); no retraction words -> `no_retraction` (keep); retraction words otherwise -> `held` (keep, the steward's).
  - Rule 2b (`system_pick`): on an ambiguous link, the one candidate that matches every 4/A row by shares, price and owner (`sole_match`) is picked and judged like a definite link.
  - Code: `backend/domain/insider_amendments.py::classify`, `backend/domain/insider_amendments.py::match_rows`, `backend/domain/insider_amendments.py::void_reading`, `backend/domain/insider_amendments.py::system_pick`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `D_RES` Needs Steward Review? (ambiguous | unresolved | void system:held), decision.
  Where the amendment sits (`review_bucket`, read by the scan and the Admin panel, not at ingest).
  - No: a system decision stands (an apply, a `no_retraction` keep, a sole-match pick that settles it) or the disposition is inert (`no_rows`, `clerical`, `unlinked`).
  - Yes: an ambiguous link with no pick that settles it, an unresolved row match, or a `system:held` void.
  - Code: `backend/domain/insider_amendments.py::system_resolution`, `backend/domain/insider_amendments.py::review_bucket`, `backend/ingest/edgar/form4a.py::write_link`
  - Invariants: #3 Deterministic triggers, #10 Person decides
- `DB_AM` Write Link & System Decision (insider_amendment_link + _decision (no_update)), store.
  Every stored 4/A appends one `insider_amendment_link` (unlinked and rowless ones too) in the transaction that stores it (`write_link`). When the system resolves it, a decision is appended at the same `recorded_at` (`replaced_rows` on a matched apply); a sole-match pick appends its `link` decision and any resolution (`write_pick`). An unresolved match or an unpicked ambiguous link gets none.
  - Bases: `system:filer-correction` (an apply that changes a signal row), `system:no-signal-effect`, `system:no-retraction`, `system:held`, `system:sole-match`.
  - A steward verdict stands over a system decision without deleting it; revoking the verdict restores it (WB#1).
  - Public clock: the 4/A, its link and `system:*` decisions count from the 4/A's `accepted`; a steward decision from its `recorded_at`.
  - Code: `backend/ingest/edgar/form4a.py::write_link`, `backend/db/migrations/0050_insider_amendments.sql`, `backend/db/migrations/0053_insider_amendment_replaced_rows.sql`
  - Invariants: #1 No lookahead, #12 DATA tenant, WB#1 Reversibility
- `A_REV` Inside Review Line (Owed)? (changed signal rows vs review_line() / pinned dial), decision.
  Does the item change a buy or sell row a live call or a published edition page can still read? `review_line`: per signal code, `min(asof, first edition night) - horizons[code]` from the detectors' declarations (`signals.horizons.insider_signal_codes`); `insider_amendment_review_horizon_days` pins one flat window instead.
  - Inside -> `owed`, in-window items listed first. A steward link awaiting its verdict, or an item whose verdict was undone, is `owed` wherever it sits.
  - Outside -> `historical`: quiet, originals stand.
  - Code: `backend/domain/insider_amendments.py::review_line`, `backend/domain/insider_amendments.py::review_bucket`
  - Invariants: #7 Inverse loudness, #9 Recall is sacred
- `A_SWEEP` Nightly Pre-Loop Sweep (daily.py -> run_amendment_sweep() (idempotent)), trigger.
  Before the per-thesis loop of a live pass, `insider_amendment_repo.sweep` writes the system decision (or sole-match pick) for every stored 4/A that has no decision at all, so tonight's calls read the resolved state.
  - An amendment with any decision is never touched, so a steward's verdict, link or Undo stands. Stamped `now()`; its own transaction; a fault is printed and the pass goes on; `--no-live` skips it.
  - Code: `backend/pipeline/insider_amendment_scan.py::run_amendment_sweep`, `backend/repositories/insider_amendment_repo.py::sweep`
  - Invariants: #1 No lookahead, #10 Person decides
- `A_ADM` Steward Panel (/admin/insider-amendments) (apply / keep / add / link / undo-pick / revoke), ui.
  The nightly `run_amendment_scan` (read-only, the active cards' members) pages once per newly owed item, naming every in-window one. The panel (`require_super_admin`) appends the steward's decisions, each with an exact Undo.
  - `POST /{security_id}/{accession}/apply` (whole replace), `/keep`, `/add` (`replaced_rows=[]`, `operator:add`), `/link` (pick a candidate), `/undo-pick` (revoke the rule 2b pick); `POST /decisions/{decision_id}/revoke`.
  - While pending, a `void` or `duplicates` link suppresses its targets; the other kinds change nothing.
  - Code: `backend/app/routers/admin_insider_amendments.py`, `backend/pipeline/insider_amendment_scan.py::run_amendment_scan`
  - Invariants: #7 Inverse loudness, #10 Person decides, WB#1 Reversibility
- `A_HIST` Unresolved — Historical (Quiet) (no live call / edition reads · originals stand), skip.
  Listed in the panel's `historical` group, still decidable, never paged. The originals stand.
  - Code: `backend/domain/insider_amendments.py::review_bucket`
  - Invariants: #7 Inverse loudness, WB#2 Keep it visible

### 4. Read-Time Resolution Seam

Stage `S4`: ResolutionInputs.resolve (Postgres & Replay parity) · instrument & private notes

- `R_LOAD` PIT Load (Postgres / Mirror) (load_inputs() / _resolution_inputs()), process.
  Postgres (`db/insider_resolution.py::load_inputs`) and the replay mirror (`replay/pit.py::_resolution_inputs`) load the same inputs, each gated at `known_at` on the read's clock (`recorded_at` on the record clock, the public instant on the public one), and hand them with the as-of `fact_insider_txn` rows to `ResolutionInputs.resolve`.
  - Inputs: the 4/A records, links and decisions; the CIK lineage (master plus `STANDING_PREDECESSOR_SQL`, identity, never as-of); the Form 4 holds with their resolved acceptance (`hold_accepted_sql`) and the steward's hold decisions.
  - Code: `backend/db/insider_resolution.py::load_inputs`, `backend/replay/pit.py::_resolution_inputs`, `backend/domain/insider_amendments.py::ResolutionInputs.resolve`
  - Invariants: #1 No lookahead, #12 DATA tenant, #13 Pure & deterministic
- `R_AMEND` 1. Compose Form 4/As (resolve_insider_rows() · compose_statements()), process.
  `resolve_insider_rows`: each amendment's effective state (newest link plus standing decisions) suppresses the rows it voids or replaces, and the applied 4/As of each original are composed in SEC-acceptance order (`statement_order`, `compose_statements`). Emitted rows carry `amends_accession` and obey `[lower, asof]`.
  - A whole replacement supersedes the original and every earlier 4/A; a row-level one replaces the same-trade rows it accounts for in an earlier 4/A, and an earlier 4/A its words supersede (`SUPERSEDE_PHRASES`).
  - A row whose `issuer_cik` is outside the lineage is dropped (rows stored before the ingest screen; an undone CIK adopt's rows leave the read).
  - Code: `backend/domain/insider_amendments.py::resolve_insider_rows`, `backend/domain/insider_amendments.py::compose_statements`
  - Invariants: #1 No lookahead, #6 Explainability, #13 Pure & deterministic
- `R_HOLD` 2. Resolve Held Rows (resolve_holds() (6-step · filing_night)), process.
  `resolve_holds` runs each visible Form 4 hold through `hold_state`, the ladder the steward's queue also reads. A row it returns is dated by `date_basis` and screened for other issuers like a stored row.
  - 1. A stored row that also has a hold is never returned at its written date.
  - 2. The filing withdrawn or a duplicate, or the row replaced (`suppression_of`) -> not returned (`filer_corrected`).
  - 3. An applied 4/A for that filing carries the same owner, code, shares and price -> not returned (`filer_corrected`); the 4/A's row counts.
  - 4. The newest standing steward decision: `approve` returns it at `ratified_date` (`date_basis='ratified'`); `dismiss` omits it.
  - 5. On time: a resolved `accepted` and a readable, possible period of report at most `insider_hold_on_time_days` before the acceptance's market date -> returned at `edgar_night(accepted)` (`date_basis='filing_night'`). The seam reads that dial from `DEFAULT_CONFIG`.
  - 6. Else omitted (`owed`).
  - Code: `backend/domain/insider_holds.py::resolve_holds`, `backend/domain/insider_holds.py::hold_state`, `backend/domain/insider_holds.py::placement_night`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability
- `R_JOINT` 3. Collapse Joint Reports (collapse_joint_reports() (0054 evidence)), process.
  One trade reported in separate Form 4s by several owners (a fund and its partner, a spouse, a trust) counts once, on the 0054 evidence.
  - A group: rows identical on date, code, shares, price and `shares_owned_after`, from 2+ owners in 2+ filings, never two direct (`D`) owners. A row missing the evidence never groups (invariant #9).
  - Only filings a holding other than 0 or the traded shares links (union-find, `filing_links`) collapse.
  - Survivor: the direct row, else the owner-set's first reporter by `accepted`; it carries `joint_reporters`, `joint_accessions` and `joint_roles` (seniority keeps every role).
  - Code: `backend/domain/insider_joint_reports.py::collapse_joint_reports`, `backend/domain/insider_joint_reports.py::filing_links`
  - Invariants: #6 Explainability, #9 Recall is sacred, #13 Pure & deterministic
- `R_XFER` 4. Tag Internal Transfers (screen_internal_transfers() (0055 text)), process.
  A code-P and a code-S row sharing date, shares and price, whose filings link their owners, are tagged `internal_transfer` and kept on the read (WB#2). Reads the pre-collapse rows for evidence.
  - Links: `same_filer`, `shared_holding` (`filing_links`), `named_holding` (a `filing_natures` entry names the other owner). Each buy pairs with one linked sale; an indirect leftover linked by a holding is tagged `co_report`.
  - A private sale between unrelated people is not linked and stays counted.
  - Code: `backend/domain/insider_internal_transfers.py::screen_internal_transfers`, `backend/domain/insider_internal_transfers.py::names_owner`
  - Invariants: #6 Explainability, #9 Recall is sacred, WB#2 Keep it visible
- `R_INST` Non-Common Instrument Screen (domain/insider_instrument.py::is_other_security() · keep-when-ambiguous), process.
  Not a seam step: a pure predicate each reader applies after the seam. `insider_conviction`, `insider_sell`, `insider_flow_90d` (and through its characters the Scoreboard chips) leave a row whose own title names preferred, notes, debentures, bonds, warrants, rights or warrant-bearing units out of common-stock totals; the row stays shown (WB#2), and the Filings reader tags its Form 4.
  - The title's head (lowercased, parentheses dropped, cut at the first connective such as `convertible into`, `representing`, `with`) must name a non-common word and no common word; a depositary head reads the full title; units need a warrant or right in the full title.
  - A NULL or ambiguous title is kept (invariant #9).
  - Code: `backend/domain/insider_instrument.py::is_other_security`, `backend/domain/insider_instrument.py::is_non_common_title`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred, WB#2 Keep it visible
- `R_PRIV` Private-Purchase Display Note (domain/insider_private_purchases.py::private_purchase_note() · txn_footnotes), process.
  Display only, never a call, score or screen input: a code-P row that is not a transfer leg gets a Scoreboard Event Ledger note when a footnote it cites matches `PRIVATE_PHRASES` and not `NOT_PRIVATE`.
  - The note carries the footnote verbatim (invariant #6) and names a counterparty only when it is a same-day seller on the tape or the issuer.
  - Code: `backend/domain/insider_private_purchases.py::private_purchase_note`
  - Invariants: #3 Deterministic triggers, #6 Explainability

### 5. Detectors, Calls & Consumers

Stage `S5`: insider_conviction · insider_sell · activist_stake · display · repair CLIs

- `DET_BUY` Insider Conviction (Buy, Code P) (signals/insider_conviction.py · CORE / FLIP), event.
  Key 1 (`ENTRY_TRIGGER`, `Kind.INSIDER`). Every kept code-P trade date is a candidate anchor; its cluster is the kept buys in `[anchor - insider_cluster_window_days, anchor]`, its total must clear `insider_min_usd` and it must be live for its grade. The strongest fires: CORE first, then the newest anchor.
  - Out of the total (still on the read): an internal-transfer leg, a non-common title, `usd > insider_max_plausible_txn_usd`, a split-scaled price more than `insider_offmarket_below_low_frac` below the day's low or `insider_offmarket_above_high_frac` above its high (no bar, or a filing-night row, skips these two), an issuer self-filing, a home-market ordinary line on an ADR's tape (`_is_foreign_ordinary`), and a planned buy only when `insider_10b5_1_buy_weight` is 0 (else its dollars are weighted).
  - CORE: a senior role in the cluster (`roles_of`, co-reporters included) and either `insider_core_min_distinct` buyers with `insider_core_min_usd`, or a cluster total of at least `insider_strong_single_usd`; else FLIP.
  - Fire date (`_public_night`): the latest `edgar_night(accepted)` among the cluster's buys (never before a buy's trade date; the trade date when no acceptance), capped at asof. Liveness (`insider_core_alpha_liveness_days` / `insider_flip_alpha_liveness_days`) counts from it.
  - The label names, inside the cluster's window, internal transfers, non-common rows, above-high rows, joint reports and filing-night rows; below-low, self, foreign-line and implausible rows leave the total unnamed.
  - Code: `backend/signals/insider_conviction.py::detect`, `backend/signals/insider_conviction.py::score`, `backend/signals/insider_conviction.py::_public_night`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability
- `DET_SELL` Insider Sell Risk (Code S) (signals/insider_sell.py · RISK_SIGNAL (grade=None)), event.
  A risk (`RISK_SIGNAL`, `Kind.INSIDER_SELL`, no grade; off when `insider_sell_enabled` is false). Kept code-S anchors are walked newest first; the first fresh one whose `insider_sell_cluster_window_days` window clears `insider_sell_min_usd`, `insider_sell_min_distinct` and (with `insider_sell_require_senior`) a senior seller fires.
  - Each sale lands in one bucket, first screen wins (`_screen`): `implausible`, `foreign`, `other_security`, `self`, `internal_transfer`, `below_low` (split-scaled; a filing-night row skips it), `planned` (`aff_10b5_1` true only), else kept.
  - Fire date: the anchor sale's trade date, not its filing night; freshness (`insider_sell_liveness_days`) counts from it.
  - Score capped at `insider_sell_max_score`, below `risk_block_severity`: a counter-case and a setup-strength haircut, never a withheld arm. Planned, below-low, transfer and non-common sales are named in the label; self, implausible and foreign counts ride the provenance detail.
  - Code: `backend/signals/insider_sell.py::detect`, `backend/signals/insider_sell.py::score`, `backend/signals/insider_sell.py::_screen`
  - Invariants: #3 Deterministic triggers, #5 Advisory only, #6 Explainability
- `DET_ACT` 13D Holder Screen (Roles) (signals/activist_stake.py · reads_insider_roles), process.
  With `activist_affiliate_screen` on, `activist_stake` reads the member's resolved Form 4 rows of every code for roles only (`reads_insider_roles`). A 13D whose filer is an officer or director there never anchors a fire, and `ACTIVIST_STAKE` is a Key-1 conviction kind, so this Form 4 data can keep a call from warming or arming.
  - A 13D filer CIK equal to a Form 4 `rpt_owner_cik` whose `insider_role` names `activist_insider_role_keywords`, dated from `activist_insider_lookback_days` before the 13D up to asof. A bare `10% owner` role does not screen; a control holder (`activist_control_pct`) is checked first. The screened 13D stays on the tape, named (WB#2). The 13D side: [schedule-13d-13g.md](./schedule-13d-13g.md).
  - Code: `backend/signals/activist_stake.py::holder_screen`, `backend/signals/activist_stake.py::DETECTOR`
  - Invariants: #1 No lookahead, #9 Recall is sacred, WB#2 Keep it visible
- `DISP_FLOW` Display Insider Flow (30d/90d) (signals/display/insider_flow.py · Cockpit Ins), ui.
  Display only, never a call input: `insider_flow_90d` states 90 days of open-market buys and sells with a 30-day buy slice (Cockpit `Ins 30d` / `Ins 90d`), and gives each code-P buy one character (`BUY_SCREEN_CHARACTERS`) that the Scoreboard chips reuse.
  - Sets aside internal transfers and non-common rows (both sides) and implausible, below-low and above-high buys; self-filings and foreign-line buys stay counted though the call screens them (a known disagreement, `docs/DISPLAY_SIGNALS.md`). The 10b5-1 flag is not read.
  - Its `fact_insider_txn` horizon is unbounded, so a name with nothing ingested reads absent, not zero.
  - Code: `backend/signals/display/insider_flow.py::compute`, `backend/signals/display/insider_flow.py::_screen`
  - Invariants: #6 Explainability, #9 Recall is sacred
- `ASM` Call Assembler (Key 1 + Risk) (Key 1 live trigger · arms with Key 2 · risk haircut), process.
  Pure (invariant #13). `Kind.INSIDER` is a Key-1 conviction (`conviction_kinds`, `own_conviction_kinds`): a live entry trigger that counts toward Warming, and arms its member when a Key-2 confirmation is live on the same member and no risk blocks it. `Kind.INSIDER_SELL` is a risk below `risk_block_severity`: counter-case and setup-strength haircut only (invariant #5).
  - `exit_by` is the latest `window_end` of the member's convictions (fire date plus liveness), so an insider buy's clock runs from its filing night. Rules: `docs/CALL_LOGIC.md`.
  - Code: `backend/calls/assembler.py`, `backend/domain/config.py::CallConfig.conviction_kinds`
  - Invariants: #4 Opinionated on timing, #5 Advisory only, #7 Inverse loudness, #13 Pure & deterministic
- `UI_CALLS` Board, Cockpit, Editions, Notify & Replay (CallCard · key1='insider' (#1 precedence) · health pages), ui.
  Live and edition CallCards; an armed name's notification (`insider buy`); the page-once health lines for newly owed 4/As and newly held uncounted rows (`notify/__init__.py`); the backtest's Key-1 attribution, where `insider` wins over every other source (`replay/key1.py`).
  - The replay mirror (`replay/export.py`) carries `fact_insider_txn`, the three 4/A tables, the two hold tables and the CIK lineage, so a backtest reads through the same seam.
  - Code: `backend/replay/key1.py::trigger_source`, `backend/notify/__init__.py`, `backend/replay/export.py`
  - Invariants: #6 Explainability, #7 Inverse loudness
- `UI_TAPE` Scoreboard, Insider Buying, Filings & Ticker (overlays.py · insider_tracker · filings.py · insider_history_flag), ui.
  Display only. These pages read the seam's rows and show screened rows grayed and labeled (WB#2); nothing here feeds a call.
  - Scoreboard overlays (`scoreboard/overlays.py::episode_insider_overlays`): each buy and sale with its character (`BUY_SCREEN_CHARACTERS`, `SELL_SCREEN_BUCKETS`), `transfer_with`, `disclosed` (from `accepted`), `ingested`, and a buy's private-purchase passage and counterparty.
  - The Filings reader (`dashboards/filings.py`; Ticker Lookup's filings page) groups Form 4 rows by accession, folds an applied 4/A's rows into its record and tags rows; Insider Buying (`dashboards/insider_tracker.py`) reads that reader's code-P rows.
  - The steward's insider history flag (`domain/insider_history_flag.py`, `/admin/insider-history-flags`): rows dated before a cutoff are tagged as possibly another security's. A flag, never a screen or a call input.
  - Code: `backend/scoreboard/overlays.py::episode_insider_overlays`, `backend/dashboards/filings.py`, `backend/dashboards/insider_tracker.py`, `backend/domain/insider_history_flag.py`
  - Invariants: #6 Explainability, #9 Recall is sacred, WB#2 Keep it visible
- `REPAIR` Repair & Backfill CLIs (backfill_accepted (--deep/--drift) · relink/rederive_amendments · repair_insider_{ownership,filer_text,trading_symbol,adr} · backfill_{aff10b5_1,insider_holds} · repair_impossible_txn_dates), trigger.
  The operator's CLIs (the `data-repair` skill). Each is a dry run by default; `--apply` (`--execute` on `backfill_accepted` and `backfill_aff10b5_1`) takes the repair lock (`pipeline/run_lock.py`, exit 75 if busy) and journals a `data_repair` row.
  - Append-only re-versions from cached filings or submissions: `backfill_accepted` (`--deep`, `--drift`), `backfill_aff10b5_1`, `repair_adr_insider_misattribution`, `repair_insider_ownership` (0054), `repair_insider_filer_text` (0055), `repair_insider_trading_symbol` (a NULL title only where a title screen fires; 0041, 0224).
  - 4/A and holds: `relink_amendments` (rules `made-public-after`, `row-tie-break`, `sees-held-rows`), `rederive_amendment_matches` (row-level `replaced_rows`), `backfill_insider_holds` (from the cache); `backfill_predecessor_filings` runs the leg for a predecessor CIK.
  - The one delete: `repair_impossible_txn_dates` (an explicit `DATABASE_URL` required) removes rows stored before 0082 with a year before 1934 or after the filing year; never an after-filing row.
  - Code: `backend/pipeline/backfill_accepted.py`, `backend/pipeline/relink_amendments.py`, `backend/pipeline/rederive_amendment_matches.py`, `backend/pipeline/repair_insider_ownership.py`, `backend/pipeline/repair_insider_filer_text.py`, `backend/pipeline/repair_insider_trading_symbol.py`, `backend/pipeline/backfill_aff10b5_1.py`, `backend/pipeline/backfill_insider_holds.py`, `backend/pipeline/repair_impossible_txn_dates.py`, `backend/pipeline/repair_adr_insider_misattribution.py`
  - Invariants: #1 No lookahead, #3 Deterministic triggers

## Data extracted

| Source | Raw field | Stored column | Rules and notes | Node |
|---|---|---|---|---|
| submissions/CIK<10>.json | form, accessionNumber, primaryDocument, filingDate | accession (key); filed (holds/4/A) | Form exactly `'4'` or `'4/A'`. `filed` judges the acceptance and is stored on holds and 4/As, not on `fact_insider_txn`. | `E3` |
| submissions JSON / *-index-headers.html | acceptanceDateTime / ACCEPTANCE-DATETIME | accepted (timestamptz) | `resolve_acceptance` (`D_ACC`, `F_HDR`). The history views' public clock and the buy cluster's `_public_night`. | `D_ACC` |
| Form 4 XML (first reportingOwner) | rptOwnerName, rptOwnerCik, reportingOwnerRelationship | insider_name, rpt_owner_cik, insider_role | The first `<reportingOwner>` only (a 4/A keeps every owner). Role: `officerTitle`, else the flags joined (`Director`, `Officer`, `10% owner`). | `F_XML` |
| Form 4 XML (issuer) | issuerCik, issuerName, issuerForeignTradingSymbol, issuerTradingSymbol | issuer_cik, issuer_name, issuer_foreign_symbol, issuer_trading_symbol | Feed the other-issuer, issuer-self and foreign-line screens; `issuer_trading_symbol` is recorded verbatim and screens nothing. | `F_XML` |
| Form 4 XML (document root) | aff10b5One | aff_10b5_1 (tri-state bool) | True planned, false discretionary, `None` unknown (never read as false). The sell side screens true; the buy side weighs it. | `F_XML` |
| Form 4 XML (Table I nonDerivativeTransaction) | transactionCode, transactionDate, transactionShares, transactionPricePerShare, securityTitle | txn_code, valid_from, shares, price, usd, txn_seq, security_title | `txn_seq` = 0-based position in the filing; `usd` = shares times price. A row with no date is neither stored nor held. `security_title` feeds the non-common and foreign-line screens. | `F_XML` |
| Form 4 XML (ownership evidence) | directOrIndirectOwnership, sharesOwnedFollowingTransaction | direct_indirect ('D'/'I'), shares_owned_after | The joint-report rule's inputs; a missing or malformed value is `None` and never merges. | `R_JOINT` |
| Form 4 XML (filer text) | natureOfOwnership, cited footnoteId texts, all Table I indirect natures | ownership_nature, txn_footnotes, filing_natures | `filing_natures` (Table I transactions and holdings) links internal transfers; `txn_footnotes` feeds `private_purchase_note`. | `R_XFER` |
| Form 4 / 4/A XML (held rows) | transactionDate text, periodOfReport, last signatureDate | insider_txn_hold (row JSON, *_as_filed, reason) | Stored as filed when the date rule fires; no date is invented (invariant #3). | `DB_HOLD` |
| Form 4/A XML | dateOfOriginalSubmission, periodOfReport, remarks, footnotes, all owners, derivativeTable count | insider_amendment.* | Stored as filed; read by the linker, the phrase lists and the steward panel. | `A1` |
| Deliberately excluded from facts | derivativeTable (Table II) on Form 4; co-owners on Form 4 | (not stored in fact_insider_txn) | Ignored. Derivatives never enter a total; co-owners are left out so one filing never double-counts. | `F_XML` |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob | Node |
|---|---|---|---|---|---|
| Ingest | Onboarding window / defer | A name still onboarding, met in a nightly pass | Windowed to `filed_since` with no 4/A for the first `onboard_nightly_max_names`; deferred after that | Settings.onboard_nightly_window_days, onboard_nightly_max_names | `D_ONB` |
| Ingest | Incremental accession skip | Accession in `fact_insider_txn` or `insider_txn_hold` (`form='4'`) | Skip with 0 fetches and 0 writes (`existing_amendment_accessions` for 4/A) | — | `D_SEEN` |
| Ingest | Other-issuer & fault isolation | `issuerCik` outside lineage `own`, or tolerable fetch/parse error | Skip and count (`FORM4_OTHER_ISSUER` / `FORM4_UNPARSEABLE`); any other error fails the leg | — | `D_OTHER` |
| Clock | Acceptance trust & fallback | ET date == `filed` and 06:00-22:00 ET | Trust the listed time; else the filing's header (cache-first); else 23:59:59 ET of the filing date | Fixed (`EDGAR_OPENS`, `EDGAR_CLOSES`) | `D_ACC` |
| Holds | Implausible transaction date | Year before 1934, after the accession's year, or after the acceptance's market date and the last signature date | Hold the row; the filing's other rows still store (invariant #9) | Fixed (invariant #3) | `D_DATE` |
| 4/A | 2-step linker & tie-breaks | `orig_date_owner` -> `owner_txn_date`, excluding `made_public_after` | One original (directly or by `row_tie_break`), `duplicates`, `ambiguous` (rule 2b `sole_match` may pick), or `unlinked` / `no_rows` | — | `A3` |
| 4/A | Row match & void reading | Matched disposition (`match_rows`) or zero-row `void` (`void_reading`) | Compute `replaced_rows` (exact shapes -> sums -> `FIX`/`ADD` words) or `retract`/`no_retraction`/`held` | — | `A4` |
| 4/A | Review line (owed vs historical) | Unresolvable 4/A changes a signal row vs `review_line` | Inside line -> `owed` (pages once); outside -> `historical` (quiet, originals stand) | Settings.insider_amendment_review_horizon_days | `A_REV` |
| Resolve | 6-step held-row ladder | Visible Form 4 hold at read time | Drop legacy fact -> 4/A withdrawn/replaced -> 4/A same trade -> steward decision -> on-time `filing_night` -> omitted | CallConfig.insider_hold_on_time_days | `R_HOLD` |
| Resolve | Joint-report collapse | 2+ owners in 2+ filings match on date, code, shares, price and holding; not two direct; filings linked | One survivor carrying `joint_reporters`, `joint_roles`, `joint_accessions` | — | `R_JOINT` |
| Resolve | Internal-transfer tag | Same `(date, shares, price)` P+S linked by `same_filer` / `shared_holding` / `named_holding` | Tag `INTERNAL_TRANSFER` (never drop); detectors exclude and name it (WB#2) | — | `R_XFER` |
| Detect | Buy conviction screens & grade | A code-P cluster of kept buys clears `insider_min_usd` and is live from its filing night for its grade | Key-1 `INSIDER`, CORE or FLIP; CORE first, then the newest anchor | CallConfig.insider_* (cluster, min_usd, liveness, offmarket, 10b5_1_buy_weight) | `DET_BUY` |
| Detect | Sell risk screens & cap | `insider_sell_enabled`, and a fresh kept code-S cluster clears the dollar, distinct-seller and senior floors | `INSIDER_SELL` risk dated at the anchor trade date, capped at `insider_sell_max_score` (never withholds an arm) | CallConfig.insider_sell_* | `DET_SELL` |

## Trace scenarios

1. Open-Market Buy -> Key-1 Call (good): An executive files a Form 4 reporting an open-market code-P buy. Prefetched, parsed, acceptance-trusted, appended to `fact_insider_txn`, resolved through the shared seam, and fired as a Key-1 conviction signal dated at its filing night.
   Path: `T1 -> E1 -> E2 -> E3 -> D_ONB [No (full recent)] -> D_SEEN [No (new)] -> F_XML -> D_OTHER [No (keep)] -> D_ACC [Yes (trusted)] -> D_DATE [No (plausible)] -> DB_F4 -> R_LOAD -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_BUY -> ASM -> UI_CALLS`
2. Discretionary Sell Risk (Code S) (warn): Several insiders, a senior one among them, report discretionary code-S sales (`aff_10b5_1` false or unknown; a true flag is screened and named). A capped `RISK_SIGNAL` dated at the anchor sale's trade date feeds the counter-case and never withholds an arm.
   Path: `DB_F4 -> R_LOAD -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_SELL -> ASM -> UI_CALLS`
3. Impossible Date -> Hold -> Filing Night (warn): A filer keys a transaction date that cannot be true. The row is held in `insider_txn_hold`, never stored as a fact, and the read returns it at the filing night when the filing was on time, at the steward's ratified date, or not at all (owed, paged once).
   Path: `F_XML -> D_OTHER [No (keep)] -> D_ACC [Yes (trusted)] -> D_DATE [Yes (held #3)] -> DB_HOLD -> HOLD_ADM [holds + steward decisions] -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_BUY`
4. Form 4/A Auto-Applied Correction (good): After the night's originals, a 4/A links to one original, its row match settles, and its link and system `apply` (with `replaced_rows`) are written in one transaction. No steward review; the read composes it in SEC-acceptance order.
   Path: `DB_F4 [after originals (full walk)] -> A1 -> A2 -> A3 -> A4 -> DB_AM [link + sys] -> D_RES [No (auto/inert)] -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_BUY`
5. Ambiguous 4/A -> Steward Review (warn): An ambiguous link neither tie-break settles, an unresolved row match, or a `system:held` void is stored with its link; inside the review line it is owed, pages once and waits on the steward panel. Until then the originals stand (a pending void or duplicates set suppresses its targets).
   Path: `A1 -> A2 -> A3 -> A4 -> DB_AM [link + sys] -> D_RES [Yes (review)] -> A_REV [Yes (owed)] -> A_ADM [verdict / undo] -> R_AMEND`
6. Joint Collapse & Internal Transfer (warn): Separate filings of one trade collapse to one row on the 0054 evidence; a buy and a sale between linked filers are tagged `internal_transfer`, kept on the read, left out of every total and named.
   Path: `DB_F4 -> R_LOAD -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> R_PRIV -> DISP_FLOW -> UI_TAPE`
7. Other-Issuer Filing Skipped (drop): A basket member filed a Form 4 as the reporting owner of another company's stock (`issuerCik` outside the member's CIK lineage). Dropped at ingest (`FORM4_OTHER_ISSUER`) with zero rows stored.
   Path: `T1 -> E1 -> E2 -> E3 -> D_ONB [No (full recent)] -> D_SEEN [No (new)] -> F_XML -> D_OTHER [Yes (skip)] -> SKIP_F4`
8. Onboarding Window + Header Fallback (warn): A name still onboarding, inside the nightly cap, reads only Form 4s filed on or after `filed_since` and no 4/A. A listed acceptance that fails the trust test is replaced by the header's `ACCEPTANCE-DATETIME`, else 23:59:59 ET of the filing date.
   Path: `T1 -> E1 -> E2 -> E3 -> D_ONB [Yes (windowed)] -> P_ONB -> D_SEEN [No (new)] -> F_XML -> D_OTHER [No (keep)] -> D_ACC [No (drifted)] -> F_HDR -> D_DATE [No (plausible)] -> DB_F4`

## Who can do what

| Entry point, route, or CLI | Who | Enforced by |
|---|---|---|
| Nightly `_form4_leg`, `run_amendment_sweep`, `run_amendment_scan`, `run_hold_scan`, onboarding `HISTORY_LEGS`, fast-lane promote (`start_ingest_job`) | Machine (cron sidecar, background thread) | `pipeline/daily.py`, `pipeline/onboarding.py`, `db/write_lock.py`, `routers/workbench.py` (`require_user`, daily allowance for plain users; stewards exempt) |
| `GET/POST /admin/insider-holds` (`approve`, `dismiss`, `decisions/{id}/revoke`) | Steward | `require_super_admin` (`backend/app/routers/admin_insider_holds.py`); append-only `insider_txn_hold_decision` with single-revoke trigger |
| `GET/POST /admin/insider-amendments` (`apply`, `keep`, `add`, `link`, `undo-pick`, `decisions/{id}/revoke`) | Steward | `require_super_admin` (`backend/app/routers/admin_insider_amendments.py`); append-only `insider_amendment_decision` |
| `GET/POST /admin/insider-history-flags` (set and undo tracking-stock cutoff flags) | Steward | `require_super_admin` (`backend/app/routers/admin_insider_history.py`) |
| `python -m pipeline.backfill_predecessor_filings`, `relink_amendments`, `rederive_amendment_matches`, `repair_insider_ownership`, `repair_insider_filer_text`, `repair_insider_trading_symbol`, `repair_adr_insider_misattribution`, `backfill_insider_holds` | Operator | Dry run by default; `--apply` takes the repair lock (exit 75 if busy) and journals a `data_repair` row |
| `python -m pipeline.backfill_accepted`, `python -m pipeline.backfill_aff10b5_1` | Operator | Dry run by default; `--execute` takes the repair lock (exit 75 if busy), appends re-versions and journals a `data_repair` row |
| `python -m pipeline.repair_impossible_txn_dates` | Operator | Dry run by default; an explicit `DATABASE_URL`; `--apply` takes the repair lock and deletes the pre-0082 rows the year rule refuses, journaled |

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

- Only `filings.recent` (about the 1,000 newest filings of all forms) is read. A Form 4 or 4/A listed only on an older `filings.files[]` page is never ingested; `backfill_accepted --deep` reads those pages only to date stored rows.
- A Table I row with no `transactionDate` is neither stored nor held, so no reader sees it.
- A filing that stored and held nothing (no Table I row) is not marked seen; every walk re-reads it from the `forms/` cache.
- The 4/A other-issuer screen compares the issuer with the one CIK being walked, not the lineage, so a 4/A listed under one lineage CIK about another is skipped as another issuer's. Each lineage CIK's 4/As link before the next CIK's originals are stored.
- A held 4/A row (`amendment_row`) is paged once and never applied (not built).
- A forward split missing from the split list restates pre-split bars down against an as-traded buy price, so a real pre-split buy can trip `insider_offmarket_above_high_frac`; the stale-split monitors guard the list.
- A pre-XML-era filing never parses (`FORM4_UNPARSEABLE`); it is counted each pass and retried.
- A co-reporter collapsed into a joint survivor keeps its role in `joint_roles` for seniority, but `activist_stake.holder_screen` reads only the surviving row's `rpt_owner_cik`.
- The buy detector's CORE size test compares the cluster total with `insider_strong_single_usd`; the dial's comment in `domain/config.py` describes a single buy.

## Related

- Interactive flowchart: [form-4-and-4a.html](./form-4-and-4a.html)
- Neighboring charts: [submissions-json.md](./submissions-json.md) (the shared submissions read and filing index), [schedule-13d-13g.md](./schedule-13d-13g.md) (the 13D tape the holder screen reads), [form-8k.md](./form-8k.md), [form-25-and-15.md](./form-25-and-15.md)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning docs: `docs/FILINGS.md`, `docs/DETECTORS.md`, `docs/DISPLAY_SIGNALS.md`, `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/CALL_LOGIC.md`, `docs/CLI.md`, `docs/INVARIANTS.md`
