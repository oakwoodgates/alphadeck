# Form 8-K family processing flowchart

End-to-end processing of the SEC Form 8-K family (`8-K`, `8-K/A`, `8-K12B`, `8-K12B/A`, `8-K12G3`, `8-K12G3/A`, `8-K15D5`, `8-K15D5/A`) across all four platform pipelines: the zero-fetch item-code tape (`fact_corporate_event`) feeding `corporate_risk` and `corporate_catalyst`, nightly succession and predecessor-link scans (`security_predecessor`), full-submission stock-split extraction and call-off guards (`security_split`), and convertible-note term parsing (`fact_dilution` and `dilution_clock`). The machine runs the item-tape leg, stop-facts reads, succession scan, and split detection on the nightly pass and onboarding jobs; stewards ratify predecessor links and split reviews on Admin; the operator runs repair and backfill CLIs; users see results on calls, filings dashboards, Ticker Lookup, and the Scoreboard drawer. Read this companion alongside the interactive visual flowchart in [form-8k.html](./form-8k.html) and the owning docs (`docs/FILINGS.md`, `docs/DETECTORS.md`, `docs/DATA_SOURCES.md`, `docs/CALL_LOGIC.md`).

Where it reaches a call and where it is display only: the Overview's first bullets. An ordinary 8-K reaches a call through `corporate_risk` (a severe item withholds its member on timing, a moderate one trims confidence) and, if switched on, `corporate_catalyst` (a Key-1 conviction that arms only with a Key-2 confirmation). A split 8-K reaches a call only through the confirmed split's effect on the bars, and a succession report only through the predecessor link the steward confirms. Neighboring steps: the shared submissions read and filing index in [submissions-json.md](./submissions-json.md), the other lineage legs in [form-4-and-4a.md](./form-4-and-4a.md) and [schedule-13d-13g.md](./schedule-13d-13g.md), the Form 15 and Form 25 evidence in [form-25-and-15.md](./form-25-and-15.md), the split list's other sources in [periodic-filings.md](./periodic-filings.md), the SPAC radar in [daily-index.md](./daily-index.md), SEC's ticker map in [sec-ticker-files.md](./sec-ticker-files.md), and the call rules in `docs/CALL_LOGIC.md`.

Generated from the data block of [form-8k.html](./form-8k.html) by `python scripts/flowcharts.py --write`: edit the data, never this file. CI runs `--check`.

## Overview

Current reports (`8-K`, `8-K/A`) and successor-issuer reports (`8-K12B`, `8-K12G3`, `8-K15D5` and amendments) serve four distinct pipelines in Alpha Deck: the zero-fetch item-code tape (`fact_corporate_event`) powering corporate risk and catalyst signals, nightly succession and predecessor-link recommendations (`security_predecessor`), full-submission stock-split extraction and call-off guards (`security_split`), and convertible-note term parsing (`fact_dilution` -> `dilution_clock`).

- Tables: `fact_corporate_event`, `security_predecessor`, `security_split` (+ `split_vendor_pull`), and `fact_dilution` (all `DATA_TENANT_ID`, append-only `no_update`).
- Call inputs: the item tape through `corporate_risk` (`CORPORATE_RISK`, `Role.RISK_SIGNAL`, default ON) and `corporate_catalyst` (`CATALYST`, `Role.ENTRY_TRIGGER`, 5.02 only, parked OFF); a split the 8-K confirms, through the price leg's rescaled bars and the split-night hold; a standing predecessor link, through the lineage every filing leg walks; `fact_dilution` through `dilution_clock` (`DILUTION_RISK`), which only the demo seed writes today.
- Display only: the Filings reader's dashboards and Ticker Lookup, Scoreboard episode drawers, rename and deregistration evidence on Admin, the Thesis Gardener's lifecycle alerts, the SPAC radar, Admin Splits and Admin Successor CIK. The replay mirror exports the tape for backtests.
- Forms Stored (8 strings): `8-K`, `8-K/A`, `8-K12B`, `8-K12B/A`, `8-K12G3`, `8-K12G3/A`, `8-K15D5`, `8-K15D5/A`
- Item Tape & Public Clock: `fact_corporate_event` · `valid_from = public_date(accepted, filed)` · 0 extra fetches
- Event Detectors: `corporate_risk` (3.01, 3.02, 4.01, 4.02, 1.03) · `corporate_catalyst` (5.02, parked)
- Full-Text Readers: Splits (`3.03`, `5.03`, `7.01`, `8.01`) + Call-offs · Convertible notes (`converts.py`)
- Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability, #8 Single dilution overhang, #9 Recall is sacred, #10 Model recommends, person decides, #11 Exact membership, #12 DATA tenant, WB#1 Reversibility, WB#2 Keep it visible

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| 8-K family form constants | `backend/domain/edgar_forms.py` | `ORDINARY_8K_FORMS, SUCCESSION_8K_FORMS, CORPORATE_EVENT_FORMS, is_succession_8k` | `E3` |
| Submissions enumeration & item/dereg/rename parsers | `backend/ingest/edgar/submissions.py` | `form8k_filings, parse_item_codes, name_change_filings, deregistration` | `E3` |
| 8-K append-if-changed ingest & public acceptance helper | `backend/ingest/edgar/form8k.py, acceptance.py` | `ingest_form8k, existing_8k_events, filing_acceptance, filing_index_url, public_date` | `CLK` |
| Nightly leg, CIK lineage, stop-facts & split hook | `backend/pipeline/ingest_thesis.py, onboarding.py` | `_form8k_leg, _filers, _stop_facts, _ingest_one, HISTORY_LEGS` | `T1` |
| Item tape schema & acceptance column | `backend/db/migrations/` | `0038_fact_corporate_event.sql, 0072_filing_acceptance_dates.sql` | `DB` |
| Corporate risk & catalyst detectors + policy map | `backend/signals/corporate_events.py, corporate_risk.py, corporate_catalyst.py` | `event_facts, live_policy_items, detect, score, horizons; CallConfig.corporate_event_items` | `D_ITEM` |
| Succession reader, predecessor scan & Admin routes | `backend/ingest/edgar/succession.py, pipeline/successor_cik.py, app/routers/admin_price_feed.py` | `succession_filings, succession_context, run_successor_scan, security_predecessor (0225)` | `D_REL` |
| Split extractor, SGML submission splitter, call-off reader & matcher | `backend/ingest/edgar/split_filing.py, submission.py, split_calloff.py, domain/splits.py, domain/split_calloffs.py` | `extract_split_screened, submission_documents, FilingDocument, read_sentence, decide, with_tape, refuse_called_off` | `SP_EXT` |
| Nightly split detector, backfill & Admin Splits | `backend/pipeline/detect_splits.py, backfill_splits.py, split_history.py, app/routers/admin_splits.py` | `detect_security, plan_against, SPLIT_8K_ITEMS, security_split (0052/0061/0236)` | `SP_DEC` |
| Convertible-note parser & dilution detector | `backend/ingest/edgar/converts.py, signals/dilution_clock.py` | `parse_convert_terms, discover_convert_issuance, ingest_convert_terms, overhang_pct, score` | `CONV_SCAN` |
| Display readers, replay Key-1, mirror export & SPAC radar | `backend/dashboards/filings.py, scoreboard/overlays.py, replay/key1.py, replay/export.py, radar/spac.py` | `rows_from_corporate_events, episode_corporate_events, trigger_source, FACT_TABLES` | `DIRECT` |
| Operator repair & predecessor backfill CLIs | `backend/pipeline/` | `repair_filing_dates, backfill_predecessor_filings, backfill_splits, detect_splits` | `REPAIR` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Ingest & 8-K Tape"]
        T1(["Ingest Entry Points: Nightly #124; Onboard #124; Promote #124; Backfill"])
        E1["Resolve CIK Lineage: _filers(conn, sec)"]
        E2[["Submissions JSON: submissions/CIK{10}.json (shared cache)"]]
        E3["Match 8 Forms & Parse Items: CORPORATE_EVENT_FORMS · NULL if blank"]
        P0["Load Latest per Accession: existing_8k_events(security_id)"]
        D_CHG{"Matches Stored Surface?: (form, items, filed) — accepted excluded"}
        SKIP_IDEM("Skip Duplicate Append: 0 rows written (idempotent)")
        CLK["Resolve Acceptance & valid_from: filing_acceptance() -#gt; public_date(accepted, filed)"]
        DB[("Append to fact_corporate_event: DATA_TENANT_ID · recorded_at = now() · no_update")]
        REPAIR(["Repair & Backfill CLIs: repair_filing_dates · backfill_predecessor"])
    end
    subgraph S2["2. Event Detectors & Calls"]
        D_SW{"Detector Master Switch ON?: corporate_risk (ON) #124; corporate_catalyst (OFF)"}
        NOOP_SW("No Fire (0 PIT Reads): detect() returns None immediately")
        D_SUCC{"PIT Read: Succession Form?: event_facts() cuts SUCCESSION_8K_FORMS"}
        SKIP_SUCC("Skip Succession Report: 8-K12B/12G3/15D5 stay on tape & UI (#9)")
        D_ITEM{"Live Policy-Mapped Item?: live_policy_items() · CallConfig.corporate_event_items"}
        NOOP_EV("No Fire (Stored Only): NULL items, unmapped (1.01, 2.02...), or expired")
        SIG_RISK(["Emit CORPORATE_RISK: 3.01/3.02/4.01 moderate · 4.02/1.03 severe"])
        SIG_CAT(["Emit CATALYST (FLIP): 5.02 personnel · Key-1 conviction"])
        ASM["Call Assembler: Severe risk vetoes timing · Moderate cuts confidence · 5.02 WARMS"]
        CALL_OUT[/"CallCard, Editions, Scoreboard & Replay: Board · Cockpit · Editions · key1='corporate_catalyst'"/]
    end
    subgraph S3["3. Succession & Predecessors"]
        SUCC_RD["Read Succession & Stop-Facts: _stop_facts: 8-K12B/12G3/15D5, 5.03, Form 15+8-K"]
        D_REL{"Unlinked Successor & Relevance?: No lineage link · age · own_history · wrong_direction"}
        SUCC_QUIET("Quiet Fold on Admin: stale_report #124; own_history #124; steward ack · no page")
        AUX_MON[/"Rename & Deregistration Evidence: Item 5.03 -#gt; rename_probe · Form 15+8-K -#gt; tape_health"/]
        SUCC_ADM[/"Admin Successor CIK Panel: Pages once · Link predecessor or No link needed"/]
        DB_PRED[("Append security_predecessor: 0225 no_update · Undo inverse · feeds E1 lineage")]
    end
    subgraph S4["4. Split Filings & Call-Offs"]
        SP_CLI(["Split Run Entry Points: Nightly detect_splits · split_history · backfill"])
        SP_SEL["Select Split-Item 8-Ks (6-K/Reg A): 3.03/5.03 charter · 7.01/8.01 catch-all · NULL"]
        SP_EXT[["Fetch Full .txt & Deterministic Extract: forms/{acc}/{acc}.txt + SHA-1 memo · EX-99.x · restatement & known_for"]]
        MASSIVE[["Massive.com Splits & Tape: 1 nightly pull · WIDE_FORMS · first-served bars"]]
        SP_CO{"Call-Off Wording or Abstain?: split_calloff.read_sentence() · ranges · past · ADS"}
        SP_UNP("Abstain (CALLED_OFF / Unplaced): Run artifact · blocks tape confirm · demote trigger")
        SP_DEC{"Two-Source Exact Agreement?: decide() · with_tape() · refuse_called_off()"}
        SP_CONF[("Confirmed / Announced: security_split · applied by price leg tonight")]
        SP_REV[/"Needs Review / Demoted -#gt; Admin: /admin/splits (require_super_admin) · WB#1 inverse"/]
    end
    subgraph S5["5. Converts & Display"]
        CONV_SCAN[["Convertible-Note 8-K Parser: converts.py · demo seed only"]]
        DB_DIL[("Append to fact_dilution: DATA_TENANT_ID · valid_from = issued_date · no_update")]
        DIL_SIG(["dilution_clock & Workbench Meter: overhang_pct() ONCE -#gt; DILUTION_RISK (veto if severe) + meter"])
        DIRECT[/"Filings Dashboards · Episode Drawers · Replay Mirror · SPAC Radar: dashboards/filings.py (Evidence Ledger, Chain Map, Read-Throughs, Ticker Lookup) · overlays.py · replay/export.py · radar/spac.py"/]
    end

    T1 --> E1
    E1 --> E2
    E2 --> E3
    E3 --> P0
    P0 --> D_CHG
    D_CHG -->|"Yes (unchanged)"| SKIP_IDEM
    D_CHG -->|"No (new / items resolved)"| CLK
    CLK --> DB
    REPAIR -.->|"repair / backfill"| DB
    DB --> D_SW
    DB -.->|"8-K split items"| SP_SEL
    DB -.->|"direct tape read"| DIRECT
    E2 -.->|"cached submissions"| SUCC_RD
    E2 -.->|"submissions (6-K/8-K)"| SP_SEL
    E2 -.->|"uncalled scanner only"| CONV_SCAN
    D_SW -->|"Disabled"| NOOP_SW
    D_SW -->|"Enabled (PIT read)"| D_SUCC
    D_SUCC -->|"Yes (8-K12B/12G3/15D5)"| SKIP_SUCC
    D_SUCC -->|"No (8-K / 8-K/A)"| D_ITEM
    D_ITEM -->|"None / unmapped"| NOOP_EV
    D_ITEM -->|"Risk item (ON)"| SIG_RISK
    D_ITEM -->|"5.02 trigger (parked)"| SIG_CAT
    SIG_RISK --> ASM
    SIG_CAT --> ASM
    ASM --> CALL_OUT
    SUCC_RD --> D_REL
    SUCC_RD -.->|"5.03 / Form 15+8-K"| AUX_MON
    D_REL -->|"Quiet / acked"| SUCC_QUIET
    D_REL -->|"Owed (loud)"| SUCC_ADM
    SUCC_ADM -->|"Steward links"| DB_PRED
    SP_CLI --> SP_SEL
    SP_SEL --> SP_EXT
    SP_EXT --> SP_CO
    SP_CO -->|"Yes (abstain)"| SP_UNP
    SP_CO -->|"No (ratio+date)"| SP_DEC
    MASSIVE -.->|"Massive.com + tape"| SP_DEC
    SP_DEC -->|"Yes (2 sources)"| SP_CONF
    SP_DEC -->|"No / demoted"| SP_REV
    SP_UNP -.->|"demote / warn"| SP_REV
    CONV_SCAN --> DB_DIL
    DB_DIL --> DIL_SIG
    DB_DIL -.->|"dilution & export"| DIRECT
```

## Steps

### 1. Ingest & 8-K Tape

Stage `S1`: pipeline/ingest_thesis.py::_form8k_leg · fact_corporate_event

- `T1` Ingest Entry Points (Nightly | Onboard | Promote | Backfill), trigger.
  Invokes `_form8k_leg` per resolved basket member inside the shared `DATA_TENANT_ID`, immediately after `_form4_leg` and before `_schedule13_leg`, the filing-index leg and split detection.
  - Nightly pass (`pipeline/daily.py` -> `ingest_thesis.py::_ingest_one`) runs `_form8k_leg` in its own isolated transaction under the company advisory lock (`db/write_lock.py`). Unlike Form 4 and 13D/G, `_form8k_leg` takes NO `filed_since` window because the item tape costs zero extra fetches. It does not run for a cold name deferred past `onboard_nightly_max_names`, for a company another writer holds past the lock wait (`lock_busy`: no leg runs, the stop facts are still read), or for a company already walked this pass for another thesis (`pipeline/walk_memo.py` copies the result).
  - Cold-name onboarding (`pipeline/onboarding.py`) treats `form8k` as one of the three `HISTORY_LEGS` (`form4`, `form8k`, `schedule13`) that gate `done`.
  - Fast-lane Workbench promote (`start_ingest_job`) and predecessor backfill CLI (`pipeline/backfill_predecessor_filings.py`, dry-run default, `--apply` holds `repair_lock_or_exit`) run the exact same `_form8k_leg`.
  - Code: `backend/pipeline/ingest_thesis.py::_form8k_leg`, `backend/pipeline/onboarding.py::HISTORY_LEGS`, `backend/pipeline/backfill_predecessor_filings.py`
  - Invariants: #11 Exact membership, #12 DATA tenant
- `E1` Resolve CIK Lineage (_filers(conn, sec)), process.
  Enumerates every CIK in the security's lineage (current CIK first) so reorganizations and redomiciles do not sever historical 8-Ks. Empty `sec.cik` returns `()` with zero fetches.
  - Includes current `security_master.cik`, prior CIKs from standing steward successor-CIK adopts (`security_cik_change`), and standing steward predecessor links (`security_predecessor`).
  - Each filing's `source_ref` EDGAR index URL is built from its own filer CIK; the surface comparison deduplicates any accession listed by two CIKs.
  - Code: `backend/securities/cik_lineage.py`, `backend/pipeline/ingest_thesis.py::_filers`
  - Invariants: #9 Recall is sacred, #11 Exact membership
- `E2` Submissions JSON (submissions/CIK{10}.json (shared cache)), external.
  Reads the company's EDGAR submissions index already cached moments earlier by `_form4_leg` (and prefetched by `pipeline/fetch_ahead.py` across the CIK lineage). Zero extra SEC requests for the item tape.
  - Walks `filings.recent` (~1,000 newest filings of all forms); older `filings.files[]` archive pages are not walked by `_form8k_leg`.
  - `form8k_filings` reads the parallel arrays `form`, `accessionNumber`, `filingDate`, `items` and `acceptanceDateTime` (never `primaryDocument`).
  - The same cached submissions document also feeds `_stop_facts` (Stage 3) and split candidate enumeration (Stage 4). The convert scanner (Stage 5) would read it too, but nothing calls it.
  - Code: `backend/ingest/edgar/client.py::EdgarClient`, `backend/ingest/edgar/submissions.py::fetch_submissions`, `backend/pipeline/fetch_ahead.py`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `E3` Match 8 Forms & Parse Items (CORPORATE_EVENT_FORMS · NULL if blank), process.
  Filters `filings.recent` to `domain.edgar_forms.CORPORATE_EVENT_FORMS` and splits each row's comma-joined `items` string via `parse_item_codes`.
  - Ordinary 8-K forms (`ORDINARY_8K_FORMS`): `8-K`, `8-K/A`.
  - Succession reports (`SUCCESSION_8K_FORMS`): `8-K12B`, `8-K12B/A`, `8-K12G3`, `8-K12G3/A`, `8-K15D5`, `8-K15D5/A`.
  - `parse_item_codes` trims comma-separated codes (`'1.01,9.01'` -> `['1.01', '9.01']`). Absent or blank strings parse to `None` (never `[]`) so 'not yet resolved by EDGAR' never conflates with 'no items'.
  - Code: `backend/domain/edgar_forms.py::CORPORATE_EVENT_FORMS`, `backend/ingest/edgar/submissions.py::form8k_filings`, `backend/ingest/edgar/submissions.py::parse_item_codes`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `P0` Load Latest per Accession (existing_8k_events(security_id)), process.
  Queries `DISTINCT ON (accession) ... ORDER BY accession, recorded_at DESC, id DESC` on `fact_corporate_event` for `(tenant_id, security_id)` to build the append-if-changed compare surface.
  - Reads `accession`, `form`, `items`, `filed`, and `accepted`.
  - The latest stored version per accession represents what the current as-of tape says.
  - Code: `backend/ingest/edgar/form8k.py::existing_8k_events`
  - Invariants: #12 DATA tenant
- `D_CHG` Matches Stored Surface? ((form, items, filed) — accepted excluded), decision.
  Compares `(form, items, filed)` against the latest stored row for this accession. `accepted` is deliberately excluded so ingest never re-dates old rows on its own.
  - If `prior` exists and `(form, items, filed)` matches -> skip write (count-the-table idempotent).
  - If new accession, OR surface changed — notably `items` resolving from `NULL` to real codes once EDGAR classifies the filing — proceed to public clock and append a new version (`reversioned++`).
  - Code: `backend/ingest/edgar/form8k.py::ingest_form8k`
  - Invariants: #1 No lookahead
- `SKIP_IDEM` Skip Duplicate Append (0 rows written (idempotent)), skip.
  The tape already records this exact `(form, items, filed)` surface; nothing is written.
  - Idempotency tests assert `count(*)` on `fact_corporate_event` before and after a re-run.
  - Code: `backend/ingest/edgar/form8k.py::ingest_form8k`
- `CLK` Resolve Acceptance & valid_from (filing_acceptance() -> public_date(accepted, filed)), process.
  Dates the filing by when EDGAR made it public so evening 8-Ks submitted after 17:30 ET count that night instead of waiting for the next business day's `filingDate`.
  - 1. Trust listed `acceptanceDateTime` if ET date == `filed` (06:00-22:00 ET), OR if ET date is the prior SEC business day and 17:30-22:00 ET (Regulation S-T Rule 13(a)(2) evening roll).
  - 2. Else check disk-cached `<accession>-index-headers.html` ONLY (`cached_header_acceptance`, 0 network requests) under the same trust test.
  - 3. Else carry forward `prior.accepted` if `prior.filed == filed` (re-version never loses a known time).
  - 4. Else `accepted = None` (`dated_by_filing++`); `valid_from = edgar_night(accepted)` if trusted, else `filed` (late, never early).
  - Code: `backend/ingest/edgar/form8k.py::filing_acceptance`, `backend/ingest/edgar/acceptance.py::resolve_public_acceptance`, `backend/ingest/edgar/acceptance.py::public_date`
  - Invariants: #1 No lookahead
- `DB` Append to fact_corporate_event (DATA_TENANT_ID · recorded_at = now() · no_update), store.
  Appends an immutable versioned row to `fact_corporate_event` with `source_ref` pointing to the EDGAR filing-index URL, then commits the leg's own transaction.
  - Columns: `id`, `tenant_id`, `security_id`, `form`, `items` (`text[]`, nullable), `accession`, `filed`, `accepted` (timestamptz, nullable), `source_ref`, `valid_from`, `valid_to`, `recorded_at`.
  - Natural identity: `(tenant_id, security_id, accession)`; version unique adds `recorded_at`. Protected by Postgres `BEFORE UPDATE` trigger `no_update`.
  - Stores EVERY 8-K and succession form regardless of item cut (#9 recall); policy is applied only on read.
  - Code: `backend/db/migrations/0038_fact_corporate_event.sql`, `backend/db/migrations/0072_filing_acceptance_dates.sql`, `backend/db/bitemporal.py::append_fact`
  - Invariants: #1 No lookahead, #6 Explainability, #9 Recall is sacred, #12 DATA tenant
- `REPAIR` Repair & Backfill CLIs (repair_filing_dates · backfill_predecessor), trigger.
  Operator maintenance CLIs. Both are dry-run by default; `--apply` acquires `repair_lock_or_exit` (exit 75 if busy) and logs a `data_repair` journal row (`repair_filing_dates` also checks before/after table counts).
  - `pipeline.repair_filing_dates` (`--tables 8k`): cache-only (0 SEC requests); appends re-dated versions when trusted acceptance falls on an earlier market day (`--same-day` opts into same-day) and calls `mark_changed`.
  - `pipeline.backfill_predecessor_filings`: runs `_form8k_leg` (with Form 4, 13D/G, and filing index) for newly linked predecessor CIKs immediately instead of waiting for the next nightly pass.
  - Code: `backend/pipeline/repair_filing_dates.py`, `backend/pipeline/backfill_predecessor_filings.py`
  - Invariants: #1 No lookahead

### 2. Event Detectors & Calls

Stage `S2`: signals/corporate_events.py · corporate_risk.py · corporate_catalyst.py · calls/assembler.py

- `D_SW` Detector Master Switch ON? (corporate_risk (ON) | corporate_catalyst (OFF)), decision.
  Each detector checks its own master switch FIRST in `detect()` before performing any point-in-time table read (`score()` stays ungated for pure tests).
  - `CallConfig.corporate_risk_enabled` defaults ON; `CallConfig.corporate_catalyst_enabled` stays parked OFF by default.
  - Replay CLI overrides independently via `--corporate-risk` / `--no-corporate-risk` (`ALPHADECK_CORPORATE_RISK`) and `--corporate-catalyst` / `--no-corporate-catalyst` (`ALPHADECK_CORPORATE_CATALYST`).
  - Code: `backend/signals/corporate_risk.py::detect`, `backend/signals/corporate_catalyst.py::detect`, `backend/domain/config.py::CallConfig`
- `NOOP_SW` No Fire (0 PIT Reads) (detect() returns None immediately), skip.
  When a detector's switch is OFF, `detect()` returns `None` without touching `pit.corporate_event_facts`. Stored rows remain intact on the tape and visible in UI drawers.
  - `corporate_catalyst` currently takes this branch in production while `corporate_risk` proceeds.
  - Code: `backend/signals/corporate_catalyst.py::detect`, `backend/signals/corporate_risk.py::detect`
- `D_SUCC` PIT Read: Succession Form? (event_facts() cuts SUCCESSION_8K_FORMS), decision.
  Reads `pit.corporate_event_facts(security_id)` with unbounded horizon (`fact_corporate_event: None`), then filters out succession reports by FORM in `event_facts()`.
  - The live call reads on the record clock (`recorded_at <= known_at`, `valid_from <= asof`); a history view and a public-clock replay gate each version on its `accepted` time, else its `filed` date (`db/public_clock.py`).
  - Both `corporate_risk` and `corporate_catalyst` share `signals/corporate_events.py::event_facts` on live Postgres and replay DuckDB.
  - Cut is strictly by FORM (`is_succession_8k`: `8-K12B`, `8-K12G3`, `8-K15D5` and `/A`), never by item code. Ordinary `8-K` / `8-K/A` rows carrying the same items still evaluate normally.
  - Code: `backend/signals/corporate_events.py::event_facts`, `backend/domain/edgar_forms.py::is_succession_8k`, `backend/db/public_clock.py`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #9 Recall is sacred
- `SKIP_SUCC` Skip Succession Report (8-K12B/12G3/15D5 stay on tape & UI (invariant #9)), skip.
  A successor issuer's reorganization report carries ordinary item codes (such as `3.01` listing transfer, `3.02` share exchange, `5.02` carried-over officers) that describe the reorganization rather than a risk or catalyst.
  - Never fires, arms, vetoes, or rides a signal's provenance.
  - Remains stored on `fact_corporate_event` and visible on filings dashboards and episode drawers. The predecessor scan (Stage 3) never reads the tape: it reads the same report from the submissions JSON through `_stop_facts`.
  - The split reader's tape path (`backfill_splits._corporate_events`) does not cut succession forms: a stored succession report carrying a split item is read for a split, with no screen (`screen_of` returns `SCREEN_NONE`).
  - Code: `backend/signals/corporate_events.py::event_facts`, `backend/domain/edgar_forms.py::SUCCESSION_8K_FORMS`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `D_ITEM` Live Policy-Mapped Item? (live_policy_items() · CallConfig.corporate_event_items), decision.
  Matches each ordinary 8-K's `items` against `CallConfig.corporate_event_items` for the detector's role (`RISK_SIGNAL` or `ENTRY_TRIGGER`) and tests `entry_signal_is_live(valid_from, policy.liveness_days, asof)`.
  - Evidence/policy seam: item policy lives in `CallConfig` and is applied on read, so retuning re-derives every call with zero re-ingest.
  - Rows with `valid_from > asof`, `items = None` (unresolved), unmapped items (such as `1.01`, `2.02`, `7.01`, `8.01`, `9.01`), or expired liveness windows yield no triples.
  - Freshness for risk signals is detector-enforced here because the assembler does not age risk signals.
  - Code: `backend/signals/corporate_events.py::live_policy_items`, `backend/domain/config.py::CorporateEventItemPolicy`, `backend/signals/common.py::entry_signal_is_live`
  - Invariants: #1 No lookahead, #3 Deterministic triggers
- `NOOP_EV` No Fire (Stored Only) (NULL items, unmapped (1.01, 2.02...), or expired), skip.
  Returns `None` from `score()`. Item `1.01` (material definitive agreement) stays stored on the tape for recall and display but is absent from the policy map so financing agreements do not fire bullish catalysts.
  - If `items` was `NULL` and EDGAR later populates a mapped item, the next nightly pass re-versions `fact_corporate_event` and the detector evaluates it on read.
  - Code: `backend/signals/corporate_risk.py::score`, `backend/signals/corporate_catalyst.py::score`
  - Invariants: #7 Inverse loudness, #9 Recall is sacred
- `SIG_RISK` Emit CORPORATE_RISK (3.01/3.02/4.01 moderate · 4.02/1.03 severe), event.
  Emits ONE `SignalEvent(role=RISK_SIGNAL, kind=CORPORATE_RISK, grade=None)` per security, headlined by the max-severity live item with every other live risk item enumerated in label and provenance.
  - Deterministic sort key: `(policy.score, valid_from, accession, item)` descending for live/replay byte parity.
  - Moderate items (`3.01` listing deficiency, `3.02` unregistered equity sales, `4.01` auditor change) score below `risk_block_severity` (counter-case + single confidence haircut).
  - Severe items (`4.02` non-reliance/restatement, `1.03` bankruptcy) score `>= risk_block_severity` and withhold the Armed call on timing. Label displays SEC `filed` date while `asof` uses public `valid_from`.
  - Code: `backend/signals/corporate_risk.py::score`, `backend/domain/enums.py::Kind.CORPORATE_RISK`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #13 Pure & deterministic
- `SIG_CAT` Emit CATALYST (FLIP) (5.02 personnel · Key-1 conviction), event.
  When `corporate_catalyst_enabled` is ON, emits ONE `SignalEvent(role=ENTRY_TRIGGER, kind=CATALYST)` from the strongest live trigger item (currently Item `5.02` officer/director departure or appointment, `CatalystType.PERSONNEL`, `Grade.FLIP`).
  - Selection key: `(policy.grade is Grade.CORE, valid_from, accession, item)` max; all live trigger items ride `provenance` chronologically with `source='8-k'`.
  - Reuses `Kind.CATALYST` so `conviction_kinds`, co-location arming, and `call_grade=max` compose with zero assembler changes.
  - Code: `backend/signals/corporate_catalyst.py::score`, `backend/domain/enums.py::Kind.CATALYST`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #14 Property-keyed behavior
- `ASM` Call Assembler (Severe risk vetoes timing · Moderate cuts confidence · 5.02 WARMS), process.
  Composes `CORPORATE_RISK` and `CATALYST` purely by role, score, and kind membership with zero 8-K special-casing.
  - Severe `CORPORATE_RISK` (`score >= risk_block_severity`) withholds an Armed call on timing (never vetoes the thesis; advisory gate logs overrides).
  - Moderate `CORPORATE_RISK` contributes counter-case context and one confidence penalty per active risk kind (`calls/confidence.py::_max_score_by_kind`).
  - When enabled, `CATALYST` (`5.02`) is a Key-1 conviction: WARMS alone and ARMS only with a co-located Key-2 confirmation.
  - Code: `backend/calls/assembler.py`, `backend/calls/confidence.py`
  - Invariants: #4 Opinionated on timing, #5 Advisory only, #7 Inverse loudness, #13 Pure & deterministic, #14 Property-keyed behavior
- `CALL_OUT` CallCard, Editions, Scoreboard & Replay (Board · Cockpit · Editions · key1='corporate_catalyst'), ui.
  Surfaces live and historical CallCards across the Board, Cockpit, nightly Editions, Scoreboard, and backtest Replay.
  - Replay Key-1 attribution (`replay/key1.py::trigger_source`) distinguishes `Kind.CATALYST` detectors by `Provenance.source`: `'8-k'` classifies as `'corporate_catalyst'` (precedence behind `'insider'`, `'activist'`, and `'ratified_catalyst'`, ahead of `'revenue_accel'` and `'theme'`).
  - Code: `backend/replay/key1.py::trigger_source`, `backend/replay/run.py`
  - Invariants: #6 Explainability

### 3. Succession & Predecessors

Stage `S3`: ingest/edgar/succession.py · pipeline/successor_cik.py · _stop_facts

- `SUCC_RD` Read Succession & Stop-Facts (_stop_facts: 8-K12B/12G3/15D5, 5.03, Form 15+8-K), process.
  After the price leg in `_ingest_one` (and for a lock-busy name in `_held_result`), `_stop_facts` walks the current CIK's cached submissions JSON, never a predecessor's, to extract succession reports, succession context, item-5.03 name-change 8-Ks, and Form 15 deregistration 8-Ks. A fault degrades to empty evidence.
  - `succession_filings` extracts `SUCCESSION_8K_FORMS`; `succession_context` anchors on the newest original succession report to check prior `PERIODIC_FORMS` (`own_history`), post-anchor `EXIT_FORMS` (`15*`/`25*`), and `CARRY_ON_FORMS` + active ticker stand-down (`reporting_after_exit`).
  - `name_change_filings` reads ordinary `8-K`/`8-K/A` with Item `5.03` (explicitly excluding succession forms).
  - `deregistration` pairs the newest Form 15 with `CORPORATE_EVENT_FORMS` carrying `1.03`, `2.01`, `3.03`, `5.01` or `8-K15D5`/`/A` filed within `DEREGISTRATION_EVENT_DAYS` up to it.
  - Code: `backend/pipeline/ingest_thesis.py::_stop_facts`, `backend/ingest/edgar/succession.py::succession_context`, `backend/ingest/edgar/submissions.py::name_change_filings`, `backend/ingest/edgar/submissions.py::deregistration`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `D_REL` Unlinked Successor & Relevance? (No lineage link · age · own_history · wrong_direction), decision.
  Nightly `run_successor_scan` (live passes only, read-only DB connection, fail-open) checks members with succession filings whose CIK lineage has no predecessor link, finds qualifying sibling master rows, and classifies relevance on pass `asof`.
  - Qualifying sibling (`PredecessorCandidate`): another `security_master` row holding the member's ticker or `price_symbol` whose CIK SEC's ticker map no longer lists (exact identifiers only, #11; never parses 8-K12B prose). One match -> `recommended`; zero or multiple -> `predecessor unknown` (steward types CIK).
  - Rule 1 (time limit): newest succession report older than `asof - predecessor_link_relevance_days` -> `quiet_reason = 'stale_report'`.
  - Rule 2 (own history): periodic report strictly before original succession report -> `quiet_reason = 'own_history'` (short window stays loud).
  - Rule 3 (`wrong_direction`): exit form (`15*`/`25*`) on/after anchor without `reporting_after_exit` stays LOUD regardless of rules 1-2 with `recommended = None` (move to successor instead). Also checks `predecessor_link_ack`.
  - Code: `backend/pipeline/successor_cik.py::run_successor_scan`, `backend/pipeline/successor_cik.py::PredecessorRow`
  - Invariants: #1 No lookahead, #10 Model recommends, person decides, #11 Exact membership
- `SUCC_QUIET` Quiet Fold on Admin (stale_report | own_history | steward ack · no page), skip.
  Non-owed predecessor rows move to the Admin panel's quiet fold with their exact reason, remain linkable by the steward, and never page.
  - A steward's 'No link needed' (`predecessor_link_ack`, migration 0234) is keyed by `(security_id, member_cik, succession_accession)` (storing the newest succession accession) so a brand-new succession report reopens it automatically.
  - Code: `backend/pipeline/successor_cik.py::PredecessorRow.owed`, `backend/db/migrations/0234_predecessor_link_ack.sql`
  - Invariants: #7 Inverse loudness, WB#2 Keep it visible
- `AUX_MON` Rename & Deregistration Evidence (Item 5.03 -> rename_probe · Form 15+8-K -> tape_health), ui.
  Display-only evidence read from the same cached submissions walk: Item `5.03` ordinary 8-Ks accompany ticker rename recommendations, and Form 15 + 45-day 8-K events explain never-priced deregistered names.
  - Rename probe (`pipeline/rename_probe.py`) cites `name_change_filings` beside EDGAR `formerNames` on Admin Price feed repairs.
  - Tape health (`pipeline/tape_health.py`) displays `deregistration` SEC item titles only (never reading filing prose).
  - Thesis Gardener (`pipeline.gardener`, or Build Studio's gardener check, cache only; its own submissions read per member's current CIK) runs `gardener/detectors.py::detect_lifecycle_events`: `submissions.form8k_filings` (every 8-K-family form, succession reports included) gives `bankruptcy_8k` on Item `1.03` and `merger_close_8k` on Item `5.01`, or `2.01` when EDGAR lists no ticker; `submissions.deregistration` gives `deregistration_form15`. Applied (`--apply`, or always from Build Studio), it appends `fact_security_lifecycle` and writes one quiet Inbox alert; the Lifecycle Alerts reader (`radar/lifecycle.py`) shows them. Display only.
  - Code: `backend/pipeline/rename_probe.py`, `backend/pipeline/tape_health.py`, `backend/gardener/detectors.py::detect_lifecycle_events`, `backend/radar/lifecycle.py`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `SUCC_ADM` Admin Successor CIK Panel (Pages once · Link predecessor or No link needed), ui.
  Owed new rows page once via `notify` (`carried_successors` diff key). The steward ratifies every link or successor-CIK adopt on Admin (`/admin/price-feed/...`, `require_super_admin`).
  - Also surfaces successor-CIK recommendations when a stored CIK lists `edgar_tickers == ()` while SEC's ticker map assigns our symbol to a new CIK (displaying the successor's `8-K12B`/`8-K12G3` as evidence).
  - Linking a predecessor makes zero network requests and changes no `security_master` column.
  - Code: `backend/app/routers/admin_price_feed.py`, `backend/notify/__init__.py`
  - Invariants: #10 Model recommends, person decides, WB#1 Reversibility
- `DB_PRED` Append security_predecessor (0225 no_update · Undo inverse · feeds E1 lineage), store.
  Appends a `link` row to `security_predecessor` (migration 0225, `DATA_TENANT_ID`, `no_update`). Reversing appends an `undo` row naming the link (WB#1).
  - Once standing, `securities/cik_lineage.py` includes the predecessor CIK in `_filers(conn, sec)` (Node `E1`) on the next nightly pass, or immediately via `pipeline.backfill_predecessor_filings --apply`.
  - This is where a succession report reaches a call: the Form 4, 8-K and 13D/G legs then store the predecessor's filings, which the insider, corporate-event and activist detectors read as the member's own. A member with any standing predecessor (a link or a successor-CIK adopt) gets no further link row.
  - Code: `backend/db/migrations/0225_security_predecessor.sql`, `backend/repositories/predecessor_link_repo.py`, `backend/securities/cik_lineage.py`
  - Invariants: #11 Exact membership, #12 DATA tenant, WB#1 Reversibility

### 4. Split Filings & Call-Offs

Stage `S4`: ingest/edgar/split_filing.py · split_calloff.py · pipeline/detect_splits.py · domain/splits.py

- `SP_CLI` Split Run Entry Points (Nightly detect_splits · split_history · backfill), trigger.
  Runs per company in `_ingest_one` after the 8-K, 13D/G and filing-index legs and BEFORE the price leg so confirmed splits rescale tonight's bars on night one. Also runs in onboarding (`split_history`) and operator CLI (`backfill_splits`).
  - Nightly (`pipeline/detect_splits.py`): one whole-market Massive.com pull (`POLYGON_LOOKBACK_DAYS`), then per-company check inside its own fail-open transaction.
  - Newcomer fill (`pipeline/split_history.py`): runs in the 30-min onboarding job outside the nightly window for any live basket joiner lacking a `security_split_history` row.
  - Operator CLIs (`pipeline.detect_splits`, `pipeline.backfill_splits`): dry-run by default; `--apply` holds the call-of-record lock (`run_lock`, exit 75 if busy).
  - Code: `backend/pipeline/detect_splits.py`, `backend/pipeline/split_history.py`, `backend/pipeline/backfill_splits.py`
  - Invariants: #1 No lookahead
- `SP_SEL` Select Split-Item 8-Ks (6-K/Reg A) (3.03/5.03 charter · 7.01/8.01 catch-all · NULL), process.
  `SecReader.refs` merges two lists by accession: stored `fact_corporate_event` rows whose `items` meet `SPLIT_8K_ITEMS` (`3.03`, `5.03`, `7.01`, `8.01`), then the current CIK's `filings.recent` rows in `SEC_FORMS`: `8-K`/`8-K/A` with a split item or unresolved `items`, `6-K`/`6-K/A` and Reg A (`1-A`, `1-A/A`, `1-A POS`, `1-U`).
  - Massive.com window: `[execution_date - 120d, + 10d]`; SEC-only nightly lookback: `SEC_LOOKBACK_DAYS` (60d).
  - `screen_of` picks the reading: catch-all 8-K (`7.01`/`8.01` without `3.03`/`5.03`) -> `SCREEN_CATCH_ALL`; any other `8-K`/`8-K/A` (charter or unresolved items) and every `6-K` -> `SCREEN_RESTATED`; Reg A and any other form -> `SCREEN_NONE`.
  - The tape path does not filter by form, so a stored succession report (`8-K12B` and the rest) carrying a split item is read too, with no screen. Its own submissions rows never enter (`SEC_FORMS` holds only `8-K`/`8-K/A`).
  - Code: `backend/pipeline/backfill_splits.py::SPLIT_8K_ITEMS`, `backend/pipeline/backfill_splits.py::screen_of`, `backend/pipeline/backfill_splits.py::_corporate_events`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `SP_EXT` Fetch Full .txt & Deterministic Extract (forms/{acc}/{acc}.txt + SHA-1 memo · EX-99.x · restatement & known_for), external.
  Fetches `{accession}.txt` once ever into the immutable `forms/` cache (under shared SEC budget), caches readings in a SHA-1 module-versioned extraction memo, and extracts ratio, first session (`trading` or `legal`), call-offs, and verbatim passage.
  - `relevant_documents` reads the 8-K body + `EX-99.x` press releases via the shared SGML complete-submission splitter (`ingest/edgar/submission.py::submission_documents`, also reused by `platform_values/audit.py`); skips `EX-3.x` charter exhibits, XBRL/graphics, and subsidiary releases of another listed issuer.
  - Fixed ratio patterns (`N-for-M`, `N:M` after the word ratio, `N for every M`, `A additional for each B`, `every M into N`, an `N to 1 basis`, `such shares shall become`, and more); each reads only a sentence about a split, except the additional-shares pattern, which also reads one where `held`, `owned` or `of record` follows it. Never an LLM (invariant #3).
  - Screens out authorized ranges, `> HISTORICAL_GAP_DAYS` past splits, already-confirmed `known_for` splits, IPO `PRE_LISTING` splits, `ADS_TERMINATION`, and `ADS_RATIO_CHANGE`. `extract_for` runs `extract_split_screened` for `SCREEN_RESTATED`, `extract_split(filed=...)` for catch-alls and bare `extract_split` for `SCREEN_NONE`.
  - A wide periodic report is read from its primary document alone; every other filing from its full `.txt`.
  - Code: `backend/ingest/edgar/split_filing.py::extract_split_screened`, `backend/ingest/edgar/split_filing.py::relevant_documents`, `backend/ingest/edgar/submission.py::submission_documents`, `backend/pipeline/backfill_splits.py::known_for`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `MASSIVE` Massive.com Splits & Tape (1 nightly pull · WIDE_FORMS · first-served bars), external.
  Supplies the second independent source required for auto-confirmation: Massive.com's whole-market split reference, targeted `WIDE_FORMS` (periodic/ADR/prospectus) on unmatched Massive.com rows, and first-served EOD bars (`with_tape`, confirming only).
  - Matches Massive.com rows by current ticker, `price_symbol`, or `security_ticker_history` former tickers.
  - `tape_at` reads first-served `fact_price_eod` bars (skipping `price_bar_fill` vendor gap fills); tape confirms only alongside one documentary source, never alone, never on forward splits, and never against a call-off stating the ratio.
  - Code: `backend/ingest/polygon_splits.py`, `backend/pipeline/detect_splits.py::tape_at`, `backend/pipeline/backfill_splits.py::WIDE_FORMS`
  - Invariants: #1 No lookahead, #3 Deterministic triggers
- `SP_CO` Call-Off Wording or Abstain? (split_calloff.read_sentence() · ranges · past · ADS), decision.
  Runs `ingest/edgar/split_calloff.py::read_sentence` FIRST on every sentence (kinds `decision` and `failed_vote`, guarded against modals, conditions, covenants, completed splits, and status lines) and abstains whenever zero or >1 operative ratios remain.
  - Call-off sentences contribute kind `called_off` ratios and date nothing; with no other operative ratio, the filing abstains as `CALLED_OFF` while carrying `SplitExtraction.calloff`.
  - Also abstains on range-only filings, past-only ratios, conflicting ratios, missing direction, `PRE_LISTING`, `ADS_TERMINATION`, or `CONSOLIDATED_AND_SUBDIVIDED`.
  - Code: `backend/ingest/edgar/split_calloff.py::read_sentence`, `backend/ingest/edgar/split_filing.py`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `SP_UNP` Abstain (CALLED_OFF / Unplaced) (Run artifact · blocks tape confirm · demote trigger), skip.
  Never silently dropped (invariant #9): unplaced split filings and call-offs are written to the run artifact (`unplaced`, `calloffs`) and served to Admin Splits (`pipeline/split_unplaced.py`).
  - Blocks `with_tape` auto-confirmation for any Massive.com row whose window has a call-off stating that ratio.
  - Under `split_calloff_warn`, matching listed splits show a call-off warning and page once (`check_called_off`). Under `split_calloff_demote`, a same-ratio call-off filed `<= first_session` demotes live system-listed splits (`refuse_called_off`, `action='demote'`).
  - Code: `backend/domain/split_calloffs.py::refuse_called_off`, `backend/pipeline/split_unplaced.py`, `backend/pipeline/detect_splits.py::check_called_off`
  - Invariants: #6 Explainability, #9 Recall is sacred
- `SP_DEC` Two-Source Exact Agreement? (decide() · with_tape() · refuse_called_off()), decision.
  Auto-confirms ONLY when two independent sources agree on the exact ratio (as fractions) and first session (exact for `trading` dates; within `SESSION_TOLERANCE` for `legal` dates), and no call-off demotes it.
  - Newer filings supersede earlier ones (`domain.splits.current` / `supersedes`). Late 8-Ks arriving after Massive.com's 30-day pull still match the stored Massive.com row (`plan_against`).
  - Auto-set-aside distributions (forward splits below `split_distribution_max_factor` listed only by Massive.com, or `stock_dividend` over an abstain) and ADR terminations (`with_adr_termination` when an `ADS_TERMINATION` filing sits in the window) land as restorable `rejected`.
  - Demoted live rows (call-off by first session, or absent from `VENDOR_WITHDRAWN_PULLS` consecutive `split_vendor_pull` fetches) route to `needs_review` (`action='demote'`).
  - Code: `backend/domain/splits.py::decide`, `backend/domain/splits.py::with_tape`, `backend/pipeline/detect_splits.py::plan_against`
  - Invariants: #3 Deterministic triggers, #10 Model recommends, person decides
- `SP_CONF` Confirmed / Announced (security_split · applied by price leg tonight), store.
  Appends `status='confirmed'` (`effective_date <= asof`) or `'announced'` (future session) with `confirmed_via` (`auto:sec+polygon`, `auto:sec+tape`, or `auto:polygon+tape`) to `security_split` (`no_update` + `no_delete`).
  - Runs BEFORE the price leg in `_ingest_one` so confirmed splits rescale pre-split bars on night one, inform insider price screens (`tape_scale`), adjust market cap, and lift the split-night hold.
  - This is where a split 8-K reaches a call: never as a signal of its own, only through the bars every price-path detector reads and the split-night hold (`docs/CALL_LOGIC.md` section 2b).
  - Code: `backend/db/migrations/0052_security_split.sql`, `backend/db/migrations/0061_security_split_detect.sql`, `backend/repositories/split_repo.py`
  - Invariants: #1 No lookahead, #6 Explainability, #12 DATA tenant
- `SP_REV` Needs Review / Demoted -> Admin (/admin/splits (require_super_admin) · WB#1 inverse), ui.
  Single-source candidates, source disagreements, and demoted splits append `status='needs_review'` on `security_split` for steward review on Admin Splits (never overwritten once the steward decides or once demoted).
  - Steward actions: Confirm SEC / Massive.com / cited values (with tape-step guard), Reject, Revoke, Restore, or Add from an unplaced filing or unlisted jump (WB#1 reversible, WB#2 grayed not deleted).
  - Protected by optimistic version check (409 on stale card) and `require_super_admin` (`app/main.py`).
  - Code: `backend/app/routers/admin_splits.py`, `backend/db/migrations/0236_split_demote_and_vendor_pull.sql`
  - Invariants: #6 Explainability, #10 Model recommends, person decides, WB#1 Reversibility, WB#2 Keep it visible

### 5. Converts & Display

Stage `S5`: ingest/edgar/converts.py · signals/dilution_clock.py · dashboards/filings.py · overlays.py

- `CONV_SCAN` Convertible-Note 8-K Parser (converts.py · demo seed only), external.
  Deterministically parses boilerplate convertible senior notes issuance 8-Ks (and pricing press releases) into `ConvertTerms` via plain regex (`clean_filing_text` + `parse_convert_terms`).
  - No nightly, onboarding or repair leg parses converts. The one writer is `pipeline/seed.py` (the demo cards, on boot only when `ALPHADECK_SEED_ON_BOOT` is on), which parses two committed fixture files, not a fetched filing.
  - `discover_convert_issuance` would scan up to `max_scan` recent `8-K` primary documents from a CIK's submissions JSON, but nothing outside its tests calls it. Fail-visible (invariant #9): it skips and logs an HTTP error (`_tolerable_fetch_error`), re-raises systemic faults (`CacheMiss`, missing UA), and raises `ConvertScanDegraded` if every attempted fetch fails.
  - Code: `backend/ingest/edgar/converts.py::parse_convert_terms`, `backend/ingest/edgar/converts.py::discover_convert_issuance`, `backend/pipeline/seed.py`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `DB_DIL` Append to fact_dilution (DATA_TENANT_ID · valid_from = issued_date · no_update), store.
  Appends parsed `ConvertTerms` JSON (`instrument_kind='convertible_notes'`) plus `shares_outstanding` basis to `fact_dilution` (migration 0004, `no_update`) and stamps `mark_changed`.
  - Columns: `instrument_kind`, `accession`, `principal_total_usd`, `shares_outstanding`, `shares_outstanding_ref`, `terms` (jsonb), `valid_from` (`terms.issued_date`), `recorded_at`.
  - Code: `backend/ingest/edgar/converts.py::ingest_convert_terms`, `backend/db/migrations/0004_dilution.sql`
  - Invariants: #1 No lookahead, #12 DATA tenant
- `DIL_SIG` dilution_clock & Workbench Meter (overhang_pct() ONCE -> DILUTION_RISK (veto if severe) + meter), event.
  Computes gross convertible overhang % ONCE (`overhang_pct`, invariant #8) over non-matured `fact_dilution` rows (`maturity_date >= asof`), feeding both the Workbench dilution meter and `SignalEvent(Role.RISK_SIGNAL, Kind.DILUTION_RISK)` into the Call Assembler.
  - Uses the latest shares basis ordered by `(valid_from, accession)` for live/replay byte parity.
  - Scales overhang against `dilution_overhang_severe_pct` and `dilution_severe_score` (capped at 0.95); score `>= risk_block_severity` withholds the Armed call on timing; provenance cites `'8-k'` accession.
  - Code: `backend/signals/dilution_clock.py::overhang_pct`, `backend/signals/dilution_clock.py::score`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #8 Single dilution overhang
- `DIRECT` Filings Dashboards · Episode Drawers · Replay Mirror · SPAC Radar (dashboards/filings.py (Evidence Ledger, Chain Map, Read-Throughs, Ticker Lookup) · overlays.py · replay/export.py · radar/spac.py), ui.
  Display and export readers read `fact_corporate_event` and `fact_dilution` through the as-of view with no item cut and no form cut, so every 8-K, succession report, unmapped item, and `NULL`-item row remains visible. None of them feeds a call.
  - The Filings reader (`dashboards/filings.py::rows_for_company` -> `rows_from_corporate_events`, dated by `filed` fallback `valid_from`) behind Filing Stream, Evidence Ledger, Chain Map, Read-Throughs, Ticker Lookup and the other filings pages: labels every standard SEC item code (`item_words`: `item_label` first, then `STANDARD_8K_ITEMS`), tags `items=None` as `'items not yet resolved'`, and drops a `fact_filing_index` row whose accession an 8-K row already shows.
  - Ticker Lookup & Scoreboard Episode Drawer (`scoreboard/overlays.py::episode_corporate_events`, dated by `valid_from`): returns every stored 8-K in-window with zero server-side item cut (invariant #9); `items=None` ships honestly as null.
  - Replay Mirror (`replay/export.py::FACT_TABLES`): exports `fact_corporate_event` and `fact_dilution` to Parquet for `replay/pit.py`. Separately, SPAC Radar (`radar/spac.py`) watches `8-K`/`8-K/A` for known blank-check shells in the EDGAR daily index (Item `1.01` joins DA-class term matching).
  - Code: `backend/dashboards/filings.py::rows_from_corporate_events`, `backend/scoreboard/overlays.py::episode_corporate_events`, `backend/replay/export.py`, `backend/radar/spac.py`
  - Invariants: #6 Explainability, #9 Recall is sacred, WB#2 Keep it visible

## Data extracted

| Source | Raw field | Stored column or target | Rules and notes | Node |
|---|---|---|---|---|
| submissions/CIK<10>.json | form | fact_corporate_event.form | Matched verbatim across all 8 strings in `CORPORATE_EVENT_FORMS` (`8-K`, `8-K/A`, `8-K12B`, `8-K12G3`, `8-K15D5` + `/A`). | `E3` |
| submissions/CIK<10>.json | items | fact_corporate_event.items | Comma-joined string split by `parse_item_codes` into `text[]`; absent/blank stores as `NULL` (unresolved, re-versioned when populated). | `E3` |
| submissions/CIK<10>.json | accessionNumber | fact_corporate_event.accession | Natural identity key with `(tenant_id, security_id)`; version unique adds `recorded_at`. Builds `source_ref` EDGAR index URL. | `DB` |
| submissions/CIK<10>.json | filingDate | fact_corporate_event.filed | Verbatim SEC filing date; shown in signal labels (`filed_date`) and used as `valid_from` fallback when no trusted acceptance exists. | `CLK` |
| submissions JSON / cached header | acceptanceDateTime / ACCEPTANCE-DATETIME | accepted & valid_from | Stored only when passing `resolve_public_acceptance` (06:00-22:00 ET on `filed`, or 17:30-22:00 ET prior SEC business day roll). `valid_from = public_date(accepted, filed)`. | `CLK` |
| submissions/CIK<10>.json | 8-K12B / 12G3 / 15D5 + periodic/exit forms | security_predecessor (on steward confirm) | Read in `_stop_facts` (`succession_filings` + `succession_context`) to recommend steward predecessor links; never parses 8-K12B prose. | `SUCC_RD` |
| submissions/CIK<10>.json | Ordinary 8-K Item 5.03; Form 15 + 45d 8-K items | (run artifact / display only) | `name_change_filings` feeds `rename_probe` (excludes succession forms); `deregistration` pairs Form 15 with items `1.03`/`2.01`/`3.03`/`5.01` or `8-K15D5`. | `AUX_MON` |
| {accession}.txt (8-K body + EX-99.x) | Split ratio, trading/legal date, call-off, passage | security_split (sec_* columns) | Deterministic extraction (`split_filing.py` + `split_calloff.py`) on items `3.03`/`5.03`/`7.01`/`8.01` or `NULL`; skips `EX-3.x` charter and subsidiary releases. | `SP_EXT` |
| 8-K primary HTML (+ pricing exhibit) | Principal, coupon, maturity, conversion rate/price, cap call | fact_dilution.terms (jsonb) | Parsed via deterministic regex (`converts.py::parse_convert_terms`); `valid_from = terms.issued_date`. Demo seed only (committed fixtures), never nightly. | `CONV_SCAN` |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob | Node |
|---|---|---|---|---|---|
| Ingest | Onboarding defer (no window) | Cold name past nightly onboarding cap | Company deferred before `_form8k_leg` runs; otherwise `_form8k_leg` walks full `filings.recent` at 0 extra fetches | Settings.onboard_nightly_max_names | `T1` |
| Ingest | Append-if-changed surface | `(form, items, filed)` matches latest stored version | Append 0 rows; else resolve public acceptance and append new version (`reversioned++` when `items` resolves) | — | `D_CHG` |
| Detect | Detector master switches | `corporate_risk_enabled` or `corporate_catalyst_enabled` is false | Detector returns `None` immediately with 0 PIT reads; tape and UI untouched | CallConfig.corporate_risk_enabled, corporate_catalyst_enabled | `D_SW` |
| Detect | Succession-form exclusion | `form` in `SUCCESSION_8K_FORMS` (`is_succession_8k`) | Dropped by `event_facts()` before item matching; stays stored and visible (`#9`) | Fixed by form (invariant #3) | `D_SUCC` |
| Detect | Policy map & liveness | Item in `corporate_event_items` for role AND `entry_signal_is_live` | Emits 1 `CORPORATE_RISK` (max-severity headline; severe `>= risk_block_severity` vetoes timing) or 1 `CATALYST` (5.02 FLIP); unmapped (`1.01`) & `NULL` items stay quiet | CallConfig.corporate_event_items, risk_block_severity | `D_ITEM` |
| Succession | Predecessor-link relevance | Unlinked successor: age, prior `PERIODIC_FORMS`, `EXIT_FORMS` / `CARRY_ON_FORMS`, or steward ack | `wrong_direction` stays loud (`recommended=None`); `stale_report`, `own_history`, or acked rows move to Admin quiet fold; owed new rows page once | Settings.predecessor_link_relevance_days | `D_REL` |
| Splits | Split extraction screen | `screen_of`: 8-K items `3.03`/`5.03` or `NULL`, or a 6-K; `7.01`/`8.01` catch-all 8-K; any other form | Restatement screen (`extract_split_screened`); catch-all -> `extract_split(filed=...)`; any other form (Reg A, a stored succession report) -> no screen; all know `known_for` confirmed splits | Fixed (HISTORICAL_GAP_DAYS) | `SP_SEL` |
| Splits | Call-off & abstain screen | `split_calloff.read_sentence` matches, or 0 / >1 operative ratios | Abstains (`CALLED_OFF` / unplaced on artifact); blocks tape confirm for stated ratio; warns/demotes listed splits under call-off rule | Settings.split_calloff_* | `SP_CO` |
| Splits | Two-source split match & demote | Exact ratio + session match across 2 independent sources, not called off or withdrawn | `confirmed` (`<= asof`) or `announced` (future); single source, disagreement, or demote -> `needs_review` on Admin Splits; small vendor-only forward splits auto-set-aside | Settings.split_distribution_*, split_sec_restate_days, split_legal_date_next_session, split_calloff_demote | `SP_DEC` |

## Trace scenarios

1. Corporate Risk Item Fires (drop): An ordinary 8-K carrying Item 4.02 (non-reliance) or 3.01 (listing deficiency) is stored from the cached submissions JSON with its public acceptance date, passes `corporate_risk` (default ON), and enters the Call Assembler (severe withholds timing; moderate trims confidence).
   Path: `T1 -> E1 -> E2 -> E3 -> P0 -> D_CHG [No (new / items resolved)] -> CLK -> DB -> D_SW [Enabled (PIT read)] -> D_SUCC [No (8-K / 8-K/A)] -> D_ITEM [Risk item (ON)] -> SIG_RISK -> ASM -> CALL_OUT`
2. Corporate Catalyst 5.02 (If ON) (good): When `corporate_catalyst_enabled` is enabled (e.g. replay `--corporate-catalyst`), an ordinary 8-K with Item 5.02 emits `Kind.CATALYST` (`Grade.FLIP`, `personnel`), acting as a Key-1 conviction that WARMS alone and classifies as `key1='corporate_catalyst'`.
   Path: `DB -> D_SW [Enabled (PIT read)] -> D_SUCC [No (8-K / 8-K/A)] -> D_ITEM [5.02 trigger (parked)] -> SIG_CAT -> ASM -> CALL_OUT`
3. Items NULL -> Re-Versioned (warn): A freshly filed 8-K arrives with blank `items` (`None`). It is stored immediately (`#9`), shown in UI as 'items not yet resolved' (`DIRECT`), and ignored by detectors (`NOOP_EV`). Once EDGAR populates `items`, `D_CHG` sees the changed surface and appends a new version (`reversioned++`).
   Path: `T1 -> E1 -> E2 -> E3 -> P0 -> D_CHG [No (new / items resolved)] -> CLK -> DB [direct tape read] -> D_SW [Enabled (PIT read)] -> D_SUCC [No (8-K / 8-K/A)] -> D_ITEM [None / unmapped] -> NOOP_EV -> DIRECT`
4. Succession 8-K12B -> Predecessor Scan (good): A successor issuer's `8-K12B` carrying `3.01`/`5.02` is stored on `fact_corporate_event` (`#9`) and displayed in UI, but skipped by event detectors (`SKIP_SUCC`). Separately, `_stop_facts` reads the same report from the cached submissions JSON and hands it to `run_successor_scan`, which flags an owed link on Admin until the steward appends `security_predecessor`; from the next pass the lineage legs store the predecessor's filings.
   Path: `T1 -> E1 -> E2 [cached submissions] -> E3 -> P0 -> D_CHG [No (new / items resolved)] -> CLK -> DB [direct tape read] -> D_SW [Enabled (PIT read)] -> D_SUCC [Yes (8-K12B/12G3/15D5)] -> SKIP_SUCC -> SUCC_RD -> D_REL [Owed (loud)] -> SUCC_ADM [Steward links] -> DB_PRED -> DIRECT`
5. Charter 8-K Split Confirmed (good): An 8-K carrying Item 5.03 (charter amendment) is selected by `detect_splits`, read once from its cached `.txt` submission under the restatement screen, matched exactly against Massive.com's split row (`decide`), and appended `confirmed` before the price leg runs.
   Path: `T1 -> E1 -> E2 [submissions (6-K/8-K)] -> E3 -> P0 -> D_CHG [No (new / items resolved)] -> CLK -> DB [8-K split items] -> SP_CLI -> SP_SEL -> SP_EXT -> MASSIVE [Massive.com + tape] -> SP_CO [No (ratio+date)] -> SP_DEC [Yes (2 sources)] -> SP_CONF`
6. Split Call-Off Abstains & Demotes (drop): An 8-K stating the company will not effect its previously announced reverse split is caught by `split_calloff.read_sentence`, abstains (`CALLED_OFF`), blocks tape confirmation, and demotes a live system-listed split back to `needs_review` on Admin Splits.
   Path: `DB [8-K split items] -> SP_CLI -> SP_SEL -> SP_EXT -> SP_CO [Yes (abstain)] -> SP_UNP [demote / warn] -> SP_REV`
7. Convertible-Note 8-K -> Dilution (warn): The demo seed parses a committed convertible senior notes issuance 8-K with `converts.py` and appends `ConvertTerms` to `fact_dilution` (no nightly leg does). `dilution_clock.overhang_pct` computes the overhang once for both the risk signal and the Workbench meter (`#8`).
   Path: `CONV_SCAN -> DB_DIL [dilution & export] -> DIL_SIG -> DIRECT`

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| Nightly `_form8k_leg`, `_stop_facts`, `run_successor_scan`, `detect_splits`; onboarding `HISTORY_LEGS`, `split_history`; fast-lane `start_ingest_job` | Machine (cron sidecar, background thread) | `pipeline/daily.py`, `pipeline/onboarding.py`, `db/write_lock.py`, `routers/workbench.py` (`require_user`, daily allowance for plain users) |
| Admin Successor CIK (`/admin/price-feed/...`: adopt CIK, link predecessor, undo, acknowledge no link needed) | Steward | `require_super_admin` on router mount in `backend/app/main.py` |
| Admin Splits (`/admin/splits/...`: confirm SEC/Massive.com/cited, reject, revoke, restore, add, dismiss unplaced) | Steward | `require_super_admin` on router mount in `backend/app/main.py`; optimistic version check (`SplitConflict` -> 409) |
| `python -m pipeline.repair_filing_dates` | Operator | Dry run by default; `--apply` takes `repair_lock_or_exit` (exit 75 if busy), cache-only append, stamps `security_change`, writes `data_repair` journal |
| `python -m pipeline.backfill_predecessor_filings` | Operator | Dry run by default; `--apply` takes `repair_lock_or_exit` (exit 75 if busy), runs lineage filing legs, writes `data_repair` journal |
| `python -m pipeline.backfill_splits`, `python -m pipeline.detect_splits`, `python -m pipeline.split_history` | Operator | Dry run by default; `--apply` holds `run_lock` (or onboarding lock for `split_history`), verifies table count, writes `data_repair` journal on backfill and when `split_history` appends rows |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `corporate_risk_enabled`, `corporate_catalyst_enabled`, `corporate_event_items`, `risk_block_severity`, `dilution_overhang_severe_pct`, `dilution_severe_score` | `backend/domain/config.py` (`CallConfig`) | No (config, not environment) |
| `ALPHADECK_CORPORATE_RISK`, `ALPHADECK_CORPORATE_CATALYST` (replay force-on; CLI `--no-*` forces off) | `backend/replay/run.py` | No |
| `ALPHADECK_PREDECESSOR_LINK_RELEVANCE_DAYS` | `backend/domain/settings.py` | Yes |
| `ALPHADECK_SPLIT_DISTRIBUTION_AUTO_SET_ASIDE`, `ALPHADECK_SPLIT_DISTRIBUTION_MAX_FACTOR`, `ALPHADECK_SPLIT_DISTRIBUTION_LABEL_OVERRIDES_ABSTAIN`, `ALPHADECK_SPLIT_SEC_RESTATE_DAYS`, `ALPHADECK_SPLIT_LEGAL_DATE_NEXT_SESSION` | `backend/domain/settings.py` | Yes |
| `ALPHADECK_SPLIT_CALLOFF_WARN`, `ALPHADECK_SPLIT_CALLOFF_FORMS`, `ALPHADECK_SPLIT_CALLOFF_AFTER_DAYS`, `ALPHADECK_SPLIT_CALLOFF_RATIO`, `ALPHADECK_SPLIT_CALLOFF_DEMOTE` | `backend/domain/settings.py` | Yes |
| `ALPHADECK_ONBOARD_NIGHTLY_MAX_NAMES`, `ALPHADECK_NIGHTLY_WALK_ONCE`, `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_USER_AGENT`, `MASSIVE_API_KEY` | `backend/domain/settings.py` | Yes (except `ALPHADECK_ONBOARD_NIGHTLY_MAX_NAMES`: No) |

## Known limits

- Only `filings.recent` (~1,000 newest filings) is enumerated by `_form8k_leg`, `_stop_facts`, and split candidate selection; older `filings.files[]` archive pages are not walked.
- `corporate_catalyst` stays parked off by default and covers Item `5.02` only; Item `1.01` is stored on `fact_corporate_event` for recall and display but fires nothing because many `1.01` filings are financing agreements rather than bullish commercial deals.
- `fact_corporate_event` stores item codes only, never located document passages; readers link to the EDGAR filing-index URL for human inspection.
- An `8-K/A` is stored as its own accession row; current existence-based detectors do not double-count it, so any future cadence-counting reader over `fact_corporate_event` must deduplicate amendments and read through `event_facts()`.
- Convertible-note 8-K parsing (`ingest/edgar/converts.py`) is not wired into any nightly, onboarding or repair path; only the demo seed (`pipeline/seed.py`) writes `fact_dilution`, so `dilution_clock` fires only for a seeded name. `discover_convert_issuance` has no caller outside its tests.
- The split reader's tape path admits a stored succession report carrying a split item and reads it with no restatement screen (`screen_of` returns `SCREEN_NONE` for a form outside `8-K`/`8-K/A`/`6-K`).
- The Thesis Gardener's lifecycle read walks every 8-K-family form, succession reports included, so a successor's own report carrying Item `5.01` raises a `merger_close_8k` alert (display only).
- Split call-off detection ignores postponements and adjournments by design, and requires a split mention near the cue in the same sentence.
- A malformed `filed` string in `submissions/CIK<10>.json` raises `ValueError` in `date.fromisoformat` inside `ingest_form8k`, rolling back only `_form8k_leg` into `leg_errors`.

## Related

- Interactive flowchart: [form-8k.html](./form-8k.html)
- Neighboring charts: [submissions-json.md](./submissions-json.md) (the shared submissions read and filing index), [form-4-and-4a.md](./form-4-and-4a.md) and [schedule-13d-13g.md](./schedule-13d-13g.md) (the other lineage legs), [form-25-and-15.md](./form-25-and-15.md) (tape health), [periodic-filings.md](./periodic-filings.md) (the split list's other filings), [daily-index.md](./daily-index.md) (the SPAC radar), [sec-ticker-files.md](./sec-ticker-files.md) (the ticker map)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/FILINGS.md`, `docs/DETECTORS.md`, `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/CALL_LOGIC.md`, `docs/ADMIN.md`, `docs/INVARIANTS.md`
