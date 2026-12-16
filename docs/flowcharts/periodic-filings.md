# 10-Q, 10-K, 20-F, 40-F, and 6-K periodic filings processing flowchart

End-to-end processing of SEC periodic and annual filings (`10-Q`, `10-K`, `20-F`, `40-F`) and inline-XBRL foreign interim reports (tagged `6-K`) from trigger selection through deterministic share-count and cash/burn extraction, confidence-tier gating, append-only platform storage, steward curation, cache-only nightly share-count auditing, business-corpus indexing, and wide-form split confirmation. The machine runs background extraction and complete-submission cache warming during the nightly pass, runs the read-only share-count audit after the pass, and extracts after onboarding batches; the operator runs backfill, rescan, corpus, and split CLIs; the steward curates flagged readings, audit findings, value flags, and stale companies; plain users read verified and filing-applied platform values on the Workbench, Ticker Lookup, and dashboards. The platform values (`fact_shares_outstanding`, `fact_cash_burn`) are display-only: no signal detector can read either table (`signals/base.py::SignalPointInTimeData` exposes neither), and a market-cap tier drawn from them is a slicing dimension only (invariant #4). The same filing's XBRL numbers do reach calls by a separate path: `fact_fundamentals`, read by `share_creep` and `revenue_acceleration` ([companyfacts-xbrl.md](./companyfacts-xbrl.md)). Read this companion alongside [periodic-filings.html](./periodic-filings.html) and the owning docs (`docs/FILINGS.md`, `docs/EXTRACTOR.md`, `docs/EXTRACTOR_ANNUAL.md`, `docs/PLATFORM_VALUES.md`, `docs/PLATFORM_EXTRACTION.md`, `docs/SHARE_CLASSES.md`, `docs/VALUE_FLAGS.md`, `docs/STALE_COMPANIES.md`).

Generated from the data block of [periodic-filings.html](./periodic-filings.html) by `python scripts/flowcharts.py --write`: edit the data, never this file. CI runs `--check`.

## Overview

End-to-end processing of SEC periodic and annual reports (`10-Q`, `10-K`, `20-F`, `40-F`) and inline-XBRL foreign interim reports (tagged `6-K`). Feeds shared platform values (shares outstanding and cash/burn), nightly cache-only share-count auditing, the business-description corpus for Discovery, and the targeted wide-form split fallback. The platform values (`fact_shares_outstanding`, `fact_cash_burn`) are display-only: no signal detector can read either table (`signals/base.py::SignalPointInTimeData` exposes neither), and a market-cap tier drawn from them is a slicing dimension only (invariant #4). The same filing's XBRL numbers do reach calls by a separate path: `fact_fundamentals`, read by `share_creep` and `revenue_acceleration` (`./companyfacts-xbrl.html`).

- Fact tables: `fact_shares_outstanding` and `fact_cash_burn` (`DATA_TENANT_ID`, append-only `no_update`; never call inputs).
- Review tables: `extraction_candidate`, `platform_value_decision`, `steward_pin`, `stale_company_decision`, `platform_extraction_attempt`, `value_flag`.
- Secondary outputs: `security_business_profile` / `security_business_chunk` embeddings (Discovery) and `security_split` / `security_split_history` (`WIDE_FORMS` split confirmation).
- Key Forms Matched: `10-Q`, `10-K`, `20-F`, `40-F` (exact) + `6-K` (`isXBRL=true` only); amendments never drive selection
- Platform Fact Tables: `fact_shares_outstanding` & `fact_cash_burn` (`DATA_TENANT_ID`, `no_update`, display-only)
- Natural Identity Key: `(tenant_id, security_id, source_ref)` · Live pick: `pick_current` (latest `valid_from`, tie -> newest write)
- Public Clock: Shares: `PublicTime('published', 'filing_accepted')` · Cash/Burn: `PublicTime('recorded', 'recorded_at')`
- Invariants: #1 No lookahead, #3 Deterministic triggers, #4 Opinionated on timing, #6 Explainability, #9 Recall is sacred, #10 Person decides, #11 Exact membership, #12 DATA tenant, WB#1 Reversibility

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Due gate, work list, rescans & per-company runner | `backend/platform_values/extraction.py` | `due, inputs_key, work_list, rescan_list, annual_rescan_list, extract_one, run_extraction` | `G1` |
| Nightly legs (submission warm, extraction), onboarding & CLI | `backend/pipeline/audit_submissions.py, nightly_extraction.py, onboarding.py, extract_values.py` | `audit_submissions.run, run_nightly_extraction, _extraction_step, run, plan_company` | `T1` |
| Domestic 10-Q/10-K extractor, lineage & purity | `backend/ingest/edgar/extract.py` | `extract_with_annual_fallback, extract_for_security, _shares, _cash_burn, lineage_filer, from_predecessor, extract_purity_for_security` | `SH_DOM` |
| Inline XBRL, class economics, cover dates & statements | `backend/ingest/edgar/inline_xbrl.py, class_economics.py, cover_dates.py, cover_statements.py` | `read_cover, eps_share_base, weigh, date_cover, cross_check, decide` | `SH_DOM` |
| Annual 20-F/40-F shares, ADS ratio & tagged 6-K | `backend/ingest/edgar/annual_shares.py, ads_ratio.py, interim_6k.py, share_age.py` | `extract_annual_shares, with_interim, read_changes, fetch_interim, apply_age_limit` | `SH_ANN` |
| Annual runway & EX-99 statement-source seam | `backend/ingest/edgar/annual_runway.py, statement_sources.py` | `annual_facts_for_security, extract_annual_runway, resolve_statements, has_statement_rows` | `CB_ANN` |
| Cached filing reader & companyfacts filing gate | `backend/ingest/edgar/cached_filing.py, companyfacts_gate.py` | `read, find, window, companyfacts_due` | `F_DOM` |
| Machine writer, split-basis settle & domain rules | `backend/platform_values/machine.py, basis.py, backend/domain/platform_values.py` | `plan, settle, record_extraction, machine_action, annual_shares_auto_eligible, pick_current` | `D_TIER` |
| Steward curation, decision notes, stale companies & Value Flags | `backend/platform_values/steward.py, stale.py, flags.py, backend/domain/text_types.py, backend/db/migrations/0241_value_flag_open_finding_per_fact.sql` | `approve, correct, dismiss, undo, pin, DECISION_NOTE_MIN, stale_decide, raise_flag, raise_audit_finding` | `STEW` |
| Nightly share-count audit, stored artifact, routes & submission splitter | `backend/platform_values/audit.py, audit_artifact.py, backend/pipeline/share_audit.py, backend/app/routers/admin_share_audit.py, backend/ingest/edgar/submission.py` | `must_see, needs_reader, raise_targets, build, open_must_see, submission_documents` | `STEW` |
| Fact writers & share publication clock (3 bases) | `backend/ingest/shares.py, cash_burn.py` | `ingest_shares_outstanding, shares_publication, count_publication, ingest_cash_burn` | `DB_PV` |
| User read, Workbench meters, Ticker Lookup & Replay | `backend/platform_values/user_view.py, market_cap.py, backend/app/routers/platform_values.py, backend/replay/export.py` | `values_for, live_caps, shares_at_event, FACT_TABLES` | `UI_WB` |
| Corpus section extractor & wide-form split fallback | `backend/corpus/extract_sections.py, backend/pipeline/business_corpus.py, backfill_splits.py` | `extract_profile_for_cik, WIDE_FORMS, PRIMARY_ONLY_FORMS` | `CORPUS` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Triggers & Filing Selection"]
        T1(["Extraction Entry Points: Nightly #124; Onboard #124; Steward #124; WB #124; CLI"])
        G1{"Due & Extractable Gate?: due() · hold_h · retry_max · non-ETF"}
        SKIP_DUE("Not Due / Held / Skipped: up to date #124; held #124; waiting #124; ETF #124; no CIK")
        WB_PUR["Plain-User Purity Extract: extract_purity_for_security -#gt; Tier.HUMAN"]
        LIN["CIK Lineage & Submissions: submissions/CIK{10}.json · lineage_filer()"]
        D_PATH{"Domestic Periodic or Annual Path?: _takes_annual_path(subs) by public time"}
    end
    subgraph S2["2. Fetch & Share-Count Extraction"]
        F_DOM[["Fetch 10-Q / 10-K & companyfacts: forms/{acc}/{doc} (immutable) · companyfacts_gate"]]
        F_ANN[["Fetch 20-F / 40-F, EX-99 & Tagged 6-K: fetch-once forms/ · 404 cover-only · statement_sources"]]
        SH_DOM["Domestic Shares: Cover, Inline XBRL & Classes: _shares · inline_xbrl · class_economics · EPS check"]
        SH_ANN["Annual & 6-K Shares (FLAG-Only): annual_shares · cover_statements · ads_ratio · interim_6k"]
        SH_GUARD["Share Age Limit & Publication Clock: share_age.apply_age_limit · shares_publication (3 cache bases)"]
    end
    subgraph S3["3. Cash, Burn & Runway Extraction"]
        CB_DOM["Domestic Cash & Quarterly Burn: _cash_burn · _compose · YTD-prior · inline XBRL"]
        CB_ANN["Annual Cash & Runway (FLAG-Only): annual_runway · scale/currency · span-norm · 6-K cf"]
        CB_GUARD{"Numbers Settle & Composition Guards?: Words raise a flag; numbers settle a value"}
        CB_EMPTY("Empty or Generative State: cash-generative #124; financials-in-exhibit #124; exhibit-ambiguous #124; unlocated")
    end
    subgraph S4["4. Confidence Tiers & Platform Storage"]
        D_TIER{"Plan Tier & Annual Auto Rule: machine.plan() · annual_shares_auto_eligible (pre-lock)"}
        SKIP_WR("Skip Fact Write (No-Op): already_on_file #124; older #124; after_today #124; dup")
        D_ACT{"Split-Basis Settle & Action Gate: acquire_company_lock · settle() · machine_action()"}
        CAND_Q[("Extraction Candidate Queue: extraction_candidate · flag / nothing · never meters")]
        ATTEMPT[("Log Extraction Attempt: platform_extraction_attempt · done/error/busy/skipped")]
        DB_PV[("Append Platform Fact Tables: fact_shares_outstanding & fact_cash_burn · no_update")]
        STEW["Admin Steward Queue & Stale Tab: approve · correct (Fix) · dismiss · undo · pin · stale"]
    end
    subgraph S5["5. Secondary Uses & Downstream Consumers"]
        UI_WB[/"Workbench Meters, Ticker Lookup & Value Flags: user_view · market-cap / runway / dilution · flags -#gt; Steward Queue"/]
        REPLAY[/"Scoreboard Tiers, Dashboards & Replay Mirrors: replay/export · shares_at_event · Peer Table · 0 call inputs (#4)"/]
        CORPUS["Business Corpus & Discovery Embeddings: corpus/extract_sections (10-K/20-F/40-F/S-1/F-1) -#gt; embedder -#gt; Discovery"]
        SPLITS["Wide-Form Split Fallback (WIDE_FORMS): backfill_splits · PRIMARY_ONLY_FORMS [-60,+120d] · restatement screen"]
    end

    T1 -->|"platform / steward"| G1
    T1 -->|"plain user WB"| WB_PUR
    G1 -->|"No (held / waiting)"| SKIP_DUE
    G1 -->|"Yes / forced"| LIN
    LIN -->|"filer CIK picked"| D_PATH
    D_PATH -->|"10-Q / 10-K newest"| F_DOM
    D_PATH -->|"20-F / 40-F (or none)"| F_ANN
    WB_PUR -.->|"purity (HUMAN)"| UI_WB
    F_DOM -->|"shares leg"| SH_DOM
    F_ANN -->|"shares leg"| SH_ANN
    SH_DOM --> SH_GUARD
    SH_ANN --> SH_GUARD
    F_DOM -->|"cash / OCF leg"| CB_DOM
    F_ANN -->|"statements leg"| CB_ANN
    SH_GUARD -->|"shares candidate"| D_TIER
    CB_DOM --> CB_GUARD
    CB_ANN --> CB_GUARD
    CB_GUARD -->|"cash-gen / empty"| CB_EMPTY
    CB_GUARD -->|"cash AUTO / FLAG"| D_TIER
    CB_EMPTY -->|"nothing reason"| D_TIER
    D_TIER -->|"AUTO / annual-agree"| D_ACT
    D_TIER -->|"FLAG / nothing (basis settled first)"| CAND_Q
    D_ACT -->|"skip (on file / older)"| SKIP_WR
    D_ACT -->|"pinned / held / no-basis"| CAND_Q
    D_ACT -->|"apply (auto)"| DB_PV
    CAND_Q -->|"steward review"| STEW
    STEW -->|"approve / Fix (#10)"| DB_PV
    SKIP_WR -.-> ATTEMPT
    CAND_Q -.-> ATTEMPT
    DB_PV -.->|"attempt row"| ATTEMPT
    DB_PV -->|"live user_view"| UI_WB
    DB_PV -->|"public clock / export"| REPLAY
    UI_WB -.->|"value flag"| STEW
    F_DOM -.->|"10-K (corpus CLI)"| CORPUS
    F_ANN -.->|"20-F / 40-F (split CLI)"| SPLITS
    F_ANN -.->|"20-F / 40-F (corpus CLI)"| CORPUS
    F_DOM -.->|"10-Q / 10-K (split CLI)"| SPLITS
```

## Steps

### 1. Triggers & Filing Selection

Stage `S1`: platform_values/extraction.py · cik_lineage · _takes_annual_path

- `T1` Extraction Entry Points (Nightly | Onboard | Steward | WB | CLI), trigger.
  Five entry points drive periodic-filing extraction under the global SEC request budget (`sec_request_budget`): four run the platform writer (`extract_one`), and Workbench interactive runs read-only.
  - Nightly legs: `pipeline/audit_submissions.py` runs first as a late fail-open passenger (skipped on `--no-live`) warming missing complete submissions (`forms/<accession>/<accession>.txt`) behind steward-set standing share counts (bounded by `MAX_FETCHES_PER_NIGHT`, `RESERVE_S` of `cron_run_timeout_s`, `MAX_FAILURES_IN_A_ROW`, size & `</SEC-DOCUMENT>` guards; reads only). Then `pipeline/nightly_extraction.py` runs before `pipeline.vendor_share_evidence` under `min(platform_extraction_budget_s, cron_run_timeout_s - elapsed - MARGIN_S)` and `platform_extraction_max_names` (0 = kill switch). After the pass and warm-up, cron step `share_audit` (`pipeline/share_audit.py`) runs cache-only (`live_fetches == 0`) to write `data/share_audit/latest.json`.
  - Onboarding step (`pipeline/onboarding.py::_extraction_step`): runs after the queue batch with all company locks released, taking never-extracted live-card names up to `platform_extraction_onboard_max_names`.
  - Steward 'Extract now' (`POST /admin/platform-values/{id}/extract`, `require_super_admin`): runs `extract_one(..., run_kind='steward')` immediately on any extractable security with a CIK in `security_master` (not only live-card companies), bypassing `due()`.
  - Operator CLIs: `python -m pipeline.extract_values` (dry-run cost plan by default; `--apply` takes job lock 7 `LOCK_ID_EXTRACTION`, yields to nightly window or active pass, unlocks `backfill_applied`, supports `--rescan awaiting` and `--rescan annual` shares-only) and `python -m pipeline.nightly_extraction --apply` (checks nightly window / active pass without taking lock 7).
  - Workbench interactive (`GET /workbench/securities/{id}/extract`): read-only for values — never calls `extract_one`, `due()`, or `machine.record_extraction`; its only write is a plain user's allowance unit (a `user_action_count` row). Plain users pass `require_own_security` + `allowance.charge('extract')` and receive purity-only (`extract_purity_for_security`); stewards bypass ownership/allowance checks and receive read-only `extract_with_annual_fallback` plus optional LLM `propose_purity`.
  - Code: `backend/pipeline/audit_submissions.py`, `backend/pipeline/nightly_extraction.py`, `backend/pipeline/share_audit.py`, `backend/pipeline/onboarding.py::_extraction_step`, `backend/pipeline/extract_values.py`, `backend/app/routers/admin_platform_values.py::extract_now`, `backend/app/routers/workbench.py::extract_scoring_facts`
  - Invariants: #4 Opinionated on timing, #12 DATA tenant
- `G1` Due & Extractable Gate? (due() · hold_h · retry_max · non-ETF), decision.
  Pure gate (`platform_values.extraction.due` + `work_list`) decides which live-card companies need extraction from stored `fact_filing_index` rows and prior `platform_extraction_attempt` rows.
  - Excludes ETFs (`extractable`: fund shares live in `fact_fund_shares`). Ranks due items: `new_filing`, then `retry`, then `never`; pen-only last, most live cards first.
  - Computes `inputs_key = <cik>|10-Q:<acc>|10-K:<acc>|20-F:<acc>|40-F:<acc>[|6-K:<acc>]` (tagged `6-K` with `isXBRL=true` only; untagged press-release `6-K`s ignored).
  - New filing must be public at `now` (`accepted`, else ET end of `filed`, invariant #1) and aged at least `platform_extraction_hold_h` hours so SEC companyfacts catches up.
  - Retries up to `platform_extraction_retry_max` consecutive failures on the same key; `busy` attempts and failed steward clicks (`run_kind='steward'`) never count toward the cap.
  - Nightly and onboarding withhold `never` companies until `backfill_applied` (at least one `done` `backfill` attempt exists). Steward Extract Now and `--rescan` bypass `due()`.
  - Code: `backend/platform_values/extraction.py::due`, `backend/platform_values/extraction.py::inputs_key`, `backend/platform_values/extraction.py::work_list`, `backend/platform_values/extraction.py::backfill_applied`
  - Invariants: #1 No lookahead, #11 Exact membership
- `SKIP_DUE` Not Due / Held / Skipped (up to date | held | waiting | ETF | no CIK), skip.
  Company is left out of this run with zero SEC fetches. `held` and `waiting` counts surface on the nightly Admin block; missing CIK logs a `skipped` attempt.
  - `held`: newest periodic or tagged 6-K filing is public for less than `platform_extraction_hold_h` hours.
  - `waiting`: hit `platform_extraction_retry_max` consecutive unattended errors on the same `inputs_key`; waits for a new filing or steward click.
  - `withheld_never`: never-extracted company held back until a backfill completes at least one `done` attempt.
  - Code: `backend/platform_values/extraction.py::WorkList`, `backend/platform_values/extraction.py::extract_one`
- `WB_PUR` Plain-User Purity Extract (extract_purity_for_security -> Tier.HUMAN), process.
  Plain users never receive unverified extracted share counts or cash/burn. Workbench `GET /extract` fetches only segment/business passages for purity (`Tier.HUMAN`, `value=None`).
  - Reads `10-K` (fallback `10-Q`) + `companyfacts` for domestic filers to locate segment revenue tables or Item 1 business description; never reads the values filing or exhibits.
  - For `20-F`/`40-F` filers, returns `empty_reason='purity-not-covered'` on the plain-user route (`extract_annual_purity_for_security` with `include_annual=True` serves Build Studio Item 4 / segment passages).
  - Code: `backend/ingest/edgar/extract.py::extract_purity_for_security`, `backend/ingest/edgar/extract.py::extract_annual_purity_for_security`, `backend/app/routers/workbench.py::extract_scoring_facts`
  - Invariants: #3 Deterministic triggers, #10 Person decides
- `LIN` CIK Lineage & Submissions (submissions/CIK{10}.json · lineage_filer()), process.
  Fetches `submissions/CIK{10}.json` (with the company write lock FREE) across the security's confirmed CIK lineage, recomputes `inputs_key`, and selects which CIK's filings to read.
  - `cik_lineage.lineage(cik, preds)` puts the current CIK first, followed by confirmed predecessor CIKs (`security_predecessor`).
  - `lineage_filer` always selects the current CIK whenever its submissions list any `10-Q`, `10-K`, `20-F`, or `40-F` (exact form match).
  - If the current CIK has filed no periodic report yet (successor issuer reorganization), selects the predecessor whose newest periodic report is newest by `_public_at`.
  - Every fact extracted from a predecessor CIK is passed through `from_predecessor`, forcing `Tier.AUTO` down to `Tier.FLAG` with `predecessor-filing` so a steward verifies the share exchange ratio.
  - Code: `backend/securities/cik_lineage.py`, `backend/ingest/edgar/extract.py::lineage_filer`, `backend/ingest/edgar/extract.py::from_predecessor`, `backend/platform_values/extraction.py::extract_one`
  - Invariants: #1 No lookahead, #9 Recall is sacred, #10 Person decides
- `D_PATH` Domestic Periodic or Annual Path? (_takes_annual_path(subs) by public time), decision.
  Compares the newest `10-Q`, `10-K`, `20-F`, and `40-F` strictly by when each became public (`_public_at`, never by period of report) to route domestic vs foreign-annual extraction.
  - If the newest periodic filing is `10-Q` or `10-K` (ties keep domestic), routes to the domestic periodic path (`extract_for_security`).
  - If the newest periodic filing is `20-F` or `40-F` (including form switchers that once filed `10-Q`s), or none exist, routes to the annual foreign path (`annual_facts_for_security`).
  - Checked from submissions BEFORE requesting companyfacts because some foreign filers return HTTP 404 on companyfacts and must still run cover-only.
  - Code: `backend/ingest/edgar/extract.py::_takes_annual_path`, `backend/ingest/edgar/extract.py::_public_at`, `backend/ingest/edgar/extract.py::extract_with_annual_fallback`
  - Invariants: #1 No lookahead, #3 Deterministic triggers

### 2. Fetch & Share-Count Extraction

Stage `S2`: forms/ cache · extract.py · annual_shares.py · interim_6k.py · shares_publication

- `F_DOM` Fetch 10-Q / 10-K & companyfacts (forms/{acc}/{doc} (immutable) · companyfacts_gate), external.
  Fetches `companyfacts/CIK{10}.json` (filing-gated on recurring passes via `companyfacts_gate.py`) and the newer of the latest `10-Q` and `10-K` (`_newer` by `_public_at`) into the immutable `forms/` cache.
  - Platform runs pass `values_only=True` so a separate `10-K` is NOT fetched for purity.
  - Fetches one extra cached document only when needed: the newest `10-K` if multi-class `class_economics` is unread on a `10-Q`, or the previous `10-Q` (`_previous_quarter`) when companyfacts lags by two quarters.
  - Cached documents under `forms/{acc}/{doc}` are immutable forever; `ingest/edgar/cached_filing.py` exposes disk-only bounded reads (`MAX_DOCUMENT_BYTES`, `READ_SLOTS`, path guard) to steward/MCP tools (`get_filing_text`).
  - Code: `backend/ingest/edgar/extract.py::extract_for_security`, `backend/ingest/edgar/extract.py::_newer`, `backend/ingest/edgar/companyfacts_gate.py`, `backend/ingest/edgar/cached_filing.py`
  - Invariants: #1 No lookahead, #6 Explainability
- `F_ANN` Fetch 20-F / 40-F, EX-99 & Tagged 6-K (fetch-once forms/ · 404 cover-only · statement_sources), external.
  Selects the newest `20-F` or `40-F` by period of report (fetched ONCE into `forms/`), reads `companyfacts` tolerating HTTP 404 (`_companyfacts_or_none`), resolves statement exhibits, and checks for a newer tagged `6-K`.
  - No `20-F` or `40-F` -> returns `empty_reason='no-annual-filing'` immediately.
  - `statement_sources.resolve_statements`: checks primary document first (0 extra fetches) for both cash + OCF row signatures; for `40-F`/MJDS wrappers, scans `EX-99` `.htm` exhibits (unknown-size then largest first, capped at `exhibit_scan_max`).
  - Tagged `6-K` (`interim_6k.newest_tagged_6k`): only `6-K` rows with `isXBRL=true` and `reportDate > annual_asof` (<= `filed`); fetches index headers + up to `interim_scan_max` docs (`EX-99` first, then `6-K` primary).
  - Code: `backend/ingest/edgar/annual_shares.py::_latest_annual_filing`, `backend/ingest/edgar/annual_shares.py::_companyfacts_or_none`, `backend/ingest/edgar/statement_sources.py::resolve_statements`, `backend/ingest/edgar/interim_6k.py::fetch_interim`
  - Invariants: #6 Explainability, #9 Recall is sacred
- `SH_DOM` Domestic Shares: Cover, Inline XBRL & Classes (_shares · inline_xbrl · class_economics · EPS check), process.
  Reads `dei:EntityCommonStockSharesOutstanding` cross-checked against the raw filing's inline XBRL cover, share-class economics, basic EPS share base, and printed cover date.
  - `screen_cover_rows` refuses any cover row dated after its filing date (`cover-after-filing`). A single current row from the cited filing (`end >= period_end`) -> `Tier.AUTO`.
  - On `FLAG` (`dual-class`, `stale-cover`, `no-companyfacts`, `cover-row-other-filing`), re-reads raw inline XBRL (`inline_xbrl.read_cover`, skipping `LegalEntityAxis` subsidiaries, ADRs, preferreds, warrants).
  - Multi-class covers are weighted by the filing's own words (`class_economics.weigh`: 0, 1, fraction, or as-converted; unread/conflict -> `value=None`).
  - Promotes clean inline/multi-class counts to `AUTO` when weighted count agrees with same-filing basic EPS base within `cover_eps_tolerance` (`_cover_applies`) and all classes are 0 or 1.
  - `_printed_date` checks the printed cover sentence (`cover_dates.date_of_count`); if printed date differs from inline XBRL tag date, uses printed date and flags `cover-date-disagrees`.
  - Code: `backend/ingest/edgar/extract.py::_shares`, `backend/ingest/edgar/extract.py::_inline_shares`, `backend/ingest/edgar/inline_xbrl.py::read_cover`, `backend/ingest/edgar/class_economics.py::weigh`, `backend/ingest/edgar/cover_dates.py::date_of_count`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `SH_ANN` Annual & 6-K Shares (FLAG-Only) (annual_shares · cover_statements · ads_ratio · interim_6k), process.
  Structurally `Tier.FLAG`-only reader (no `AUTO` token in module): parses strict SEC cover instructions, pairs per-sentence dates, cross-checks statements, extracts exact ADS ratios, and checks newer tagged `6-K`s.
  - Fail-closed: requires primary class-enumeration or secondary direct-count SEC cover instruction + parseable count (`cover-not-located` if absent; never companyfacts alone).
  - Pairs counts with per-sentence dates (`cover_dates.date_cover`), weighs printed/inline classes (`class_economics.weigh`, using 40-F exhibit notes if fetched), and applies later-as-of-wins against companyfacts.
  - `cover_statements`: cross-checks cover against same-filing inline statement outstanding/issued counts (`statements-agree`, `statement-net-offered`, `own-shares-held`, `cover-includes-nonoutstanding`).
  - `ads_ratio`: parses exact `Fraction` ratios (incl. fractional ratios, ratio changes, and ADR terminations); ADR evidence without a defensible ratio sets `ads_ratio_status='unread'` (withholds market cap). `count_basis` reads explicit post-split dates.
  - `with_interim`: if a newer tagged `6-K` (`isXBRL`) has readable outstanding counts (excluding `ix:hidden`), replaces the annual candidate (`source='interim-6k'`, always FLAG, checking 6-K ADS wording); read failures keep the 20-F flagged `interim-unread`.
  - Code: `backend/ingest/edgar/annual_shares.py::extract_annual_shares`, `backend/ingest/edgar/annual_shares.py::with_interim`, `backend/ingest/edgar/cover_statements.py::decide`, `backend/ingest/edgar/ads_ratio.py::read_changes`, `backend/ingest/edgar/interim_6k.py::interim_fact`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #9 Recall is sacred
- `SH_GUARD` Share Age Limit & Publication Clock (share_age.apply_age_limit · shares_publication (3 cache bases)), process.
  Applies the universal share-count age limit on every path and resolves when a share count became public using cache-only filing proofs (never early, invariant #1).
  - `share_age.apply_age_limit`: any share count older than `shares_max_age_days` keeps its note and located passage but clears `value=None`, sets `Tier.FLAG`, and adds `no-current-sec-count` (cannot be approved blindly).
  - `ingest/shares.py::shares_publication`: resolves the earliest `(accession, acceptance)` from disk cache only (0 SEC requests) across 3 exact-match bases: (A) `count_publication` (earliest companyfacts cover row), (B) `cited_publication` (cited filing's inline cover), (C) `cited_text_publication` (cited annual printed cover).
  - If no base matches exactly (e.g. weighted multi-class sum or uncached), stores `filing_accepted=None` so the public clock falls back to `recorded_at` (late, never early).
  - Code: `backend/ingest/edgar/share_age.py::apply_age_limit`, `backend/ingest/shares.py::shares_publication`, `backend/ingest/shares.py::count_publication`, `backend/ingest/shares.py::cited_publication`, `backend/ingest/shares.py::cited_text_publication`
  - Invariants: #1 No lookahead, #6 Explainability

### 3. Cash, Burn & Runway Extraction

Stage `S3`: extract.py (_cash_burn) · annual_runway.py · statement_sources.py

- `CB_DOM` Domestic Cash & Quarterly Burn (_cash_burn · _compose · YTD-prior · inline XBRL), process.
  Composes single-date balance-sheet cash + marketable securities and derives quarterly operating cash burn from `companyfacts`, falling back to raw inline XBRL when companyfacts lags.
  - Cash (`_compose`): newest balance-sheet cash tag + same-dated short-term investments + long-term marketable securities (largest per role, never summed across overlapping tags; equity-securities and deferred-tax statement guards; reconciled against `CashCashEquivalentsAndShortTermInvestments` within `investments_reconcile_tolerance`).
  - Burn (`_quarter`): native quarter or clean `YTD - prior YTD` (reproducible arithmetic -> stays AUTO); cross-filing (`ytd-derived-across-filings`), cross-tag (`ytd-derived-across-tags`), or raw YTD (`ytd-raw`) always FLAG.
  - When companyfacts lags the cited period, reads raw inline XBRL (`_cash_candidate`; AUTO if every check and one-time reconciliation pass and `cash_auto_companyfacts_behind` is enabled).
  - Checks non-routine reconciliation lines (`_detect_one_time` >= `one_time_line_fraction` -> `possible-one-time`); attaches YTD pace (`ytd_quarterly_burn_usd`, `ytd_burn_days`) as a display caveat only.
  - Code: `backend/ingest/edgar/extract.py::_cash_candidate`, `backend/ingest/edgar/extract.py::_cash_burn`, `backend/ingest/edgar/extract.py::_compose`, `backend/ingest/edgar/extract.py::_detect_one_time`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `CB_ANN` Annual Cash & Runway (FLAG-Only) (annual_runway · scale/currency · span-norm · 6-K cf), process.
  Structurally `Tier.FLAG`-only parser over the winning statement text (primary `20-F`/`40-F` or single `EX-99` exhibit): normalizes OCF burn by span days, settles currency/scale, and cross-checks companyfacts.
  - Strips zero-width characters, locates consolidated balance-sheet cash + same-block current deposits/STI/marketable securities (quotes unconfirmed other investments without adding), and paired OCF total row.
  - Settles unit scale (`in thousands`/`in millions`, else `unit-scale-unread`), report-year column (`column-ambiguous` if duplicated), span days (exact companyfacts match -> period phrase -> annual header), and ISO currency (reproducing companyfacts unit -> explicit header markers -> `currency-unread`; bare `$` is never assumed USD).
  - Later-as-of-wins vs companyfacts (e.g. a fresher `6-K` interim in companyfacts wins and re-cites that `6-K`); exact printed-precision cross-check flags `figures-disagree` only on same-date contradictions.
  - Computes `quarterly_burn_usd = -(ocf / span_days) * (365.25 / 4)` and flags `stale-runway` past `annual_stale_runway_days`.
  - Code: `backend/ingest/edgar/annual_runway.py::extract_annual_runway`, `backend/ingest/edgar/annual_runway.py::annual_facts_for_security`, `backend/ingest/edgar/statement_sources.py::has_statement_rows`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #9 Recall is sacred
- `CB_GUARD` Numbers Settle & Composition Guards? (Words raise a flag; numbers settle a value), decision.
  Enforces Alpha Deck's filing-reader discipline: clean AUTO requires settled, reconciled numbers on the cited period; missing inputs stay `None` (never fake `$0`), and unlocated/generative annuals emit explicit empty reasons.
  - Domestic `AUTO` requires: cash dated on cited `period_end`, reconciled investments, quarterly burn within `quarterly_span_min_days..quarterly_span_max_days` ending on `period_end`, no `possible-one-time`, and not `from_predecessor`.
  - Annual cash/burn is structurally `Tier.FLAG` (never auto-applied); positive annual OCF emits `cash-generative` state (or FLAG fact with positive OCF -> top-pip runway on ratify).
  - Code: `backend/ingest/edgar/extract.py::_cash_burn`, `backend/ingest/edgar/annual_runway.py::extract_annual_runway`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `CB_EMPTY` Empty or Generative State (cash-generative | financials-in-exhibit | exhibit-ambiguous | unlocated), skip.
  Fail-closed non-value outcomes recorded honestly with a distinct `runway_empty_reason` or `empty_reason` so nothing is fabricated.
  - `cash-generative`: positive operating cash flow (runway does not apply).
  - `financials-in-exhibit`: burning annual filer whose statements were not found in primary doc or scanned `EX-99` exhibits.
  - `exhibit-ambiguous`: multiple `EX-99` exhibits matched the statement signature (chain-stopping deferral, never guessed).
  - `statements-not-located` / `no-annual-filing` / `cover-not-located` / `no-candidate`: explicit unread states.
  - Code: `backend/platform_values/machine.py::_nothing_reason`, `backend/ingest/edgar/statement_sources.py::StatementsDeferred`
  - Invariants: #6 Explainability, #9 Recall is sacred

### 4. Confidence Tiers & Platform Storage

Stage `S4`: platform_values/machine.py · steward.py · stale.py · DATA tenant

- `D_TIER` Plan Tier & Annual Auto Rule (machine.plan() · annual_shares_auto_eligible (pre-lock)), decision.
  Maps each value type (shares, cash/burn) to `auto`, `flag`, or `nothing` before taking the company write lock. Under the company lock, split-basis `settle()` runs on every share-count reading, FLAG included, before the flag/auto branch; `flag` and `nothing` then go to the candidate queue, and `auto` enters the action gate.
  - Ignores any LLM `estimate_source` (invariant #3; `machine.py` imports nothing from `llm`).
  - Annual share-count rule (`annual_shares_auto_eligible`): promotes an `annual-cover` FLAG share count to `auto` ONLY when `statements-agree` is present, all other flags are in `{annual-cover, stale-cover}`, ADS status is `None` or (`known` with `ads_ratio >= 1`; fractional ADS ratios carry `ads_ratio=None` and `ads-ratio-fraction`), and `0 <= age_days <= annual_shares_auto_max_age_days` (`event_date <= today`).
  - Split-basis `settle()` runs next under `acquire_company_lock` inside `_decide_and_write`: a `flag` plan held for split basis (`p.held == 'flag'`) routes to `CAND_Q`, while an `auto` plan held for split basis (`p.held == 'auto'`) still passes through `machine_action` so `after_today`, `already_on_file`, and `older_than_on_file` skip cleanly before any basis hold queues.
  - Code: `backend/platform_values/machine.py::plan`, `backend/platform_values/machine.py::settle`, `backend/domain/platform_values.py::annual_shares_auto_eligible`, `backend/platform_values/basis.py`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #10 Person decides
- `SKIP_WR` Skip Fact Write (No-Op) (already_on_file | older | after_today | dup), skip.
  Writes zero fact rows when the filing is already recorded (including set-aside undone versions), older than the shown value, dated after today, or repeats an identical/decided candidate.
  - `already_on_file` matches by accession across URL forms (`filing_on_file`) and includes undone versions so a steward's undo is never silently re-applied (WB#1).
  - One exception: if an active stored count on file lacks a share basis while the settled reading names one (`_on_file_without_basis`), raises a single `count-basis-open` candidate asking the steward for a Fix.
  - Code: `backend/domain/platform_values.py::machine_action`, `backend/platform_values/machine.py::_decide_and_write`, `backend/platform_values/machine.py::_record_candidate`
  - Invariants: #10 Person decides, WB#1 Reversibility
- `D_ACT` Split-Basis Settle & Action Gate (acquire_company_lock · settle() · machine_action()), decision.
  Fetches and `plan()` finish BEFORE taking `acquire_company_lock`; under the lock, `_decide_and_write` runs split-basis `settle()`, re-reads current state, per-fact-type pin status, and stored filings in one transaction to decide apply vs queue vs skip.
  - Split-basis settle (`settle` + `platform_values/basis.py`): normalizes legal split dates to first trading session; holds (`count-basis-open` / `count-basis-unread`) whenever an unsettled split sits after the count date or ahead of today.
  - 1. `event_date > today` -> skip (`after_today`).
  - 2. `(security_id, fact_type)` is `pinned` (`steward_pin`, scoped per fact type — shares and cash/burn pin independently) -> queue as `flag` candidate (`pinned`).
  - 3. Filing has any stored version -> skip (`already_on_file`), unless active stored count lacks a share basis (`_on_file_without_basis` -> queues one `count-basis-open` candidate).
  - 4. `event_date <= shown.valid_from` -> skip (`older_than_on_file`), except same-day `annual-cover` replacing machine-written `10-q-cover` (`annual_cover_replaces`).
  - 5. `decision.action == 'apply'` with `p.held == 'auto'` -> redirect to `CAND_Q` as `flag`; otherwise -> `apply` (strictly newer clean filing replaces even a verified older value unless that fact type is pinned).
  - Code: `backend/platform_values/machine.py::record_extraction`, `backend/domain/platform_values.py::machine_action`, `backend/db/write_lock.py::acquire_company_lock`
  - Invariants: #1 No lookahead, #10 Person decides, #12 DATA tenant
- `CAND_Q` Extraction Candidate Queue (extraction_candidate · flag / nothing · never meters), store.
  Stores `flag` and `nothing` outcomes in `extraction_candidate` outside every fact table. Deduplicates against the newest candidate and against any previously decided `flag` (approve/correct/dismiss).
  - `DerivedState.meter_value` returns ONLY picked facts, never candidates: an awaiting or pending candidate can never reach a meter or call.
  - A newer failed `nothing` read never hides an older open `flag` (`open_flag`).
  - An undone decision (`undo`) stops closing its candidate so it re-queues cleanly (WB#1).
  - Code: `backend/db/migrations/0200_v2_extraction_candidate.sql`, `backend/platform_values/machine.py::_record_candidate`, `backend/domain/platform_values.py::open_flag`, `backend/domain/platform_values.py::derive_state`
  - Invariants: #6 Explainability, #10 Person decides, WB#1 Reversibility
- `ATTEMPT` Log Extraction Attempt (platform_extraction_attempt · done/error/busy/skipped), store.
  Every `extract_one` call appends exactly one row to `platform_extraction_attempt` recording `run_kind`, `inputs_key`, `status`, per-type reasons, bounded one-line `error`, and `live_fetches`.
  - Fail-open per company: `CompanyLockBusy` records `busy` (retried next pass, not a failure); any SEC or parse exception records `error` via bounded `error_reason(exc)` (<= 200 chars, never raw URLs/secrets).
  - Powers `due()`, `retry_max` streaks, `backfill_applied`, and the Admin run-history readout.
  - Code: `backend/db/migrations/0207_v2_platform_extraction_attempt.sql`, `backend/platform_values/extraction.py::_append`, `backend/platform_values/extraction.py::error_reason`
  - Invariants: #6 Explainability
- `DB_PV` Append Platform Fact Tables (fact_shares_outstanding & fact_cash_burn · no_update), store.
  Appends immutable versioned rows in `DATA_TENANT_ID` (protected by `no_update` triggers and `ratified_by` check constraint) and stamps `mark_changed` in the same transaction.
  - `fact_shares_outstanding`: `shares`, `ads_ratio`, `ads_shares_per_ads`, `ads_ratio_status`, `ads_ratio_changes_on`, `ads_ratio_read_on`, `count_basis_date`, `filing_accession`, `filing_accepted`, `source`, `source_ref`, `valid_from`, `ratified_by` (`'auto'` or steward email).
  - `fact_cash_burn`: `cash_usd`, `quarterly_burn_usd`, `currency`, `investments_usd`, `ytd_quarterly_burn_usd`, `ytd_burn_days`, `source`, `source_ref`, `valid_from`, `ratified_by`.
  - Live value pick (`pick_current`): latest `valid_from <= today`, tie-broken by newest write (`recorded_at`, `id`), skipping set-aside versions.
  - Code: `backend/ingest/shares.py::ingest_shares_outstanding`, `backend/ingest/cash_burn.py::ingest_cash_burn`, `backend/db/migrations/0206_v2_ratified_by_vocabulary.sql`, `backend/domain/platform_values.py::pick_current`
  - Invariants: #1 No lookahead, #6 Explainability, #12 DATA tenant
- `STEW` Admin Steward Queue & Stale Tab (approve · correct (Fix) · dismiss · undo · pin · stale), process.
  Super-admin routes (`require_super_admin`) review flagged candidates, user Value Flags, audit findings, vendor share checks, and stale companies under the company write lock.
  - `platform_values/steward.py`: `approve` (refused if held for basis -> requires Fix), `correct` (Fix; checks `correction_wins` and re-verifies `_verify_shown` before commit), `dismiss`, `undo` (sets aside version, WB#1), `pin` / `unpin`. Approve and Fix require a note of at least `DECISION_NOTE_MIN` characters (`domain/text_types.py`) stored ONLY on `platform_value_decision.reason` (steward-only; Fix never writes the steward note onto the shared fact row's `note`). Closing an audit finding (`kept`/`fixed`) needs a note of the same minimum, stored on `value_flag.outcome_note`; `kept` writes no decision row.
  - Nightly share-count audit (`platform_values/audit.py`, `pipeline/share_audit.py`, `app/routers/admin_share_audit.py`): read-only, cache-only (`live_fetches == 0`, falls back to cached complete submissions via `ingest/edgar/submission.py::submission_documents`) pass writes `data/share_audit/latest.json` (`must_see`, `needs_reader`, `unaudited`; `vendor-gap` 2x Massive.com check). Served via `GET /admin/share-audit`, `GET /admin/share-audit/rows`, `POST /admin/share-audit/raise` (refused in nightly window / active pass / stale / old code), and steward `get_shared_facts` MCP tool. Migration `0241` keys open audit findings per `fact_id` so superseded findings stay visible in a quiet fold without blocking new findings.
  - Steward writes stamp `ratified_by=<steward email>`, never overwrite history, and enforce ADS pairing, currency/investment bounds, and split-basis guards. Admin company and cash pages distinguish missing market caps (`unknown` vs. `withheld`).
  - `platform_values/stale.py`: proposes `deregistered` (Form 15/15F) or `delisted` (Form 25/25-NSE) from `fact_filing_index` for counts past `shares_max_age_days`; steward decides `keep`, `withhold` (hides from live meters only, never past views), `successor`, or `reopen`.
  - Code: `backend/platform_values/steward.py`, `backend/platform_values/audit.py`, `backend/platform_values/audit_artifact.py`, `backend/platform_values/stale.py`, `backend/app/routers/admin_platform_values.py`, `backend/app/routers/admin_share_audit.py`, `backend/app/routers/admin_stale_companies.py`, `backend/db/migrations/0241_value_flag_open_finding_per_fact.sql`
  - Invariants: #1 No lookahead, #10 Person decides, WB#1 Reversibility

### 5. Secondary Uses & Downstream Consumers

Stage `S5`: Workbench meters · Ticker Lookup · Value Flags · Scoreboard · Corpus · Splits

- `UI_WB` Workbench Meters, Ticker Lookup & Value Flags (user_view · market-cap / runway / dilution · flags -> Steward Queue), ui.
  Serves shared platform values to plain users via `platform_values/user_view.py`: powers market-cap and runway meters, Ticker Lookup, Peer Table, Market Map, and user Value Flags.
  - `user_view.values_for`: shows `from_filing` / `verified` figures, ratifier kind (`machine`/`steward`/`carried`, never email), and pending filing ref only (never unverified awaiting/pending numbers).
  - Suppresses runway/pace on financials (`securities.business_type.runway_applies`: banks, insurers, brokers, exchanges, lenders, fund trusts). Dilution meter reads `signals/dilution_clock.py` separately (invariant #8).
  - Value Flags (`platform_values/flags.py`, `app/routers/value_flags.py`): plain user (`_plain_user_only`, 403 for stewards) flags a wrong/missing value under `_require_own_security` + transactional `allowance.take(conn, user.id, 'flag')`; steward closes `fixed` (linked to a decision) or `kept` (with note), or reopens.
  - Code: `backend/platform_values/user_view.py`, `backend/workbench/scoring.py`, `backend/dashboards/ticker_lookup.py`, `backend/platform_values/flags.py`, `backend/app/routers/value_flags.py`
  - Invariants: #6 Explainability, #8 Single dilution clock, #10 Person decides, #12 DATA tenant
- `REPLAY` Scoreboard Tiers, Dashboards & Replay Mirrors (replay/export · shares_at_event · Peer Table · 0 call inputs (invariant #4)), ui.
  Exports `fact_shares_outstanding` and `fact_cash_burn` into Replay Parquet mirrors on their public clocks and computes event-time market-cap tiers on Scoreboard outcome reports.
  - `db/public_clock.py` + `replay/export.py`: `fact_shares_outstanding` uses `PublicTime('published', 'filing_accepted')` (with same-statement guard); `fact_cash_burn` uses `PublicTime('recorded', 'recorded_at')`.
  - `dashboards/track_record.py` + `dashboards/market_cap.py::shares_at_event`: computes approximate event-time market-cap tiers (nano/micro/small/mid/large via `domain/market_cap.py`, applying ADS ratio and split scale).
  - Zero call detectors read either table (`signals/base.py::SignalPointInTimeData` exposes neither; concrete `PointInTimeData` exposes them only for `workbench/scoring.py`); display and slicing only, never a call input (invariant #4).
  - Code: `backend/replay/export.py::FACT_TABLES`, `backend/db/public_clock.py`, `backend/dashboards/market_cap.py::shares_at_event`, `backend/dashboards/track_record.py`
  - Invariants: #1 No lookahead, #4 Opinionated on timing
- `CORPUS` Business Corpus & Discovery Embeddings (corpus/extract_sections (10-K/20-F/40-F/S-1/F-1) -> embedder -> Discovery), process.
  Reuses the same immutable `forms/` periodic documents to extract business descriptions and segment footnotes deterministically (zero LLM), chunk, and embed for thematic Discovery.
  - `corpus/extract_sections.py`: prefers newest annual report (`10-K` Item 1, `20-F` Item 4, `40-F` Business Overview) over `S-1`/`F-1` unless the annual report is >365 days older; skips TOC blocks and inline cross-references; caps at `MAX_SECTION_CHARS`.
  - Extracts top numeric segment windows via `extract._segment_passages`, splits into sentence-aware chunks (`chunk_section`), and embeds via `corpus/embedder.py`.
  - Populated by `python -m pipeline.business_corpus` (dry-run by default; `--backfill`, `--daily`, `--embed-only`) under `DATA_TENANT_ID`.
  - Code: `backend/corpus/extract_sections.py::extract_profile_for_cik`, `backend/pipeline/business_corpus.py`, `backend/corpus/embedder.py`, `backend/workbench/discovery_v2.py`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred, #12 DATA tenant
- `SPLITS` Wide-Form Split Fallback (WIDE_FORMS) (backfill_splits · PRIMARY_ONLY_FORMS [-60,+120d] · restatement screen), process.
  When a Massive.com split has no agreeing `8-K`/`6-K`/Reg A in its primary window, `pipeline/backfill_splits.py` performs a targeted confirmation look across `WIDE_FORMS`.
  - Periodic reports (`10-Q`, `10-Q/A`, `10-K`, `10-K/A`, `20-F`, `20-F/A`, `40-F`, `40-F/A` in `PRIMARY_ONLY_FORMS`) filed within `[first_session - 60, +120]` days are read from their primary document ONLY (avoiding multi-hundred-MB full submissions).
  - Other wide forms (`F-6`/`F-6/A`/`F-6 POS`/`F-6EF`, `424B3`, `424B4`, `DEF 14C`, `PRE 14C`) are read whole. All pass through `split_filing.extract_split_screened` (restatement screen).
  - Exact ratio + first-session agreement confirms the split (`auto:sec+polygon`); otherwise the prior verdict stands and wide-form evidence is noted.
  - Code: `backend/pipeline/backfill_splits.py::WIDE_FORMS`, `backend/pipeline/backfill_splits.py::PRIMARY_ONLY_FORMS`, `backend/ingest/edgar/split_filing.py::extract_split_screened`
  - Invariants: #3 Deterministic triggers, #6 Explainability

## Data extracted

| Source | Raw field | Stored column or target | Rules and notes | Node |
|---|---|---|---|---|
| submissions/CIK<10>.json | form, accessionNumber, filingDate, reportDate, primaryDocument, acceptanceDateTime, isXBRL | inputs_key, source_ref, valid_from | Exact match on `10-Q`, `10-K`, `20-F`, `40-F`, plus `6-K` only when `isXBRL=true`. | `LIN` |
| companyfacts / inline XBRL | dei:EntityCommonStockSharesOutstanding (+ class members) | fact_shares_outstanding.shares | Refuses `asof > filed` (`cover-after-filing`); multi-class covers weighted by filing text (`class_economics.weigh`). | `SH_DOM` |
| 20-F / 40-F cover + inline statements | Cover instruction count, per-sentence date, CommonStockSharesOutstanding / NumberOfSharesOutstanding | shares, valid_from, count_basis_date | Cross-checked via `cover_statements` (`statements-agree` required for annual auto-apply); `count_basis` reads explicit post-split date. | `SH_ANN` |
| 20-F / 40-F / 6-K text + F-6 history | ADS ratio statements, ratio changes, ADR termination sentences | ads_ratio, ads_shares_per_ads, ads_ratio_status, ads_ratio_changes_on, ads_ratio_read_on | Exact `Fraction` stored as exact decimal; ADR evidence without a defensible ratio sets `unread` and withholds market cap. | `SH_ANN` |
| EDGAR disk cache (3 bases) | companyfacts cover row, cited inline cover, or cited annual printed cover | filing_accession, filing_accepted | Earliest cache-only exact match (`shares_publication`); NULL falls back to `recorded_at` on the public clock (late, never early). | `SH_GUARD` |
| 10-Q / 10-K companyfacts & inline XBRL | Cash tags, same-dated STI + LT marketable, OperatingCashFlow (native or YTD - prior YTD) | fact_cash_burn.cash_usd, quarterly_burn_usd, investments_usd, ytd_quarterly_burn_usd, ytd_burn_days | Single balance-sheet date composition with equity & deferred-tax guards; YTD pace is display-only caveat. | `CB_DOM` |
| 20-F / 40-F primary or EX-99 exhibit | Balance-sheet cash + current-block deposits/STI, OCF total, scale header, currency markers | cash_usd, quarterly_burn_usd, currency, investments_usd | Span-normalized burn `-(ocf/span)*91.3125`; native currency stored verbatim (bare `$` never assumed USD); always FLAG. | `CB_ANN` |
| 10-K / 20-F / 40-F / S-1 / F-1 primary | Item 1 (10-K), Item 4 (20-F), Business Overview (40-F), segment revenue footnote | security_business_profile, security_business_chunk (embeddings) | Deterministic regex extraction skipping TOC & cross-references (`corpus/extract_sections.py`) -> Discovery search. | `CORPUS` |
| Periodic report primary doc (WIDE_FORMS) | Reverse/forward split ratio & first trading session disclosures | security_split, security_split_history (split confirmation) | Read from primary document alone (`PRIMARY_ONLY_FORMS`) through the restatement screen only when primary 8-K/6-K window lacked agreement. | `SPLITS` |
| Deliberately excluded / never auto-sourced | LLM purity/value guesses (`estimate_source`), untagged press-release 6-Ks, generic long-term investments | (ignored by machine writer) | Ignored. Invariant #3: `machine.py` imports nothing from `llm` and ignores any fact carrying `estimate_source`. | `D_TIER` |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob | Node |
|---|---|---|---|---|---|
| Select | Due gate & companyfacts hold | New periodic or tagged 6-K public < `hold_h` hours, ETF, or `retry_max` unattended errors | Skip this run (`held`, `waiting`, `up to date`); a steward's failed clicks do not count toward the cap | Settings.platform_extraction_hold_h, platform_extraction_retry_max | `G1` |
| Select | Company with no CIK | Company carries no CIK | `due()` does not check the CIK; then `extract_one` skips it before any fetch and still appends a `skipped` attempt row (`no CIK`) | — | `SKIP_DUE` |
| Select | Backfill unlock gate | Company has never been extracted and no `done` backfill attempt exists | Withhold `never` companies from nightly and onboarding until backfill runs once | platform_values.extraction.backfill_applied | `G1` |
| Select | Predecessor CIK fallback | Current CIK has no 10-Q/10-K/20-F/40-F; confirmed predecessor does | Read newest predecessor CIK; force every AUTO candidate to FLAG (`predecessor-filing`) | Fixed (invariant #10) | `LIN` |
| Select | Domestic vs annual path | Newest periodic filing by public time (`_public_at`) is 20-F or 40-F (or none) | Route to annual path (`annual_facts_for_security`), tolerating companyfacts 404 | Fixed (invariant #1) | `D_PATH` |
| Shares | Cover date after filing | Cover count `asof > filed` (companyfacts or inline XBRL) | Refuse bad row and flag `cover-after-filing` | Fixed (invariant #1) | `SH_DOM` |
| Shares | Inline multi-class EPS agreement | Weighted inline cover (all classes 0 or 1) within `cover_eps_tolerance` of basic EPS base | Promote domestic inline/multi-class count to `AUTO`; else queue `FLAG` | ExtractorConfig.cover_eps_tolerance | `SH_DOM` |
| Shares | Share-count age limit | Count `event_date` older than `shares_max_age_days` | Clear `value=None`, set `Tier.FLAG` + `no-current-sec-count` (keeps passage) | ExtractorConfig.shares_max_age_days | `SH_GUARD` |
| Cash | Domestic cash & burn AUTO guards | Reconciled cash on `period_end`, burn span within quarter window ending on `period_end`, no `possible-one-time` | Emit `Tier.AUTO`; any breach or missing input (`None`) emits `Tier.FLAG` | ExtractorConfig.quarterly_span_*, one_time_line_fraction, investments_reconcile_tolerance | `CB_GUARD` |
| Cash | Annual exhibit resolution | Primary 20-F/40-F lacks cash + OCF row signature | Scan up to `exhibit_scan_max` EX-99 docs; >1 match stops chain (`exhibit-ambiguous`) | ExtractorConfig.exhibit_scan_max | `CB_ANN` |
| Store | Annual share-count auto rule | `annual-cover` share count has `statements-agree`, only annual flags, ADS `None` or `known` with `ads_ratio >= 1`, `0 <= age <= cap` | Promote to `auto` plan; annual cash/burn never auto-applies | ExtractorConfig.annual_shares_auto_max_age_days | `D_TIER` |
| Store | Split-basis settle hold | Live split sits after count date with no settled basis, or split not yet in force (`settle()` under company lock, on every share-count reading, FLAG included, before the flag/auto branch) | Hold as `FLAG` (`count-basis-open` / `count-basis-unread`); `p.held == 'auto'` skips `already_on_file`/`older` before queuing; a FLAG reading can come out with an open basis, and steward Approve is then refused (`no_basis`) until a Fix names the basis | Fixed (platform_values.basis) | `D_ACT` |
| Store | Machine action & pin protection | `(security_id, fact_type)` is `pinned`, filing `already_on_file` (incl. set-aside), `older_than_on_file`, or `after_today` | Queue `pinned` candidate or skip write; shares and cash/burn pin independently; otherwise a strictly newer filing the machine settles replaces a steward-verified value unless that company's fact type is pinned (`machine_action` rule 5) | Fixed (invariant #10) | `D_ACT` |
| Store | Candidate dedup | Reading repeats the company's newest candidate for that fact type, or matches a flagged reading a steward already decided (approve, Fix or dismiss) | Not queued again; an undone decision decides nothing, so its reading queues again (WB#1) | — | `CAND_Q` |
| Steward | Mandatory decision note & isolation | Steward clicks Approve or Fix (`correct`) on shares or cash/burn, or closes an audit finding (`kept`/`fixed`) | Approve and Fix require a note >= `DECISION_NOTE_MIN` chars stored only on `platform_value_decision.reason` (steward-only); Fix never copies note onto shared fact row. Closing an audit finding needs a note of the same minimum, stored on `value_flag.outcome_note`; `kept` writes no decision row, `fixed` names the Fix decision | DECISION_NOTE_MIN (domain/text_types.py) | `STEW` |
| Audit | Nightly share-count audit & cache warm | Standing share count re-checked cache-only (`live_fetches == 0`) with complete-submission fallback (`audit_submissions` warms missing `.txt`) | Classifies loud values into `must_see` (incl. `vendor-gap`), `needs_reader`, `quiet`; writes `data/share_audit/latest.json`; open findings key per `fact_id` (`0241`) | SHARE_AUDIT, SHARE_AUDIT_TIMEOUT_S, MAX_FETCHES_PER_NIGHT, VENDOR_GAP_FACTOR | `STEW` |

## Trace scenarios

1. Clean 10-Q / 10-K Auto-Apply (good): A domestic filer's new 10-Q clears the `hold_h` gate. Single-class cover shares and reconciled quarterly cash/OCF both pass deterministic guards, clear `machine_action` under the company lock, append `ratified_by='auto'` facts, and refresh Workbench meters and Scoreboard mirrors.
   Path: `T1 [platform / steward] -> G1 [Yes / forced] -> LIN [filer CIK picked] -> D_PATH [10-Q / 10-K newest] -> F_DOM [shares leg] -> SH_DOM -> SH_GUARD [shares candidate] -> CB_DOM -> CB_GUARD [cash AUTO / FLAG] -> D_TIER [AUTO / annual-agree] -> D_ACT [apply (auto)] -> DB_PV [attempt row] -> ATTEMPT -> UI_WB -> REPLAY`
2. 20-F Shares Auto + Runway Flag (good): A foreign private issuer's 20-F (with 404 or lagging companyfacts) matches the cover instruction and `cover_statements` confirms `statements-agree` within `annual_shares_auto_max_age_days`. Shares promote to AUTO via `annual_shares_auto_eligible`; annual cash/runway queues as FLAG for steward review.
   Path: `T1 [platform / steward] -> G1 [Yes / forced] -> LIN [filer CIK picked] -> D_PATH [20-F / 40-F (or none)] -> F_ANN [shares leg] -> SH_ANN -> SH_GUARD [shares candidate] -> CB_ANN -> CB_GUARD [cash AUTO / FLAG] -> D_TIER [AUTO / annual-agree] -> D_ACT [apply (auto)] -> DB_PV -> CAND_Q [steward review] -> STEW`
3. Tagged Foreign 6-K Interim Shares (warn): A 20-F filer publishes a half-year `isXBRL` 6-K (EX-99.1) newer than its annual cover. `interim_6k` reads tagged outstanding shares and carries the 20-F's ADS ratio, queuing a `FLAG` candidate (`source='interim-6k'`) until the steward approves it onto `fact_shares_outstanding`.
   Path: `T1 [platform / steward] -> G1 [Yes / forced] -> LIN [filer CIK picked] -> D_PATH [20-F / 40-F (or none)] -> F_ANN [shares leg] -> SH_ANN -> SH_GUARD [shares candidate] -> D_TIER [FLAG / nothing (basis settled first)] -> CAND_Q [steward review] -> STEW [approve / Fix (#10)] -> DB_PV [live user_view] -> UI_WB`
4. Predecessor CIK Fallback (FLAG) (warn): A reorganized successor issuer has filed no periodic report under its new CIK yet. `lineage_filer` reads the confirmed predecessor CIK and `from_predecessor` demotes every AUTO reading to FLAG (`predecessor-filing`) so a steward verifies the share exchange ratio before approving.
   Path: `T1 [platform / steward] -> G1 [Yes / forced] -> LIN [filer CIK picked] -> D_PATH [10-Q / 10-K newest] -> F_DOM [shares leg] -> SH_DOM -> SH_GUARD [shares candidate] -> D_TIER [FLAG / nothing (basis settled first)] -> CAND_Q [steward review] -> STEW [approve / Fix (#10)] -> DB_PV`
5. Split-Basis Hold / User Flag -> Fix (warn): An unresolved split basis (`settle()` -> `count-basis-open`), a pinned `(security_id, fact_type)`, or a user Value Flag from the Workbench routes the value into the Steward Queue; Approve is refused on basis holds until the steward submits a Fix setting `count_basis_date`.
   Path: `SH_GUARD [shares candidate] -> D_TIER [AUTO / annual-agree] -> D_ACT [pinned / held / no-basis] -> CAND_Q [steward review] -> STEW [approve / Fix (#10)] -> DB_PV [live user_view] -> UI_WB [value flag]`
6. Held or Not-Due Short-Circuit (drop): A filing accepted less than `hold_h` hours ago, an ETF, a waiting retry-capped company, or an up-to-date `inputs_key` stops at `G1 -> SKIP_DUE` with 0 SEC fetches. (When forced via Extract Now on an already-stored filing, it instead skips writes later at `D_ACT -> SKIP_WR`.)
   Path: `T1 [platform / steward] -> G1 [No (held / waiting)] -> SKIP_DUE`
7. Secondary: Corpus & Wide Splits (good): Independent of `G1`/`LIN`/`D_PATH`, two operator CLIs make their own reads of the same form families through the `forms/` cache: `python -m pipeline.business_corpus` (`corpus/extract_sections.py`) extracts 10-K Item 1 / 20-F Item 4 / 40-F Business Overview / S-1 and F-1 / segment chunks for Discovery embeddings, and `python -m pipeline.backfill_splits` reads 10-Q, 10-K, 20-F and 40-F primary documents among the `WIDE_FORMS` to confirm unmatched Massive.com splits.
   Path: `F_DOM [10-K (corpus CLI)] -> F_ANN [20-F / 40-F (corpus CLI)] -> CORPUS -> SPLITS`

## Who can do what

| Entry point, route, or CLI | Who | Enforced by |
|---|---|---|
| Nightly late legs (`pipeline/audit_submissions.py`, then `pipeline/nightly_extraction.py`, before `vendor_share_evidence`), post-pass `pipeline/share_audit.py` cron step, and onboarding post-queue step (`pipeline/onboarding.py`) | Machine (cron sidecar) | `audit_submissions`: `MAX_FETCHES_PER_NIGHT`, `RESERVE_S` of `cron_run_timeout_s`, `MAX_FAILURES_IN_A_ROW`, size & `</SEC-DOCUMENT>` guards (reads only); `nightly_extraction`: kill switch (`platform_extraction_max_names`), pass budget, company write lock (`db/write_lock.py`); `share_audit`: read-only DB conn, cache-only (`live_fetches == 0`), refuses exit 75 while lock 1 is held, writes `data/share_audit/latest.json` and `data/cron_steps/share_audit.json` |
| `POST /admin/platform-values/{security_id}/extract` (any extractable security with CIK in `security_master`), `/candidates/{candidate_id}/approve` & `/dismiss`, `/{security_id}/correct`, `/decisions/{decision_id}/undo`, `/{security_id}/pin` & `/unpin`, `/flags/{flag_id}/close` & `/reopen`, `/admin/stale-companies/...`, and `/admin/share-audit` (`GET`, `GET /rows?list=needs_reader\|unaudited`, `POST /raise`) | Steward | `require_super_admin` (`app/main.py`), `platform_values/steward.py` (company write lock, correction rule, `DECISION_NOTE_MIN` note stored only on `platform_value_decision.reason`), `admin_share_audit.py` (`POST /raise` refuses inside nightly window, active pass, stale run, or code mismatch), `tests/app/test_workspace_isolation.py` |
| `GET /platform-values/theses/{thesis_id}`, `GET /platform-values/{security_id}` (`app/routers/platform_values.py`) | Anyone signed in | `require_user`; serves `user_view.values_for` (never unverified awaiting/pending numbers or steward emails) |
| `GET /workbench/securities/{security_id}/extract` (read-only for values; never calls `extract_one`, `due()`, or `record_extraction`; its only write is a plain user's allowance unit, a `user_action_count` row) | Anyone signed in (role-split) | Plain users: `require_own_security` + `allowance.charge("extract")` -> purity-only (`extract_purity_for_security`); stewards: exempt from ownership/allowance checks -> read-only `extract_with_annual_fallback` + optional LLM `propose_purity` |
| `POST /value-flags` and `GET /admin/filings/...` (`cached_filing.py`) | Plain user (flags) / Steward (cached filing reader) | Flags: `_plain_user_only` (403 for stewards), `_require_own_security`, transactional `allowance.take(conn, user.id, "flag")`; cached reader: `require_super_admin` + path/slot guards |
| `python -m pipeline.extract_values` (`--apply`, `--rescan awaiting`, `--rescan annual`) | Operator | Dry run by default; `--apply` takes job lock 7 (`LOCK_ID_EXTRACTION`), refuses inside nightly window or active pass (exit 75) |
| `python -m pipeline.nightly_extraction --apply` | Operator | Refuses inside nightly window or active pass via `_refusal(conn)` (exit 75); does not take lock 7 |
| `python -m pipeline.business_corpus`, `python -m pipeline.backfill_splits` | Operator | Dry run by default; `--apply` writes under `DATA_TENANT_ID` (`backfill_splits` takes call-of-record lock, exit 75) |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_PLATFORM_EXTRACTION_MAX_NAMES`, `ALPHADECK_PLATFORM_EXTRACTION_BUDGET_S`, `ALPHADECK_PLATFORM_EXTRACTION_ONBOARD_MAX_NAMES`, `ALPHADECK_PLATFORM_EXTRACTION_HOLD_H`, `ALPHADECK_PLATFORM_EXTRACTION_RETRY_MAX` | `backend/domain/settings.py` | Yes (API and cron) |
| `ALPHADECK_CRON_RUN_TIMEOUT_S`, `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_USER_AGENT` | `backend/domain/settings.py` | Yes (API and cron) |
| `ALPHADECK_ALLOWANCE_EXTRACT_PER_DAY`, `ALPHADECK_ALLOWANCE_FLAG_PER_DAY` | `backend/domain/settings.py` | Yes (API only) |
| `SHARE_AUDIT`, `SHARE_AUDIT_TIMEOUT_S` | `docker-compose.yml` -> `backend/scripts/daily_cron.sh` (`ALPHADECK_SHARE_AUDIT*`) | Yes (cron only) |
| `quarterly_span_min_days`, `quarterly_span_max_days`, `one_time_line_fraction`, `one_time_cash_positive_quarter`, `investments_reconcile_tolerance`, `pace_ratio_low`, `pace_ratio_high`, `cover_eps_tolerance`, `cash_auto_companyfacts_behind`, `debt_securities_counted`, `investments_equity_guard`, `investments_statement_guard`, `annual_shares_auto_max_age_days`, `shares_max_age_days`, `interim_scan_max`, `annual_stale_runway_days`, `exhibit_scan_max` | `backend/domain/config.py` (`ExtractorConfig`) | No (config, not environment) |

## Known limits

- Only `filings.recent` in `submissions/CIK<10>.json` is inspected for periodic forms, tagged `6-K`s, and `F-6` ADR evidence; older archive pages are not walked.
- Amendments (`10-Q/A`, `10-K/A`, `20-F/A`, `40-F/A`, `6-K/A`) never trigger periodic selection or path switching (though a newer companyfacts cover count from an amendment blocks domestic `AUTO` via `newer-count-other-filing`, and `WIDE_FORMS` includes periodic `/A` forms for split fallback).
- Annual `20-F`/`40-F` cash and burn readings and tagged `6-K` interim share counts never auto-apply; they always wait for steward ratification.
- Untagged foreign `6-K` filings (press releases without `isXBRL`) are never parsed for interim share counts or cash/burn because narrative tables lack machine-tagged period dates.
- Share counts without an exact match across the three disk-cache publication bases (such as weighted multi-class totals or manually edited values) store `filing_accepted=NULL` and count from `recorded_at` on historical public-clock reads (late, never early).
- `fact_cash_burn` carries no filing acceptance column and always gates on `recorded_at` on the public clock; `stale.py` `withhold` decisions apply only to live views and never rewrite past-as-of history (invariant #1).
- `cached_filing.py` refuses documents larger than `MAX_DOCUMENT_BYTES` and serves only already-cached files under `forms/` without issuing live SEC requests.
- `audit_submissions` warms complete submissions (`forms/<accession>/<accession>.txt`) behind steward-set standing share counts only when both the cited doc and complete submission are absent from disk cache, skipping bodies past `SUBMISSION_BOUND_MULTIPLE * MAX_DOCUMENT_BYTES` (`too_large_accessions`) and rejecting truncated bodies not ending `</SEC-DOCUMENT>` (`InvalidBody`, uncached).
- Admin company and cash pages distinguish why a market cap is missing (`unknown` when no price or share count is available vs. `withheld` when the platform withholds the count).

## Related

- Interactive flowchart: [periodic-filings.html](./periodic-filings.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/FILINGS.md`, `docs/EXTRACTOR.md`, `docs/EXTRACTOR_ANNUAL.md`, `docs/PLATFORM_VALUES.md`, `docs/PLATFORM_EXTRACTION.md`, `docs/SHARE_CLASSES.md`, `docs/VALUE_FLAGS.md`, `docs/STALE_COMPANIES.md`, `docs/INVARIANTS.md`
