# Side flows flowchart

> **Verified against code, 2026-12-29.** The 44 backend files this chart cites are unchanged since that check (docstrings, comments and whitespace aside).

The parts of the product beside the nightly call path that no other chart draws end to end, traced from the code: the SPAC and fund radars after their nightly scan (what a match is, attach, send to the Inbox), the Thesis Gardener, the business corpus build and its daily update, the three Saturday jobs, Playbooks, Ticker Lookup, the backtests and the repair and backfill CLIs as one group. For each: what starts it, what it reads and writes and in which tenant scope, and where its result is seen.

Only the two radar legs (nightly) and the three Saturday jobs run by themselves. The Gardener runs when someone presses its button or the operator runs its CLI; the corpus build and its `--daily` update, the backtests and every repair exist only as CLIs nothing runs. The radar scan itself is the [daily-index](./daily-index.md) chart's; triage after the Inbox is [discovery-to-basket](./discovery-to-basket.md)'s; the read behind Ticker Lookup is [views-and-decisions](./views-and-decisions.md)'s.

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [side-flows.html](./side-flows.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

The parts of the product beside the nightly call path that no other chart draws end to end. Each row reads left to right: what starts it, what it reads or decides, what it writes and in which tenant scope, and where a person sees the result. Four things start them: the nightly pass (only the two radar legs), the cron sidecar's Saturday loops (three jobs), a user's click, and the operator at a shell. The Gardener, the business corpus, the backtests and the repair CLIs are started by a person or not at all: nothing schedules them. None of these flows writes the `calls` log or feeds a call.

- Workspace rows a user's click writes: basket members (attach), `thesis_candidate` Inbox rows and alerts (Send to Inbox, the Gardener), `thesis_playbook` and `thesis_playbook_card` (Playbooks). `fact_term_mentions` is a workspace table too, but the Saturday job writes it, not a click.
- Shared data rows: `fact_security_lifecycle` (the Gardener), `security_business_profile` and `security_business_chunk` (the corpus), the company list, `vendor_share_reading`, and whatever a repair CLI rewrites, journaled in `data_repair`.
- Files outside the database: the backtest store, the master-refresh, term-mentions and vendor-sweep run records, the repair provenance under `data/repairs`.
- Run by themselves: The two radar legs (nightly) and the three Saturday jobs; nothing else here is scheduled
- Exist only as a CLI nothing runs: The corpus build and its `--daily` update, the Gardener's all-cards pass, the backtests, every repair and backfill
- Write shared data on a user's click: The Gardener button (`fact_security_lifecycle`)
- Write nothing: The fund and IPO matches (derived on read), Ticker Lookup, the `/backtest` routes
- Invariants: #2 Every feature attaches to a thesis, #3 Deterministic triggers, #4 Deferential on the thesis, #7 Inverse loudness, #10 Model recommends; person decides, #11 Exact allowlist, #12 Two tenant scopes, WB#1 Reversibility

## Path

- **1. Four ways a side flow starts** (pipeline/daily.py · scripts/daily_cron.sh · the app's routes · a shell)
  - `T_NIGHT` The Radar Legs: The only flows here the nightly runs: the SPAC and fund radar legs, fail-open at the end of a live pass.
  - `T_CLICK` A Signed-in User: Attach, Send to Inbox, Check Gardener, a playbook edit and Ticker Lookup run on a click, in the caller's workspace.
  - `T_SAT` The Saturday Loops: Three background loops of the cron sidecar, each on its own day and time (defaults Saturday 09:00, 10:00 and 12:00 in the container's time zone), each fail-open and each with its own off switch.
  - `T_CLI` A CLI Nothing Runs: The corpus build and its daily update, the Gardener over every card, the backtests and every repair or backfill run only when the operator types them.
- **2. After the radars' scan: what a match is, attach, send to Inbox** (radar/spac.py · radar/fund_match.py · radar/ipos.py · app/routers/radar.py · app/routers/fund_radar.py)
  - `RS_START` A Deal Filing Arrives: A shell's deal-announcement filing (a merger form, or an 8-K with item 1.01) in tonight's window is matched against the live cards' term sets.
  - `RS_MATCH` A Term Hit in the Filing: At least one of a card's terms (SIGNAL or BROAD) found in the filing's full submission text at word boundaries; an acronym matches case-sensitively, a phrase case-insensitively.
  - `RS_STORE` fact_spac_match: One row per card and filing in the card's own workspace, appended only when the matched terms changed.
  - `RS_SEEN` The SPAC Tape: Each shell filing with its deal state (derived on read over the full history), the cards it matched with their terms, and which cards already hold it or have it in the Inbox.
  - `RF_START` A Screen Asks: Fund and IPO matches are computed when a screen asks, from stored facts and the caller's live cards; nothing is stored per card and no SEC request is made.
  - `RF_FUND` Theme Read or Name Read: The fund's name holds one of the card's terms (signal or broad: fund names are short), or names one of the card's companies by ticker or cleaned company name, with stricter rules for short tickers.
  - `RF_IPO` A Term Hit in the S-1: A stored S-1 or F-1 from an issuer with no prior annual or quarterly report, not a shell or a fund, whose business text holds one of the card's terms.
  - `RF_SEEN` Funds, New IPOs, the Cockpit Line: The Fund launches and New IPOs tabs list each match with its card and terms; the Cockpit's fund line shows one card's matches as of its night, hidden when there are none.
  - `RA_CLICK` Add to a Card: The user adds a matched name straight to a card's basket.
  - `RA_SPAC` Listed Company Only: The CIK must have a master row (422 otherwise) with a listed ticker (422).
  - `RA_FUND` Plain User or Steward: A plain user may attach only a fund already in the company list as a fund (404 otherwise); a steward's attach may create the master row.
  - `RA_WRITE` Basket, Then the Data Load: The card's basket (and, for a SPAC, its `thesis_candidate` row set to voting); an exclusion of that name on the card is cleared; after the commit the new name's data load starts, the fast lane or the onboarding queue.
  - `RI_CLICK` Queue for Triage: The user queues a SPAC deal, a New IPO or a fund launch into one card's Build Studio Inbox without touching the basket.
  - `RI_WRITE` An Inbox Candidate: A `thesis_candidate` row in `inbox`, or `unresolved` when no master row matches the CIK or ticker, with its badge and tier:
  - `RI_UNDO` Strip This Source: While the row is still in the Inbox, removes only this radar's source and badge; the row itself is deleted only when no other source (discovery, the Gardener) remains.
  - `RI_SEEN` Triage Takes Over: The row waits, unseen, in the card's Build Studio Inbox and its count; triage from there is the `discovery-to-basket` chart's.
- **3. The Thesis Gardener: four checks, a button and a CLI** (pipeline/gardener.py · gardener/detectors.py · POST /build/theses/{id}/gardener-check · radar/lifecycle.py)
  - `GD_START` Check Gardener: The Build Studio button runs it for one card, cache-only, and writes.
  - `GD_LIFE` Lifecycle Events: From each member's submissions: an 8-K item 1.03 bankruptcy, a merger close (item 5.01, or 2.01 with no active ticker), a Form 25 delisting of the common, a Form 15 with no active ticker.
  - `GD_DROP` 10-K Mention Drop: A member whose prior annual business section held one of the card's SIGNAL terms and whose latest holds none, read from the two newest annual profiles in the corpus.
  - `GD_ENT` New Entrants and IPOs: A corpus profile from the last 7 days whose business text holds a SIGNAL term of the card (card-wide or link-scoped), for a company not yet on the card in any state.
  - `GD_RAD` Radar Matches to the Inbox: The last 7 days' fund launches that match the card and SPAC matches stored for it, for companies not yet on the card.
  - `GD_WRITE` Shared Fact, Workspace Alerts: A lifecycle event appends `fact_security_lifecycle` under the data tenant (shared) through the scope-checked writer; an event already recorded is skipped.
  - `GD_SEEN` Alerts and Badges: Build Studio shows each member's alert and mention drop and each new row's badge; the Radar page's Lifecycle tab rolls them up across the workspace's live cards.
  - `GD_SCHED` Runs Only When Asked: No schedule runs it: a card is gardened only when someone presses the button or the operator runs the CLI.
- **4. The business corpus build and its daily update** (pipeline/business_corpus.py · corpus/extract_sections.py · corpus/embedder.py)
  - `CO_START` Build or Update the Corpus: `--backfill` reads every active US company on the master; `--daily` reads only the companies the daily index shows filing an annual report or an S-1/F-1 in the last `--days`; `--embed-only` fills missing vectors.
  - `CO_READ` Extract the Business Section: The company's newest annual report or registration: the business section and the segment note, cut deterministically and chunked.
  - `CO_WRITE` Profiles and Chunks: One profile per company and filing, its chunks replaced, under the data tenant, one commit per company.
  - `CO_SEEN` Discovery, Gardener, IPOs, Purity: Discovery's corpus net, the Gardener's entrant and mention-drop checks, the New IPOs tab and the estimated purity read it.
- **5. The Saturday jobs: company list, term mentions, vendor share sweep** (scripts/daily_cron.sh · pipeline/populate_master.py · pipeline/term_mentions.py · pipeline/vendor_share_check.py)
  - `MR_START` Company-list Refresh: Refuses (exit 75) inside the nightly window, beside a pass or another refresh; holds its own lock.
  - `MR_READ` SEC's Company and Fund Files: SEC's current company ticker file and the fund list, planned against the master: new companies, renames, new classes, the primary flags.
  - `MR_WRITE` The Master, in Place: `security_master` (a rename updated in place, so every fact stays attached), `security_ticker_history`, and a run record with any conflict under `data/master_runs`.
  - `MR_SEEN` Company-list Card: The Admin Overview's company-list line and its conflicts, each with a steward action and its inverse; a failed or stale run on the Issues tab.
  - `TM_START` Term-mentions Count: Runs once per workspace, refuses in the window or beside a pass, and stops between terms when a pass starts.
  - `TM_READ` One Count per Term and Month: Each live card's SIGNAL terms, counted on EDGAR full-text search for the current month and the one before, plus any month missing for a newly added term.
  - `TM_WRITE` fact_term_mentions: Append-only rows under each card's own workspace, one transaction per term, and a run artifact under `data/term_mentions`.
  - `TM_SEEN` Narrative Adoption Curve: The Narrative Adoption Curve dashboard, and the adoption slope on two others.
  - `VS_START` Vendor Share Sweep: Bounded at 8 hours; refuses in the nightly window and checks it before every read; takes no lock; stops after three failed reads in a row.
  - `VS_READ` The Vendor's Share Count: Massive.com's count for every company with a count shown or in the steward's share-count queue, the queue first; then one EDGAR search for each differing number.
  - `VS_WRITE` vendor_share_reading: One reading per company and day, and the filing search's result; a CSV under `data/vendor_share_check`.
  - `VS_SEEN` Evidence Beside the Count: The steward's share-count queue shows the reading next to the count shown and the waiting candidate; the steward decides.
- **6. Playbooks and Ticker Lookup** (app/routers/playbooks.py · repositories/playbook_repo.py · app/routers/dashboards/ticker_lookup.py)
  - `PB_START` Group Sibling Cards: A user creates a playbook, orders its cards, edits or archives it; or spins a growing link of a card out into a new sibling card linked into a playbook (Build Studio).
  - `PB_READ` Cards, Calls, Returns, Inbox: The list reads each card's recorded call in effect; the detail recomputes each card's live call, and adds split-adjusted 1W and 1M returns, Inbox counts and the cards' catalysts.
  - `PB_WRITE` thesis_playbook: `thesis_playbook` and its ordered `thesis_playbook_card` rows (replaced whole on an edit); a spin-out also writes the new card and moves the link's members and terms.
  - `PB_SEEN` The Rotation Strip: The cards in rotation order with their calls and returns, the combined universe, ETF sleeves and catalyst calendar; the Radar page's playbook filter.
  - `TL_START` Ticker Lookup: A user types any ticker (a former one with `former=true`); the exact master match resolves it, else 404.
  - `TL_READ` What the Platform Holds: Identity and approximate cap, the cards it sits on and its place there from the record, a year of triggers, its tape, filings, catalysts, meters, shared values and the user's decisions.
  - `TL_WRITE` Display Only: It gathers figures other screens compute; it makes no number, ranks or screens nothing, and writes nothing.
  - `TL_SEEN` The Ticker Lookup Page: The per-name page under Dashboards, with its indicator and price-window reads.
- **7. Backtests and the repair and backfill CLIs** (backtest/run.py · app/routers/backtest.py · pipeline/run_lock.py · repositories/data_repair_repo.py)
  - `BT_START` Run a Backtest: The operator or a developer runs it with the `.[replay]` extra; a moved dial needs a stated hypothesis and decision rule.
  - `BT_READ` Export, Then Replay: Exports the facts from the database `DATABASE_URL` names into a frozen point-in-time mirror, then replays the call logic over it, scores the episodes and draws the nulls.
  - `BT_WRITE` The Backtest Store: A new directory per run (manifest, episodes, outcomes, metrics, the mirror) and a summary row in the registry file, `index.json`.
  - `BT_SEEN` Runs and Sweep Curves: The steward's `/backtest` page reads the store's JSON only and writes nothing.
  - `RP_START` A Repair or Backfill: The operator runs one by hand, after a backup, to rewrite rows stored before a fix or fill history the nightly missed.
  - `RP_LOCK` Dry Run, Then the Repair Lock: A dry run by default; the write option takes the call-of-record lock, then the fact-writer gate.
  - `RP_WRITE` The Repair and Its Journal: The tool's own rows, then one append-only `data_repair` row (tool, counts, rows changed, a deletes flag, a provenance path), most with a file under `data/repairs`.
  - `RP_SEEN` A Repair Trial, a Cleared Flag: No route lists the journal.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| SPAC match | A deal-class filing whose full text holds one of the card's terms | A `fact_spac_match` row; a page if the shell just moved into announced | `RS_MATCH` |
| Fund match | Fund name holds a card term, or names a card company | Shown on the tab and the Cockpit line | `RF_FUND` |
| SPAC attach refused | No master row, or no listed ticker | 422, nothing written | `RA_SPAC` |
| Fund attach by a plain user | Symbol is not already a fund in the company list | 404, nothing written | `RA_FUND` |
| Company cap | The add would pass the workspace's company cap | 409, nothing added | `RA_SPAC` |
| Form 25 of another class | The Form 25 removed warrants, notes or another class; or uncached on a listed company in cache-only mode | No lifecycle event | `GD_LIFE` |
| Mention drop | Prior annual section held a SIGNAL term, latest holds none | Mention-drop alert on the member | `GD_DROP` |
| Unchanged profile | Same accession and extract status as stored | Skipped before embedding | `CO_READ` |
| Term mentions skip | `--weekly` on a workspace with no stored rows | Skipped until the operator backfills it | `TM_START` |
| Repair lock held | A pass, another repair or busy company writers | Exit 75, nothing written | `RP_LOCK` |

## Scenarios

1. A Deal Filing Matches a Card and the User Attaches It: `T_NIGHT [radar legs] -> RS_START -> RS_MATCH [a hit] -> RS_STORE -> RS_SEEN [click] -> RA_CLICK -> RA_SPAC -> RA_WRITE`
2. A New Fund Fits a Card and Goes to the Inbox: `T_CLICK -> RF_START -> RF_FUND -> RF_SEEN -> RI_CLICK -> RI_WRITE [undo] -> RI_UNDO -> RI_SEEN`
3. A User Presses Check Gardener: `T_CLICK -> GD_START -> GD_LIFE -> GD_DROP -> GD_ENT -> GD_RAD -> GD_WRITE -> GD_SEEN -> GD_SCHED`
4. Nobody Runs the Corpus Update: `T_CLI -> CO_START -> CO_READ [--apply] -> CO_WRITE -> CO_SEEN`
5. A Saturday Runs Its Three Jobs: `T_SAT [Saturday] -> MR_START -> MR_READ -> MR_WRITE -> MR_SEEN -> TM_START -> TM_READ -> TM_WRITE -> TM_SEEN -> VS_START -> VS_READ -> VS_WRITE -> VS_SEEN`
6. The Operator Runs a Repair: `T_CLI -> RP_START -> RP_LOCK [write] -> RP_WRITE -> RP_SEEN`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| SPAC match and tape | `backend/radar/spac.py, matcher.py, repo.py` | `_match_events, match_term_set, record_match_if_changed, latest_matches` | `RS_MATCH` |
| Fund and IPO matches | `backend/radar/fund_match.py, fund_cards.py, ipos.py` | `match_launches, card_inputs, read_new_ipos` | `RF_FUND` |
| Radar routes | `backend/app/routers/radar.py, fund_radar.py` | `spac_tape, spac_attach, spac_detach, radar_send_to_inbox, radar_remove_from_inbox, lifecycle_alerts, fund_tape, fund_launches, fund_attach, fund_detach` | `RA_CLICK` |
| The Gardener | `backend/pipeline/gardener.py, backend/gardener/detectors.py` | `run_gardener, detect_lifecycle_events, detect_mention_drop, detect_new_entrants_from_profiles, detect_radar_matches` | `GD_START` |
| The Gardener button and its readers | `backend/app/routers/build_studio.py, backend/radar/lifecycle.py` | `run_gardener_check, read_lifecycle_alerts` | `GD_SEEN` |
| The business corpus | `backend/pipeline/business_corpus.py, backend/corpus/extract_sections.py, embedder.py, search.py` | `run_corpus_ingest, extract_profile_for_cik, get_embedder, hybrid_search` | `CO_START` |
| The Saturday jobs | `backend/pipeline/populate_master.py, term_mentions.py, vendor_share_check.py` | `run, main` | `MR_START` |
| The Saturday loops | `backend/scripts/daily_cron.sh` | `master_refresh_loop, term_mentions_loop, vendor_share_check_loop, note_step` | `T_SAT` |
| Playbooks | `backend/app/routers/playbooks.py, backend/repositories/playbook_repo.py` | `list_playbooks, get_playbook_detail, create_playbook, update_playbook, archive_playbook, set_playbook_cards, spin_out_link_to_card` | `PB_START` |
| Ticker Lookup | `backend/app/routers/dashboards/ticker_lookup.py` | `ticker_lookup_resolve, ticker_lookup` | `TL_START` |
| Backtests | `backend/backtest/run.py, store.py, artifact.py, backend/app/routers/backtest.py` | `execute, DEFAULT_ROOT, store_exists, list_runs, read_run, read_sweep` | `BT_START` |
| The repair contract | `backend/pipeline/run_lock.py, backend/repositories/data_repair_repo.py, backend/editions/cut.py` | `repair_lock_or_exit, acquire_repair_lock, journal, pending, detect` | `RP_LOCK` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| `POST /radar/spac/attach`, `/detach`, `POST /radar/send-to-inbox`, `/remove-from-inbox`, `POST /radar/funds/attach`, `/detach` | Any signed-in user, own workspace (a steward's fund attach may create a master row) | `require_user`, `get_workspace`, `workspace_caps.check` |
| `POST /build/theses/{thesis_id}/gardener-check` | Any signed-in user, own card | `require_user`, `get_thesis_or_404`; no allowance charge |
| `/playbooks` routes, `POST /build/theses/{thesis_id}/spin-out` | Any signed-in user, own workspace | `require_user`, `get_workspace` |
| Ticker Lookup routes | Any signed-in user | `require_user`, `get_workspace` |
| `GET /backtest/runs`, `/runs/{run_id}`, `/sweeps`, `/sweep` | Steward | `require_super_admin` on the router |
| The three Saturday jobs | The cron sidecar; the operator by hand | `scripts/daily_cron.sh` loops; each job's own window and lock refusal |
| `pipeline.gardener`, `pipeline.business_corpus`, `backtest.*`, the repair and backfill CLIs | Operator (shell) | Shell access; dry run by default except where the `data-repair` skill says otherwise |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_MASTER_REFRESH`, `_DOW`, `_AT`, `_TIMEOUT_S` | `backend/scripts/daily_cron.sh` | Yes (cron) |
| `ALPHADECK_TERM_MENTIONS`, `_DOW`, `_AT`, `_TIMEOUT_S` | `backend/scripts/daily_cron.sh` | Yes (cron) |
| `ALPHADECK_VENDOR_SHARE_CHECK`, `_DOW`, `_AT`, `_TIMEOUT_S` | `backend/scripts/daily_cron.sh` | Yes (cron) |
| `MASSIVE_API_KEY` | `domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_EMBEDDING_PROVIDER`, `VOYAGE_API_KEY` | `corpus/embedder.py` (read from the environment) | Yes (backend, cron) |
| `repair_lock_wait_s` | `domain/settings.py` | No |

## Known limits

- Nothing schedules the Gardener: a card is gardened only when someone presses Check Gardener (cache-only) or the operator runs `pipeline.gardener`.
- Nothing schedules the corpus: `pipeline.business_corpus --daily` is hand-run, so the corpus that discovery (its corpus net and estimated purity), the Gardener and the New IPOs tab read is as old as its last run.
- The Gardener button lets any signed-in user append shared `fact_security_lifecycle` rows, which every workspace holding the company then sees on its Lifecycle tab.
- A Gardener lifecycle alert lands only on a basket member that already has a `thesis_candidate` row; for a member with none the shared event is stored and the alert is not.
- `pipeline.term_mentions --weekly` skips a workspace with no stored rows, so a new workspace's cards are never counted until the operator backfills that workspace.
- Send to Inbox stores the matched terms the request carries rather than re-deriving them from the stored match.
- No route or page lists the `data_repair` journal; a repair is seen only through the editions repair trial, the call cache token and, for a split repair, a cleared data flag.

## Acceptance questions

1. What is a SPAC radar match, where is it stored and in which scope, and what does Attach write?
2. A user sends a new fund launch to a card's Inbox, then removes it. What is written, and when is the row deleted?
3. What does the Thesis Gardener check, what does it write to which tenant scope, and does anything run it on a schedule?
4. Who keeps the business corpus current, and which screens go stale when nobody does?
5. Which jobs run on Saturday, what does each write, and where does a failed run show?
6. What does a backtest read and write, and can it ever reach the `calls` log?

## Related

- Interactive flowchart: [side-flows.html](./side-flows.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- The radar scan and storage: [daily-index.md](./daily-index.md); the Inbox and triage: [discovery-to-basket.md](./discovery-to-basket.md); a basket add's data load: [onboarding.md](./onboarding.md)
- The company list: [sec-ticker-files.md](./sec-ticker-files.md); term mentions and the vendor filing search: [sec-efts.md](./sec-efts.md); the share-count queue: [platform-values.md](./platform-values.md); the sidecar's schedules: [nightly-pass.md](./nightly-pass.md)
- Ticker Lookup and the dashboards' cache: [views-and-decisions.md](./views-and-decisions.md); the repair trial: [editions.md](./editions.md)
- Owning repo docs: `docs/BUILD_STUDIO.md`, `docs/FUND_RADAR.md`, `docs/CRON_SIDECAR.md`, `docs/BACKTEST.md`, `docs/CLI.md`
