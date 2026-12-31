# Platform values flowchart

> **Code changed since last check** (verified 2026-12-29). Changed since then: `backend/ingest/edgar/extract.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

How a company's share count or its cash and burn comes to be shown, traced from the code: the nightly extraction step, what the machine writer applies by itself and what it sends to the steward, the state every reader shares, the steward's queue and each click with what it writes, a user's value flag, Massive.com's share evidence, the share audit, and every place the result and the approximate market cap are shown. Read this companion beside the interactive chart, [platform-values.html](./platform-values.html); the owning docs are `docs/PLATFORM_VALUES.md`, `docs/PLATFORM_EXTRACTION.md` and `docs/VALUE_FLAGS.md`.

In one line: the machine applies a clean value from a filing newer than the value shown, even over the steward's, unless the company is pinned; everything it is unsure of waits for the steward as a candidate; every steward click appends a row and writes only a value that will be shown; flags, vendor readings and audit findings never change a value; and no call input reads any of it.

How the filings are read underneath: the `periodic-filings` and `companyfacts-xbrl` charts. When the step runs in a night: the `nightly-pass` chart.

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [platform-values.html](./platform-values.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

How a company's share count or its cash and burn comes to be shown. Late in the nightly pass, after every call of record is committed, `pipeline.nightly_extraction` walks the due companies on live cards (a new filing past the hold, a retry, a CIK change, or never extracted) and runs the deterministic extractor on each. The machine writer (`platform_values.machine`) then decides per value type: a clean AUTO value is applied as a fact stamped `auto`, even over a steward's value when its filing is strictly newer, unless the company is pinned; a flagged reading, a held share basis or a pinned company's newer reading becomes a candidate for the steward; no value becomes a "nothing" candidate; a filing already on file, an older date or a date after today writes nothing. The one pick and the four states (`domain.platform_values`) decide what every reader shows. The steward works a queue that unions waiting candidates, users' flags, audit findings and counts past the age limit, and each click (Approve, Fix, Dismiss, Undo, Pin, a stale-company decision, Close as kept or fixed) appends a row under the company write lock; nothing is updated or deleted. Massive.com's share count and the nightly share audit are evidence only: they never write a value. The result reaches users through the read-only user view, the Workbench meters and the dashboards' approximate market cap, which is withheld, with its reason, whenever the count or the price cannot be trusted. No call input reads these tables; two risk detectors read share counts from their own stores (`share_creep` from `fact_fundamentals`, the dilution overhang from `fact_dilution`).

- `fact_shares_outstanding` and `fact_cash_burn` in the data tenant: append-only versions stamped `auto` (the machine), a steward's email, or `operator` (carried over from V1).
- `extraction_candidate` (flag or nothing), `platform_value_decision` (approve, correct, dismiss, undo), `steward_pin`, `stale_company_decision` and `platform_extraction_attempt`: the working rows beside the values, never a fact.
- `value_flag` (users' flags and audit findings), `vendor_share_reading` and `vendor_share_filing_search` (evidence), and the share audit's stored run `data/share_audit/latest.json`.
- The machine applies: A clean AUTO value (or an eligible annual cover count) from a filing not on file, dated on or before today and after the value shown, for a company not pinned, with its share basis settled
- Over a steward's value: Yes, when the filing is strictly newer and the company is not pinned; a same-day annual cover replaces only the machine's own quarterly count
- The steward decides: Every flagged reading, held basis, pinned newer reading and user flag; Approve and Fix write only a value that will be shown
- A call input?: Not these tables: the detector protocol has no accessor for them. Two risk detectors read share counts from other stores (`share_creep`: XBRL series in `fact_fundamentals`; the dilution overhang: `fact_dilution`); no call reads a cash value
- Invariants: #1 No lookahead, #3 Model never sources a number, #4 Deferential on the thesis, #6 Explainability, #10 Model recommends; person decides, #12 Two tenant scopes

## Path

- **1. The Nightly Extraction Step** (pipeline/daily.py::_platform_extraction_leg · pipeline/nightly_extraction.py::run_nightly_extraction · platform_values/extraction.py)
  - `IN_PASS` Late in the Nightly Pass: The pass runs the step after every thesis's call of record is written and committed, the artifact is finished and the passenger legs are done, so nothing it writes can move a call.
  - `D_RUN` Live Pass, Switch On, Time Left?: A `--no-live` pass records `skipped: no-live`. `ALPHADECK_PLATFORM_EXTRACTION_MAX_NAMES=0` is the kill switch (status `off`).
  - `OFF` Skipped, Off or No Time Left: The block still lands on the artifact with its Admin line, so the step is never silent.
  - `OTHER` Onboarding, Backfill, Extract Now: The onboarding job's step takes only never-extracted companies; the operator's `pipeline.extract_values` backfill takes every due company (and the rescans); the steward's Extract now runs one company.
  - `WORKLIST` Who Is Due, in What Order: Every company on a live card in any workspace, ETFs left out.
  - `NOTDUE` Up to Date, Held or Waiting: Up to date (the last attempt read today's filings), held (a new filing inside the hold), waiting (failed `retry_max` times on the same filings), or never extracted before a backfill.
  - `ATTEMPT` platform_extraction_attempt: Exactly one row per company per attempt: the run kind, the inputs key read, the machine writer's reason per value type, a one-line error built from the exception's class (never its text), and the SEC requests made.
  - `EXTRACT_ONE` extract_one: Rolls back any open transaction, fetches over the company's CIK lineage on the recurring SEC client, and only then hands the result to the machine writer, which takes the company write lock.
  - `FETCH` The Deterministic Extractor: Reads the submissions index, companyfacts and the periodic filing (the annual path for a 20-F or 40-F filer) and returns an `ExtractionResult`: per value type a fact with its tier (AUTO or FLAG), flags, passages and filing, or an empty reason.
- **2. What the Machine Settles by Itself** (platform_values/machine.py::record_extraction · plan · settle · domain/platform_values.py::machine_action)
  - `CAND` extraction_candidate: A flagged reading with its raw values, flags, filing, acceptance, date and passages, or a "nothing" with the extractor's reason.
  - `PLAN` Plan: AUTO, Flag or Nothing: The extractor's own fact for the type:
  - `ANNUAL` An Annual Cover Count Applied as AUTO: A 20-F or 40-F cover count always comes as FLAG.
  - `SETTLE` Is the Count's Share Basis Settled?: A basis naming a split's legal date is stored as the split's listed first session.
  - `D_ACTION` After Today? On File? Older? Pinned?: Dated after today: skip.
  - `SKIP` after_today · already_on_file · older_than_on_file: The value shown stands.
  - `APPLY` Write a Fact Stamped auto: The extractor's values, source, filing URL, date and note, `ratified_by='auto'`, in the data tenant: one value for every workspace.
  - `FACTS` fact_shares_outstanding · fact_cash_burn: The values themselves.
- **3. The State and the Steward's Queue** (platform_values/state.py::read_states · domain/platform_values.py::derive_state · admin_platform_values.py::list_queue)
  - `STATE` What Is Shown, and Its State: The newest `valid_from` wins, then the newest write, never a row dated after today.
  - `AGED` A Share Count Shown Too Long: A count shown more than `shares_max_age_days` old stays shown and joins the queue until a newer count arrives, the steward enters one, or a stale-company decision takes it out.
  - `QUEUE` The Steward's Queue: One row per company with a waiting candidate, an open user flag, an open audit finding on the value shown, or a count past the age limit, with the card count across workspaces (a number only).
- **4. The Steward's Clicks and What Each Writes** (platform_values/steward.py · app/routers/admin_platform_values.py · app/routers/admin_stale_companies.py)
  - `D_CLICK` Which Click?: Each action takes the company write lock, re-reads and checks under it, appends (never updates) and commits in one transaction. `ratified_by` and `decided_by` are the signed-in steward's email, never a request body's.
  - `DISMISS` Close a Candidate, No Value: A `dismiss` decision closes the candidate; no fact changes.
  - `APPROVE` The Candidate's Own Value: Writes the candidate's own values, filing, acceptance and note as the value.
  - `FIX` The Steward's Own Value: The steward's values, `source='ratified'`, citing a filing URL and dated by the steward.
  - `PIN` Hold Every Future Value: A pinned value is never replaced by the machine: an AUTO reading of a newer filing becomes a `pinned` candidate for the steward, once per filing.
  - `UNDO` Revoke a Decision: Every read skips the fact version an undone approve or correct wrote and falls back to the version before; an undone approve or dismiss reopens its candidate.
  - `CORR_RULE` Would the New Value Be Shown?: Its date must be on or after the value shown from any other filing and not after today; a Fix of the shown filing itself replaces it.
  - `PINSTORE` steward_pin: The newest event per company and type decides; the machine and the state read it.
  - `STALE` Reason, Keep, Withhold, Successor: For a count past the age limit (or none current): a reason only, or a decision with a permanent reason and a note. `withhold` hides the count from users and withholds the market cap on live views.
  - `WRITE` A Fact Stamped with the Steward's Email: The fact goes into the data tenant with `ratified_by` the steward's email, so the state reads `verified`, then an `approve` or `correct` decision names it and the candidate it closes.
  - `REFUSED` Refused with What Blocks It: The steward sees the date and filing that would still be shown.
  - `STALESTORE` stale_company_decision: Why a count is old and what the steward decided, with the proposed evidence (a deregistration or delisting filing) when it matches.
  - `DECISIONS` platform_value_decision: Each decision with its candidate, its fact, the steward's reason and email.
- **5. A User's Value Flag and Its Life** (app/routers/value_flags.py · platform_values/flags.py · notify/flags.py)
  - `USER` Flag a Value as Wrong or Missing: A user flags a company's share count or cash and burn in any state, with an optional note.
  - `D_FLAG` Own Card, No Open Flag, Allowance Left?: The company must be on one of the user's own cards (404 otherwise, before any flag read); one open flag per user and value (409); the day's flag allowance must have a unit (429).
  - `FLAG_REFUSED` Refused, Nothing Spent: A refusal rolls back the allowance unit with the row.
  - `WITHDRAW` Withdraw: Closes the user's own open flag as `withdrawn`; the allowance unit is not given back.
  - `FLAGSTORE` value_flag: Users' flags and the share audit's findings.
  - `REOPEN` Reopen: A new open row copying the closed one, stamped `reopened_by`.
  - `CLOSE` Close as Kept or Close as Fixed?: Kept: the value stands, with a note.
  - `SLACK` A Message to the Steward: Names the company, the value and what was current (a share count's figure, never a figure for cash or a value awaiting the steward), the note and a link to the company page.
- **6. Massive.com Evidence and the Share Audit** (pipeline/vendor_share_evidence.py · pipeline/vendor_share_check.py · pipeline/share_audit.py · platform_values/audit.py)
  - `VENDOR_NIGHT` Massive.com Reads for the Queue: For the share-count queue's companies with no fresh reading, at most `vendor_share_evidence_max_names` reads, never-read first.
  - `VENDOR_READ` vendor_share_reading: One reading per company and day, committed per company.
  - `VENDOR_WEEK` The Weekly Vendor Sweep: Saturday by default:
  - `FSEARCH` Search the Filings for the Vendor's Number: For a queue company whose latest reading differs, one search for that exact number in the company's own filings, stored as `vendor_share_filing_search`.
  - `COMPARE` Compare with the Count Shown and the Candidate: The stored count is put in the vendor's units by the market cap's own ADS and basis rules and nothing else.
  - `EVIDENCE_UI` Vendor Evidence on the Queue and Company Page: Each queue row and company page shows the latest reading beside the count shown and the waiting candidate, with any filing hits; a list ranks every count shown that differs.
  - `AUDIT` The Share Audit: Re-reads every share count shown against its own filing and companyfacts from the EDGAR cache alone, on a read-only connection; steward-set counts are also re-read by today's extractor.
  - `ARTIFACT` data/share_audit/latest.json: When it ran, the code sha, the counts and three lists.
  - `RAISE_FIND` Raise as Findings: One `origin='audit'` row per must-see value under the clicking steward, from the stored run.
- **7. Where the Result Is Shown, and the Withheld Market Cap** (platform_values/user_view.py · platform_values/market_cap.py · workbench/scoring.py · dashboards/)
  - `USERREAD` The User's Read: Each value's state in words, who set it as a kind (never an email), the applied value with its filing, a pending line when a newer filing waits, and the user's own flag.
  - `CAP` Market Cap: Stated or Withheld?: Latest close times the picked count, divided by the ADS ratio and put on the close's split scale.
  - `CAPWITHHELD` A Blank Cap with Its Reason: Flagged (a data flag reaches the price readings; on Admin, the price hold or a split awaiting review), withheld (the steward withheld the count), an ADS ratio not read, a share basis not settled, no price (no close at all on a dashboard, the scored read and Build Studio, which take a close of any age; no close within 14 days on Admin's `live_caps`), no count, or a non-positive count or close.
  - `SCREENS` Shared Values, Cockpit, Ticker Lookup: Build Studio's candidate rail with its read-only Shared values block (with the Flag control), the Cockpit's name panel, the dashboards' company drawer and Ticker Lookup all read the user view.
  - `CAPSHOWN` Dashboards, Peer Table, Scored Read, Queue: The dashboards (Peer Table, Hot Board, Insider Tracker, Theme Leaderboard, Market Map) compute their cap with tier through `cap_cell`, the same `cap_of` rule, from the latest close and the Workbench count; the Market Map alone falls back to a recent 10-Q cover count (`pick_shares`) when there is no Workbench count.
  - `DATAFLAGS` The Market-Cap Flag: The data flags read the same picked count (a withheld one reads as none) and raise a flag when the count and the price tape disagree on a split; the live cap's price hold uses these same rules.
  - `NOTCALL` No Detector or Call Reads These Tables: The detector protocol offers no share-count or cash accessor, and no module of `calls/`, the detectors or `pipeline/call_for_thesis.py` imports a platform-value, market-cap, vendor or flag module.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Due | Never attempted; a new public periodic filing past the hold; a CIK change; a failure streak under retry_max; the last attempt busy | In the work list, else up to date, held or waiting | `WORKLIST` |
| Run | A live pass; max_names above 0; a budget above 0 | Run, else skipped, off or no time left | `D_RUN` |
| Plan | AUTO with a finite value; FLAG; no fact | auto, flag or nothing | `PLAN` |
| Annual rule | annual-cover, statements-agree, only annual flags, ADS ratio known at least 1 or absent, age within the cap | A FLAG annual count plans auto | `ANNUAL` |
| Share basis | The named basis against the live split list; no basis with a split after the count's date | Basis stored as the split's first session, or held as a candidate | `SETTLE` |
| machine_action | After today; filing on file; on or before the value shown (unless the same-day annual tie); pinned | skip, skip, skip, a pinned candidate once per filing, else apply over any setter | `D_ACTION` |
| The one pick | Latest valid_from, then the newest write, never after today | The value shown and its state | `STATE` |
| Correction rule | Dated on or after the value shown from another filing, not after today; the new row is the meter's pick after the write | Written, else 409 / 422 | `CORR_RULE` |
| Raise | On the user's own card; no open flag on the value; an allowance unit left; not the steward | One value_flag row, else 403 / 404 / 409 / 429 | `D_FLAG` |
| Close | kept: a note; fixed: a standing approve or correct of this value, recorded at or after the flag opened, not the one the flag saw | Closed, else 409 / 422 | `CLOSE` |
| Vendor compare | A listed reading with a count; the stored count converted by the cap's ADS and basis rules; no split since the reading | agrees, differs, not comparable, no reading | `COMPARE` |
| Must see | DIFFERS, an unsettled split at acceptance, any other HIGH finding, a statements gap over 5%, a vendor gap | Listed MUST SEE; raisable as a finding | `ARTIFACT` |
| Market cap | Price readings trusted (no data flag on a dashboard; no price hold or split review on Admin); count not withheld; ADS ratio read; basis settled; a close (within 14 days on Admin); positive | Stated with its tier, else a gap with its reason | `CAP` |

## Scenarios

1. A clean quarterly share count is applied overnight: `IN_PASS -> D_RUN [run] -> WORKLIST [due, in order] -> EXTRACT_ONE [fetch first] -> FETCH [ExtractionResult] -> PLAN [AUTO] -> SETTLE [settled] -> D_ACTION [apply] -> APPLY -> FACTS [the versions] -> STATE [the same pick and state] -> USERREAD -> SCREENS -> CAP [stated] -> CAPSHOWN -> NOTCALL`
2. A flagged reading waits and the steward approves it: `IN_PASS -> D_RUN [run] -> WORKLIST [due, in order] -> EXTRACT_ONE [fetch first] -> FETCH [ExtractionResult] -> PLAN [flag or nothing] -> CAND [the flag that waits] -> STATE -> QUEUE [the steward opens a company] -> D_CLICK [Approve] -> APPROVE -> CORR_RULE [shown] -> WRITE [the steward's version] -> DECISIONS -> FACTS`
3. A newer filing arrives for a count the steward set: `EXTRACT_ONE [fetch first] -> FETCH [ExtractionResult] -> PLAN [AUTO] -> SETTLE [settled] -> D_ACTION [apply] -> APPLY -> FACTS [the versions] -> STATE`
4. A user flags a count; the steward keeps it: `USER -> D_FLAG [raised] -> FLAGSTORE [a user's raise] -> SLACK -> QUEUE -> CLOSE [closes the row] -> FLAGSTORE [a user's raise]`
5. Massive.com and the audit disagree with a count; the steward fixes it: `VENDOR_WEEK -> VENDOR_READ -> COMPARE -> EVIDENCE_UI -> AUDIT -> ARTIFACT [must see] -> RAISE_FIND [origin audit] -> FLAGSTORE [open flags and findings] -> QUEUE [the steward opens a company] -> D_CLICK [Fix] -> FIX -> CORR_RULE [shown] -> WRITE -> DECISIONS -> CLOSE [closes the row] -> FLAGSTORE [open flags and findings]`
6. A post-split count with no share basis is held: `PLAN [AUTO] -> SETTLE [held] -> CAND [the flag that waits] -> STATE [the picked count] -> QUEUE [the steward opens a company] -> D_CLICK [Fix] -> FIX -> CORR_RULE [shown] -> WRITE -> CAP [withheld] -> CAPWITHHELD`
7. A cache-only pass on a dev stack: `IN_PASS -> D_RUN [no] -> OFF`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| The nightly step and its hand run | `backend/pipeline/nightly_extraction.py` | `run_nightly_extraction, leg_budget, skipped_no_live_block, error_block, main` | `D_RUN` |
| The pass's call to the step | `backend/pipeline/daily.py` | `_platform_extraction_leg` | `IN_PASS` |
| The gate, the work list, one company, a run | `backend/platform_values/extraction.py` | `due, inputs_key, work_list, extract_one, run_extraction, backfill_applied, KILL_SWITCHED` | `WORKLIST` |
| The machine writer | `backend/platform_values/machine.py` | `plan, settle, record_extraction, _decide_and_write, _record_candidate, _already_offered, _apply` | `D_ACTION` |
| Pure rules: pick, state, machine rule, annual rule, correction rule | `backend/domain/platform_values.py` | `pick_current, derive_state, open_flag, machine_action, machine_replacement, annual_cover_replaces, annual_shares_auto_eligible, correction_wins` | `STATE` |
| The one reader and the queue's inputs | `backend/platform_values/state.py` | `read_states, read_state, awaiting, aged_share_counts, replaced_steward_values` | `STATE` |
| The steward's actions | `backend/platform_values/steward.py` | `approve, correct, dismiss, undo, pin, unpin, stale_decide, stale_reopen` | `D_CLICK` |
| Steward routes: queue, company, actions, flags, Extract now | `backend/app/routers/admin_platform_values.py` | `list_queue, get_company_values, approve_candidate, correct_value, dismiss_candidate, undo_decision, pin_value, unpin_value, close_flag, reopen_flag, extract_now, list_vendor_disagrees, list_replaced_steward_values` | `QUEUE` |
| Value flags and audit findings | `backend/platform_values/flags.py` | `raise_flag, withdraw, steward_close, close, reopen, raise_audit_finding, audit_findings_by_company` | `FLAGSTORE` |
| The user's flag routes | `backend/app/routers/value_flags.py` | `raise_flag, list_my_flags, withdraw_flag` | `USER` |
| Massive.com evidence | `backend/pipeline/vendor_share_evidence.py, backend/pipeline/vendor_share_check.py, backend/platform_values/vendor_check.py` | `run_vendor_share_evidence, covered, run, compare, compare_row` | `COMPARE` |
| The share audit | `backend/pipeline/share_audit.py, backend/platform_values/audit.py, backend/app/routers/admin_share_audit.py` | `run, audit, must_see, raise_targets, raise_findings` | `AUDIT` |
| The user's read | `backend/platform_values/user_view.py` | `values_for` | `USERREAD` |
| The market cap | `backend/platform_values/market_cap.py` | `cap_of, live_caps, workbench_shares` | `CAP` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| The nightly extraction step | Machine (cron sidecar, prod only) | `pipeline.daily`; the pass's lock |
| `python -m pipeline.nightly_extraction --apply`, `pipeline.extract_values --apply` | Operator, by hand | Refuse in the nightly window or during a pass (exit 75) |
| `/admin/platform-values/*` (queue, company page, the replaced list, Approve, Fix, Dismiss, Undo, Pin, Unpin, flag close and reopen, Extract now) | Steward | `require_super_admin` |
| `/admin/stale-companies/*` | Steward | `require_super_admin` |
| `POST /admin/share-audit/raise` | Steward | `require_super_admin`; refused in the nightly window and during a pass |
| `GET /platform-values/...` | Any signed-in user | `require_user`; current only |
| `POST /value-flags`, `POST /value-flags/{flag_id}/withdraw` | Plain user, own cards | `_plain_user_only`; the allowance |
| The share audit, the weekly vendor sweep | Machine (cron sidecar, prod only) | `backend/scripts/daily_cron.sh` |

## Settings

| Setting or flag | Owner | Read by |
|---|---|---|
| `ALPHADECK_PLATFORM_EXTRACTION_MAX_NAMES` (0 is the kill switch), `_BUDGET_S`, `_HOLD_H`, `_RETRY_MAX`, `_ONBOARD_MAX_NAMES` | Operator, compose env (backend and cron) | `run_nightly_extraction`, `work_list`, `run_extraction` |
| `ALPHADECK_CRON_RUN_TIMEOUT_S` (`Settings.cron_run_timeout_s`) | Operator, compose env | `leg_budget`, the vendor reads' time bound |
| `ALPHADECK_INGEST_LOCK_REQUEST_WAIT_S` | `domain/settings.py` | Every writer's company-lock wait |
| `ExtractorConfig.annual_shares_auto_max_age_days`, `shares_max_age_days` | Operator, by PR (`domain/config.py`) | `annual_shares_auto_eligible`, `aged_share_counts` |
| `MASSIVE_API_KEY`, `ALPHADECK_VENDOR_SHARE_EVIDENCE_MAX_NAMES`, `_FRESH_DAYS`, `ALPHADECK_VENDOR_SHARE_CHECK_THRESHOLD_PCT` | Operator, compose env | `run_vendor_share_evidence`, `vendor_check.compare` |
| `VENDOR_SHARE_CHECK`, `VENDOR_SHARE_CHECK_DOW`, `_AT`, `_TIMEOUT_S` | Operator, cron env | `vendor_share_check_loop` in `backend/scripts/daily_cron.sh` |
| `SHARE_AUDIT`, `SHARE_AUDIT_TIMEOUT_S` | Operator, cron env | `share_audit` in `backend/scripts/daily_cron.sh` |
| `ALPHADECK_ALLOWANCE_FLAG_PER_DAY`, `ALPHADECK_STEWARD_SLACK_WEBHOOK_URL` (else `SLACK_WEBHOOK_URL`) | Operator, compose env | `raise_flag`, `notify.flags.post_flag` |

## Known limits

- A strictly newer filing replaces a steward's or carried value unless the company is pinned; a pin is the only way to keep a steward's value against the machine. Admin lists each steward's value replaced this way (Replaced by a newer filing).
- A company whose last attempt is `done` on today's filings is not retaken until a new periodic filing; the steward presses Extract now.
- Cash and burn store no filing acceptance: a history view counts them from when they were written.
- The user's read is current only; a dated view must not use it to explain an old meter.
- Massive.com's reading and the share audit are evidence and recommendations: neither writes a value, and the audit writes no flag until the steward presses Raise as findings.

## Acceptance questions

1. The steward fixed a share count last month and the company files a newer 10-Q with a clean cover count tonight. What is shown tomorrow?
2. The extractor flags a cash value for a company with nothing shown. What does a user see, and what does the steward see?
3. A user flags a share count they think is wrong. Does the value change, and who is told?
4. Massive.com's count differs from the count shown by a factor of three. What happens without a click?
5. Why is a company's market cap blank on a dashboard while its share count is shown in the Shared values block?
6. Does any call, grade or trigger read a share count or a cash value?

## Related

- Interactive flowchart: [platform-values.html](./platform-values.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Underneath: [periodic-filings.md](./periodic-filings.md) (the extractor), [companyfacts-xbrl.md](./companyfacts-xbrl.md); when it runs: [nightly-pass.md](./nightly-pass.md)
- Owning repo docs: `docs/PLATFORM_VALUES.md`, `docs/PLATFORM_EXTRACTION.md`, `docs/VALUE_FLAGS.md`, `docs/VENDOR_SHARE_CHECK.md`, `docs/STALE_COMPANIES.md`, `docs/INVARIANTS.md`
