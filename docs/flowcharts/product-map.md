# Product map

> **Code changed since last check** (verified 2026-12-30). Changed since then: `backend/calls/assembler.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

Read this first. It is the whole product in the order data moves, one line per box, each naming the chart that owns its detail. Read the map, then the stage chart a box names, then a filing type's chart. Each stage says who starts it and which stores it reads and writes. The interactive map is [product-map.html](./product-map.html); the hub is [index.html](./index.html).

Generated from the data block in [product-map.html](./product-map.html): edit the data, never this file (README, "Editing a chart").

## Overview

Alpha Deck end to end. A user seeds a thesis and runs discovery; the names it finds land in the Inbox, where the user triages them into a basket. A basket add starts loading each new company's history. Every session night the nightly pass refreshes each card's companies from SEC and Massive.com, assembles the card's call from the stored facts, appends it to the `calls` log when it changed and pushes the move. After the loop the monitors raise data problems to Admin, and late in the night the extractor reads share counts and cash and burn for the steward to curate: display only, no call reads them. The user reads the Board, a card and the dashboards and logs decisions; the Scoreboard computes from the `calls` log or an edition, which the cron cuts after the pass. Sign-in and the two tenant scopes sit under all of it. Each band below is one stage, top to bottom in that order; its header says who starts it and which stores it reads and writes, and each box's "open" link goes to the chart that owns its detail.

- DATA (shared, the feed writes it): `security_master`, every `fact_*` table, the split list, `security_onboarding`, the platform values.
- WORKSPACE (one per user): the card and its terms, `thesis_candidate`, the basket, the append-only `calls` log, `operator_decision`, the editions store.
- Invariants: #1 No lookahead, #3 Deterministic triggers, #5 Advisory only, #7 Inverse loudness, #9 Recall is sacred, #10 Model recommends; person decides, #11 Exact allowlist, #12 Two tenant scopes

## Path

- **1. Seed a thesis**
  - Starts: user click (Build Studio). Reads: `security_master`, SEC full-text search. Writes: the card, its links, `thesis_term` (WORKSPACE).
  - `BLUEPRINT` Draft a Blueprint: The user gives a narrative, anchor tickers and ETFs; a model drafts the value-chain links and terms, which the user edits. Chart: [discovery-to-basket](./discovery-to-basket.md).
  - `PROBE` Probe each term: Each term is probed once against SEC full-text search, so the user keeps, demotes or drops it on evidence. Chart: [sec-efts](./sec-efts.md).
  - `COMMIT` Commit the card: The edited Blueprint is written in one transaction. Chart: [discovery-to-basket](./discovery-to-basket.md).
  - `ST_SEED` The card and its terms: The card, its value-chain links, its term set and the anchors as first members, in the user's workspace. Chart: [discovery-to-basket](./discovery-to-basket.md).
- **2. Discover: the five nets**
  - Starts: user click, then a background job. Reads: SEC, stored filing text, N-PORT, radar matches, `security_master`. Writes: `thesis_candidate` (WORKSPACE).
  - `DISC` Start a discovery run: The user starts discovery over the card's terms; it runs as a background job under a slot check and the daily allowance. Chart: [discovery-to-basket](./discovery-to-basket.md).
  - `NETS` Run the five nets: Five nets over-include: full-text search over every term, a search of stored business text per link, the card's ETF holdings, SPAC and fund-launch radar matches, and a model's tail-sweep for missing names. Chart: [discovery-to-basket](./discovery-to-basket.md).
  - `BIND` Exact bind to the master: Every name binds by exact CIK or ticker to a `security_master` row, or it does not bind. Chart: [discovery-to-basket](./discovery-to-basket.md).
  - `SCREEN` Tier and screen: Each bound name gets a tier from its identity, and a model screens the top names against their filings. Chart: [discovery-to-basket](./discovery-to-basket.md).
  - `ST_CAND` Candidates: One row per name the run found for the card: `inbox` when bound, `unresolved` when not. Chart: [discovery-to-basket](./discovery-to-basket.md).
  - `EFTS` Full-text search: SEC full-text search over every term of the card; each filer binds by its CIK. Chart: [sec-efts](./sec-efts.md).
  - `NPORT` The card's ETF holdings: For each ETF on the card, its N-PORT holdings for the newest report period, mapped to the master by CUSIP. Chart: [form-nport](./form-nport.md).
  - `RADARS` SPAC and fund radars: SPAC deal matches and fund launches the radars already stored from SEC's daily index, bound by exact CIK or ticker. Chart: [daily-index](./daily-index.md).
- **3. Surface and triage**
  - Starts: user click. Reads: `thesis_candidate`, DATA facts. Writes: `basket_member`, `thesis_exclusion` (WORKSPACE).
  - `INBOX` The Inbox: Every candidate joined to its identity, price, liquidity, shares, cash and the model's screen, grouped by tier. Chart: [discovery-to-basket](./discovery-to-basket.md).
  - `READS` Per-name reads: Reads on one name before placing it: revenue purity from its filing (a fact only when the user confirms it), business type, and the Gardener's check of the card. Chart: [discovery-to-basket](./discovery-to-basket.md).
  - `TRIAGE` Triage each name: The user moves each name: `voting` or `silent` places it on the basket, `excluded` and `retired` keep it visible off the basket. Chart: [discovery-to-basket](./discovery-to-basket.md).
  - `ST_BASKET` The basket: The card's members and exclusions, written in the same transaction as the candidate's move. Chart: [discovery-to-basket](./discovery-to-basket.md).
- **4. Onboard new members**
  - Starts: the basket add; the cron's job every 30 min. Reads: SEC filings, price bars. Writes: `security_onboarding`, `fact_*` (DATA).
  - `ADD` Start the member load: Every write that adds companies to a card hands the new ids to the member load after its own commit. Chart: [onboarding](./onboarding.md).
  - `LANE` Fast lane or the job?: Names no other live card holds are queued. Chart: [onboarding](./onboarding.md).
  - `FAST` Fast lane ingest: A background ingest of just the new names, cache first, marking each name done when its filing legs succeed. Chart: [onboarding](./onboarding.md).
  - `JOB` Staged onboarding job: The cron sidecar's job, outside the nightly window: split history first, then each queued name's legs with a checkpoint after each. Chart: [onboarding](./onboarding.md).
  - `ST_ONB` Load state and history: One load row per company (`queued` to `done`) and the facts its legs append. Chart: [onboarding](./onboarding.md).
- **5. The nightly pass**
  - Starts: the nightly (cron sidecar, session nights). Reads: SEC, Massive.com, every card. Writes: `fact_*` (DATA), `calls` (WORKSPACE).
  - `NIGHT` A night starts: The cron sidecar starts the pass at its run time on each session night (a steward's Run Now runs the same pass); it takes the call-of-record lock and writes a start artifact. Chart: [nightly-pass](./nightly-pass.md).
  - `PRE` Shared inputs: Once per night before any card: the Form 4/A sweep, the split-reference read, tonight's grouped bars and the benchmark tape. Chart: [nightly-pass](./nightly-pass.md).
  - `LOOP` Ingest, then the call: For each card: refresh its companies' facts, then assemble, record and push its call. Chart: [nightly-pass](./nightly-pass.md).
  - `PRICE` Price bars: End-of-day bars, fetched, settled and split-adjusted per company. Chart: [price-data](./price-data.md).
  - `SUBS` Submissions JSON: Each company's filing index, read once per pass; the filing legs below read their filings from it. Chart: [submissions-json](./submissions-json.md).
  - `F4` Form 4 and 4/A: Insider transactions, amendments linked to their originals. Chart: [form-4-and-4a](./form-4-and-4a.md).
  - `F8K` Form 8-K: Corporate events by item code, and splits from the filing text. Chart: [form-8k](./form-8k.md).
  - `F13` Schedule 13D and 13G: Beneficial-ownership stakes, dated on the public clock. Chart: [schedule-13d-13g](./schedule-13d-13g.md).
  - `XBRL` Companyfacts XBRL: Fundamentals, refreshed after the card's ingest only for companies with a new filing. Chart: [companyfacts-xbrl](./companyfacts-xbrl.md).
  - `ST_FACTS` Shared facts: Every leg appends; nothing is updated in place. Chart: [nightly-pass](./nightly-pass.md).
  - `CALL` Assemble the call: The card's facts as of tonight run through every registered detector; a pure assembler composes them into the card's call. Chart: [call-assembly](./call-assembly.md).
  - `KEYS` Verdict, grades, exit_by: A name arms when a conviction key and a confirmation key agree and no risk vetoes it; grades and `exit_by` follow. Chart: [breakout-to-call](./breakout-to-call.md).
  - `RECORD` Record if changed: The call is appended only when it differs in substance from the latest call of record. Chart: [record-and-push](./record-and-push.md).
  - `ST_CALLS` The calls log: The record: one row per changed call. Chart: [record-and-push](./record-and-push.md).
  - `PUSH` Push the move: The move goes to the card's workspace destinations; loud only when a name arms. Chart: [record-and-push](./record-and-push.md).
- **6. After the loop: monitors**
  - Starts: the nightly, after the last card. Reads: stored facts, Massive.com. Writes: the run artifact; Admin reads it.
  - `TAPE` Why a tape stopped: Delisting and deregistration notices from the cached filing index classify a stopped price tape. Chart: [form-25-and-15](./form-25-and-15.md).
  - `MON` Post-loop scans: Scans over the stored data: split basis, missing closes, the tape cross-check, renames and successor CIKs, held insider rows. Chart: [monitors-to-admin](./monitors-to-admin.md).
  - `AUDIT` Self-audit: The pass checks its own work through a read-only connection, then finishes the run artifact and pages on a problem. Chart: [monitors-to-admin](./monitors-to-admin.md).
  - `ST_RUN` Run artifact: The night's artifact with every card's result, the monitors and the audit; Admin derives its issues from it. Chart: [nightly-pass](./nightly-pass.md).
  - `ADMIN` Admin blocks: Each finding shows in an Admin block; the steward's click repairs or acknowledges it, and it clears when the next pass no longer finds it. Chart: [monitors-to-admin](./monitors-to-admin.md).
- **7. Late: platform values**
  - Starts: the nightly's late steps; a steward click. Reads: cached periodic filings. Writes: `fact_shares_outstanding`, `fact_cash_burn` (DATA).
  - `PERIODIC` Periodic filings: The deterministic extractor reads share counts, cash and burn from the periodic filings. Chart: [periodic-filings](./periodic-filings.md).
  - `EXTRACT` Extract platform values: Late in the pass, after every call of record is committed and after the monitors, the self-audit and the radars, the extractor runs on the companies whose filings changed. Chart: [platform-values](./platform-values.md).
  - `SETTLE` Settle or queue: A clean value is applied as `auto`; a flagged reading, a held basis or a pinned company's newer filing becomes a candidate for the steward. Chart: [platform-values](./platform-values.md).
  - `STEWARD` Curate the queue: The steward works a queue of candidates, users' value flags and audit findings; each click appends a row. Chart: [platform-values](./platform-values.md).
  - `ST_VALUES` Platform values: One shown share count and cash-and-burn per company, for everyone. Chart: [platform-values](./platform-values.md).
- **8. Read and decide**
  - Starts: user click, any time. Reads: `calls`, live assembly, DATA facts. Writes: `operator_decision` (WORKSPACE).
  - `BOARD` The Board: The workspace's cards, each placed by its call. Chart: [views-and-decisions](./views-and-decisions.md).
  - `CARD` A card's call: Tonight's call is assembled live (cached); a past night reads the record in effect. Chart: [views-and-decisions](./views-and-decisions.md).
  - `DECIDE` Log a decision: The user logs what they did with the call. Chart: [views-and-decisions](./views-and-decisions.md).
  - `ST_DEC` Decisions: The user's decision log, beside the calls it answered. Chart: [views-and-decisions](./views-and-decisions.md).
  - `DASH` Dashboards, Ticker Lookup: Cross-card dashboards computed over the record and cached per workspace; Ticker Lookup reads any one company. Chart: [views-and-decisions](./views-and-decisions.md).
  - `MCP` MCP agent tools: The agent tools read the same routes the screens do, as the signed-in user, read-only. Chart: [views-and-decisions](./views-and-decisions.md).
- **9. Score**
  - Starts: the cron after the pass; user opens the Scoreboard. Reads: `calls`, `operator_decision`, prices. Writes: the editions store (WORKSPACE).
  - `EDITION` Editions nightly: After a finished live pass and the backup, the job appends tonight's page to the current edition and cuts a new one when the rules changed the record's substance. Chart: [editions](./editions.md).
  - `ST_ED` The editions store: Frozen re-runs of the call rules over the workspace's history. Chart: [editions](./editions.md).
  - `SB` The Scoreboard: Computed on every read, never stored: from the `calls` log (Edition 0) or a stored edition. Chart: [scoreboard](./scoreboard.md).
  - `SB_CALC` Episodes and metrics: Arm episodes scored to `exit_by`, seven metrics each gated at n >= 10, decisions beside them, the Track Record by cap tier. Chart: [scoreboard](./scoreboard.md).
- **Under it all: sign-in and scopes**
  - Starts: every request. Reads: users, sessions, tokens. Writes: sessions, allowance use.
  - `SIGNIN` Sign-in and the gate: Every request is tied to one person by a session, a personal token, an OAuth token or the system token. Chart: [sign-in-and-workspaces](./sign-in-and-workspaces.md).
  - `WS` The caller's workspace: Every workspace read names the caller's workspace; another workspace's card answers like an unknown id. Chart: [sign-in-and-workspaces](./sign-in-and-workspaces.md).
  - `SCOPES` DATA and WORKSPACE: DATA is the one shared tenant the feed writes; WORKSPACE is one per user. Chart: [sign-in-and-workspaces](./sign-in-and-workspaces.md).
  - `ALLOW` Roles and allowances: A plain user and the steward; costly actions spend a daily allowance the steward is exempt from. Chart: [sign-in-and-workspaces](./sign-in-and-workspaces.md).
- **Beside it: side flows**
  - Starts: weekly cron jobs, the nightly, user and operator. Reads: SEC ticker files, daily index, full-text search. Writes: `security_master`, radar facts.
  - `SIDE` Side flows: Everything beside the main path: the radars, the Gardener, the weekly jobs, Playbooks and backtests. Chart: [side-flows](./side-flows.md).
  - `MASTER` Company list refresh: SEC's company files onto the master each week (Saturday morning by default, never inside the nightly window); a rename updates the company's row in place. Chart: [sec-ticker-files](./sec-ticker-files.md).
  - `ST_MASTER` The company master: The exact allowlist every bind reads: anchors, discovery and triage resolve against it. Chart: [sec-ticker-files](./sec-ticker-files.md).
  - `RADARS_NIGHT` SPAC and fund radars: Late steps of the nightly scan SEC's daily index for SPAC events and fund launches; discovery's Net 4 reads what they store. Chart: [daily-index](./daily-index.md).
  - `TERMWEEK` Term-mentions count: One full-text count per card signal term each week, for the card's term trend. Chart: [sec-efts](./sec-efts.md).

## Scenarios

1. A Name From Discovery to Its First Call: `BLUEPRINT -> PROBE -> COMMIT [one transaction] -> ST_SEED [the card and its terms] -> DISC -> EFTS -> NETS -> BIND -> SCREEN [inbox or unresolved] -> ST_CAND [candidates] -> INBOX -> READS -> TRIAGE [voting or silent] -> ST_BASKET [a basket add] -> ADD -> LANE -> FAST [legs done] -> ST_ONB [the card's members, next night] -> LOOP [per company] -> SUBS [filing index] -> F4 -> PRICE [every leg appends] -> ST_FACTS -> CALL -> KEYS -> RECORD -> ST_CALLS -> PUSH -> BOARD -> CARD -> DECIDE -> ST_DEC [decisions] -> SB -> SB_CALC`
2. One Night, End to End: `NIGHT -> PRE -> LOOP [per company] -> PRICE [every leg appends] -> SUBS [filing index] -> F4 -> F8K -> F13 -> XBRL -> ST_FACTS -> CALL -> KEYS -> RECORD -> ST_CALLS -> PUSH [after the last card] -> MON -> AUDIT -> ST_RUN [late steps] -> ADMIN -> EXTRACT -> SETTLE [auto] -> ST_VALUES -> EDITION -> ST_ED`

## Known limits

- The nightly loop runs per card, not per company: each card refreshes its own companies, then assembles its call, before the next card starts. A company on two cards is walked once a night when its first walk was clean (`pipeline/walk_memo.py`), and both cards read the result.
- Stage 8 runs any time, not after stage 7: the Board and a card read the latest record and assemble tonight's call live.

## Acceptance questions

1. Which chart owns how a basket add loads a new company's filings and prices, and what does that stage write, in which scope?
2. What starts discovery, and what does it write, in which scope?
3. In what order does one night refresh a card's facts, assemble and record its call, run the post-loop monitors, run the share-count and cash extractor, and cut the edition?
4. A user adds names to a new card's basket in the afternoon. Before that night's pass runs, can they see a call on the card, and is anything written to the calls log?
5. Which chart do you open to learn how SEC's company list reaches the company master, and how often does that refresh run?
6. Is the editions store shared between users or one per workspace, and what starts the job that writes it?

## Related

- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `README.md` (Core concepts), `docs/FEED_LOOP.md`, `docs/CALL_LOGIC.md`, `docs/TENANT_SCOPES.md`
