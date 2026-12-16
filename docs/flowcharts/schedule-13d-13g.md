# Schedule 13D and 13G processing flowchart

End-to-end processing of SEC beneficial ownership schedules (`SC 13D`, `SC 13D/A`, `SCHEDULE 13D`, `SCHEDULE 13D/A`, `SC 13G`, `SC 13G/A`, `SCHEDULE 13G`, `SCHEDULE 13G/A`) from submissions enumeration through `fact_activist_stake` storage, `activist_stake` detection, call composition, and UI overlays. The machine runs the ingest leg on the nightly pass, cold-name onboarding, and fast-lane promote; the operator runs repair and predecessor backfill CLIs; users see results through calls, filings dashboards, Ticker Lookup, and the Scoreboard drawer. Read this companion alongside the interactive visual flowchart in [schedule-13d-13g.html](./schedule-13d-13g.html) and the owning docs (`docs/FILINGS.md`, `docs/DETECTORS.md`, `docs/DATA_SOURCES.md`).

Where this filing reaches a call: only a live, unscreened 13D-family original, read point in time by `signals/activist_stake.py`, becomes a Key-1 conviction; its CORE grade and its liveness (`exit_by`) enter the call assembler. 13G rows and 13D/A amendments change a call only through that detector: a 13G enriches the label, a same-filer 13D/A under 5% ends the fire, and a Form 4 role (read from the Form 4 tape) can screen an original out. Everything else is display only: the filings dashboards, Ticker Lookup and the episode drawers show every stored row, and none of them feeds a call.

Neighboring steps live in other charts: the submissions index and its cache in [submissions-json.md](./submissions-json.md); the Form 4 tape the holder screen reads in [form-4-and-4a.md](./form-4-and-4a.md); the shared acceptance helper (`filing_acceptance`) and the 8-K tape in [form-8k.md](./form-8k.md). The call assembler has no chart: `docs/CALL_LOGIC.md` owns it.

Generated from the data block of [schedule-13d-13g.html](./schedule-13d-13g.html) by `python scripts/flowcharts.py --write`: edit the data, never this file. CI runs `--check`.

## Overview

Beneficial ownership schedules filed with the SEC when a holder crosses 5% ownership. `13D` declares intent to influence (Key-1 conviction candidate); `13G` is passive ownership (stored for recall and 13G->13D switch enrichment).

- Table: `fact_activist_stake` (`DATA_TENANT_ID`, `no_update` trigger; append-only on ingest and date repairs).
- Signal: `SignalEvent(role=ENTRY_TRIGGER, kind=ACTIVIST_STAKE, grade=CORE)` — dials in `domain/config.py`.
- Call effect: Key-1 conviction — WARMS alone; ARMS with a co-located Key-2 confirmation (`TECHNICAL_BREAKOUT` or `LAGGARD`) unless a risk signal withholds it.
- Reaches a call only through `signals/activist_stake.py` (a live, unscreened 13D-family original). Display only: every 13G, every amendment, screened and stale originals, on the filings dashboards and episode drawers.
- Forms Matched (8 strings): `SC 13D`, `SC 13D/A`, `SCHEDULE 13D`, `SCHEDULE 13D/A`, `SC 13G`, `SC 13G/A`, `SCHEDULE 13G`, `SCHEDULE 13G/A`
- Destination Table: `fact_activist_stake` (`DATA_TENANT_ID`, `no_update` trigger)
- Natural Key & Version Unique: Identity: `(tenant_id, security_id, accession)` · Version unique: `(+ recorded_at)`
- Public Clock: `valid_from = public_date(accepted, filed)` — never in-document `dateOfEvent`
- Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability, #9 Recall is sacred, #11 Exact membership, #12 DATA tenant, WB#2 Keep it visible

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Submissions enumeration (8 form strings) | `backend/ingest/edgar/submissions.py` | `SCHEDULE13_FORMS, schedule13_filings, form4_doc_url, filed_on_or_after` | `E3` |
| Ingest leg, CIK lineage, WalkMemo, skips | `backend/pipeline/ingest_thesis.py, walk_memo.py` | `_schedule13_leg, _filers, is_clean` | `T1` |
| Cover/header parsing, outbound screen, append write | `backend/ingest/edgar/schedule13.py` | `ingest_schedule13, _fetch_identity, parse_structured_cover, parse_sgml_filed_by, parse_sgml_subject_cik` | `F_XML` |
| Public acceptance clock | `backend/ingest/edgar/acceptance.py` | `resolve_public_acceptance, listed_is_trusted_rolled, cached_header_acceptance, public_date` | `CLK` |
| Acceptance helper shared with 8-K | `backend/ingest/edgar/form8k.py` | `filing_acceptance, filing_index_url` | `CLK` |
| Onboarding gate, nightly budget, fast-lane job | `backend/pipeline/onboarding.py, daily.py, workbench/ingest_jobs.py` | `HISTORY_LEGS, plan_promote, _OnboardingPlan, start_ingest_job` | `E4` |
| Table schema & no_update trigger | `backend/db/migrations/0039_fact_activist_stake.sql` | `fact_activist_stake (+ 0072 accepted column)` | `DB` |
| Detector, holder screen, exit termination, 13G switch | `backend/signals/activist_stake.py` | `detect, score, holder_screen, _is_misattributed, _stake_exited, _switch_from_13g, horizons` | `HS` |
| Config dials & conviction kind membership | `backend/domain/config.py` | `CallConfig (activist_* dials, conviction_kinds)` | `D_SW` |
| Call assembly, replay Key-1, notifications | `backend/calls/assembler.py, replay/key1.py, notify/__init__.py` | `conviction_kinds, trigger_source` | `ASM` |
| Filings dashboards, episode overlays, mirror export | `backend/dashboards/filings.py, scoreboard/overlays.py, replay/export.py` | `rows_from_stakes, episode_activist_stakes, FACT_TABLES` | `DIRECT` |
| Operator repair & backfill CLIs | `backend/pipeline/` | `repair_filing_dates, repair_activist_misattribution, backfill_predecessor_filings` | `REPAIR` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Triggers & Enumeration"]
        T1(["Ingest Entry Points: Nightly #124; Onboard #124; Promote #124; Backfill"])
        E4{"Still Onboarding Tonight?: OnboardingWindow: full, windowed or deferred"}
        DEFER("Not Walked Tonight: onboarding_deferred · listed, not an error")
        E1["Resolve CIK Lineage: _filers(conn, sec)"]
        E2[["Submissions JSON: submissions/CIK{10}.json (shared cache)"]]
        E3["Match 8 Form Strings: SC/SCHEDULE 13D, 13D/A, 13G, 13G/A"]
        E5["Filter filed #gt;= filed_since: filed_on_or_after() (no window: all kept)"]
    end
    subgraph S2["2. Identity & Subject Resolution"]
        P0["Load Latest Stored per Accession: existing_schedule13(security_id)"]
        D1{"Prior Has Filer Identity?: prior.filer_cik OR prior.filer_name"}
        P_REUSE["Reuse Stored Identity: 0 SEC requests · subject_cik = None"]
        D2{"Document Era & Form Family?: .xml cover vs non-XML 13D vs non-XML 13G"}
        F_XML[["Fetch & Parse primary_doc.xml: forms/{acc}/{doc} · parse_structured_cover()"]]
        F_SGML[["Fetch & Parse SGML {acc}.txt: FILED BY + SUBJECT COMPANY headers"]]
        P_13G["No Document Fetch by Design: filer_cik / filer_name / pct_owned = NULL"]
        D_ERR{"Fetch or Parse Exception?: One filing's error never fails the leg"}
        P_ERR("Keep Row with NULL Identity: identity_skipped++ · retry next pass")
    end
    subgraph S3["3. Ingest Screens, Public Clock & Storage"]
        D_OUT{"Outbound 13D Stake?: 13D-family AND subject_cik != owner_cik"}
        DROP_OUT("Skip Outbound Stake: subject_skipped++ · SCHEDULE13_OUTBOUND")
        D_CHG{"Matches Latest Stored Surface?: form, filed, filer_cik, filer_name, pct_owned"}
        SKIP_IDEM("Skip Duplicate Append: 0 rows written (idempotent)")
        CLK["Resolve Acceptance & valid_from: filing_acceptance() -#gt; public_date(accepted, filed)"]
        DB[("Append to fact_activist_stake: DATA_TENANT_ID · recorded_at = now() · no_update")]
        REPAIR(["Repair & Backfill Tools: repair_filing_dates · misattribution · pred."])
    end
    subgraph S4["4. Read-Time Detection & Screening"]
        D_SW{"activist_stake_enabled?: Checked first in detect() before PIT reads"}
        NOOP1("No Fire (None): 0 PIT reads · detector skipped")
        PIT["Point-in-Time Tape Read: pit.activist_stake_facts() · horizon: unbounded"]
        SPLIT["Partition 13D vs. 13G Family: 13D -#gt; candidate pool #124; 13G -#gt; switch pool only"]
        F4_IN[("Subject Form 4 Tape: pit.insider_txns() (only if affiliate screen ON)")]
        HS{"Outside Activist or Control / Insider?: 13D originals: pct #gt;= control_pct OR Form 4 officer/dir"}
        SCREENED("Label as Control Holder / Insider: Excluded from firing · rides provenance & drawer")
        CAND["Filter to Live Clean 13D Originals: Not /A · next-session live · not misattributed · not screened"]
        EXIT{"Has Fired Holder Exited (#lt; 5%)?: If activist_exit_terminates: later same-filer 13D/A #lt; 5%"}
        DROP_EX("Exclude Exited Original: Terminated early before liveness expiry")
        D_ANY{"Any Live Original Survives?: len(live_originals) #gt; 0"}
        NOOP2("No Fire (None): No live activist conviction")
        ANCHOR["Pick Anchor & Enrich Provenance: Newest (valid_from, acc) + 13G-#gt;13D switch"]
    end
    subgraph S5["5. Signal Event & Consumers"]
        SIG(["Emit SignalEvent: ENTRY_TRIGGER · ACTIVIST_STAKE · CORE"])
        ASM["Call Assembler (Key 1): WARMS alone · ARMS with a Key-2 confirmation"]
        CALL_OUT[/"CallCard, Editions, Notify & Replay: Board · Cockpit · Scoreboard · Notify · key1='activist'"/]
        DIRECT[/"Filings Dashboards · Episode Drawers · Replay Mirror Export: dashboards/filings.py (Evidence Ledger, Filing Stream, Chain Map, Read-Throughs, Ticker Lookup) · overlays.py (WB#2) · replay/export.py"/]
    end

    T1 --> E4
    E4 -->|"Walk"| E1
    E4 -->|"Deferred (past cap)"| DEFER
    E1 --> E2
    E2 --> E3
    E3 --> E5
    E5 --> P0
    P0 --> D1
    D1 -->|"Yes"| P_REUSE
    D1 -->|"No (new / NULL)"| D2
    D2 -->|".xml (13D / 13G)"| F_XML
    D2 -->|"Non-XML 13D"| F_SGML
    D2 -->|"Non-XML 13G"| P_13G
    F_XML --> D_ERR
    F_SGML --> D_ERR
    D_ERR -->|"Yes"| P_ERR
    P_REUSE --> D_OUT
    D_ERR -->|"No"| D_OUT
    P_ERR --> D_OUT
    P_13G --> D_OUT
    D_OUT -->|"Yes (outbound)"| DROP_OUT
    D_OUT -->|"No (keep)"| D_CHG
    D_CHG -->|"Yes"| SKIP_IDEM
    D_CHG -->|"No (new / changed)"| CLK
    CLK --> DB
    REPAIR -.->|"repair / backfill"| DB
    DB --> D_SW
    DB -.->|"direct tape read"| DIRECT
    D_SW -->|"No"| NOOP1
    D_SW -->|"Yes"| PIT
    PIT --> SPLIT
    SPLIT --> HS
    F4_IN -.->|"role check"| HS
    HS -->|"Screened"| SCREENED
    SCREENED -.-> D_ANY
    HS -->|"Outside filer"| CAND
    CAND --> EXIT
    EXIT -->|"Yes (exited)"| DROP_EX
    EXIT -->|"No (active)"| D_ANY
    DROP_EX -.-> D_ANY
    D_ANY -->|"No"| NOOP2
    D_ANY -->|"Yes"| ANCHOR
    SPLIT -.->|"13G switch check"| ANCHOR
    ANCHOR --> SIG
    SIG --> ASM
    ASM --> CALL_OUT
```

## Steps

### 1. Triggers & Enumeration

Stage `S1`: pipeline/ingest_thesis.py::_schedule13_leg

- `T1` Ingest Entry Points (Nightly | Onboard | Promote | Backfill), trigger.
  Invokes `_schedule13_leg` per resolved basket member, writing into the shared `DATA_TENANT_ID` so a company held in multiple workspaces is ingested once.
  - Nightly pass (`pipeline/daily.py` -> `ingest_thesis.py`) runs Form 4, 8-K, then Schedule 13D/G in isolated per-leg transactions under the company advisory lock (`db/write_lock.py`). Under `nightly_walk_once`, `WalkMemo` reuses a company's walk across theses unless `sched13_identity_skipped > 0`.
  - Cold-name onboarding (`pipeline/onboarding.py`) runs under the company lock and treats `schedule13` as one of the three `HISTORY_LEGS` (`form4`, `form8k`, `schedule13`) that gate `done`; it walks the full `recent` list (no window).
  - Fast-lane Workbench promote (`onboarding.plan_promote` + `routers/workbench.py`) runs when outside the nightly window, cold names `<= onboard_fast_lane_max`, `ingest_jobs.has_room`, and within the plain user's daily allowance (stewards exempt). It launches a background daemon-thread job (`workbench/ingest_jobs.py::start_ingest_job`) and marks rows via `onboarding.mark_from_results`.
  - Predecessor backfill CLI (`pipeline/backfill_predecessor_filings.py`) is dry-run by default; `--apply` takes the global repair lock (`repair_lock_or_exit`, exit 75 if busy), runs `_schedule13_leg`, and writes a `data_repair` journal row.
  - Code: `backend/pipeline/ingest_thesis.py::_schedule13_leg`, `backend/pipeline/onboarding.py::HISTORY_LEGS`, `backend/workbench/ingest_jobs.py::start_ingest_job`, `backend/pipeline/backfill_predecessor_filings.py`
  - Invariants: #11 Exact membership, #12 DATA tenant
- `E4` Still Onboarding Tonight? (OnboardingWindow: full, windowed or deferred), decision.
  Decided per company before its lock is taken. On the nightly pass a name still queued, in progress or failed in `security_onboarding` gets a windowed walk, up to `onboard_nightly_max_names` distinct names per pass; later ones are deferred. Every other run (and every warm name) walks the full list.
  - Windowed names: `filed_since` = `asof` minus `onboard_nightly_window_days`, so recent filings that could arm are read tonight.
  - Past `onboard_nightly_max_names`: `OnboardingWindow(defer=True)` and the company is not walked tonight (`onboarding_deferred=True`: no lock, no submissions fetch, no leg, no write).
  - Full history loads separately in `pipeline/onboarding.py` outside the nightly window; the thesis records `ingest_fresh = false` until done.
  - Code: `backend/domain/onboarding.py::OnboardingWindow`, `backend/pipeline/daily.py::_OnboardingPlan`, `backend/pipeline/ingest_thesis.py::ingest_thesis`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `DEFER` Not Walked Tonight (onboarding_deferred · listed, not an error), skip.
  A cold name past the pass's onboarding cap is listed on the result with its onboarding status and skipped; its 13D/G filings load when the onboarding job or a later pass walks it.
  - `WalkMemo.is_clean` never reuses a deferred result, so a later thesis does not inherit the skip as a clean walk.
  - Code: `backend/pipeline/ingest_thesis.py::ingest_thesis`, `backend/pipeline/walk_memo.py::is_clean`
  - Invariants: #9 Recall is sacred
- `E1` Resolve CIK Lineage (_filers(conn, sec)), process.
  Enumerates every CIK belonging to the security's lineage, current CIK first, so re-registrations and reorganizations do not hide historical stakes. Returns `()` (zero fetches) when `sec.cik` is empty.
  - Includes: current `security_master.cik`, prior CIKs from standing steward successor-CIK adopts (`security_cik_change`), and standing steward predecessor links (`security_predecessor`).
  - Each CIK in the lineage is treated as `owner_cik` for its own submissions feed; all rows land under the one `security_id`, compared per `(tenant_id, security_id, accession)`.
  - Code: `backend/securities/cik_lineage.py`, `backend/pipeline/ingest_thesis.py::_filers`
  - Invariants: #9 Recall is sacred, #11 Exact membership
- `E2` Submissions JSON (submissions/CIK{10}.json (shared cache)), external.
  Reads the company's own EDGAR submissions index. Because EDGAR indexes every 13D/G under both the filer and the subject, the subject's own submissions JSON lists every stake filed about it at zero extra enumeration fetches.
  - Reuses the submissions document fetched by the Form 4 and 8-K legs moments earlier (recurring TTL on scheduled passes; interactive TTL on ad-hoc calls; prefetched on live walks by `pipeline/fetch_ahead.py` across the CIK lineage).
  - Reads `filings.recent` (~1,000 newest filings of all forms). Older `filings.files[]` archive pages are not enumerated.
  - Pulls parallel arrays: `form`, `accessionNumber`, `filingDate`, `primaryDocument`, and `acceptanceDateTime`.
  - Code: `backend/ingest/edgar/client.py::EdgarClient`, `backend/ingest/edgar/submissions.py::fetch_submissions`, `backend/pipeline/fetch_ahead.py`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `E3` Match 8 Form Strings (SC/SCHEDULE 13D, 13D/A, 13G, 13G/A), process.
  Filters `filings.recent` against `SCHEDULE13_FORMS` across both EDGAR naming eras so the Dec 2024 structured-XML rename never silently drops filings.
  - 13D-family (intent): `SC 13D`, `SC 13D/A`, `SCHEDULE 13D`, `SCHEDULE 13D/A` (`SCHEDULE13_D_FORMS`).
  - 13G-family (passive): `SC 13G`, `SC 13G/A`, `SCHEDULE 13G`, `SCHEDULE 13G/A` (`SCHEDULE13_G_FORMS`).
  - Stores every 13D and 13G filing (originals and amendments); fire policy is applied on read, never baked into storage (invariant #9).
  - Code: `backend/ingest/edgar/submissions.py::schedule13_filings`, `backend/ingest/edgar/submissions.py::SCHEDULE13_FORMS`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `E5` Filter filed >= filed_since (filed_on_or_after() (no window: all kept)), process.
  Always runs: with no window (`filed_since = None`) every schedule passes; for a windowed onboarding name only those filed on or after `filed_since` pass. Unparseable `filed` strings pass (invariant #9); `ingest_schedule13` then raises `ValueError` on `date.fromisoformat`, rolling back only the leg into `leg_errors`.
  - Shared pure helper `filed_on_or_after` used identically across the per-filing legs.
  - Once `pipeline/onboarding.py` finishes the full walk, older historical filings land with their true public dates.
  - Code: `backend/ingest/edgar/submissions.py::filed_on_or_after`
  - Invariants: #9 Recall is sacred

### 2. Identity & Subject Resolution

Stage `S2`: ingest/edgar/schedule13.py::_fetch_identity

- `P0` Load Latest Stored per Accession (existing_schedule13(security_id)), process.
  Queries `DISTINCT ON (accession) ... ORDER BY accession, recorded_at DESC, id DESC` from `fact_activist_stake` for `(tenant_id, security_id)` to build the compare surface.
  - Reads: `accession`, `form`, `filed`, `filer_cik`, `filer_name`, `pct_owned`, `accepted`.
  - Because `fact_activist_stake` is versioned by `recorded_at`, the newest row per accession represents what the current as-of tape says.
  - Code: `backend/ingest/edgar/schedule13.py::existing_schedule13`
  - Invariants: #12 DATA tenant
- `D1` Prior Has Filer Identity? (prior.filer_cik OR prior.filer_name), decision.
  Avoids re-fetching any document whose activist identity is already stored on the tape. Rows stored with NULL identity (from a prior fetch failure) fall through to retry.
  - If `prior` exists and either `filer_cik` or `filer_name` is non-empty -> reuse stored identity with 0 SEC fetches.
  - If `prior` is missing, OR both `filer_cik` and `filer_name` are NULL -> proceed to `_fetch_identity`.
  - Code: `backend/ingest/edgar/schedule13.py::ingest_schedule13`
  - Invariants: #9 Recall is sacred
- `P_REUSE` Reuse Stored Identity (0 SEC requests · subject_cik = None), process.
  Carries forward `filer_cik`, `filer_name`, and `pct_owned` from the latest stored version without touching disk cache or SEC.
  - No `subject_cik` is returned on reuse, so the outbound screen skips and the idempotency check short-circuits if `(form, filed)` did not change.
  - Code: `backend/ingest/edgar/schedule13.py::ingest_schedule13`
- `D2` Document Era & Form Family? (.xml cover vs non-XML 13D vs non-XML 13G), decision.
  Applies Alpha Deck's bounded identity depth strategy so SEC traffic is only spent where structured covers exist or where 13D intent can fire. Note: individual 13D/G documents are fetched inline during `_schedule13_leg` (not prefetched by `fetch_ahead.py`).
  - Structured cover (`primary_doc` ends with `.xml`, post-Dec 2024): fetched for BOTH 13D and 13G families (small XML cover, cached forever).
  - Non-XML 13D-family (`is_13d_family(form)`): fetch `{accession}.txt` SGML header.
  - Non-XML 13G-family (classic 13G, or any 13G whose `primary_doc` is blank or non-XML): skip fetch by design (13G never anchors a fire).
  - Code: `backend/ingest/edgar/schedule13.py::_fetch_identity`
  - Invariants: #3 Deterministic triggers
- `F_XML` Fetch & Parse primary_doc.xml (forms/{acc}/{doc} · parse_structured_cover()), external.
  Strips the `xsl.../` display folder (`form4_doc_url`) to fetch the raw XML cover inline into the immutable `forms/` cache via the shared Postgres SEC budget (`sec_request_budget`).
  - Matches first non-empty element by localname across `root.iter()` (namespace-tolerant): `reportingPersonName` -> `filer_name`; `reportingPersonCIK` (fallback: first `cik`) -> 10-digit `filer_cik`; `percentOfClass` -> float `pct_owned`; `issuerCIK` -> `subject_cik`.
  - Lead reporting person only for group filings (the provenance index URL links to the full group).
  - Deliberately ignores `dateOfEvent` because the in-document stake crossing predates public dissemination by up to 10 days (no-lookahead invariant #1).
  - Code: `backend/ingest/edgar/schedule13.py::parse_structured_cover`, `backend/ingest/edgar/submissions.py::form4_doc_url`, `backend/ingest/sec_budget.py`
  - Invariants: #1 No lookahead, #3 Deterministic triggers
- `F_SGML` Fetch & Parse SGML {acc}.txt (FILED BY + SUBJECT COMPANY headers), external.
  Fetches `{accession}.txt` inline into the immutable `forms/` cache and parses machine-generated SEC SGML header key-value lines deterministically (no NLP).
  - `parse_sgml_filed_by`: reads first `FILED BY` block truncated before `SUBJECT COMPANY` -> `COMPANY CONFORMED NAME` and `CENTRAL INDEX KEY`.
  - `parse_sgml_subject_cik`: reads first `SUBJECT COMPANY` block truncated before `FILED BY`/`FILER:`/`REPORTING` -> `CENTRAL INDEX KEY`.
  - `pct_owned` stays `NULL` (classic SGML headers do not carry structured ownership percentages).
  - Code: `backend/ingest/edgar/schedule13.py::parse_sgml_filed_by`, `backend/ingest/edgar/schedule13.py::parse_sgml_subject_cik`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `P_13G` No Document Fetch by Design (filer_cik / filer_name / pct_owned = NULL), process.
  Non-XML passive 13G filings return `identity = None` without any SEC request. The row is still stored on `fact_activist_stake` for full tape recall.
  - Non-XML 13G rows cannot anchor a fire, and skipping their SGML fetch avoids unnecessary SEC traffic.
  - Stored with NULL identity; backfillable later if ever needed.
  - Code: `backend/ingest/edgar/schedule13.py::_fetch_identity`
  - Invariants: #9 Recall is sacred
- `D_ERR` Fetch or Parse Exception? (One filing's error never fails the leg), decision.
  Catches any HTTP, cache, or XML/SGML parse error inside `_fetch_identity` so one bad document never aborts the security's leg or silently drops the filing.
  - On error -> sets `identity = None`, stores the row anyway with NULL filer, and counts it loudly.
  - On success -> passes resolved `{filer_cik, filer_name, pct_owned, subject_cik}` to the ingest screens.
  - Code: `backend/ingest/edgar/schedule13.py::ingest_schedule13`
  - Invariants: #9 Recall is sacred
- `P_ERR` Keep Row with NULL Identity (identity_skipped++ · retry next pass), skip.
  Keeps the filing with NULL filer fields instead of dropping it, increments `identity_skipped`, and records a `SCHEDULE13_IDENTITY` skip.
  - A new accession is appended with NULL filer; an accession already stored with NULL filer matches its stored surface and appends nothing, but the failed read is still counted.
  - Printed once per unique `(kind, accession)` across passes (`known_skips` dedup in `ingest/skips.py`).
  - Because `prior.filer_cik` and `prior.filer_name` remain NULL, future passes automatically retry `_fetch_identity` and append a new version when it resolves.
  - Code: `backend/ingest/edgar/schedule13.py::ingest_schedule13`, `backend/ingest/skips.py`
  - Invariants: #9 Recall is sacred

### 3. Ingest Screens, Public Clock & Storage

Stage `S3`: DATA tenant · fact_activist_stake

- `D_OUT` Outbound 13D Stake? (13D-family AND subject_cik != owner_cik), decision.
  EDGAR indexes a 13D in both the filer's and the subject's feeds. If a basket member FILED a 13D about another company, its cover/header names a different `subject_cik` than `owner_cik`.
  - Applies to 13D-family filings with a resolved `subject_cik` only.
  - If resolved `subject_cik != owner_cik` -> DROP (the true subject ingests it under its own feed).
  - If `subject_cik` matches `owner_cik`, OR is unresolved (`None`), OR filing is 13G-family -> KEEP (recall-safe #9; detector still holds belt-and-suspenders `_is_misattributed`).
  - Code: `backend/ingest/edgar/schedule13.py::ingest_schedule13`
  - Invariants: #9 Recall is sacred
- `DROP_OUT` Skip Outbound Stake (subject_skipped++ · SCHEDULE13_OUTBOUND), skip.
  Discards the filing from this security's tape because the feed owner is the FILER of a stake in someone else, not the subject company.
  - Increments `subject_skipped` and appends `(accession, reason)` to `outbound`.
  - Logged once (`known_skips` mutes repeat lines on subsequent nightly passes while keeping the count).
  - Code: `backend/ingest/edgar/schedule13.py::ingest_schedule13`, `backend/ingest/skips.py`
  - Invariants: #6 Explainability
- `D_CHG` Matches Latest Stored Surface? (form, filed, filer_cik, filer_name, pct_owned), decision.
  Compares the candidate row's 5-field fact surface against the latest stored version for this accession. `accepted` is deliberately excluded from the compare surface (re-dating runs only via `repair_filing_dates`).
  - Unchanged -> skip write (count-the-table idempotent re-runs append 0 rows).
  - New accession OR changed surface (for example, NULL filer resolving on retry) -> proceed to public clock + append.
  - Code: `backend/ingest/edgar/schedule13.py::ingest_schedule13`
  - Invariants: #1 No lookahead
- `SKIP_IDEM` Skip Duplicate Append (0 rows written (idempotent)), skip.
  The tape already records this exact filing surface; nothing is written.
  - Idempotency tests assert `count(*)` on `fact_activist_stake` before and after a re-run.
  - Code: `backend/ingest/edgar/schedule13.py::ingest_schedule13`
- `CLK` Resolve Acceptance & valid_from (filing_acceptance() -> public_date(accepted, filed)), process.
  Dates the filing by when EDGAR made it public (rule `2026-11-filings-dated-by-acceptance`), never the in-document crossing date.
  - 1. Trust listed `acceptanceDateTime` if ET date == `filed` and 06:00-22:00 ET, OR if ET date is the prior SEC business day and 17:30-22:00 ET (Regulation S-T Rule 13(a)(2) evening roll, allowing at most 1 weekday holiday between).
  - 2. Else read `<accession>-index-headers.html` from disk cache ONLY (`cached_header_acceptance`, 0 network requests) and apply the same trust test.
  - 3. Else carry forward `prior.accepted` if `prior.filed == filed` (never lose a known time on re-version).
  - 4. Else `accepted = None` (`SOURCE_FILED`). `valid_from = edgar_night(accepted)` if trusted, else `filed` (late, never early).
  - Code: `backend/ingest/edgar/form8k.py::filing_acceptance`, `backend/ingest/edgar/acceptance.py::resolve_public_acceptance`, `backend/ingest/edgar/acceptance.py::public_date`
  - Invariants: #1 No lookahead
- `DB` Append to fact_activist_stake (DATA_TENANT_ID · recorded_at = now() · no_update), store.
  Inserts an immutable versioned row into `fact_activist_stake` with `source_ref` pointing to the EDGAR filing-index URL, then commits the leg's own transaction.
  - Columns: `id`, `tenant_id`, `security_id`, `form`, `filer_cik`, `filer_name`, `pct_owned`, `accession`, `filed`, `accepted`, `source_ref`, `valid_from`, `valid_to`, `recorded_at`.
  - Protected by Postgres `BEFORE UPDATE` trigger `no_update`; normal writes and date repairs always append a new version.
  - Increments `appended` (first time seen) or `reversioned` (updated surface). Any unhandled leg error rolls back only this leg and records on `NameResult.leg_errors`.
  - Code: `backend/db/migrations/0039_fact_activist_stake.sql`, `backend/db/migrations/0072_filing_acceptance_dates.sql`, `backend/db/bitemporal.py::append_fact`
  - Invariants: #1 No lookahead, #6 Explainability, #12 DATA tenant
- `REPAIR` Repair & Backfill Tools (repair_filing_dates · misattribution · pred.), trigger.
  Operator-run maintenance CLIs. Each is dry-run by default and `--apply` takes the global repair lock (`repair_lock_or_exit`, exit 75 if busy) and writes a `data_repair` journal row.
  - `pipeline.repair_filing_dates`: cache-only (0 SEC requests); appends re-dated versions when trusted acceptance falls on an earlier market day (`--same-day` opts into same-day), and stamps `security_change` via `mark_changed`.
  - `pipeline.repair_activist_misattribution`: hard-deletes (`DELETE FROM fact_activist_stake`, permitted because there is no delete trigger) legacy pre-fix self-filed `(security_id, accession)` rows.
  - `pipeline.backfill_predecessor_filings`: ingests a newly linked predecessor CIK's historical 13D/G filings before the next pass (append-only).
  - Code: `backend/pipeline/repair_filing_dates.py`, `backend/pipeline/repair_activist_misattribution.py`, `backend/pipeline/backfill_predecessor_filings.py`
  - Invariants: #1 No lookahead

### 4. Read-Time Detection & Screening

Stage `S4`: signals/activist_stake.py::detect / score

- `D_SW` activist_stake_enabled? (Checked first in detect() before PIT reads), decision.
  Top-level config switch checked FIRST in `detect()`. When disabled, returns `None` immediately with zero PIT table reads (`score()` remains ungated for pure unit tests).
  - See `CallConfig.activist_stake_enabled` in `backend/domain/config.py`.
  - Replay CLI can pass `--no-activist-stake` to disable or `--activist-stake` / `ALPHADECK_ACTIVIST_STAKE` to force on.
  - Code: `backend/domain/config.py::CallConfig.activist_stake_enabled`, `backend/signals/activist_stake.py::detect`
- `NOOP1` No Fire (None) (0 PIT reads · detector skipped), skip.
  Returns `None` before querying `pit.activist_stake_facts`, `pit.security_cik`, or `pit.insider_txns`.
  - Stored rows remain untouched on `fact_activist_stake` and visible in UI drawers.
  - Code: `backend/signals/activist_stake.py::detect`
- `PIT` Point-in-Time Tape Read (pit.activist_stake_facts() · horizon: unbounded), process.
  Reads the latest bitemporal version per accession with `valid_from <= asof` through `SignalPointInTimeData` (plus `pit.security_cik` for the self-filed screen, and `pit.insider_txns` only if `activist_affiliate_screen` is on).
  - Uses `db/public_clock.py` (`PublicTime('filing', 'accepted', 'filed')`) on history and replay views so no filing leaks early.
  - Declares read horizon `fact_activist_stake: None` (unbounded) so the detector's own liveness and 13G-switch logic see full history.
  - Code: `backend/db/public_clock.py`, `backend/db/bitemporal.py`, `backend/signals/activist_stake.py::horizons`
  - Invariants: #1 No lookahead
- `SPLIT` Partition 13D vs. 13G Family (13D -> candidate pool | 13G -> switch pool only), process.
  The SEC form type is the fire boundary (invariant #3): 13D indicates >5% with intent to influence; 13G is passive ownership and never anchors a fire.
  - 13D-family (`_13D_FORMS`, parity-pinned to `SCHEDULE13_D_FORMS` by test) enters `d_family`.
  - 13G-family (`_13G_FORMS`) never fires on its own, but stays available to `_switch_from_13g`.
  - Code: `backend/signals/activist_stake.py::score`, `backend/signals/activist_stake.py::_13D_FORMS`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `F4_IN` Subject Form 4 Tape (pit.insider_txns() (only if affiliate screen ON)), store.
  Read ONLY when `activist_affiliate_screen` is ON: fetches the subject's own point-in-time Form 4 rows to identify officers and directors filing 13Ds on their own company.
  - Declared horizon: `activist_13d_liveness_days + activist_insider_lookback_days` (plus `signals/horizons.py::MARGIN_DAYS` on the view).
  - Declares `reads_insider_roles=True` (no `txn_codes`) so it reads officer/director identity regardless of transaction code (awards, conversions, buys, etc.).
  - Point-in-time (invariant #1): a Form 4 only screens once public by `asof`.
  - Code: `backend/signals/activist_stake.py::horizons`, `backend/signals/activist_stake.py::DETECTOR`
  - Invariants: #1 No lookahead
- `HS` Outside Activist or Control / Insider? (13D originals: pct >= control_pct OR Form 4 officer/dir), decision.
  Evaluates 13D originals (grouped by accession) to screen out non-outsiders (parent companies, SPAC sponsors, founders, CEOs) who must file a 13D above 5% without being an outside party committing fresh capital.
  - Gated by `CallConfig.activist_affiliate_screen` (when OFF, returns `{}` with zero Form 4 reads).
  - Control holder (checked first; wins when both hold): any row of the same accession reports `pct_owned >= activist_control_pct`.
  - Insider: any filer's `filer_cik` matches a Form 4 `rpt_owner_cik` whose `insider_role` matches `activist_insider_role_keywords` dated no earlier than `activist_insider_lookback_days` before the 13D (or later, once public).
  - A bare `'10% owner'` role does NOT match and keeps firing. NULL-safe (invariant #9): missing pct or unresolved CIK never screens.
  - Code: `backend/signals/activist_stake.py::holder_screen`, `backend/domain/config.py::CallConfig.activist_affiliate_screen`
  - Invariants: #1 No lookahead, #6 Explainability, #9 Recall is sacred
- `SCREENED` Label as Control Holder / Insider (Excluded from firing · rides provenance & drawer), skip.
  Screened originals cannot anchor a fire, but are never hidden: if another activist anchors an episode on or before this filing, it rides that episode's provenance and `_screened_note` label.
  - Shown grayed and labeled in Ticker Lookup and the Scoreboard Drawer via `episode_activist_stakes` (WB#2: keep it visible).
  - Code: `backend/signals/activist_stake.py::_screened_note`, `backend/scoreboard/overlays.py::episode_activist_stakes`
  - Invariants: #6 Explainability, WB#2 Keep it visible
- `CAND` Filter to Live Clean 13D Originals (Not /A · next-session live · not misattributed · not screened), process.
  Filters `d_family` down to original 13D filings eligible to anchor a Key-1 conviction signal (`live_originals`).
  - 1. Original only: excludes `/A` amendments (direction-blind; ride provenance instead of re-anchoring).
  - 2. Live window: `entry_signal_is_live(valid_from, activist_13d_liveness_days, asof)` (next scheduled trading session `<= valid_from + liveness`).
  - 3. Belt-and-suspenders `_is_misattributed`: excludes `filer_cik == subject_cik` (self-filed) OR present `pct_owned < 5.0` (statutorily impossible for a 13D original). NULL-safe (invariant #9).
  - 4. Not present in `holder_screen` output.
  - Code: `backend/signals/activist_stake.py::score`, `backend/signals/activist_stake.py::_is_misattributed`, `backend/signals/common.py::entry_signal_is_live`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `EXIT` Has Fired Holder Exited (< 5%)? (If activist_exit_terminates: later same-filer 13D/A < 5%), decision.
  When `CallConfig.activist_exit_terminates` is ON, checks each eligible original for a subsequent sell-down below 5% by the SAME resolved filer.
  - Requires: a 13D/A with `valid_from > original.valid_from` (and `<= asof`), matching non-empty normalized `filer_cik`, and PRESENT `pct_owned < 5.0`.
  - NULL-safe (invariant #9): unparsed pct or unresolved anchor CIK never asserts exit; another activist's `/A` never terminates this holder.
  - Evaluated BEFORE anchor selection so an exited newer 13D cannot silence an earlier still-active 13D by a different activist.
  - Code: `backend/signals/activist_stake.py::_stake_exited`, `backend/domain/config.py::CallConfig.activist_exit_terminates`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `DROP_EX` Exclude Exited Original (Terminated early before liveness expiry), skip.
  Drops the exited 13D from `live_originals` before picking the anchor.
  - If another non-exited live 13D exists on the security, that surviving activist can still anchor the fire.
  - Code: `backend/signals/activist_stake.py::score`
- `D_ANY` Any Live Original Survives? (len(live_originals) > 0), decision.
  If at least one eligible, non-exited 13D original remains, selects the anchor and emits a signal; otherwise returns `None`.
  - Code: `backend/signals/activist_stake.py::score`
- `NOOP2` No Fire (None) (No live activist conviction), skip.
  No `ACTIVIST_STAKE` signal is emitted for this security on `asof`.
  - Code: `backend/signals/activist_stake.py::score`
  - Invariants: #7 Inverse loudness
- `ANCHOR` Pick Anchor & Enrich Provenance (Newest (valid_from, acc) + 13G->13D switch), process.
  Selects the newest surviving original by `(valid_from, accession)` (deterministic tie-break for live/replay parity), collects every 13D-family filing from the anchor on (amendments and other originals) into provenance, and applies two display enrichments.
  - Episode provenance: anchor + every 13D-family filing with `valid_from >= anchor.valid_from` (and `<= asof`), sorted chronologically, including labeled holder-screened originals in that span.
  - 13G -> 13D Switch (`_switch_from_13g`): finds earliest non-misattributed prior 13G by the SAME resolved `filer_cik` at least `activist_switch_min_gap_days` earlier. Prepends 13G to provenance and appends `' — ESCALATED from a prior 13G passive stake filed <YYYY-MM-DD>'` to label without altering fire, grade, or score.
  - Screened note: appends `'; N 13D(s) not counted — Name (control holder|insider)'` for screened originals inside the episode.
  - Code: `backend/signals/activist_stake.py::score`, `backend/signals/activist_stake.py::_switch_from_13g`
  - Invariants: #6 Explainability, #13 Pure & deterministic

### 5. Signal Event & Consumers

Stage `S5`: calls/assembler.py · UI overlays · replay export

- `SIG` Emit SignalEvent (ENTRY_TRIGGER · ACTIVIST_STAKE · CORE), event.
  Emits a deterministic Key-1 conviction `SignalEvent` anchored on `anchor.valid_from` with full EDGAR provenance.
  - `detector`: `'activist_stake'` | `role`: `Role.ENTRY_TRIGGER` | `kind`: `Kind.ACTIVIST_STAKE`.
  - `grade`: `Grade.CORE` (fixed structural grade) | `score`: `cfg.activist_13d_score` | `alpha_liveness_days`: `cfg.activist_13d_liveness_days`.
  - `provenance`: list of `source_provenance('schedule13', accession, detail={form, filed, filer_cik, filer_name, pct_owned, index_url, [holder, holder_basis]})`.
  - Code: `backend/signals/activist_stake.py::score`, `backend/domain/enums.py::Kind.ACTIVIST_STAKE`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `ASM` Call Assembler (Key 1) (WARMS alone · ARMS with a Key-2 confirmation), process.
  Because `Kind.ACTIVIST_STAKE` is in `conviction_kinds` and `own_conviction_kinds`, it plugs directly into the two-key call gate with zero special-casing.
  - A lone 13D conviction WARMS the name (quiet); arming needs a co-located Key-2 confirmation (`confirmation_kinds`: `TECHNICAL_BREAKOUT` or `LAGGARD`) on the same member, and a risk signal at or above `risk_block_severity` (or a de-arming breakdown) withholds the arm.
  - Its CORE grade is the conviction key's grade (`call_grade`, the highest fired); the entry grade is the weaker of the two keys (invariant #14).
  - Its liveness (`alpha_liveness_days = activist_13d_liveness_days`) from the anchor's `valid_from` sets the conviction hold clock `exit_by`; it ranks as an own conviction above the theme fallback.
  - Pure and deterministic (invariant #13); no DB or ambient clock.
  - Code: `backend/calls/assembler.py`, `backend/calls/grading.py::call_grade`, `backend/domain/config.py::CallConfig.conviction_kinds`, `backend/domain/config.py::CallConfig.confirmation_kinds`
  - Invariants: #4 Opinionated on timing, #5 Advisory only, #7 Inverse loudness, #13 Pure & deterministic, #14 Property-keyed behavior
- `CALL_OUT` CallCard, Editions, Notify & Replay (Board · Cockpit · Scoreboard · Notify · key1='activist'), ui.
  Drives live and historical CallCards across the Board, Cockpit, nightly Editions, Scoreboard, armed notifications, and backtest Replay.
  - Replay Key-1 attribution (`replay/key1.py`) classifies `Kind.ACTIVIST_STAKE` as `'activist'`, precedence #2 behind `'insider'` and ahead of catalysts, revenue acceleration, and theme.
  - Notifications (`notify/__init__.py`) maps `'activist_stake'` to `'activist'` in armed-name labels.
  - Code: `backend/replay/key1.py::trigger_source`, `backend/notify/__init__.py`, `backend/app/routers/scoreboard.py`
  - Invariants: #6 Explainability
- `DIRECT` Filings Dashboards · Episode Drawers · Replay Mirror Export (dashboards/filings.py (Evidence Ledger, Filing Stream, Chain Map, Read-Throughs, Ticker Lookup) · overlays.py (WB#2) · replay/export.py), ui.
  Display and export consumers read `fact_activist_stake` directly without fire-policy filtering so users and replay mirrors see every 13D, 13G, amendment, and screened filing. None of these feeds a call.
  - Filings readers (`dashboards/filings.py::rows_from_stakes`, dated by `filed` fallback `valid_from`): powers Evidence Ledger, Filing Stream, Chain Map (`last_filing`), Read-Throughs (`last_filing`), and Ticker Lookup filings table; deduplicates against `fact_filing_index` so the richer stake row wins. The Daily Digest and Insider Tracker read Form 4 rows only.
  - Ticker Lookup, the dashboards' company drawer and the Scoreboard Episode Drawer (`scoreboard/overlays.py::episode_activist_stakes`, dated by `valid_from`): runs `holder_screen` on the same as-of tape + Form 4s to label `'control holder'` / `'insider'`; UI grays 13G passive rows and screened rows without hiding them (WB#2).
  - Replay Mirror Export (`replay/export.py::FACT_TABLES`): exports `fact_activist_stake` to Parquet for `replay/pit.py` (call-cache invalidation in prod runs via `security_change` / `data_repair`, not a direct table scan).
  - Code: `backend/dashboards/filings.py::rows_from_stakes`, `backend/scoreboard/overlays.py::episode_activist_stakes`, `backend/replay/export.py`
  - Invariants: #6 Explainability, #9 Recall is sacred, WB#2 Keep it visible

## Data extracted

| Source | Raw field | Stored column (`fact_activist_stake`) | Rules and notes | Node |
|---|---|---|---|---|
| submissions/CIK<10>.json | form | form | Matched across all 8 strings: `SC/SCHEDULE 13D`, `13D/A`, `13G`, `13G/A`. | `E3` |
| submissions/CIK<10>.json | accessionNumber | accession | Natural identity key with `(tenant_id, security_id)`; also builds `source_ref` EDGAR index URL. | `E3` |
| submissions/CIK<10>.json | filingDate | filed | Verbatim SEC filing date; fallback for `valid_from` when no trusted acceptance exists. | `CLK` |
| submissions JSON / cached header | acceptanceDateTime / ACCEPTANCE-DATETIME | accepted & valid_from | Stored only when passing `listed_is_trusted_rolled` (06:00-22:00 ET on `filed` day, or 17:30-22:00 ET prior SEC business day), else the stored version's time when its `filed` matches, else NULL. `valid_from = public_date(accepted, filed)`. | `CLK` |
| primary_doc.xml (structured era) | reportingPersonName | filer_name | First non-empty element by localname (lead filer); NULL if absent or fetch/parse fails. | `F_XML` |
| primary_doc.xml (structured era) | reportingPersonCIK (fallback: cik) | filer_cik | First non-empty element by localname; normalized to 10-digit zero-padded string; NULL if non-numeric/absent. | `F_XML` |
| primary_doc.xml (structured era) | percentOfClass | pct_owned | Parsed float (strips `%`); NULL if non-numeric. Evidence plus deterministic input to `_is_misattributed`, `holder_screen`, and `_stake_exited`. | `F_XML` |
| primary_doc.xml (structured era) | issuerCIK | (ingest screen only) | First non-empty `issuerCIK` localname; compared against `owner_cik` on 13D-family filings to drop outbound stakes; not stored as a column. | `D_OUT` |
| {accession}.txt SGML (non-XML 13D) | FILED BY -> COMPANY CONFORMED NAME, CENTRAL INDEX KEY | filer_name, filer_cik | Truncated before `SUBJECT COMPANY` so subject keys are never misread. `pct_owned` stays NULL. | `F_SGML` |
| {accession}.txt SGML (non-XML 13D) | SUBJECT COMPANY -> CENTRAL INDEX KEY | (ingest screen only) | Truncated before `FILED BY` / `FILER:` / `REPORTING`; used to drop outbound 13D stakes. | `D_OUT` |
| Deliberately ignored | dateOfEvent (in-document crossing date) | (never read) | Ignored. Predates SEC dissemination by up to 10 days; reading it would violate invariant `#1` (no lookahead). | `F_XML` |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob | Node |
|---|---|---|---|---|---|
| Ingest | Onboarding nightly window / defer | Company still onboarding, nightly pass only (checked before the lock) | Windowed to `onboard_nightly_window_days`, or not walked tonight past `onboard_nightly_max_names` | Settings.onboard_nightly_window_days, onboard_nightly_max_names | `E4` |
| Ingest | Cached identity reuse | Prior row has `filer_cik` or `filer_name` | Reuse stored identity; 0 SEC fetches | — | `D1` |
| Ingest | Non-XML 13G depth cap | 13G-family with blank or non-`.xml` `primary_doc` | Skip fetch; store with NULL filer and `pct_owned` | Fixed by design | `D2` |
| Ingest | Identity fetch/parse fault | Exception in `_fetch_identity` | Keep row with NULL filer (`#9`), `identity_skipped++`, retry next pass | — | `D_ERR` |
| Ingest | Outbound stake screen | 13D-family AND resolved `subject_cik != owner_cik` | Drop row, `subject_skipped++`; unresolved subject kept (`#9`) | — | `D_OUT` |
| Ingest | Idempotent append | `(form, filed, filer_cik, filer_name, pct_owned)` matches latest | Append 0 rows; else append new version at DB `now()` | — | `D_CHG` |
| Detect | Master switch (first check) | `activist_stake_enabled` is false | Detector returns `None` immediately (0 PIT reads) | CallConfig.activist_stake_enabled | `D_SW` |
| Detect | Form-type fire boundary | 13G-family or `/A` amendment | Never anchors a fire (13G powers switch; `/A` rides provenance and exit) | Fixed (invariant #3) | `SPLIT` |
| Detect | Holder screen: control | Any row of 13D original has `pct_owned >= activist_control_pct` | Labeled `'control holder'` (wins over insider), blocked from firing, visible in UI | CallConfig.activist_affiliate_screen, activist_control_pct | `HS` |
| Detect | Holder screen: insider | `filer_cik` matches subject Form 4 officer/director within lookback prior (or after, once public) | Labeled `'insider'`, blocked from firing; bare `'10% owner'` NOT screened | CallConfig.activist_insider_lookback_days, activist_insider_role_keywords | `HS` |
| Detect | Liveness & mis-attribution | Next session past liveness OR `filer_cik == subject_cik` OR `pct_owned < 5.0` | Cannot anchor; NULL fields kept (`#9`) | CallConfig.activist_13d_liveness_days | `CAND` |
| Detect | Exit termination | Later same-filer 13D/A (`<= asof`) has present `pct_owned < 5.0` | Terminates that original before anchor pick | CallConfig.activist_exit_terminates | `EXIT` |
| Detect | 13G -> 13D switch | Earliest prior same-filer clean 13G at least min gap earlier | Enriches label and prepends to provenance (no fire/grade/score change) | CallConfig.activist_switch_min_gap_days | `ANCHOR` |

## Trace scenarios

1. New Activist 13D (XML) (good): An outside fund files a structured SCHEDULE 13D reporting >5% ownership. Fetched once, stored append-only with its trusted public date, passes all screens, and emits a CORE Key-1 conviction.
   Path: `T1 -> E4 [Walk] -> E1 -> E2 -> E3 -> E5 -> P0 -> D1 [No (new / NULL)] -> D2 [.xml (13D / 13G)] -> F_XML -> D_ERR [No] -> D_OUT [No (keep)] -> D_CHG [No (new / changed)] -> CLK -> DB -> D_SW [Yes] -> PIT -> SPLIT -> HS [Outside filer] -> CAND -> EXIT [No (active)] -> D_ANY [Yes] -> ANCHOR -> SIG -> ASM -> CALL_OUT`
2. 13G -> 13D Escalation (good): A passive 13G holder switches to an active SCHEDULE 13D at least `activist_switch_min_gap_days` later. The 13G pool enriches the firing 13D's label and provenance (no extra fire or grade change).
   Path: `DB -> D_SW [Yes] -> PIT -> SPLIT [13G switch check] -> HS [Outside filer] -> CAND -> EXIT [No (active)] -> D_ANY [Yes] -> ANCHOR -> SIG -> ASM -> CALL_OUT`
3. Outbound 13D Dropped (drop): A basket member files a SCHEDULE 13D about ANOTHER company. EDGAR lists it in the member's own submissions feed, but `issuerCIK != owner_cik` drops it at ingest (`subject_skipped++`).
   Path: `T1 -> E4 [Walk] -> E1 -> E2 -> E3 -> E5 -> P0 -> D1 [No (new / NULL)] -> D2 [.xml (13D / 13G)] -> F_XML -> D_ERR [No] -> D_OUT [Yes (outbound)] -> DROP_OUT`
4. Control / Insider Screened (warn): A parent company (`>= activist_control_pct`) or Form 4 officer/director files a 13D. It is stored on `fact_activist_stake`, caught by `holder_screen`, excluded from firing, and shown grayed and labeled in UI drawers (WB#2).
   Path: `DB [direct tape read] -> D_SW [Yes] -> PIT -> SPLIT -> F4_IN [role check] -> HS [Screened] -> SCREENED -> D_ANY [No] -> NOOP2 -> DIRECT`
5. Activist Exit (<5% /A) (warn): The firing activist later files a 13D/A reporting `pct_owned < 5.0`. `_stake_exited` terminates that original before anchor selection so it stops firing (without silencing other active funds).
   Path: `DB -> D_SW [Yes] -> PIT -> SPLIT -> HS [Outside filer] -> CAND -> EXIT [Yes (exited)] -> DROP_EX -> D_ANY [No] -> NOOP2`
6. Non-XML 13G (No Fetch) (warn): Non-XML passive 13G skips document fetch by design, stores with NULL filer on `fact_activist_stake` (invariant #9), stays visible in UI drawers (grayed), and never anchors a fire.
   Path: `T1 -> E4 [Walk] -> E1 -> E2 -> E3 -> E5 -> P0 -> D1 [No (new / NULL)] -> D2 [Non-XML 13G] -> P_13G -> D_OUT [No (keep)] -> D_CHG [No (new / changed)] -> CLK -> DB [direct tape read] -> DIRECT`
7. Fetch Error -> Keep NULL (drop): An XML or SGML fetch/parse error never drops the row (invariant #9). It is stored with NULL filer (`identity_skipped++`), and the next pass retries because `prior` still has NULL filer.
   Path: `P0 -> D1 [No (new / NULL)] -> D2 [.xml (13D / 13G)] -> F_XML -> D_ERR [Yes] -> P_ERR -> D_OUT [No (keep)] -> D_CHG [No (new / changed)] -> CLK -> DB`

## Who can do what

| Entry point or CLI | Who | Enforced by |
|---|---|---|
| Nightly `_schedule13_leg`, onboarding `HISTORY_LEGS`, fast-lane promote background job (`start_ingest_job`) | Machine (cron sidecar, background thread) | `pipeline/daily.py`, `pipeline/onboarding.py`, `db/write_lock.py`, `routers/workbench.py` (`require_user`, daily allowance for plain users) |
| `python -m pipeline.repair_filing_dates` | Operator | Dry run by default; `--apply` takes `repair_lock_or_exit` (exit 75 if busy), cache-only append, stamps `security_change`, writes `data_repair` journal |
| `python -m pipeline.repair_activist_misattribution` | Operator | Dry run by default; `--apply` takes `repair_lock_or_exit` (exit 75 if busy), executes hard `DELETE` on legacy self-filed rows, writes `data_repair` journal |
| `python -m pipeline.backfill_predecessor_filings` | Operator | Dry run by default; `--apply` takes `repair_lock_or_exit` (exit 75 if busy), runs `_schedule13_leg`, writes `data_repair` journal |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `activist_stake_enabled`, `activist_13d_score`, `activist_13d_liveness_days`, `activist_switch_min_gap_days`, `activist_exit_terminates`, `activist_affiliate_screen`, `activist_control_pct`, `activist_insider_role_keywords`, `activist_insider_lookback_days` | `backend/domain/config.py` (`CallConfig`) | No (config, not environment) |
| `ALPHADECK_ACTIVIST_STAKE` (replay force-on; CLI `--no-activist-stake` forces off) | `backend/replay/run.py` | No |
| `ALPHADECK_ONBOARD_NIGHTLY_WINDOW_DAYS`, `ALPHADECK_ONBOARD_NIGHTLY_MAX_NAMES`, `ALPHADECK_ONBOARD_FAST_LANE_MAX`, `ALPHADECK_NIGHTLY_WALK_ONCE` | `backend/domain/settings.py` | No (`ALPHADECK_NIGHTLY_WALK_ONCE`: Yes) |
| `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_USER_AGENT` | `backend/domain/settings.py` | Yes |

## Known limits

- Only `filings.recent` (~1,000 newest filings) is enumerated; older `filings.files[]` archive pages are not walked.
- Individual 13D/G identity documents are fetched serially inline during `_schedule13_leg`; `pipeline/fetch_ahead.py` prefetches only the submissions JSON (and Form 4/4A), not 13D/G covers or SGML headers.
- Group filings record only the lead reporting person (`reportingPersonName` or first `FILED BY` block); other group members are visible via the EDGAR provenance URL and cannot be matched individually by `holder_screen`.
- Non-XML 13G filings keep NULL filer identity by design and do not participate in 13G-to-13D switch matching.
- The outbound screen checks 13D-family filings only: a structured-era 13G that a member files about another company is stored on the member's own tape and shows in its filings rows as a stake about it. It never fires, and `_is_misattributed` keeps a self-filed one out of the switch.
- A filer whose Form 4 rows were collapsed under a co-reporter (`domain/insider_joint_reports.py`) has no Form 4 row under its own CIK for the insider half of `holder_screen`.
- Standard backtest mirrors exported with `identity=False` return `None` from `ReplayPointInTimeData.security_cik()`, disabling the self-filed half of `_is_misattributed` while keeping the sub-5% half (edition mirrors pass `identity=True` for full parity).
- A malformed `filed` string passes `filed_on_or_after` (invariant #9) and then fails `date.fromisoformat` inside `ingest_schedule13`, rolling back the leg into `leg_errors` rather than skipping only that row.

## Related

- Interactive flowchart: [schedule-13d-13g.html](./schedule-13d-13g.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Neighboring charts: [submissions-json.md](./submissions-json.md) (enumeration and the shared cache), [form-4-and-4a.md](./form-4-and-4a.md) (the Form 4 tape the holder screen reads), [form-8k.md](./form-8k.md) (the shared acceptance helper)
- Owning repo docs: `docs/FILINGS.md`, `docs/DETECTORS.md`, `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/CALL_LOGIC.md`, `docs/INVARIANTS.md`
