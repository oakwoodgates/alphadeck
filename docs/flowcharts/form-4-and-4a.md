# Form 4 and Form 4/A processing flowchart

End-to-end processing of SEC Section 16 insider ownership filings (`Form 4` originals and `Form 4/A`
amendments) for every resolved basket member's CIK lineage, from submissions enumeration and fetch-ahead
XML parsing through `fact_insider_txn`, `insider_txn_hold`, and `insider_amendment` storage, the shared
read-time seam (`ResolutionInputs.resolve`), buy conviction and sell risk detection, call assembly, and
UI displays. The machine runs the ingest leg, pre-loop amendment sweep, and nightly scans; the steward
reviews held rows, ambiguous amendments, and history cutoff flags in Admin; the operator runs dry-run-first
repair and backfill CLIs; users see results through calls, Cockpit insider flow, Insider Buying, Filings,
Ticker Lookup, and Scoreboard overlays. Read this companion alongside the interactive visual flowchart in
[form-4-and-4a.html](./form-4-and-4a.html) and the owning docs (`docs/FILINGS.md`, `docs/DETECTORS.md`,
`docs/DISPLAY_SIGNALS.md`, `docs/DATA_SOURCES.md`).

## Code

| Piece | Module and symbols |
|---|---|
| Ingest leg, CIK lineage, per-filing tolerance | `backend/pipeline/ingest_thesis.py` (`_form4_leg`, `_form4_filer`, `_filers`, `_tolerable_filing_error`), `backend/securities/cik_lineage.py` (`predecessor_ciks`), `backend/db/write_lock.py` (`acquire_company_lock`), `backend/ingest/skips.py` |
| Concurrent prefetch pool and replay handoff | `backend/pipeline/fetch_ahead.py` (`FetchAhead`, `ReplayingEdgar`, `Handoff`, `fetch_workers`), `backend/ingest/sec_budget.py` |
| Submissions enumeration and Form 4/4A filter | `backend/ingest/edgar/submissions.py` (`fetch_submissions`, `form4_filings`, `form4_doc_url`, `filed_on_or_after`), `backend/ingest/edgar/form4a.py` (`form4_leg_filings`) |
| Onboarding window, nightly plan, fast-lane job | `backend/domain/onboarding.py` (`OnboardingWindow`), `backend/pipeline/onboarding.py` (`HISTORY_LEGS`, `plan_promote`), `backend/pipeline/daily.py` (`_OnboardingPlan`), `backend/workbench/ingest_jobs.py` (`start_ingest_job`) |
| Form 4 XML parser, sanity bound, fact and hold writers | `backend/ingest/edgar/form4.py` (`parse_form4`, `ingest_form4`, `implausible_txn_date_code`, `filing_held_rows`, `write_hold`, `other_issuer_cik`, `existing_accessions`), `backend/db/migrations/0037_insider_natural_key_security_id.sql`, `backend/db/migrations/0082_insider_txn_hold.sql`, `backend/db/migrations/0083_insider_txn_hold_decision.sql` |
| Acceptance clock trust test, header fetch, and bound | `backend/ingest/edgar/acceptance.py` (`resolve_acceptance`, `listed_is_trusted`, `read_header_acceptance`, `filing_date_bound`, `trusted_listed`) |
| Form 4/A ingest, linking persistence, and system decisions | `backend/ingest/edgar/form4a.py` (`ingest_amendments`, `ingest_form4a`, `parse_form4a`, `stored_rows_by_accession`, `write_link`, `write_pick`), `backend/db/migrations/0050_insider_amendments.sql`, `backend/db/migrations/0053_insider_amendment_replaced_rows.sql` |
| Pure 4/A rules, linker, row match, composition, and seam | `backend/domain/insider_amendments.py` (`link_amendment`, `_cascade`, `made_public_after`, `row_tie_break`, `classify`, `match_rows`, `void_reading`, `sole_match`, `system_pick`, `system_resolution`, `compose_statements`, `resolve_insider_rows`, `ResolutionInputs.resolve`, `review_line`, `review_bucket`) |
| Pure held-row 6-step ladder and deterministic suggestions | `backend/domain/insider_holds.py` (`resolve_holds`, `hold_state`, `placement_night`, `suggest`, `peer_matches`, `PAGED_BUCKETS`) |
| Joint-report collapse and internal-transfer screen | `backend/domain/insider_joint_reports.py` (`collapse_joint_reports`, `filing_links`), `backend/domain/insider_internal_transfers.py` (`screen_internal_transfers`, `names_owner`) |
| Non-common instrument screen and private-purchase note | `backend/domain/insider_instrument.py` (`is_other_security`, `is_non_common_title`), `backend/domain/insider_private_purchases.py` (`private_purchase_note`), `backend/domain/insider_history_flag.py` |
| Dual-engine PIT loaders and public clock | `backend/db/insider_resolution.py` (`load_inputs`), `backend/db/public_clock.py` (`aux_public_sql`, `hold_accepted_sql`), `backend/replay/pit.py` (`_resolution_inputs`) |
| Nightly scans, pre-loop sweep, and steward Admin APIs | `backend/pipeline/insider_amendment_scan.py` (`run_amendment_sweep`, `run_amendment_scan`), `backend/pipeline/insider_hold_scan.py` (`run_hold_scan`), `backend/repositories/insider_amendment_repo.py` (`sweep`), `backend/app/routers/admin_insider_amendments.py`, `backend/app/routers/admin_insider_holds.py`, `backend/app/routers/admin_insider_history.py` |
| Detectors, display flow, calls, overlays, dashboards, export | `backend/signals/insider_conviction.py` (`detect`, `score`, `_public_night`), `backend/signals/insider_sell.py` (`detect`, `score`, `_screen`), `backend/signals/activist_stake.py` (`holder_screen`, `DETECTOR`), `backend/signals/display/insider_flow.py` (`compute`, `_screen`), `backend/calls/assembler.py`, `backend/notify/__init__.py`, `backend/replay/key1.py` (`trigger_source`), `backend/replay/export.py`, `backend/scoreboard/overlays.py` (`episode_insider_overlays`), `backend/dashboards/filings.py`, `backend/dashboards/insider_tracker.py` |
| Operator repair and backfill CLIs | `backend/pipeline/backfill_accepted.py`, `backend/pipeline/backfill_predecessor_filings.py`, `backend/pipeline/relink_amendments.py`, `backend/pipeline/rederive_amendment_matches.py`, `backend/pipeline/repair_insider_ownership.py`, `backend/pipeline/repair_insider_filer_text.py`, `backend/pipeline/repair_insider_trading_symbol.py`, `backend/pipeline/repair_adr_insider_misattribution.py`, `backend/pipeline/backfill_aff10b5_1.py`, `backend/pipeline/backfill_insider_holds.py`, `backend/pipeline/repair_impossible_txn_dates.py` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Triggers, Lineage, and Form 4 Parse"]
        T1(["Ingest Entry Points: Nightly | Onboarding | Promote | Backfill"])
        E1["Resolve CIK lineage (_filers -> current + predecessor CIKs)"]
        E2[("Submissions JSON CIK{10}.json + FetchAhead XML pool")]
        E3["Enumerate Form 4 and 4/A (form4_leg_filings)"]
        D_ONB{"Onboarding window active? (filed_since set; defer past cap)"}
        P_ONB["Filter Form 4s >= filed_since; skip Form 4/A"]
        D_SEEN{"Form 4 accession already seen? (facts UNION form '4' holds)"}
        SKIP_SEEN["Skip already handled (0 SEC fetches, 0 writes)"]
        F_XML[("Fetch and parse Form 4 XML (forms/ cache, Table I, 1st owner)")]
        D_OTHER{"Other issuer (!= own lineage) or tolerable fetch/parse error?"}
        SKIP_F4["Skip filing (logged once: other_issuer / unparseable)"]

        T1 --> E1 --> E2 --> E3 --> D_ONB
        D_ONB -- "Yes (windowed)" --> P_ONB --> D_SEEN
        D_ONB -- "No (full recent)" --> D_SEEN
        D_SEEN -- "Yes" --> SKIP_SEEN
        D_SEEN -- "No (new)" --> F_XML --> D_OTHER
        D_OTHER -- "Yes (skip)" --> SKIP_F4
    end

    subgraph S2["2. Acceptance Clock, Holds, and Storage"]
        D_ACC{"Listed acceptance trusted? (ET date == filed, 06:00-22:00 ET)"}
        F_HDR[("Header fetch (ACCEPTANCE-DATETIME) -> 23:59:59 ET bound")]
        D_DATE{"Implausible transaction date? (<1934 | >filing yr | >acc & sig)"}
        DB_F4[("Append to fact_insider_txn (DATA tenant, no_update)")]
        DB_HOLD[("Write to insider_txn_hold (form='4', ON CONFLICT DO NOTHING)")]
        HOLD_SCAN["Nightly hold scan and page-once (owed / amendment_row)"]
        HOLD_ADM["Steward holds queue (/admin/insider-holds): suggest, approve, dismiss, revoke"]

        D_OTHER -- "No (keep)" --> D_ACC
        D_ACC -- "No (drifted)" --> F_HDR --> D_DATE
        D_ACC -- "Yes (trusted)" --> D_DATE
        D_DATE -- "No (plausible)" --> DB_F4
        D_DATE -- "Yes (held #3)" --> DB_HOLD
        DB_HOLD --> HOLD_SCAN
        DB_HOLD --> HOLD_ADM
    end

    subgraph S3["3. Form 4/A Ingest and Linking"]
        A1[("Fetch and parse unseen Form 4/A oldest-first (parse_form4a, forms/ cache)")]
        A2["Screen other-issuer, hold 4/A rows, store in insider_amendment"]
        A3["Link 4/A to original Form 4 (2-step cascade + held rows, made_public_after)"]
        A4["Classify (12 dispositions), match_rows, void_reading, sole_match"]
        DB_AM[("Write insider_amendment_link and any system:* decision (append-only, no_update)")]
        D_RES{"Needs steward review? (ambiguous, unresolved, or void system:held)"}
        A_REV{"Inside review_line (owed)? (changed signal rows vs horizon)"}
        A_SWEEP(["Nightly pre-loop sweep (run_amendment_sweep, idempotent)"])
        A_ADM["Steward panel (/admin/insider-amendments) + nightly scan (page once)"]
        A_HIST["Unresolved historical (quiet, originals stand, WB#2)"]

        DB_F4 -- "after originals (full walk)" --> A1
        DB_HOLD -. "held Form 4 rows" .-> A3
        A1 --> A2 --> A3 --> A4 --> DB_AM
        DB_AM -- "link + sys" --> D_RES
        D_RES -- "Yes (review)" --> A_REV
        D_RES -. "No (auto/inert)" .-> R_AMEND
        A_REV -- "Yes (owed)" --> A_ADM
        A_REV -- "No (outside)" --> A_HIST
        A_SWEEP -. "sweep" .-> DB_AM
        A_ADM -. "verdict / undo" .-> DB_AM
    end

    subgraph S4["4. Read-Time Resolution Seam"]
        R_LOAD["PIT load (Postgres load_inputs / DuckDB _resolution_inputs, 6 inputs)"]
        R_AMEND["1. Compose Form 4/As (resolve_insider_rows, compose_statements)"]
        R_HOLD["2. Resolve held rows (6-step resolve_holds ladder, filing_night)"]
        R_JOINT["3. Collapse joint reports (collapse_joint_reports, D/I + after)"]
        R_XFER["4. Tag internal transfers (screen_internal_transfers, WB#2)"]
        R_INST["Non-common instrument screen (is_other_security, keep-when-ambiguous)"]
        R_PRIV["Private-purchase display note (private_purchase_note, display only)"]

        DB_F4 --> R_LOAD
        DB_AM --> R_AMEND
        HOLD_ADM -. "holds + steward decisions" .-> R_HOLD
        R_LOAD --> R_AMEND --> R_HOLD --> R_JOINT --> R_XFER
        R_XFER --> R_INST
        R_XFER -.-> R_PRIV
    end

    subgraph S5["5. Detectors, Calls, and Consumers"]
        DET_BUY(["Insider Conviction detector (code P -> Key-1 INSIDER, CORE/FLIP)"])
        DET_SELL(["Insider Sell Risk detector (code S -> RISK_SIGNAL, capped)"])
        DET_ACT["13D holder screen (activist_stake reads_insider_roles, all codes)"]
        DISP_FLOW["Display Insider Flow 30d/90d (insider_flow_90d, Cockpit Ins)"]
        ASM["Call Assembler (Key-1 WARMS, ARMS w/ Key-2, sell risk haircut)"]
        UI_CALLS["Board, Cockpit, Editions, Notify (armed + health pages), Replay (key1='insider')"]
        UI_TAPE["Direct tape readers: Scoreboard overlays, Insider Buying, Filings, Ticker Lookup"]
        REPAIR(["Operator repair and backfill CLIs (dry-run default, repair lock, data_repair)"])

        R_INST --> DET_BUY
        R_INST --> DET_SELL
        R_INST --> DISP_FLOW
        R_XFER -. "all-code roles" .-> DET_ACT
        R_PRIV -.-> UI_TAPE
        DET_BUY --> ASM
        DET_SELL --> ASM
        DET_ACT -.-> ASM
        ASM --> UI_CALLS
        DISP_FLOW --> UI_TAPE
        REPAIR -.-> DB_F4
    end
```

## Data extracted

| Source document | Raw field | Stored column | Rules and notes |
|---|---|---|---|
| `submissions/CIK<10>.json` (`filings.recent`) | `form`, `accessionNumber`, `primaryDocument`, `filingDate` | `accession` (key); `filed` on holds and 4/A | Exact form matches `'4'` and `'4/A'`. `filed` is stored on `insider_txn_hold` and `insider_amendment` and checks the acceptance clock (not a column on `fact_insider_txn`). |
| Submissions JSON or cached `*-index-headers.html` | `acceptanceDateTime` or `ACCEPTANCE-DATETIME` | `accepted` (`timestamptz`) | Validated via `resolve_acceptance` (06:00-22:00 ET on `filed`, else cached header, else 23:59:59 ET bound). Public clock for history views (`db/public_clock.py`) and buy-cluster `_public_night`. |
| Form 4 XML (first `reportingOwner`) | `rptOwnerName`, `rptOwnerCik`, `reportingOwnerRelationship` | `insider_name`, `rpt_owner_cik`, `insider_role` | First `reportingOwner` only on Form 4 (all owners are stored on `insider_amendment.owners`). Role prefers `officerTitle`, falling back to flags (`Director`, `Officer`, `10% owner`). |
| Form 4 XML (issuer) | `issuerCik`, `issuerName`, `issuerForeignTradingSymbol`, `issuerTradingSymbol` | `issuer_cik`, `issuer_name`, `issuer_foreign_symbol`, `issuer_trading_symbol` | Powers other-issuer screen, issuer-self screen, and ADR foreign-ordinary screen; `issuer_trading_symbol` is recorded verbatim (not screened). |
| Form 4 XML (document root) | `aff10b5One` | `aff_10b5_1` (tri-state bool) | `True` means planned, `False` means clear, and `None` means absent or unknown (never coerced to `False`). Screened on the sell side; optional weight on the buy side. |
| Form 4 XML (Table I `nonDerivativeTransaction`) | `transactionCode`, `transactionDate`, `transactionShares`, `transactionPricePerShare`, `securityTitle` | `txn_code`, `valid_from`, `shares`, `price`, `usd`, `txn_seq`, `security_title` | Table I only; `txn_seq` is the 0-based position in the filing. `_ISO_DATE_PREFIX` strips trailing timezone offsets while failing on malformed dates; `security_title` powers non-common and ADR screens. |
| Form 4 XML (ownership evidence) | `directOrIndirectOwnership`, `sharesOwnedFollowingTransaction` | `direct_indirect` (`'D'` or `'I'`), `shares_owned_after` | Required evidence for `collapse_joint_reports`; missing or malformed values stay `None` and never collapse. |
| Form 4 XML (filer text) | `natureOfOwnership`, cited `footnoteId` texts, all Table I indirect natures | `ownership_nature`, `txn_footnotes`, `filing_natures` | `filing_natures` spans Table I transactions and holdings for internal-transfer linking; `txn_footnotes` feeds `private_purchase_note`. |
| Form 4 and 4/A XML (held rows) | `transactionDate` text, `periodOfReport`, last `signatureDate` | `insider_txn_hold` (`row` JSON, `*_as_filed`, `reason`) | Written verbatim once per `(tenant_id, security_id, accession, txn_seq, form)` when `implausible_txn_date_code` fires; no corrected date is invented (invariant #3). |
| Form 4/A XML | `dateOfOriginalSubmission`, `periodOfReport`, `remarks`, `footnotes`, all owners, `derivativeTable` count | `insider_amendment.*` | Stored separately as filed (never appended to `fact_insider_txn`); drives the 2-step linker, `FIX`/`ADD`/`RETRACTION`/`SUPERSEDE` phrase readings, and steward evidence. |
| Deliberately excluded from facts | `derivativeTable` (Table II) on Form 4; co-owners on Form 4 | *(not stored in `fact_insider_txn`)* | Derivatives (options, RSUs) are excluded from Table I conviction totals; co-owners are omitted on Form 4 to avoid intra-filing double counting. |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob |
|---|---|---|---|---|
| Ingest | Onboarding window or defer | Company still onboarding during a nightly pass | Windowed to `filed_since` with Form 4/A skipped up to cap; names past cap are deferred before the leg runs (no lock, fetch, or write) | `Settings.onboard_nightly_window_days`, `onboard_nightly_max_names` |
| Ingest | Incremental accession skip | Accession already in `fact_insider_txn` or `insider_txn_hold` (`form='4'`) | Skip with 0 SEC fetches and 0 appends (`existing_amendment_accessions` for Form 4/A) | None |
| Ingest | Other-issuer and fault isolation | `issuerCik` outside lineage `own`, or tolerable fetch/parse error (`ET.ParseError`, `ValueError`, `httpx.HTTPError`) | Skip filing (`FORM4_OTHER_ISSUER` or `FORM4_UNPARSEABLE`, deduped log); systemic faults (`CacheMiss` with live off, DB errors, missing User-Agent) abort the leg | None |
| Clock | Acceptance trust and fallback | ET date equals `filed` and time within 06:00-22:00 ET | Trust listed time (`SOURCE_LISTED`); else fetch cached `*-index-headers.html` (`SOURCE_HEADER`); else bound to 23:59:59 ET on `filed` (`SOURCE_BOUND`) | Fixed (Reg S-T Rule 13(a)(4)) |
| Holds | Implausible transaction date | Year before 1934, after accession filing year, or after accepted market date (and after last `signatureDate` if present) | Write row to `insider_txn_hold` (never `fact_insider_txn`); keep valid sibling rows (invariant #9) | Fixed (invariant #3) |
| Form 4/A | 2-step linker and tie-breaks | `orig_date_owner` then `owner_txn_date` over stored plus held Form 4 rows, excluding `made_public_after` | Link definite original, `DUPLICATES`, `row_tie_break`, rule 2b `sole_match`, or `AMBIGUOUS` | None |
| Form 4/A | Row match and void reading | Matched disposition (`match_rows`) or zero-row `void` (`void_reading`) | Compute `replaced_rows` (held originals first, exact shapes, subset sums, `FIX`/`ADD` phrases) or `retract` / `no_retraction` / `held` | None |
| Form 4/A | Review line (owed vs historical) | Unresolvable 4/A changes a signal row relative to `review_line` | Inside line (or steward-linked/undone under `operator:*` basis) routes to `owed` (pages once); outside routes to `historical` (quiet, originals stand, WB#2) | `Settings.insider_amendment_review_horizon_days` |
| Resolve | 6-step held-row ladder | Visible Form 4 hold (`form='4'`) at read time | Drop legacy fact -> 4/A withdrawn/replaced -> 4/A same trade -> steward decision (`approve` / `dismiss`) -> on-time `filing_night` -> omitted (`owed`) | `CallConfig.insider_hold_on_time_days` |
| Resolve | Joint-report collapse | Two or more owners and filings share `(valid_from, txn_code, shares, price, shares_owned_after)`, not two direct (`D`) owners, balance-fingerprint linked | Keep direct (else earliest indirect) survivor with `joint_reporters`, `joint_roles`, and `joint_accessions`; missing evidence never collapses (invariant #9) | None |
| Resolve | Internal-transfer tag | Same `(valid_from, shares, price)` code-`P` and code-`S` linked by `same_filer`, `shared_holding`, or `named_holding` | Tag `INTERNAL_TRANSFER` without dropping; detectors exclude and name it while displays render it grayed (WB#2) | None |
| Detect | Buy conviction screens and grade | Code-`P` cluster clears floors, screens (transfer, non-common, issuer-self, foreign ordinary, max USD, split-scaled off-market bounds skipping `is_filing_night` rows, 10b5-1 weight), and filing-night liveness | Emit Key-1 `INSIDER` (`CORE` or `FLIP`), preferring `CORE` over `FLIP` then newest anchor | `CallConfig.insider_*` (`cluster_window_days`, `min_usd`, `core_*`, `strong_single_usd`, `offmarket_*`, `max_plausible_txn_usd`, `10b5_1_buy_weight`, `*_liveness_days`) |
| Detect | Sell risk screens and cap | `insider_sell_enabled` and discretionary code-`S` cluster clears floors (`aff_10b5_1 is True` screened; `None` kept) | Emit `INSIDER_SELL` `RISK_SIGNAL` capped at `insider_sell_max_score` (below `risk_block_severity`, never withholds an arm) | `CallConfig.insider_sell_*` |

## Trace scenarios

1. **Open-market buy to Key-1 call:** `T1 -> E1 -> E2 -> E3 -> D_ONB (No) -> D_SEEN (No) -> F_XML -> D_OTHER (No) -> D_ACC (Yes) -> D_DATE (No) -> DB_F4 -> R_LOAD -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_BUY -> ASM -> UI_CALLS`.
2. **Discretionary sell risk (code S):** `DB_F4 -> R_LOAD -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_SELL -> ASM -> UI_CALLS` (planned `aff_10b5_1 is True` sales are screened and named; capped `RISK_SIGNAL` feeds the counter-case without withholding an arm).
3. **Impossible date to hold and filing-night placement:** `F_XML -> D_OTHER (No) -> D_ACC (Yes) -> D_DATE (Yes) -> DB_HOLD -> HOLD_SCAN / HOLD_ADM -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_BUY` (on-time holds emit at `edgar_night(accepted)` with `date_basis='filing_night'`; late holds wait for steward ratification).
4. **Form 4/A auto-applied correction:** `DB_F4 -> A1 -> A2 -> A3 -> A4 -> DB_AM -> D_RES (No) -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_BUY` (link and system decision write in the same transaction and compose at read time in SEC-acceptance order).
5. **Ambiguous 4/A to steward review:** `A1 -> A2 -> A3 -> A4 -> DB_AM -> D_RES (Yes) -> A_REV (Yes) -> A_ADM -> DB_AM -> R_AMEND` (link and any `system:held` keep write at ingest; pages once until a steward applies, keeps, adds, or links, with exact revoke/Undo per WB#1).
6. **Joint collapse and internal transfer:** `DB_F4 -> R_LOAD -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST / R_PRIV -> DISP_FLOW -> UI_TAPE` (separate filings of one trade collapse once, paired buy/sell legs between linked filers tag `INTERNAL_TRANSFER`, and non-transfer private buys carry `private_purchase_note` for Scoreboard display).
7. **Other-issuer filing skipped:** `T1 -> E1 -> E2 -> E3 -> D_ONB (No) -> D_SEEN (No) -> F_XML -> D_OTHER (Yes) -> SKIP_F4` (logged once as `FORM4_OTHER_ISSUER`, zero rows written).
8. **Onboarding window with header fallback:** `T1 -> E1 -> E2 -> E3 -> D_ONB (Yes) -> P_ONB -> D_SEEN (No) -> F_XML -> D_OTHER (No) -> D_ACC (No) -> F_HDR -> D_DATE (No) -> DB_F4` (windowed recent Form 4s only, Form 4/A skipped until full onboarding, drifted acceptance resolved via cached header or 23:59:59 ET bound).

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
