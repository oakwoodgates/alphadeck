# Form 25 / 25-NSE and Form 15 processing flowchart

End-to-end processing of SEC delisting notifications (`25-NSE`, `25`) and deregistration forms
(`15-12B`, `15-12G`, plus `15-15D` and `15F-*` for unpriceable evidence and secondary consumers).
Unlike signal tapes, these forms are never written into a signal fact table and never feed a
`CallCard`. Instead, the machine derives stopped-tape classifications on read during each live
nightly pass from already-cached EDGAR submissions JSON, fetches Form 25 documents at most once into
the immutable `forms/` cache to verify the delisted security class, excuses expected vendor 404s,
and writes the inventory to the cron run artifact. The steward triages open rows on Admin Price Feed
Repairs, while users see derived stopped-feed status through Cockpit data flags and Track Record.
Read this companion alongside the interactive visual flowchart in
[form-25-and-15.html](./form-25-and-15.html) and the owning docs (`docs/FEED_MONITORS.md`,
`docs/ADMIN.md`, `docs/DATA_SOURCES.md`, `docs/FILINGS.md`).

## Code

| Piece | Module and symbols |
|---|---|
| Submissions enumeration and deregistration evidence | `backend/ingest/edgar/submissions.py` (`DELISTING_FORMS`, `DelistingFiling`, `delisting_filings`, `DEREGISTRATION_FORMS`, `Deregistration`, `DeregistrationEvent`, `deregistration`, `edgar_tickers`, `form4_doc_url`) |
| Form 25 immutable fetch and class parser | `backend/ingest/edgar/form25.py` (`FORM_25`, `EQUITY`, `OTHER`, `Form25Class`, `class_description`, `class_kind`, `fetch_form25_class`, `delisted_class_is_other`) |
| Cached SEC ticker map (rename guard) | `backend/securities/sec_tickers.py` (`cached_tickers_by_cik`, `cached_tickers_for_cik`), `backend/domain/price_feed_basis.py` (`BASIS_RENAME_PIN`, `is_rename_pin`) |
| Per-name ingest fact gathering | `backend/pipeline/ingest_thesis.py` (`NameResult`, `_stop_facts`, `_tape_edge`, `_held_result`, `_is_not_found`) |
| Pure recency rule and stop classifier | `backend/pipeline/tape_health.py` (`is_tape_stale`, `stale_tapes`, `classify_stop`, `is_unpriceable`, `mark_deregistered`, `mark_massive`, `StaleTape`, `StopClassification`) |
| Expected 404 excusal and acknowledgments | `backend/pipeline/price_feed.py` (`mark_acknowledged`, `expected_miss_reasons`, `excuse_expected_misses`, `ExpectedPriceMiss`) |
| Nightly pass, diff baseline, artifact, health page | `backend/pipeline/daily.py` (`_run_daily_loop`, `assess_health`), `backend/pipeline/cron_run_log.py` (`previous_stale_tapes`, `carried_inventory`, `build_run_payload`, `write_cron_run_log`) |
| Rename splice probe, auto-adopt, Massive.com reference | `backend/pipeline/rename_probe.py` (`run_rename_probe`, `run_auto_adopt`), `backend/pipeline/massive_evidence.py` (`run_massive_reference`) |
| Admin Price Feed Repairs and status | `backend/app/routers/admin_price_feed.py` (`price_repairs_out`, `adopt_successor`, `set_symbol`, `acknowledge_unpriceable`, `mark_limited_history`), `backend/app/routers/admin.py` |
| Cockpit data flags and Track Record | `backend/pipeline/data_flags.py` (`stopped_flag`, `stop_readings`, `run_reads`), `backend/app/routers/dashboards/track_record.py` (`ended_companies`) |
| Secondary Form 25 / 15 consumers | `backend/gardener/detectors.py` (`make_form25_checker`, `detect_lifecycle_events`), `backend/platform_values/stale.py` (`propose`), `backend/ingest/edgar/succession.py` (`deregistration_filings`, `succession_context`, `EXIT_FORMS`), `backend/radar/spac.py` (`KNOWN_ONLY_FORMS`) |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Fact Gathering and Enumeration"]
        T1(["Nightly live pass: pipeline/daily.py -> ingest_thesis.py"])
        E1[("Cached submissions/CIK{10}.json + company_tickers_exchange.json")]
        E2["Enumerate DELISTING_FORMS, DEREGISTRATION_FORMS, and edgar_tickers"]
        E3["Attach raw monitor facts to NameResult (tape_edge, filings, 404)"]

        T1 --> E1 --> E2 --> E3
    end

    subgraph S2["2. Recency Gate and Rename Guard"]
        D_STALE{"Price tape stale? (edge is None or asof - edge >= tape_stale_days)"}
        LIVE_SKIP["Live tape: not classified (0 Form 25 fetches)"]
        D_RENAME{"Listed under another symbol? (edgar_tickers or sec_map_tickers)"}
        OUT_RENAMED(["Classify: RENAMED (loud repair, never closed)"])
        D_EDGE{"Has stored last bar? (edge is not None)"}
        OUT_UNPRICE(["Classify: UNPRICEABLE (+ Form 15 evidence, ack check)"])

        E3 --> D_STALE
        D_STALE -- "No (fresh)" --> LIVE_SKIP
        D_STALE -- "Yes (stale)" --> D_RENAME
        D_RENAME -- "Yes (other ticker)" --> OUT_RENAMED
        D_RENAME -- "No (ours or empty)" --> D_EDGE
        D_EDGE -- "No (edge=None)" --> OUT_UNPRICE
    end

    subgraph S3["3. Proximity Window and Form 25 Class Check"]
        WIN["Filter [edge - before_days, edge + after_days] and filed <= asof, sort nearest-first"]
        D_CAND{"Next candidate in window?"}
        OUT_GAP(["Classify: PLAIN STALE GAP (loud repair)"])
        D_F25{"Is candidate Form 25 or 25-NSE?"}
        F15_COUNT["Form 15-12B / 15-12G counts directly (0 doc fetches)"]
        F25_FETCH[("Fetch & parse Form 25 (forms/{acc}/{doc} immutable cache)")]
        D_CLASS{"Form 25 class reading? (EQUITY | OTHER | Unknown)"}
        F25_OTHER["Ignore non-common class OTHER (warrants, preferred, units, notes)"]
        F25_UNK["Fail-safe Unknown: log warning with why and count"]
        OUT_CLOSED(["Classify: CLOSED (closed_at = f.filed, expected stop)"])

        D_EDGE -- "Yes (has last bar)" --> WIN --> D_CAND
        D_CAND -- "None left" --> OUT_GAP
        D_CAND -- "Next nearest" --> D_F25
        D_F25 -- "No (15-12B / 15-12G)" --> F15_COUNT --> OUT_CLOSED
        D_F25 -- "Yes (25 / 25-NSE)" --> F25_FETCH --> D_CLASS
        D_CLASS -- "OTHER" --> F25_OTHER -- "try next" --> D_CAND
        D_CLASS -- "Unknown (None)" --> F25_UNK -- "count (fail-safe)" --> OUT_CLOSED
        D_CLASS -- "EQUITY" --> OUT_CLOSED
    end

    subgraph S4["4. Nightly Effects and Run Artifact"]
        QUIET_404["Quiet path (closed or acked): off page + excuse price HTTP 404"]
        LOUD_DIFF["Loud path (renamed, unpriceable, gap): diff previous_stale_tapes"]
        ENRICH_PROBES["Post-loop (serial): mark_massive -> run_rename_probe -> run_auto_adopt"]
        ARTIFACT[("Write cron run artifact (data/cron_runs/<started>.json; never CallCard)")]
        HEALTH_PAGE(["Emit benign HealthEvent page (tape_stale_new)"])

        OUT_CLOSED --> QUIET_404 --> ARTIFACT
        OUT_UNPRICE -. "if acknowledged" .-> QUIET_404
        OUT_UNPRICE -- "if unacknowledged" --> LOUD_DIFF
        OUT_RENAMED --> LOUD_DIFF
        OUT_GAP --> LOUD_DIFF
        LOUD_DIFF --> ENRICH_PROBES --> ARTIFACT
        ARTIFACT -- "if newly stale" --> HEALTH_PAGE
    end

    subgraph S5["5. Admin Triage and Secondary Consumers"]
        ADM_PANEL["Admin Status and Price Feed Repairs (carried_inventory + live DB)"]
        ADM_ACT(["Steward writes: Adopt, Set symbol, Acknowledge, Limited history, Undo"])
        FLAGS_TR["Cockpit stopped_flag and Track Record ended_companies"]
        OTHER_CONS["Secondary consumers: Gardener, Stale Companies, Successor-CIK, SPAC Radar"]

        ARTIFACT -- "carried_inventory" --> ADM_PANEL --> ADM_ACT
        ARTIFACT -- "run_reads()" --> FLAGS_TR
        E2 -. "shared form25 / submissions" .-> OTHER_CONS
    end
```

## Data extracted

| Source document | Raw field | Derived or artifact field | Rules and notes |
|---|---|---|---|
| `submissions/CIK<10>.json` (`filings.recent`) | `form`, `filingDate`, `accessionNumber`, `primaryDocument`, `cik` | `DelistingFiling` (in memory) | Matches `DELISTING_FORMS` (`25-NSE`, `25`, `15-12B`, `15-12G`), sorted newest-first; skips blank or malformed dates. Never persisted in a signal fact table. |
| `submissions/CIK<10>.json` (`filings.recent`) | `form`, `filingDate`, `accessionNumber`, `primaryDocument`, `items` | `StaleTape.deregistered` (artifact JSON) | Newest Form 15 / 15F in `DEREGISTRATION_FORMS` (`15-12B`, `15-12G`, `15-15D`, `15F-12B`, `15F-12G`, `15F-15D`) plus 8-K-family events within `DEREGISTRATION_EVENT_DAYS` up to it (`1.03`, `2.01`, `3.03`, `5.01`, or `8-K15D5` / `8-K15D5/A`). Serializes item codes only; SEC item titles derive on read. |
| `submissions/CIK<10>.json` | `tickers` | `StaleTape.edgar_tickers` | Upper-cased current ticker tuple (`()` = none listed; `None` = unread). Checked by membership, never `tickers[0]`. |
| `company_tickers_exchange.json` (cached on disk) | `cik` to `ticker` rows | `NameResult.sec_map_tickers` | Disk-only memoized map (`cached_tickers_for_cik`); second rename-guard source checked whenever `edgar_tickers` did not already fire `RENAMED`. |
| `fact_price_eod` | `MAX(d)` | `NameResult.tape_edge` / `StaleTape.edge` | Read after the price leg and outside its `try/except`; `None` when never priced. |
| Form `25-NSE` XML (`forms/{acc}/{doc}`) | `<descriptionClassSecurity>` | `Form25Class(text, kind, why)` | Primary shape for exchange-filed `25-NSE`; unescapes HTML entities, strips tags, collapses whitespace; values longer than `_MAX_DESCRIPTION` return `None`. |
| Form `25` HTML or text (`forms/{acc}/{doc}`) | Text between `(Address...)` and `(Description of class of securities)` | `Form25Class(text, kind, why)` | Fallback shape for issuer-filed Form `25`; strips leading template residue; values longer than `_MAX_DESCRIPTION` return `None`. |
| `form25.class_kind()` | Semicolon-split leading phrases cut at `_HEAD_CUT` | `EQUITY`, `OTHER`, or `None` | Fixed order: depositary (unless preferred or debt) -> preferred, debt, warrants, rights -> units (unless partnership, limited partner, beneficial interest, or common units) -> common, ordinary, beneficial interest, capital stock -> `None`. Any `EQUITY` wins; else any `None`; only all-`OTHER` yields `OTHER`. |
| Price leg vendor 404 | `httpx.HTTPStatusError` (404) | `ExpectedPriceMiss` (artifact) | Excused from `NameResult.leg_errors` only for `closed` or `acknowledged` unpriceable rows; non-404 failures stay loud. |
| Deliberately ignored | `security_master.status` | *(never used for closed)* | Listing-presence heuristic from `parse_identity`, never a delisting verdict; neither `classify_stop` nor `track_record.ended_companies` trusts it. |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob |
|---|---|---|---|---|
| Gate | Price tape recency | `edge is None` OR `(asof - edge).days >= tape_stale_days` | Stale enters `classify_stop`; fresh skips with 0 Form 25 fetches | `Settings.tape_stale_days` |
| Classify | Rename guard (runs first) | `edgar_tickers` or `sec_map_tickers` non-empty and disjoint from `ours` (`{price_symbol}` if `system:rename-pin`, else `{ticker, price_symbol}`) | `renamed=True` (loud repair, never closed, even with a Form 25 at `edge`) | None |
| Classify | Last bar required to close | `edge is None` and not renamed | `is_unpriceable=True` (never closed by proximity); `mark_deregistered` attaches Form 15 evidence only when `edgar_tickers == ()` | None |
| Classify | Proximity window and public clock | Delisting form in `DELISTING_FORMS` with `filed <= asof` inside `[edge - before_days, edge + after_days]` | Sorted nearest to `edge` (tie goes to later filing); out-of-window forms ignored | `Settings.tape_closed_before_days`, `tape_closed_after_days` |
| Class check | Form 25 vs Form 15 scope | `f.form in FORM_25` (`25`, `25-NSE`) vs `15-12B` / `15-12G` | `15-12B` and `15-12G` count directly with 0 fetches; `25` and `25-NSE` invoke `removes_other_class` | Fixed |
| Class check | Form 25 class policy | `class_kind` returns `EQUITY`, `OTHER`, or `None` | `OTHER` skips filing and tries next window form; `EQUITY` closes; `None` prints warning with `why` and closes (fail-safe) | Fixed (invariant #3) |
| Nightly | Quiet path and 404 excusal | `StaleTape.closed` OR `StaleTape.acknowledged` (unpriceable only) | Excluded from newly-stale page; vendor HTTP 404 moves to `ExpectedPriceMiss`; nightly price fetch still runs | None |
| Nightly | Auto-adopt strict splice | `renamed` row with `price_symbol_basis == 'system:rename-pin'` passes strict splice | Adopts SEC's new ticker (`system:auto-adopt`, undoable); all other renames wait for steward Adopt (invariant #10) | None |
| Admin | Cross-class unpriced adopt | Candidate `listing_class` differs from member class (ADR vs foreign ordinary) | Needs `confirm_class=True` when `confirm`; always returns 409 when `refuse` | `Settings.price_feed_cross_class_adopt` |
| Admin | Known feed limitation | Live vendor pull returns at most `LIMITED_HISTORY_MAX_VENDOR_BARS` bars (at least 1) and reason is non-blank | Appends `price_feed_ack` (`action='limited_history'`); never quiets a stale tape or excuses a 404 | `LIMITED_HISTORY_MAX_VENDOR_BARS` |

## Trace scenarios

1. **Common-stock Form 25-NSE near stopped tape (closed):** `T1 -> E1 -> E2 -> E3 -> D_STALE (Yes) -> D_RENAME (No) -> D_EDGE (Yes) -> WIN -> D_CAND (Next) -> D_F25 (Yes) -> F25_FETCH -> D_CLASS (EQUITY) -> OUT_CLOSED -> QUIET_404 -> ARTIFACT -> ADM_PANEL / FLAGS_TR`.
2. **Warrant-only Form 25-NSE ignored (plain stale gap):** `T1 -> E1 -> E2 -> E3 -> D_STALE (Yes) -> D_RENAME (No) -> D_EDGE (Yes) -> WIN -> D_CAND (Next) -> D_F25 (Yes) -> F25_FETCH -> D_CLASS (OTHER) -> F25_OTHER -> D_CAND (None left) -> OUT_GAP -> LOUD_DIFF -> ENRICH_PROBES -> ARTIFACT -> HEALTH_PAGE / ADM_PANEL`.
3. **Form 15-12G near last bar (0 document fetches):** `T1 -> E1 -> E2 -> E3 -> D_STALE (Yes) -> D_RENAME (No) -> D_EDGE (Yes) -> WIN -> D_CAND (Next) -> D_F25 (No) -> F15_COUNT -> OUT_CLOSED -> QUIET_404 -> ARTIFACT -> ADM_PANEL`.
4. **Old Form 25 outside proximity window (plain stale gap):** `T1 -> E1 -> E2 -> E3 -> D_STALE (Yes) -> D_RENAME (No) -> D_EDGE (Yes) -> WIN -> D_CAND (None left) -> OUT_GAP -> LOUD_DIFF -> ENRICH_PROBES -> ARTIFACT -> HEALTH_PAGE / ADM_PANEL`.
5. **Unfetchable or paper Form 25 (unknown fail-safe):** `D_EDGE (Yes) -> WIN -> D_CAND (Next) -> D_F25 (Yes) -> F25_FETCH -> D_CLASS (Unknown) -> F25_UNK -> OUT_CLOSED -> QUIET_404 -> ARTIFACT`.
6. **Renamed ticker overrides Form 25 at last bar:** `T1 -> E1 -> E2 -> E3 -> D_STALE (Yes) -> D_RENAME (Yes) -> OUT_RENAMED -> LOUD_DIFF -> ENRICH_PROBES -> ARTIFACT -> HEALTH_PAGE / ADM_PANEL -> ADM_ACT`.
7. **Never-priced member with Form 15 deregistration evidence:** `T1 -> E1 -> E2 -> E3 -> D_STALE (Yes) -> D_RENAME (No) -> D_EDGE (No) -> OUT_UNPRICE -> LOUD_DIFF -> ENRICH_PROBES -> ARTIFACT -> HEALTH_PAGE / ADM_PANEL` (steward either removes the name in the basket editor or quiets it via `ADM_ACT` Acknowledge; note `mark_massive` also attaches `massive_ref` to acknowledged unpriceable rows).

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| Nightly stopped-tape classification, Form 25 class read, Massive.com reference, rename probe, artifact write, health page | Machine (cron sidecar), steward (`POST /admin/run-daily`), or operator (`python -m pipeline.daily`) | Runs on live passes (`allow_live=True`) inside `pipeline.daily.run_daily_pass`; admin trigger guarded by `require_super_admin` |
| `GET /admin/status` (Feed Freshness `_tape_out` incl. plain stale gaps; Price Feed Repairs `price_repairs_out` for closed/renamed/unpriceable) | Steward | `require_super_admin` on admin routers (`backend/app/main.py`, pinned by `tests/app/test_auth_gate.py`) |
| `/admin/price-feed/{id}/adopt`, `/set-symbol`, `/acknowledge`, `/limited-history`, `/changes/{change_id}/undo`, `/acks/{ack_id}/revoke`, `/limitations/{mark_id}/revoke` | Steward | `require_super_admin` (`backend/app/main.py`); append-only tables (`price_symbol_change`, `price_feed_ack`) with exact Undo/Revoke (WB#1) |
| Basket removal for deregistered unpriceable names | User (own workspace) or steward | Standard basket editor routes (no delete path inside Admin Price Feed Repairs) |
| Cockpit `price_feed_stopped` data flag and Track Record `ended_companies` | Any signed-in user (own workspace) | `require_user`; display and evaluation read only |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_TAPE_STALE_DAYS`, `ALPHADECK_FUND_SHARES_STALE_DAYS` | `backend/domain/settings.py` | No |
| `ALPHADECK_TAPE_CLOSED_BEFORE_DAYS`, `ALPHADECK_TAPE_CLOSED_AFTER_DAYS` | `backend/domain/settings.py` | No |
| `ALPHADECK_PRICE_FEED_CROSS_CLASS_ADOPT` | `backend/domain/settings.py` | No |
| `ALPHADECK_MASSIVE_REFERENCE_MAX_NAMES` | `backend/domain/settings.py` | Yes |
| `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_USER_AGENT` | `backend/domain/settings.py` | Yes |

## Known limits

- Only `filings.recent` (~1,000 newest filings) on the security's current CIK is walked for delisting and deregistration forms; older `filings.files[]` archive pages and predecessor CIKs are not walked for stopped-tape classification.
- `DELISTING_FORMS` in `classify_stop` includes `25-NSE`, `25`, `15-12B`, and `15-12G`; `15-15D` and foreign-issuer `15F-*` forms are covered by `submissions.DEREGISTRATION_FORMS` (unpriceable evidence, Gardener, Stale Companies), while `ingest/edgar/succession.py` defines its own `EXIT_FORMS` for succession checks.
- Form 25 class parsing (`form25.py`) reads leading phrases per `;`-separated segment. A description that leads with another class and lists common stock after a comma (`"Warrants, Common Stock"`), or a company name carrying a class word (`"Preferred Bank Common Stock"`), reads `OTHER` (erring toward the loud direction so a genuine close stays visible rather than silencing a gap).
- Because `domain/market_time.py` deliberately has no trading calendar, `tape_stale_days` counts calendar days; a rare two-session market closure adjacent to a weekend can trip a live tape for one night before clearing on the next session.
- A never-priced company (`edge is None`) can never be classified closed by proximity, even with a Form 15 on file: it remains a loud unpriceable row carrying `deregistered` evidence until the steward acknowledges it or removes it in the basket editor.
- The nightly price fetch still executes for closed and acknowledged names (costing one vendor request per name per night) so a relisted security or a vendor that starts serving bars clears itself automatically.
- Cockpit `stopped_flag` borrows today's carried nightly classification only on the live record view (`clock == "record"`, never on history views, invariant #1). Track Record `ended_companies` checks `r.closed_at <= asof and r.edge == reads[sid].since` against `flags_reader.run_reads()` without a separate `clock == "record"` gate.

## Related

- Interactive flowchart: [form-25-and-15.html](./form-25-and-15.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/FEED_MONITORS.md`, `docs/ADMIN.md`, `docs/DATA_SOURCES.md`, `docs/FILINGS.md`, `docs/STALE_COMPANIES.md`, `docs/INVARIANTS.md`
