# 10-Q, 10-K, 20-F, 40-F, and 6-K periodic filings processing flowchart

End-to-end processing of SEC periodic and annual filings (`10-Q`, `10-K`, `20-F`, `40-F`) and inline-XBRL foreign interim reports (tagged `6-K`) from trigger selection through deterministic share-count and cash/burn extraction, confidence-tier gating, append-only platform storage, steward curation, cache-only nightly share-count auditing, business-corpus indexing, and wide-form split confirmation. The machine runs background extraction and complete-submission cache warming during the nightly pass, runs the read-only share-count audit after the pass, and extracts after onboarding batches; the operator runs backfill, rescan, corpus, and split CLIs; the steward curates flagged readings, audit findings, value flags, and stale companies; plain users read verified and filing-applied platform values on the Workbench, Ticker Lookup, and dashboards. The platform values (`fact_shares_outstanding`, `fact_cash_burn`) are display-only: no signal detector can read either table (`signals/base.py::SignalPointInTimeData` exposes neither), and a market-cap tier drawn from them is a slicing dimension only (invariant #4). The same filing's XBRL numbers do reach calls by a separate path: `fact_fundamentals`, read by `share_creep` and `revenue_acceleration` ([companyfacts-xbrl.md](./companyfacts-xbrl.md)). Read this companion alongside [periodic-filings.html](./periodic-filings.html) and the owning docs (`docs/FILINGS.md`, `docs/EXTRACTOR.md`, `docs/EXTRACTOR_ANNUAL.md`, `docs/PLATFORM_VALUES.md`, `docs/PLATFORM_EXTRACTION.md`, `docs/SHARE_CLASSES.md`, `docs/VALUE_FLAGS.md`, `docs/STALE_COMPANIES.md`).

## Code

| Piece | Module and symbols |
|---|---|
| Due gate, work list, rescans, and per-company runner | `backend/platform_values/extraction.py` (`due`, `inputs_key`, `work_list`, `rescan_list`, `annual_rescan_list`, `backfill_applied`, `extract_one`, `run_extraction`) |
| Nightly legs, onboarding step, and backfill/rescan CLI | `backend/pipeline/audit_submissions.py` (`run`), `backend/pipeline/nightly_extraction.py` (`run_nightly_extraction`), `backend/pipeline/onboarding.py` (`_extraction_step`), `backend/pipeline/extract_values.py` (`run`, `plan_company`) |
| Interactive routes (Admin steward, share audit, user reads, Workbench, flags) | `backend/app/routers/admin_platform_values.py` (`extract_now`), `backend/app/routers/admin_share_audit.py` (`get_share_audit`, `get_share_audit_rows`, `raise_findings`), `backend/app/routers/admin_stale_companies.py`, `backend/app/routers/platform_values.py`, `backend/app/routers/workbench.py` (`extract_scoring_facts`), `backend/app/routers/value_flags.py` |
| Domestic periodic extractor, lineage, and purity | `backend/ingest/edgar/extract.py` (`extract_with_annual_fallback`, `extract_for_security`, `_takes_annual_path`, `_newer`, `_shares`, `_inline_shares`, `_cash_candidate`, `_cash_burn`, `_compose`, `lineage_filer`, `from_predecessor`, `extract_purity_for_security`) |
| Inline XBRL, share classes, cover dates, and statements | `backend/ingest/edgar/inline_xbrl.py` (`read_cover`, `eps_share_base`), `backend/ingest/edgar/class_economics.py` (`weigh`), `backend/ingest/edgar/cover_dates.py` (`date_cover`, `date_of_count`), `backend/ingest/edgar/cover_statements.py` (`cross_check`, `decide`) |
| Annual shares, ADS ratios, tagged 6-K, and age limit | `backend/ingest/edgar/annual_shares.py` (`extract_annual_shares`, `with_interim`, `count_basis`), `backend/ingest/edgar/ads_ratio.py` (`parse_ratio_phrase`, `read_changes`, `read_terminations`), `backend/ingest/edgar/interim_6k.py` (`newest_tagged_6k`, `fetch_interim`, `interim_fact`), `backend/ingest/edgar/share_age.py` (`apply_age_limit`) |
| Annual runway and EX-99 statement-source seam | `backend/ingest/edgar/annual_runway.py` (`annual_facts_for_security`, `extract_annual_runway`), `backend/ingest/edgar/statement_sources.py` (`resolve_statements`, `has_statement_rows`) |
| Disk cache reader and companyfacts filing gate | `backend/ingest/edgar/cached_filing.py` (`read`, `find`, `window`), `backend/ingest/edgar/companyfacts_gate.py` (`companyfacts_due`) |
| Machine writer, split-basis settle, and pure rules | `backend/platform_values/machine.py` (`plan`, `settle`, `record_extraction`), `backend/platform_values/basis.py`, `backend/domain/platform_values.py` (`machine_action`, `annual_shares_auto_eligible`, `pick_current`, `derive_state`, `open_flag`) |
| Steward actions, decision notes, stale companies, and value flags | `backend/platform_values/steward.py` (`approve`, `correct`, `dismiss`, `undo`, `pin`), `backend/domain/text_types.py` (`DECISION_NOTE_MIN`), `backend/platform_values/stale.py` (`propose`, `withholds`), `backend/platform_values/flags.py` (`raise_flag`, `raise_audit_finding`, `steward_close`), `backend/db/migrations/0241_value_flag_open_finding_per_fact.sql` |
| Nightly share-count audit, stored artifact, and submission splitter | `backend/platform_values/audit.py` (`must_see`, `needs_reader`, `raise_targets`), `backend/platform_values/audit_artifact.py` (`build`, `write`, `read`, `open_must_see`), `backend/pipeline/share_audit.py`, `backend/ingest/edgar/submission.py` (`submission_documents`), `backend/agent_tools/views/admin/shared_facts.py` |
| Fact writers and share publication clock | `backend/ingest/shares.py` (`ingest_shares_outstanding`, `shares_publication`, `count_publication`, `cited_publication`, `cited_text_publication`), `backend/ingest/cash_burn.py` (`ingest_cash_burn`) |
| User read, meters, market-cap tiers, and Replay export | `backend/platform_values/user_view.py` (`values_for`), `backend/platform_values/market_cap.py` (`live_caps`), `backend/dashboards/market_cap.py` (`shares_at_event`), `backend/dashboards/track_record.py`, `backend/replay/export.py` (`FACT_TABLES`), `backend/db/public_clock.py` |
| Business corpus and wide-form split fallback | `backend/corpus/extract_sections.py` (`extract_profile_for_cik`), `backend/pipeline/business_corpus.py`, `backend/corpus/embedder.py`, `backend/pipeline/backfill_splits.py` (`WIDE_FORMS`, `PRIMARY_ONLY_FORMS`) |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Triggers and Filing Selection"]
        T1(["Nightly | Onboard | Steward Extract Now | Workbench | CLI"])
        G1{"Due and extractable? (due(), hold_h, retry_max, non-ETF)"}
        SKIP_DUE["Not due / held / waiting / ETF / no CIK (0 fetches)"]
        WB_PUR["Plain-user Workbench purity extract (Tier.HUMAN only)"]
        LIN["Fetch submissions across CIK lineage (lineage_filer)"]
        D_PATH{"Domestic periodic or annual path? (_takes_annual_path)"}

        T1 -- "platform / steward" --> G1
        T1 -- "plain user WB" --> WB_PUR
        G1 -- "No (held / waiting)" --> SKIP_DUE
        G1 -- "Yes / forced" --> LIN
        LIN -- "filer CIK picked" --> D_PATH
    end

    subgraph S2["2. Fetch and Share-Count Extraction"]
        F_DOM[("Fetch 10-Q / 10-K into forms/ + companyfacts (filing-gated)")]
        F_ANN[("Fetch 20-F / 40-F, EX-99 exhibits, tagged 6-K (404 cover-only)")]
        SH_DOM["Domestic shares: cover + inline XBRL + class_economics + EPS check"]
        SH_ANN["Annual and tagged 6-K shares (FLAG-only): cover_statements + ads_ratio"]
        SH_GUARD["Share age limit (apply_age_limit) + publication clock (3 cache bases)"]

        D_PATH -- "10-Q / 10-K newest" --> F_DOM
        D_PATH -- "20-F / 40-F (or none)" --> F_ANN
        F_DOM -- "shares leg" --> SH_DOM --> SH_GUARD
        F_ANN -- "shares leg" --> SH_ANN --> SH_GUARD
    end

    subgraph S3["3. Cash, Burn, and Runway Extraction"]
        CB_DOM["Domestic cash and burn (_cash_burn, _compose, YTD-prior, inline XBRL)"]
        CB_ANN["Annual cash and runway (FLAG-only): scale, currency, span-norm, 6-K cf"]
        CB_GUARD{"Numbers settle and composition guards pass?"}
        CB_EMPTY["Empty / generative state (cash-generative | financials-in-exhibit | exhibit-ambiguous | unlocated)"]

        F_DOM -- "cash / OCF leg" --> CB_DOM --> CB_GUARD
        F_ANN -- "statements leg" --> CB_ANN --> CB_GUARD
        CB_GUARD -- "cash-gen / empty" --> CB_EMPTY
    end

    subgraph S4["4. Confidence Tiers and Platform Storage"]
        D_TIER{"Plan tier and annual auto rule (machine.plan, pre-lock)"}
        SKIP_WR["Skip fact write (already_on_file | older | after_today | dup)"]
        D_ACT{"Split-basis settle and action gate under company lock (settle, machine_action)"}
        CAND_Q[("Append extraction_candidate (flag / nothing; never read by meters)")]
        ATTEMPT[("Append platform_extraction_attempt (done / error / busy / skipped)")]
        DB_PV[("Append fact_shares_outstanding and fact_cash_burn (DATA, no_update)")]
        STEW["Admin Steward Queue and Stale Tab (approve, Fix, dismiss, undo, pin, stale)"]

        SH_GUARD -- "shares candidate" --> D_TIER
        CB_GUARD -- "cash AUTO / FLAG" --> D_TIER
        CB_EMPTY -- "nothing reason" --> D_TIER
        D_TIER -- "AUTO / annual-agree" --> D_ACT
        D_TIER -- "FLAG / nothing (share basis settled first, under lock)" --> CAND_Q
        D_ACT -- "skip (on file / older)" --> SKIP_WR
        D_ACT -- "pinned / held / no-basis" --> CAND_Q
        D_ACT -- "apply (auto)" --> DB_PV
        CAND_Q -- "steward review" --> STEW
        STEW -- "approve / Fix (#10)" --> DB_PV
        SKIP_WR -.-> ATTEMPT
        CAND_Q -.-> ATTEMPT
        DB_PV -. "attempt row" .-> ATTEMPT
    end

    subgraph S5["5. Secondary Uses and Downstream Consumers"]
        UI_WB["Workbench meters, Ticker Lookup, and Value Flags (user_view)"]
        REPLAY["Scoreboard market-cap tiers, dashboards, and Replay export (0 call inputs)"]
        CORPUS["Business corpus sections and Discovery embeddings (10-K/20-F/40-F/S-1/F-1)"]
        SPLITS["Wide-form split fallback (WIDE_FORMS primary doc + restatement screen)"]

        WB_PUR -. "purity (HUMAN)" .-> UI_WB
        DB_PV -- "live user_view" --> UI_WB
        DB_PV -- "public clock / export" --> REPLAY
        UI_WB -. "value flag" .-> STEW
        F_DOM -. "10-K primary (business_corpus CLI)" .-> CORPUS
        F_ANN -. "20-F / 40-F primary (business_corpus CLI)" .-> CORPUS
        F_DOM -. "10-Q / 10-K primary (backfill_splits CLI)" .-> SPLITS
        F_ANN -. "20-F / 40-F primary (backfill_splits CLI)" .-> SPLITS
    end
```

## Data extracted

| Source document | Raw field | Stored column or target | Rules and notes |
|---|---|---|---|
| `submissions/CIK<10>.json` (`filings.recent`) | `form`, `accessionNumber`, `filingDate`, `reportDate`, `primaryDocument`, `acceptanceDateTime`, `isXBRL` | `inputs_key`, `source_ref`, `valid_from` | Exact match on `10-Q`, `10-K`, `20-F`, `40-F`, plus `6-K` only when `isXBRL=true`. Amendments never trigger path selection. |
| `10-Q` / `10-K` companyfacts and inline XBRL | `dei:EntityCommonStockSharesOutstanding` (incl. class members), basic EPS share base | `fact_shares_outstanding.shares` | Refuses `asof > filed` (`cover-after-filing`); multi-class covers weighed by filing text (`class_economics.weigh`); printed cover date checked via `cover_dates`. |
| `20-F` / `40-F` cover and inline statements | Cover instruction count, per-sentence date, `CommonStockSharesOutstanding` / `NumberOfSharesOutstanding` | `shares`, `valid_from`, `count_basis_date` | Fail-closed cover instructions; cross-checked by `cover_statements` (`statements-agree` required for annual auto-apply); `count_basis` reads explicit post-split date. |
| `20-F` / `40-F` / `6-K` text and `F-6` history | ADS ratio statements, ratio changes, ADR termination sentences | `ads_ratio`, `ads_shares_per_ads`, `ads_ratio_status`, `ads_ratio_changes_on`, `ads_ratio_read_on` | Exact `Fraction` stored as exact decimal; ADR evidence without a defensible ratio sets `unread` and withholds market cap. |
| EDGAR disk cache (3 bases) | Companyfacts cover row, cited inline cover, or cited annual printed cover | `filing_accession`, `filing_accepted` | Earliest cache-only exact match (`shares_publication`); NULL falls back to `recorded_at` on the public clock (late, never early). |
| `10-Q` / `10-K` companyfacts and inline XBRL | Cash tags, same-dated STI and LT marketable securities, operating cash flow (native or `YTD - prior YTD`) | `fact_cash_burn.cash_usd`, `quarterly_burn_usd`, `investments_usd`, `ytd_quarterly_burn_usd`, `ytd_burn_days` | Single balance-sheet date composition with equity and deferred-tax statement guards; YTD pace is display-only caveat. |
| `20-F` / `40-F` primary or `EX-99` exhibit | Balance-sheet cash and current-block deposits/STI, OCF total, scale header, currency markers | `cash_usd`, `quarterly_burn_usd`, `currency`, `investments_usd` | Span-normalized quarterly burn; native ISO currency stored verbatim (bare `$` is never assumed USD); always `Tier.FLAG`. |
| `10-K`, `20-F`, `40-F`, `S-1`, `F-1` primary | Item 1 (`10-K`), Item 4 (`20-F`), Business Overview (`40-F`), segment revenue footnote | `security_business_profile`, `security_business_chunk` | Deterministic regex extraction skipping TOC and cross-references (`corpus/extract_sections.py`), chunked and embedded for Discovery. |
| Periodic report primary doc (`WIDE_FORMS`) | Split ratio and first trading session disclosures | `security_split`, `security_split_history` (split confirmation) | Read from primary document alone (`PRIMARY_ONLY_FORMS`) through the restatement screen only when primary `8-K`/`6-K` window lacked agreement. |
| Deliberately excluded | LLM guesses (`estimate_source`), untagged press-release `6-K`s, generic long-term investments | *(ignored by machine writer)* | Invariant #3: `platform_values/machine.py` imports nothing from `llm` and ignores any fact carrying `estimate_source`. |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob |
|---|---|---|---|---|
| Select | Due gate and companyfacts hold | New filing public for less than `hold_h` hours, ETF, or consecutive errors at cap | Skip this run (`held`, `waiting`, `up to date`); steward failed clicks do not count toward cap | `Settings.platform_extraction_hold_h`, `platform_extraction_retry_max` |
| Select | Company with no CIK | Company carries no CIK | `due()` does not check the CIK; then `extract_one` skips it before any fetch and still appends a `skipped` attempt row (`no CIK`) | None |
| Select | Backfill unlock gate | Company never extracted and no `done` backfill attempt exists | Nightly and onboarding withhold `never` companies until a backfill extracts at least one company | `platform_values.extraction.backfill_applied` |
| Select | Predecessor CIK fallback | Current CIK lists no periodic report; confirmed predecessor does | Extract newest predecessor CIK; `from_predecessor` forces every `AUTO` candidate to `FLAG` (`predecessor-filing`) | Fixed (invariant #10) |
| Select | Domestic vs annual router | Newest periodic filing by `_public_at` is `20-F` or `40-F` (or none) | Route to `annual_facts_for_security` before requesting companyfacts (tolerates HTTP 404) | Fixed (invariant #1) |
| Shares | Cover date after filing | Cover count `asof > filed` | Refuse row and add `cover-after-filing` flag | Fixed (invariant #1) |
| Shares | Inline multi-class EPS agreement | Weighted inline cover (all classes 0 or 1) within tolerance of basic EPS base | Promote domestic inline/multi-class count to `AUTO`; else queue `FLAG` | `ExtractorConfig.cover_eps_tolerance` |
| Shares | Share-count age limit | Count `event_date` older than max age | Clear `value=None`, set `Tier.FLAG` and `no-current-sec-count` (passage kept) | `ExtractorConfig.shares_max_age_days` |
| Cash | Domestic AUTO composition and span | Cash on `period_end`, reconciled investments, burn span in quarter window ending on `period_end`, no `possible-one-time` | Emit `Tier.AUTO`; any guard failure or missing input (`None`) emits `Tier.FLAG` | `ExtractorConfig.quarterly_span_min_days`, `quarterly_span_max_days`, `one_time_line_fraction`, `investments_reconcile_tolerance` |
| Cash | Annual statement-source seam | Primary `20-F`/`40-F` lacks cash + OCF row signature | Scan bounded `EX-99` exhibits; >1 match stops chain as `exhibit-ambiguous` | `ExtractorConfig.exhibit_scan_max` |
| Store | Annual share-count auto rule | `annual-cover` share count has `statements-agree`, only annual flags, ADS `None` or `known` with `ads_ratio >= 1`, `0 <= age <= max_age` | Promote to `auto` plan; annual cash/burn never auto-applies | `ExtractorConfig.annual_shares_auto_max_age_days` |
| Store | Split-basis settle hold | Live split after count date with no settled basis, or split not yet in force (`settle()` under company lock, on every share-count reading, FLAG included, before the flag/auto branch) | Hold as `FLAG` (`count-basis-open` / `count-basis-unread`); `p.held == "auto"` skips `already_on_file`/`older` before queuing; a FLAG reading can come out with an open basis, and steward Approve is then refused (`no_basis`) until a Fix names the basis | Fixed (`platform_values.basis`) |
| Store | Machine action and pin guard | `(security_id, fact_type)` `pinned`, filing `already_on_file` (incl. set-aside), `older_than_on_file`, or `after_today` | Queue `pinned` candidate or skip fact write; shares and cash/burn pin independently; otherwise a strictly newer filing the machine settles replaces a steward-verified value unless that company's fact type is pinned (`machine_action` rule 5) | Fixed (invariant #10) |
| Store | Candidate dedup | Reading repeats the company's newest candidate for that fact type, or matches a flagged reading a steward already decided (approve, Fix or dismiss) | Not queued again; an undone decision decides nothing, so its reading queues again (WB#1) | None |
| Steward | Mandatory decision note and note isolation | Steward clicks Approve or Fix (`correct`) on shares or cash/burn, or closes an audit finding (`kept` / `fixed`) | Approve and Fix require a note of at least `DECISION_NOTE_MIN` characters stored only on `platform_value_decision.reason` (steward-only); Fix never writes the steward note onto the shared fact row's `note`. Closing an audit finding needs a note of the same minimum, stored on `value_flag.outcome_note`; `kept` writes no decision row, `fixed` names the Fix decision | `DECISION_NOTE_MIN` (`domain/text_types.py`) |
| Audit | Nightly share-count audit and submission cache warm | Standing share count re-checked cache-only (`live_fetches == 0`) via `platform_values/audit.py` (falling back to cached complete submissions warmed by `audit_submissions`) | Classifies loud values into `must_see` (extractor `DIFFERS`, unsettled `split-listed-at-acceptance`, HIGH finding, statements gap over `STATEMENT_GAP_MUST_SEE_PCT`, `vendor-gap`), `needs_reader`, and `quiet`; writes `data/share_audit/latest.json`; open audit findings key per `fact_id` (`0241`) so superseded findings stay in a quiet fold | `SHARE_AUDIT`, `SHARE_AUDIT_TIMEOUT_S`, `MAX_FETCHES_PER_NIGHT`, `VENDOR_GAP_FACTOR` |

## Trace scenarios

1. **Clean 10-Q / 10-K auto-apply:** `T1 -> G1 (Yes) -> LIN -> D_PATH (10-Q/10-K) -> F_DOM -> SH_DOM -> SH_GUARD` and `F_DOM -> CB_DOM -> CB_GUARD -> D_TIER (AUTO) -> D_ACT (apply) -> DB_PV -> ATTEMPT`, then `DB_PV -> UI_WB` and `DB_PV -> REPLAY`.
2. **20-F annual shares auto + runway flag:** `T1 -> G1 -> LIN -> D_PATH (20-F/40-F) -> F_ANN -> SH_ANN -> SH_GUARD -> D_TIER (annual-agree) -> D_ACT -> DB_PV`; simultaneously `F_ANN -> CB_ANN -> CB_GUARD -> D_TIER (FLAG) -> CAND_Q -> STEW`.
3. **Tagged foreign 6-K interim shares:** `T1 -> G1 -> LIN -> D_PATH (20-F/40-F) -> F_ANN -> SH_ANN (interim_6k) -> SH_GUARD -> D_TIER (FLAG) -> CAND_Q -> STEW (approve) -> DB_PV -> UI_WB`.
4. **Predecessor CIK fallback (forced FLAG):** `T1 -> G1 -> LIN (predecessor CIK) -> D_PATH -> F_DOM -> SH_DOM -> SH_GUARD -> D_TIER (FLAG: predecessor-filing) -> CAND_Q -> STEW -> DB_PV`.
5. **Split-basis hold, per-type pin, or user Value Flag -> steward Fix:** `SH_GUARD -> D_TIER -> D_ACT (pinned/held/no-basis) -> CAND_Q -> STEW (Fix) -> DB_PV -> UI_WB` (with user feedback loop `UI_WB -> STEW` via `value_flag`).
6. **Held or not-due short-circuit:** `T1 -> G1 (No: held < hold_h, waiting, or ETF) -> SKIP_DUE` with zero SEC fetches. (When forced via Extract Now on an already-recorded filing, the skip happens later at `D_ACT -> SKIP_WR`.)
7. **Secondary uses (corpus and wide-form splits):** Independent of `G1`/`LIN`/`D_PATH`, two operator CLIs make their own reads of the same form families through the `forms/` cache: `F_DOM -.-> CORPUS` and `F_ANN -.-> CORPUS` (`python -m pipeline.business_corpus`: `10-K` Item 1, `20-F` Item 4, `40-F` Business Overview, `S-1`/`F-1`, segments -> Discovery embeddings), and `F_DOM -.-> SPLITS` and `F_ANN -.-> SPLITS` (`python -m pipeline.backfill_splits`: `10-Q`, `10-K`, `20-F`, `40-F` primary documents among the `WIDE_FORMS` -> `security_split` confirmation).

## Who can do what

| Entry point, route, or CLI | Who | Enforced by |
|---|---|---|
| Nightly late legs (`pipeline/audit_submissions.py`, then `pipeline/nightly_extraction.py`, before `vendor_share_evidence`), post-pass `pipeline/share_audit.py` cron step, and onboarding post-queue step (`pipeline/onboarding.py`) | Machine (cron sidecar) | `audit_submissions`: `MAX_FETCHES_PER_NIGHT`, `RESERVE_S` of `cron_run_timeout_s`, `MAX_FAILURES_IN_A_ROW`, size & `</SEC-DOCUMENT>` guards (reads only); `nightly_extraction`: kill switch (`platform_extraction_max_names`), pass budget, company write lock (`db/write_lock.py`); `share_audit`: read-only DB conn, cache-only (`live_fetches == 0`), refuses exit 75 while lock 1 is held, writes `data/share_audit/latest.json` and `data/cron_steps/share_audit.json` |
| `POST /admin/platform-values/{security_id}/extract` (any extractable security with CIK in `security_master`), `/candidates/{candidate_id}/approve` & `/dismiss`, `/{security_id}/correct`, `/decisions/{decision_id}/undo`, `/{security_id}/pin` & `/unpin`, `/flags/{flag_id}/close` & `/reopen`, `/admin/stale-companies/...`, and `/admin/share-audit` (`GET`, `GET /rows?list=needs_reader|unaudited`, `POST /raise`) | Steward | `require_super_admin` (`app/main.py`), `platform_values/steward.py` (company write lock, correction rule, `DECISION_NOTE_MIN` note stored only on `platform_value_decision.reason`), `admin_share_audit.py` (`POST /raise` refuses inside nightly window, active pass, stale run, or code mismatch), `tests/app/test_workspace_isolation.py` |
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
