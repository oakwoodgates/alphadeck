# Form 8-K family processing flowchart

End-to-end processing of the SEC Form 8-K family (`8-K`, `8-K/A`, `8-K12B`, `8-K12B/A`, `8-K12G3`, `8-K12G3/A`,
`8-K15D5`, `8-K15D5/A`) across all four platform pipelines: the zero-fetch item-code tape (`fact_corporate_event`)
feeding `corporate_risk` and `corporate_catalyst`, nightly succession and predecessor-link scans
(`security_predecessor`), full-submission stock-split extraction and call-off guards (`security_split`), and
convertible-note term parsing (`fact_dilution` and `dilution_clock`). The machine runs the item-tape leg,
stop-facts reads, succession scan, and split detection on the nightly pass and onboarding jobs; stewards ratify
predecessor links and split reviews on Admin; the operator runs repair and backfill CLIs; users see results on
calls, filings dashboards, Ticker Lookup, and the Scoreboard drawer. Read this companion alongside the interactive
visual flowchart in [form-8k.html](./form-8k.html) and the owning docs (`docs/FILINGS.md`, `docs/DETECTORS.md`,
`docs/DATA_SOURCES.md`, `docs/CALL_LOGIC.md`).

## Code

| Piece | Module and symbols |
|---|---|
| 8-K family form constants | `backend/domain/edgar_forms.py` (`ORDINARY_8K_FORMS`, `SUCCESSION_8K_FORMS`, `CORPORATE_EVENT_FORMS`, `is_succession_8k`) |
| Submissions enumeration and parsers | `backend/ingest/edgar/submissions.py` (`form8k_filings`, `parse_item_codes`, `name_change_filings`, `deregistration`) |
| Append-if-changed ingest and acceptance clock | `backend/ingest/edgar/form8k.py` (`ingest_form8k`, `existing_8k_events`, `filing_acceptance`, `filing_index_url`), `backend/ingest/edgar/acceptance.py` (`resolve_public_acceptance`, `cached_header_acceptance`, `public_date`), `backend/db/public_clock.py` |
| Nightly leg, CIK lineage, stop-facts, onboarding | `backend/pipeline/ingest_thesis.py` (`_form8k_leg`, `_filers`, `_stop_facts`, `_ingest_one`), `backend/pipeline/onboarding.py` (`HISTORY_LEGS`), `backend/securities/cik_lineage.py` |
| Corporate-event tape schema | `backend/db/migrations/0038_fact_corporate_event.sql`, `backend/db/migrations/0072_filing_acceptance_dates.sql` |
| Event detectors, policy map, call assembly | `backend/signals/corporate_events.py` (`event_facts`, `live_policy_items`, `filed_date`, `item_label`), `backend/signals/corporate_risk.py`, `backend/signals/corporate_catalyst.py`, `backend/domain/config.py` (`CallConfig.corporate_event_items`), `backend/calls/assembler.py`, `backend/calls/confidence.py` |
| Succession reader, predecessor scan, Admin panel | `backend/ingest/edgar/succession.py` (`succession_filings`, `succession_context`), `backend/pipeline/successor_cik.py` (`run_successor_scan`, `PredecessorRow`), `backend/app/routers/admin_price_feed.py`, `backend/db/migrations/0225_security_predecessor.sql`, `backend/db/migrations/0234_predecessor_link_ack.sql` |
| Split extractor, submission splitter, call-off reader, matcher, detector | `backend/ingest/edgar/split_filing.py` (`extract_split_screened`, `extract_split`, `relevant_documents`), `backend/ingest/edgar/submission.py` (`submission_documents`, `FilingDocument`, shared with `platform_values/audit.py`), `backend/ingest/edgar/split_calloff.py` (`read_sentence`), `backend/domain/splits.py` (`decide`, `with_tape`), `backend/domain/split_calloffs.py` (`refuse_called_off`, `called_off`), `backend/pipeline/detect_splits.py`, `backend/pipeline/backfill_splits.py` (`SPLIT_8K_ITEMS`, `screen_of`, `known_for`), `backend/pipeline/split_history.py`, `backend/app/routers/admin_splits.py`, `backend/db/migrations/0052_security_split.sql`, `backend/db/migrations/0061_security_split_detect.sql`, `backend/db/migrations/0236_split_demote_and_vendor_pull.sql` |
| Convertible-note parser and dilution clock | `backend/ingest/edgar/converts.py` (`parse_convert_terms`, `discover_convert_issuance`, `ingest_convert_terms`), `backend/pipeline/seed.py`, `backend/signals/dilution_clock.py` (`overhang_pct`, `score`, `detect`), `backend/db/migrations/0004_dilution.sql` |
| Display readers, gardener, replay, SPAC radar, CLIs | `backend/dashboards/filings.py` (`rows_from_corporate_events`, `STANDARD_8K_ITEMS`), `backend/scoreboard/overlays.py` (`episode_corporate_events`), `backend/gardener/detectors.py` (`detect_lifecycle_events`), `backend/replay/key1.py` (`trigger_source`), `backend/replay/export.py`, `backend/radar/spac.py`, `backend/pipeline/repair_filing_dates.py`, `backend/pipeline/backfill_predecessor_filings.py` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Ingest and 8-K Tape"]
        T1(["Nightly | Onboarding | Fast-lane promote | Backfill"])
        E1["Resolve CIK lineage (_filers; empty CIK -> 0 fetches)"]
        E2[("Submissions JSON submissions/CIK{10}.json (shared cache)")]
        E3["Match 8 forms (CORPORATE_EVENT_FORMS) and parse items (NULL if blank)"]
        P0["Load latest stored per accession (existing_8k_events)"]
        D_CHG{"Matches latest (form, items, filed)?"}
        SKIP_IDEM["Skip duplicate append (0 rows written)"]
        CLK["Resolve acceptance and valid_from = public_date(accepted, filed)"]
        DB[("Append to fact_corporate_event (DATA tenant, no_update)")]
        REPAIR(["Operator CLIs: repair_filing_dates, backfill_predecessor_filings"])

        T1 --> E1 --> E2 --> E3 --> P0 --> D_CHG
        D_CHG -- "Yes (unchanged)" --> SKIP_IDEM
        D_CHG -- "No (new / items resolved)" --> CLK --> DB
        REPAIR -. "repair / backfill" .-> DB
    end

    subgraph S2["2. Event Detectors and Call Assembly"]
        D_SW{"Detector master switch ON? (corporate_risk ON | corporate_catalyst OFF)"}
        NOOP_SW["No fire (None; 0 PIT reads)"]
        D_SUCC{"PIT read: form in SUCCESSION_8K_FORMS? (event_facts)"}
        SKIP_SUCC["Skip succession report (stays on tape and UI, invariant #9)"]
        D_ITEM{"Live policy-mapped item? (live_policy_items)"}
        NOOP_EV["No fire (NULL items, unmapped like 1.01, or expired)"]
        SIG_RISK(["Emit SignalEvent (RISK_SIGNAL, CORPORATE_RISK)"])
        SIG_CAT(["Emit SignalEvent (ENTRY_TRIGGER, CATALYST, FLIP 5.02)"])
        ASM["Call Assembler (severe risk vetoes timing; moderate cuts confidence; 5.02 WARMS)"]
        CALL_OUT["CallCard -> Board, Cockpit, Editions, Scoreboard, Replay (key1='corporate_catalyst')"]

        DB --> D_SW
        D_SW -- "Disabled" --> NOOP_SW
        D_SW -- "Enabled (PIT read)" --> D_SUCC
        D_SUCC -- "Yes (8-K12B/12G3/15D5)" --> SKIP_SUCC
        D_SUCC -- "No (8-K / 8-K/A)" --> D_ITEM
        D_ITEM -- "None / unmapped" --> NOOP_EV
        D_ITEM -- "Risk item (ON)" --> SIG_RISK --> ASM
        D_ITEM -- "5.02 trigger (parked)" --> SIG_CAT --> ASM
        ASM --> CALL_OUT
    end

    subgraph S3["3. Succession and Predecessors"]
        SUCC_RD["Read succession and stop-facts (_stop_facts: 8-K12B/12G3/15D5, 5.03, Form 15+8-K)"]
        D_REL{"Unlinked successor and relevance rules? (run_successor_scan)"}
        SUCC_QUIET["Quiet fold on Admin (stale_report, own_history, or steward ack)"]
        AUX_MON["Auxiliary monitors (Item 5.03 -> rename_probe; Form 15+8-K -> tape_health; 1.03/5.01/2.01 -> gardener)"]
        SUCC_ADM["Admin Successor CIK panel (pages once; Link predecessor or No link needed)"]
        DB_PRED[("Append security_predecessor (0225, Undo inverse -> feeds E1 lineage)")]

        E2 -. "cached submissions" .-> SUCC_RD
        SUCC_RD --> D_REL
        SUCC_RD -. "5.03 / Form 15+8-K" .-> AUX_MON
        D_REL -- "Quiet / acked" --> SUCC_QUIET
        D_REL -- "Owed (loud)" --> SUCC_ADM
        SUCC_ADM -- "Steward links" --> DB_PRED
    end

    subgraph S4["4. Split Filings and Call-Offs"]
        SP_CLI(["Nightly detect_splits | split_history | backfill_splits"])
        SP_SEL["Select split-item 8-Ks (3.03/5.03 charter, 7.01/8.01 catch-all, NULL) and 6-K/Reg A"]
        SP_EXT[("Fetch full .txt + SHA-1 memo and deterministic extract (EX-99.x, restatement, known_for)")]
        MASSIVE[("Massive.com splits pull + targeted WIDE_FORMS + first-served EOD tape")]
        SP_CO{"Call-off wording or extractor abstain? (split_calloff.read_sentence)"}
        SP_UNP["Abstain (CALLED_OFF / unplaced on artifact; blocks tape confirm; warn/demote)"]
        SP_DEC{"Two-source exact agreement and not demoted? (decide / with_tape)"}
        SP_CONF[("Confirmed / Announced on security_split (applied by price leg tonight)")]
        SP_REV["Needs review / demoted -> Admin Splits (Steward confirms, rejects, revokes, restores)"]

        DB -. "8-K split items" .-> SP_SEL
        E2 -. "submissions (6-K/8-K)" .-> SP_SEL
        SP_CLI --> SP_SEL --> SP_EXT --> SP_CO
        SP_CO -- "Yes (abstain)" --> SP_UNP
        SP_CO -- "No (ratio+date)" --> SP_DEC
        MASSIVE -. "Massive.com + tape" .-> SP_DEC
        SP_DEC -- "Yes (2 sources)" --> SP_CONF
        SP_DEC -- "No / demoted" --> SP_REV
        SP_UNP -. "demote / warn" .-> SP_REV
    end

    subgraph S5["5. Converts and Direct Display"]
        CONV_SCAN[("Convertible-note 8-K parser (converts.py; seed.py / library, not nightly)")]
        DB_DIL[("Append to fact_dilution (DATA tenant, valid_from = issued_date, no_update)")]
        DIL_SIG(["dilution_clock.overhang_pct ONCE (#8) -> DILUTION_RISK + Workbench meter"])
        DIRECT["Direct readers: Filings dashboards (Evidence Ledger, Chain Map, Read-Throughs, Ticker Lookup), Episode Drawers, Replay Export, SPAC Radar"]

        E2 -. "8-K primary docs (seed / library)" .-> CONV_SCAN
        CONV_SCAN --> DB_DIL --> DIL_SIG
        DB -. "direct tape read" .-> DIRECT
        DB_DIL -. "dilution & export" .-> DIRECT
    end
```

## Data extracted

| Source document | Raw field | Stored column or target | Rules and notes |
|---|---|---|---|
| `submissions/CIK<10>.json` (`filings.recent`) | `form` | `fact_corporate_event.form` | Matched verbatim across all 8 strings in `CORPORATE_EVENT_FORMS` (`8-K`, `8-K/A`, `8-K12B`, `8-K12G3`, `8-K15D5`, and `/A` amendments). |
| `submissions/CIK<10>.json` | `items` | `fact_corporate_event.items` | Comma-joined codes split by `parse_item_codes` into `text[]`. Absent or blank entries store as `NULL` (never `[]`) and re-version once EDGAR populates them. |
| `submissions/CIK<10>.json` | `accessionNumber` | `fact_corporate_event.accession` | Natural identity key with `(tenant_id, security_id)`; version unique adds `recorded_at`. Builds `source_ref` EDGAR index URL using the filing's own lineage CIK. |
| `submissions/CIK<10>.json` | `filingDate` | `fact_corporate_event.filed` | Verbatim SEC filing date; shown in signal labels (`filed_date`) and used as `valid_from` fallback when no trusted acceptance exists. |
| Submissions JSON or cached `*-index-headers.html` | `acceptanceDateTime` or `ACCEPTANCE-DATETIME` | `accepted`, `valid_from` | Stored only when passing `resolve_public_acceptance` (06:00 to 22:00 ET on `filed`, or 17:30 to 22:00 ET prior SEC business day evening roll). `valid_from = public_date(accepted, filed)`. |
| `submissions/CIK<10>.json` | Succession forms plus periodic/exit forms | `security_predecessor` (after steward confirm) | Read in `_stop_facts` (`succession_filings`, `succession_context`) to recommend predecessor links from exact ticker/CIK identifiers; 8-K12B text is never parsed. |
| `submissions/CIK<10>.json` | Ordinary 8-K Item `5.03`; Form 15 plus 45-day 8-Ks; 8-K Items `1.03`, `5.01`, `2.01` | *(run artifact, Admin, and Gardener Inbox)* | `name_change_filings` cites ordinary `5.03` 8-Ks for `rename_probe`; `deregistration` pairs Form 15 with items `1.03`, `2.01`, `3.03`, `5.01`, or `8-K15D5`/`/A`; `gardener/detectors.py::detect_lifecycle_events` reads `form8k_filings` for `bankruptcy_8k` (`1.03`) and `merger_close_8k` (`5.01`, or `2.01` with empty `edgar_tickers`). |
| `{accession}.txt` (8-K body + `EX-99.x`) | Split ratio, `trading`/`legal` date, call-off cue, passage | `security_split` (`sec_*` columns) | Deterministic extraction (`split_filing.py`, `split_calloff.py`) on items `3.03`, `5.03`, `7.01`, `8.01`, or `NULL`. Skips `EX-3.x` charters, XBRL/graphics, and subsidiary releases. |
| 8-K primary HTML (+ pricing exhibit) | Principal, coupon, maturity, conversion rate/price, cap call | `fact_dilution.terms` (`jsonb`) | Deterministic regex (`converts.py::parse_convert_terms`); `valid_from = terms.issued_date`. Invoked by `pipeline/seed.py` and library scanner (not wired into nightly). |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob |
|---|---|---|---|---|
| Ingest | Onboarding defer (no window) | Cold name past nightly onboarding cap | Company deferred before `_form8k_leg` runs; otherwise `_form8k_leg` walks full `filings.recent` at 0 extra fetches | `Settings.onboard_nightly_max_names` |
| Ingest | Append-if-changed surface | `(form, items, filed)` matches latest stored version | Append 0 rows (idempotent); otherwise resolve public acceptance and append new version (`accepted` excluded from compare surface) | None |
| Detect | Detector master switches | `corporate_risk_enabled` or `corporate_catalyst_enabled` disabled | Detector returns `None` immediately with 0 PIT reads; stored tape and UI stay intact | `CallConfig.corporate_risk_enabled`, `corporate_catalyst_enabled` |
| Detect | Succession-form exclusion | `form` in `SUCCESSION_8K_FORMS` (`is_succession_8k`) | Dropped by `event_facts()` before item matching; stays on tape and UI (invariant #9) | Fixed by form (invariant #3) |
| Detect | Policy map and liveness | Item mapped in `corporate_event_items` for role and `entry_signal_is_live` | Emits one `CORPORATE_RISK` (max-severity headline; severe `>= risk_block_severity` vetoes timing) or one `CATALYST` (`5.02`, `FLIP`); unmapped (`1.01`) and `NULL` items stay quiet | `CallConfig.corporate_event_items`, `risk_block_severity` |
| Succession | Predecessor-link relevance | Unlinked successor age, prior `PERIODIC_FORMS`, `EXIT_FORMS` / `CARRY_ON_FORMS`, steward ack | `wrong_direction` stays loud (`recommended=None`); `stale_report`, `own_history`, or acked rows move to Admin quiet fold; owed new rows page once | `Settings.predecessor_link_relevance_days` |
| Splits | Charter vs. catch-all screen | Ordinary 8-K with `3.03`/`5.03` or `NULL` vs. `7.01`/`8.01` only | Charter/unresolved runs `extract_split_screened`; catch-all runs `extract_split(filed=...)`; both pass `known_for` confirmed splits | Fixed (`HISTORICAL_GAP_DAYS`) |
| Splits | Call-off and abstain guard | `split_calloff.read_sentence` matches, or zero / multiple operative ratios | Abstains (`CALLED_OFF` / unplaced on artifact); blocks tape confirm for stated ratio; warns or demotes live system rows | `Settings.split_calloff_warn`, `split_calloff_forms`, `split_calloff_after_days`, `split_calloff_ratio`, `split_calloff_demote` |
| Splits | Two-source match and demote | Exact ratio + session match across 2 independent sources, not called off or withdrawn | `confirmed` (`<= asof`) or `announced` (future); single source, disagreement, or demote -> `needs_review`; small vendor-only forward splits auto-set-aside | `Settings.split_distribution_*`, `split_sec_restate_days`, `split_legal_date_next_session` |

## Trace scenarios

1. **Corporate risk item fires:** `T1 -> E1 -> E2 -> E3 -> P0 -> D_CHG (No) -> CLK -> DB -> D_SW (Enabled) -> D_SUCC (No) -> D_ITEM (Risk item) -> SIG_RISK -> ASM -> CALL_OUT`.
2. **Corporate catalyst 5.02 (when enabled):** `DB -> D_SW (Enabled) -> D_SUCC (No) -> D_ITEM (5.02 trigger) -> SIG_CAT -> ASM -> CALL_OUT`.
3. **Items NULL, then re-versioned later:** `T1 -> E1 -> E2 -> E3 -> P0 -> D_CHG (No) -> CLK -> DB -> D_SW (Enabled) -> D_SUCC (No) -> D_ITEM (None) -> NOOP_EV` and `DB -> DIRECT` (tagged `"items not yet resolved"` until EDGAR populates `items` and the next pass appends a new version).
4. **Succession 8-K12B stored, skipped by detectors, and routed to predecessor scan:** `T1 -> ... -> DB -> D_SW -> D_SUCC (Yes) -> SKIP_SUCC` plus `E2 -> SUCC_RD -> D_REL (Owed) -> SUCC_ADM -> DB_PRED` and `DB -> DIRECT`.
5. **Charter 8-K split confirmed with Massive.com:** `T1 -> ... -> DB -> SP_SEL` (with `E2 -> SP_SEL` and `SP_CLI -> SP_SEL`) `-> SP_EXT -> SP_CO (No) -> SP_DEC (Yes, paired with MASSIVE) -> SP_CONF`.
6. **Split call-off abstains and demotes:** `DB -> SP_SEL` (with `SP_CLI -> SP_SEL`) `-> SP_EXT -> SP_CO (Yes) -> SP_UNP -> SP_REV`.
7. **Convertible-note 8-K to dilution overhang:** `E2 -> CONV_SCAN -> DB_DIL -> DIL_SIG` and `DB_DIL -> DIRECT`.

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
- Convertible-note 8-K parsing (`ingest/edgar/converts.py`) is not wired into the nightly `_ingest_one` loop; only `pipeline/seed.py` currently writes `fact_dilution`, and `discover_convert_issuance` is an on-demand library scanner tuned to standard convertible senior notes phrasing.
- Split call-off detection ignores postponements and adjournments by design, and requires a split mention near the cue in the same sentence.
- A malformed `filed` string in `submissions/CIK<10>.json` raises `ValueError` in `date.fromisoformat` inside `ingest_form8k`, rolling back only `_form8k_leg` into `leg_errors`.

## Related

- Interactive flowchart: [form-8k.html](./form-8k.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/FILINGS.md`, `docs/DETECTORS.md`, `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/CALL_LOGIC.md`, `docs/ADMIN.md`, `docs/INVARIANTS.md`
