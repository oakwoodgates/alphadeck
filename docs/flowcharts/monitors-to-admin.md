# Monitors to Admin flowchart

> **Verified against code, 2026-12-29.** The 32 backend files this chart cites are unchanged since that check (docstrings, comments and whitespace aside).

How the platform notices a data problem after the nightly loop and where it shows it, traced from the code: for each scan in `backend/pipeline/daily.py` after the per-thesis loop (and the shell sweep, a late step), what it looks for and writes, whether it changes data by itself or only raises something for a person, the Admin block that shows it, what the steward can click and what that click writes, when the item clears, and whether it reaches a user's screen.

The order the scans run in is the [nightly-pass](./nightly-pass.md) chart's; split detection and the price leg are the [price-data](./price-data.md) chart's. The operator's rule is that every detected issue stays visible on an Admin page while it is true.

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [monitors-to-admin.html](./monitors-to-admin.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

After the per-thesis loop, the nightly pass runs its scans (the order is the `nightly-pass` chart's). Each row here is one scan: what it looks for and writes, the Admin block that shows it, what the steward can click and what that writes, when the item clears, and whether it reaches a user's screen. Two scans after the loop change data by themselves (the pinned-rename auto-adopt and the shell sweep); every other one only raises something for a person. Before the loop, the Form 4/A sweep also writes with no click: system decision rows (the `form-4-and-4a` chart). Findings leave by three roads: the run artifact (read by the next pass and by most Admin blocks), the health page (new items, once) and the Admin panels that re-read their own tables on every request.

- Each scan's block on the run artifact `data/cron_runs/<started-at>.json`, the baseline the next pass diffs against.
- One health page per pass when something is new (benign class), or a self-audit check failed (alarm).
- Admin blocks on the Overview, Prices & splits and Insiders tabs; and data flags on a user's card.
- Scans: 13: split basis, call-offs, jumps, missing closes, tape cross-check, Massive.com reference, rename probe, auto-adopt, successor CIK, Form 4/A, held rows, self-audit, shell sweep
- Change data by themselves: After the loop: auto-adopt (`price_symbol`) and the shell sweep (the company's SEC profile on `security_master`: sector from SEC's SIC description, status, category, the origin and filer-form fields); the rest only raise. Before the loop: the Form 4/A sweep's system rows
- Steward clicks: Each appends a row with its own Undo or Revoke; Adopt, Set and Adopt CIK also change `security_master` in place
- Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability, #7 Inverse loudness, #9 Recall is sacred, #10 Model recommends; person decides, WB#1 Reversibility, WB#2 Keep it visible

## Path

- **1. Where a finding goes: the artifact, the page, the Admin read** (pipeline/daily.py · pipeline/cron_run_log.py · app/routers/admin.py)
  - `ENTRY` The Pass's Scans: The scans run after the per-thesis loop, in the order the `nightly-pass` chart draws; the shell sweep runs after the health page, as a late step.
  - `ART` Run Artifact: Most scans' blocks ride the finished artifact `data/cron_runs/<started-at>.json`; the next pass diffs against it, so an item pages once.
  - `HEALTH` Health Page: New items page once, benign class: newly stale price tapes, split-basis defects, call-offs, successor rows and owed predecessor links, owed Form 4/As, held insider rows.
  - `ADMINREAD` How Admin Reads It: Two kinds of block: artifact-read ones (the Overview's freshness and cron cards, Price feed repairs) and live ones (Splits, Insider amendments, Held insider rows) that re-read their tables on each request.
- **2. The split scans: split basis, call-offs, unlisted jumps** (split_basis.py · detect_splits.check_called_off · split_jumps.py · admin_splits.py)
  - `SB_SCAN` Split-basis Scan: One read-only scan of every active basket name's stored tape, over the widest call-path price lookback, for a mixed split basis: an island, a lone up cliff, or a flap.
  - `SB_ADMIN` Record Freshness: Split Basis: Loud rows per name and kind in the Overview's Record freshness card, marking the ones that paged, from the newest finished live artifact whose scan ran.
  - `SB_CLICK` Repair Lies Elsewhere: The block has no button.
  - `SB_USER` Mixed-scale Flag: Yes: the card's mixed-scale flag (in doubt: the number grayed, the reason on hover) on each Cockpit cell that reads those bars.
  - `CO_SCAN` Called-off Check: Matches each filing tonight's split detection read with call-off wording against the split list's newest versions, by the one matcher under the `split_calloff_*` settings.
  - `CO_ADMIN` Splits: Called Off: Every listed split names the filings that call it off, matched again on read from the newest nightly artifact's and the newest check record's call-off rows.
  - `CO_CLICK` Reject, Revoke or Restore: Reject a split in review, Revoke a confirmed one, Restore either: each appends a `security_split` version naming the steward and the version acted on.
  - `CO_USER` Split-review Flag: Indirect: a split in Needs review (a demote, or one source that cannot settle it) puts the split-review flag on the card; the check itself shows a user nothing.
  - `JU_SCAN` Unlisted Jump Scan: Each split-shaped price jump on an active basket name that the split-night hold has released and no listed split sits near, within the last `WINDOW_DAYS`.
  - `JU_ADMIN` Splits: Unlisted Jumps: Split-shaped jumps with no split listed, loud while one stands, each with its step and the bars after it; counted on the Overview's owed card.
  - `JU_CLICK` Dismiss, Undo or Add: Dismiss says the jump was a real move (an append-only `split_jump_dismissal` row); Undo appends the inverse.
  - `JU_USER` Split-night Hold: Before release, yes: the split-night hold holds the name's price triggers on the call card and shows the split-hold flag.
- **3. The closing-price scans: missing closes, the tape cross-check, Massive.com's reference** (missing_closes.py · tape_crosscheck.py · massive_evidence.py · admin.py)
  - `MC_SCAN` Missing Closes: Every active basket company with no stored close for tonight's session, judged on every settled session of the market calendar, and the previous pass's open entries re-checked.
  - `MC_ADMIN` Record Freshness: Closes: One quiet, foldable line each night; loud only for an older session's close still missing after a pass for a later session.
  - `MC_CLICK` Arrives, Goes Stale or Leaves: Clears when the bar arrives (listed once as late, arrived), when the tape reads stale (it moves to the stopped price tapes) or when the company leaves every basket.
  - `MC_USER` No Flag for a Missing Close: No data flag names a missing close; the card reads the newest stored bar.
  - `XC_SCAN` Tape Cross-check: What Yahoo itself answered for tonight, for each company the missing-close check judged, against Massive.com's raw grouped day: agree, checked by its last price, disagree, one source, no trade, unmapped.
  - `XC_ADMIN` Counts, Then the List: Under the missing-close line: how many Yahoo prices disagree, how many companies traded with no stored close, how many stopped tapes still trade, how many earlier findings are still open.
  - `XC_CLICK` Nothing to Decide: No decision exists.
  - `XC_USER` The Card Reads the Stored Close: A disagreeing close stays on the card as stored.
  - `MR_SCAN` Massive.com Reference: For each open stale price row, what Massive.com's ticker overview says of its symbol (listed, active, type, delisted date) and whether it traded tonight.
  - `MR_ADMIN` Evidence on the Row: One quiet line on each open stale row once read: under a plain stopped tape on the Overview, in the evidence fold of a renamed or never-priced row in Price feed repairs.
  - `MR_CLICK` Evidence for the Row's Repair: It informs the renamed or never-priced row's own repair (stage 4:
  - `MR_USER` Steward Evidence Only: The card's stopped-feed flag does not quote it.
- **4. The identity scans: rename probe, auto-adopt, successor CIK** (rename_probe.py · successor_cik.py · admin_price_feed.py)
  - `RP_SCAN` Rename Probe: For each stopped tape classified renamed, one vendor fetch per symbol EDGAR now lists, spliced against the stored tape; for each never-priced name, the other symbols EDGAR lists, marked by class.
  - `RP_ADMIN` Price Feed Repairs: Renamed (loud): each candidate with its splice verdict and the recommended symbol.
  - `RP_CLICK` Adopt, Set, Acknowledge: Adopt or Set writes a `price_symbol_change` row and `security_master.price_symbol`; Acknowledge appends a `price_feed_ack` (quiet from the next pass).
  - `RP_USER` Stopped-feed Flag: Yes: the stopped-feed flag marks the numbers known wrong, so the price, volume and market-cap cells show a dash with the reason (renamed, the symbols EDGAR now lists).
  - `AA_SCAN` Pinned Rename Auto-adopt: Changes data by itself: a renamed name the company-list refresh pinned to its old ticker is adopted onto SEC's new ticker when the probe verifies it under the strict rule.
  - `AA_ADMIN` In Force: Adopted Automatically: Each auto-adoption is a standing change, listed quietly as adopted automatically, with its Undo.
  - `AA_CLICK` Undo: Undo restores the master's prior `price_symbol` exactly (an `undo` row, basis `operator:undo`); the nightly never auto-adopts that name again.
  - `AA_USER` Prices Resume: From the next pass the tape re-pulls under the new symbol, and the stopped-feed flag drops once the tape is fresh.
  - `SC_SCAN` Successor-CIK Scan: For every ingested member: a stored CIK that lists no tickers while SEC maps our symbol to another CIK, and a succession report with no linked predecessor.
  - `SC_ADMIN` Successor CIK and Links: Successor rows (loud) and predecessor-link rows (owed ones loud, quiet ones folded with the reason), from the per-thesis carry-forward of scanned passes.
  - `SC_CLICK` Adopt CIK, Link, No Link Needed: Adopt CIK re-points `security_master.cik` in place (a `security_cik_change` row); Link appends a `security_predecessor` row; No link needed appends a `predecessor_link_ack`.
  - `SC_USER` No Flag of Its Own: No flag names the dead CIK; until Adopt, the filing legs keep reading it, so the card's filing-fed numbers simply stop moving.
- **5. The insider scans: Form 4/A inventory, held rows** (insider_amendment_scan.py · insider_hold_scan.py · admin_insider_amendments.py · admin_insider_holds.py)
  - `AM_SCAN` Form 4/A Inventory: Every stored Form 4/A of the active basket union owed a steward decision: only what the system cannot resolve and a call can read, the ones inside today's signal windows first.
  - `AM_ADMIN` Insider Amendments: Owed your decision (count loud in the title) with the filing's evidence; resolved automatically, decided, historical, queued and inert lists quiet.
  - `AM_CLICK` Use, Keep, Add, Link: Use the correction, keep the original, add to the original, link an ambiguous one, or undo the system's pick: each one append-only `insider_amendment_decision` row; Revoke undoes it.
  - `AM_USER` Counts Move, No Flag: No data flag.
  - `HO_SCAN` Held Insider Rows: Every Form 4 row the ingest held because its transaction date cannot be true (`insider_txn_hold`), bucketed by the insider read's own ladder.
  - `HO_ADMIN` Held Insider Rows: Owed your decision (the only loud bucket; `insider_holds_owed` on the status read) with the filing's words and a date suggested from the filing.
  - `HO_CLICK` Approve, Dismiss, Undo: Approve ratifies a date (suggested or typed); Dismiss (reason required) says it is not a trade.
  - `HO_USER` Held-rows Flag: Yes: the insider counts leave owed rows out, and each insider cell whose window holds the filing's market date carries the held-rows flag (in doubt) until a decision.
- **6. The self-audit and the shell sweep** (self_audit.py · radar/shell_sweep.py · nightly_issues.py · admin_issues.py)
  - `AU_SCAN` Self-audit: Six read-only checks of the record the pass left: on-time rows, code sha known, every thesis finished, split scan ran, no unsettled bars, splits applied to the stored tape.
  - `AU_ADMIN` Unhealthy Verdict: A failed check turns the Overview's Cron health verdict unhealthy (the last run's problems) and marks the run row in Runs & backups.
  - `AU_CLICK` Fixed Outside Admin: Clears when the newest finished pass's audit passes the check.
  - `AU_USER` Steward Only: The audit judges the record; a user sees its causes (a stale card, a held trigger), never the audit.
  - `SW_SCAN` Shell Sweep: Changes data by itself: the master's un-enriched blank-check-shaped names (and, on the week's first session, the known shells) get their SEC profile stored on `security_master` (sector from SEC's SIC description, status, category, the origin and filer-form fields).
  - `SW_ADMIN` Nightly Issues: A failed leg is listed in the Cron health card's Nightly issues block, with how many passes running and since when; the run row carries it too.
  - `SW_CLICK` Clears When the Leg Recovers: Clears when the newest finished pass no longer lists the leg; a CIK that failed is selected again next run.
  - `SW_USER` Blank-check Marker: Indirect: the SPAC radar right after reads the freshly enriched shells by their stored SIC.
- **7. Where it reaches a person beyond Admin's panels** (pipeline/data_flags.py · app/routers/data_flags.py · app/routers/admin_issues.py)
  - `FLAGS` Data Flags on a Card: Computed on read on the view's clock, never stored, never a call input.
  - `CARD` The Call Card: No scan writes the card.
  - `ISSUES` Issues Tab: Open now lists a non-quiet cron verdict and anything in Nightly issues, linking to the Overview card.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| New split-basis defect | Its kind and security absent from the previous evaluated pass | One benign page; loud on the Overview until the scan stops finding it | `SB_SCAN` |
| New call-off | A match absent from the previous checked pass | One benign page; display only | `CO_SCAN` |
| Unlisted jump | Released by the hold, no listed split near, within the window, not dismissed | Loud on Splits; never paged | `JU_SCAN` |
| Missing close loud | Still missing after a pass for a later session | Loud on the Overview; never paged | `MC_SCAN` |
| Short night | More than 10% of the judged companies have no close at the run | Loud the same night: Nightly issues, the run row, the cron verdict unhealthy; never paged | `MC_SCAN` |
| Closes from Massive.com loud | More than 10% of the judged companies' closes came from Massive.com | A loud line on the Overview and in Nightly issues; never paged, never the verdict | `MC_SCAN` |
| Cross-check disagree | Log ratio past the tolerance and a gap of more than a cent | A `disagree` row on Record freshness until that night's stored close agrees (for a protected Massive.com bar, with `price_protect_massive` on or `price_session_source` set to `massive`, until Yahoo's newest recorded close agrees), or until the company is on no card; never paged | `XC_SCAN` |
| Rename verified | Enough shared dates, median ratio near 1 | Recommended on Price feed repairs | `RP_SCAN` |
| Auto-adopt | Pinned by the refresh, 20 or more shared bars at x1.000, no earlier auto-adopt row for the name | Adopted, undoable, no page | `AA_SCAN` |
| Owed link row | No link, no acknowledgment, not quiet by report age or own history | Loud; a new one pages once | `SC_SCAN` |
| Owed Form 4/A | The system cannot resolve it and a call can read it | Loud; a new one pages once, named | `AM_SCAN` |
| Held row paged | New, and owed or a held Form 4/A row | One page, named; the rest a quiet count | `HO_SCAN` |
| Failed check | Any check returns false, or the audit cannot start | Pages every pass; the cron verdict unhealthy | `AU_SCAN` |
| Repeat line | The sweep raised on this and the previous finished live pass | One Slack line, once | `SW_SCAN` |

## Scenarios

1. A Vendor Tape Mixes Two Split Bases: `ENTRY [each scan] -> SB_SCAN -> ART [new items] -> HEALTH -> SB_ADMIN -> SB_CLICK -> SB_USER [data flags] -> FLAGS`
2. A Form 4 Row Is Held for an Impossible Date: `ENTRY [blocks] -> HO_SCAN -> ART [new items] -> HEALTH -> HO_ADMIN -> HO_CLICK -> HO_USER`
3. A Pinned Rename Adopts Itself: `ENTRY -> RP_SCAN [pinned rows] -> AA_SCAN [writes] -> AA_ADMIN -> AA_CLICK -> AA_USER`
4. A Stored Close Disagrees with Massive.com: `ENTRY [blocks] -> MC_SCAN -> ART -> XC_SCAN -> XC_ADMIN -> XC_CLICK -> XC_USER`
5. The Splits-applied Check Fails: `ENTRY [blocks] -> AU_SCAN [fails] -> ART [new items] -> HEALTH -> AU_ADMIN -> AU_CLICK`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| The scans | `backend/pipeline/split_basis.py, detect_splits.py, split_jumps.py, missing_closes.py, tape_crosscheck.py, massive_evidence.py, rename_probe.py, successor_cik.py, insider_amendment_scan.py, insider_hold_scan.py, self_audit.py` | `run_split_scan, check_called_off, run_jump_scan, run_missing_closes, run_tape_crosscheck, run_massive_reference, run_rename_probe, run_auto_adopt, run_successor_scan, run_amendment_scan, run_hold_scan, run_audit` | `SB_SCAN` |
| The shell sweep | `backend/radar/shell_sweep.py` | `run_shell_sweep` | `SW_SCAN` |
| The health page | `backend/pipeline/daily.py` | `assess_health, _note_passenger` | `HEALTH` |
| Admin status, run rows and the cron verdict | `backend/app/routers/admin.py` | `get_admin_status, _split_out, _missing_closes_out, _crosscheck_out, cron_health, _problems` | `ADMINREAD` |
| The live panels and the Issues tab | `backend/app/routers/admin_splits.py, admin_price_feed.py, admin_insider_amendments.py, admin_insider_holds.py, admin_issues.py, admin_failing_fetches.py` | `list_splits, price_repairs_out, list_amendments, list_holds, get_admin_issues, get_admin_failing_fetches` | `ADMINREAD` |
| Nightly issues | `backend/pipeline/nightly_issues.py` | `passenger_issues` | `SW_ADMIN` |
| The scans that failed while the pass carried on | `backend/pipeline/failed_steps.py` | `failed_steps` | `SW_ADMIN` |
| Data flags | `backend/pipeline/data_flags.py, backend/app/routers/data_flags.py` | `read_flags, member_flags, get_data_flags` | `FLAGS` |
| The Admin components | `frontend/src/admin/Admin.tsx, NightlyIssues.tsx, PriceFeedRepairs.tsx, SplitList.tsx, InsiderAmendments.tsx, InsiderHolds.tsx` | `MissingClosesBlock, SplitDefectBlock, StaleFeedBlock, NightlyIssuesBlock, PriceFeedRepairs, SplitList, InsiderAmendments, InsiderHolds` | `ADMINREAD` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| The scans, the auto-adopt and the shell sweep | The nightly pass | Run only inside `run_daily_pass` |
| `GET /admin/status`, `/admin/runs`, `/admin/issues` | Steward | `require_super_admin` on the admin router |
| `/admin/splits/...`: reject, revoke, restore, confirm, add, jump and filing dismiss and their undo | Steward | Same; each an appended version or row |
| `/admin/price-feed/...`: adopt, set-symbol, acknowledge, adopt-cik, link-predecessor, no-predecessor and their undo or revoke | Steward | Same |
| `/admin/insider-amendments/...`, `/admin/insider-holds/...` | Steward | Same |
| `GET /data-flags`, `GET /theses/{thesis_id}/data-flags` | Any signed-in user, for their workspace | Display only, computed on read |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_TAPE_CROSSCHECK`, `ALPHADECK_TAPE_CROSSCHECK_TOLERANCE` | `domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_MASSIVE_REFERENCE_MAX_NAMES` | `domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_SPLIT_CALLOFF_WARN`, `_FORMS`, `_AFTER_DAYS`, `_RATIO`, `_DEMOTE` | `domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_PREDECESSOR_LINK_RELEVANCE_DAYS` | `domain/settings.py` | Yes (backend, cron) |
| `tape_stale_days`, `price_feed_cross_class_adopt`, `price_settle_time` | `domain/settings.py` | No |
| `SLACK_WEBHOOK_URL` | `domain/settings.py` | Yes (backend, cron) |

## Known limits

- A Yahoo close of zero or less is refused by the price reader and is a loss kind on the Skipped filings card (`price_close_refused`): one row per company and session, SPY's and IWM's included, loud on the night it is new and quiet while it stands. No scan raises it; the price leg reports it to the pass's skip tally (the `price-data` chart). A bar whose open, high or low could not be right is the same kind of row (`price_range_refused`): those figures are stored blank, the close is kept, and the row names Yahoo or Massive.com.
- The short-night share counts only judged companies. A vendor outage long enough to age tapes past `tape_stale_days` moves them onto the stale-feed page and out of the count.
- The tape cross-check re-checks an earlier finding against the Massive.com close read on its own night, or read again by the next pass (on a bar that is Massive.com's own the finding stays open and shows the updated close): a close Massive.com revises after that is not read. What that second read changed is one quiet line in Record freshness, under the missing closes. No click closes a finding, and one on a company that left every basket stays listed.
- A failed auto-adopt shows only its error's class name on Admin; the full text is in the artifact and the cron log.
- A held Form 4/A row pages once when new but takes no decision on Admin (409): it stays listed, quiet, with no click (not built).
- An unapplied recent split fails `splits_applied` for five sessions, then moves to the passing check's backlog line: the alarm stops without a repair.
- A close the vendor never serves while later bars keep arriving stays a loud missing close indefinitely; no click closes it.
- Artifact-read blocks look at the newest 20 run artifacts (`list_run_logs(limit=20)`); an item older than that window drops from them.

## Acceptance questions

1. Tonight's split-basis scan finds a new island on a basket name. What pages, where does the steward see it on Admin, what does a user see on the card, and what makes both go away?
2. On a night Yahoo sent no close for half the companies, so Massive.com's were stored, the tape cross-check finds one company whose last price from Yahoo disagrees. What is each of the others checked against, does anything page, where on Admin does the steward see it, and when does the disagreement leave?
3. A renamed name the company-list refresh pinned verifies under the strict rule. What does the pass write, does it page, and how does the steward reverse it?
4. A Form 4 row is held for an impossible transaction date. What does the user's card show until the steward acts, what can the steward click, and what does each click write?
5. The self-audit's `splits_applied` check fails. How loud is it, where on Admin does it show, and when does it clear?
6. Of the scans after the per-thesis loop, the shell sweep included, which two change stored data with no person's click, and what do they write?

## Related

- Interactive flowchart: [monitors-to-admin.html](./monitors-to-admin.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- The order of the steps: [nightly-pass.md](./nightly-pass.md); split detection, the price leg and the gap fill: [price-data.md](./price-data.md); Form 4/A and held rows at ingest: [form-4-and-4a.md](./form-4-and-4a.md)
- Owning repo docs: `docs/FEED_MONITORS.md`, `docs/ADMIN.md`, `docs/FILINGS.md`, `docs/DATA_SOURCES.md`
