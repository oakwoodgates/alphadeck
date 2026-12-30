# Onboarding flowchart

> **Verified against code, 2026-12-29.** The 30 backend files this chart cites are unchanged since that check (docstrings, comments and whitespace aside).

What happens between a write that adds companies to a card and those companies having their history loaded, traced from the code. Every basket writer calls `start_member_load`. Cold names (no other live card holds them, or their load is still pending) are queued; a few, outside the nightly window, load at once in a background fast lane, and the rest wait for the staged onboarding job, which the cron sidecar fires 30 minutes after its previous run ends and which refuses inside the window. A name is ready when its row is `done`: its Form 4 and 4/A, 8-K and 13D/G legs all succeeded. Until then the nightly reads only its last 30 days of Form 4 and 13D/G filings (no 4/A), runs its 8-K tape, filing index and price leg as for any name, and marks its cards' call rows `ingest_fresh=false`.

Where this reaches a call: it does not gate one. The call is assembled every night from whatever is stored, so a partly loaded name can still fire on recent filings and prices; `ingest_fresh=false` is the only mark, and the editions nightly holds the card. The price leg, split detection and gap fill have their own chart (`price-data`), as do the nightly's steps (`nightly-pass`) and the recording gate (`record-and-push`). Read this companion beside the interactive chart, [onboarding.html](./onboarding.html), and the owning docs (`docs/INGEST.md`, `docs/WORKBENCH.md`, `docs/ADMIN.md`, `docs/AUTH.md`).

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [onboarding.html](./onboarding.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

What happens between a write that adds companies to a card and those companies having their filing history loaded. Every basket writer calls `start_member_load` after its commit. A name no other live card holds is cold and gets a `security_onboarding` row. A few cold names, outside the nightly window, with room under the global ingest cap and (for a plain user) enough of today's allowance, take the fast lane: a background, cache-first `ingest_thesis` scoped to the new names. Otherwise the cold names wait for the staged onboarding job, which the cron sidecar fires 30 minutes after its previous run ends, refusing inside the nightly window: it fills split history, then runs each queued name's legs with a checkpoint after each. A name is `done` when its three history legs (Form 4 and 4/A, 8-K, 13D/G) succeed; price, filing index, fund shares and fundamentals are tail legs that never block it. Until then the nightly reads only the name's last 30 days of Form 4 and 13D/G filings and records its cards with `ingest_fresh=false`.

- `security_onboarding` (DATA, operational state updated in place): one row per company, `queued`, `in_progress`, `done` or `failed`, with `legs_done`, `attempts` and `last_error`.
- The facts the legs append (`fact_insider_txn`, `fact_corporate_event`, `fact_activist_stake`, `fact_filing_index`, `fact_price_eod`, `fact_fundamentals`, fund shares) and the split list (`security_split`, `security_split_history`), all DATA and append-only.
- Run records: the job's artifact under `data/onboard_runs/`, the fast-lane job's in-memory poll result, and `ingest_fresh=false` on the call rows of cards holding a name not yet `done`.
- Fast lane: At most `onboard_fast_lane_max` (5) cold names, outside the nightly window, under `ingest_jobs_max_running` (4), one `price_pull` unit per new name for a plain user
- Staged job: Every `ONBOARD_EVERY_S` (1800 s) after the last run ends; 50 names or 1500 s a run, 200 names attempted a day (counted from midnight market time); refuses 21:30 to 23:30 market time by default
- Done when: Form 4 (and 4/A), 8-K and 13D/G legs all succeeded; a failure re-queues, three failed runs mark `failed`, which the nightly then tries again on 3 more nights
- Meanwhile: The nightly windows Form 4 and 13D/G to 30 days, skips 4/A, caps the treatment at 300 names, and records `ingest_fresh=false`
- Invariants: #1 No lookahead, #7 Inverse loudness, #9 Recall is sacred, #12 Two tenant scopes, WB#1 Reversibility, WB#3 Honest loudness

## Path

- **1. A write adds companies: which lane** (app/routers/workbench.py::start_member_load · pipeline/onboarding.py::plan_promote)
  - `ADD` A Write Adds Companies: Every basket writer that adds companies calls `start_member_load` with the ids it added, after its own commit, so the job's connection sees the new basket rows.
  - `PLAN` Queue the Cold Names, Pick a Lane: A new name is cold when its queue row is queued, in progress or failed, or when it has no row and no other live card (any workspace) holds it.
  - `QUEUE` The Onboarding Queue: One row per (DATA tenant, company): status, `legs_done` (the checkpoint), `attempts`, `last_error`, `source` and the thesis that queued it.
  - `CLI` Operator CLI and Steward Retry: `--enqueue-thesis` queues a card's cold members (for a name added without a basket writer); `--retry-failed` and the Admin Retry put a `failed` name back to `queued` with its attempts and nightly retries reset and its checkpoint kept.
  - `LANE` Room for a Fast-Lane Job?: Two more checks, in order: the global ingest cap (`ingest_jobs_max_running` jobs across all cards; a card with a running job always has room, its new names merge into one follow-up run), then a plain user's `price_pull` allowance, one unit per new name, warm ones included.
  - `WAITQ` Names Wait for the Job: No fast-lane job starts.
- **2. The fast lane: a background ingest now** (workbench/ingest_jobs.py · pipeline/ingest_thesis.py · onboarding.mark_from_results)
  - `FJOB` The Fast-Lane Job: A daemon thread in the backend runs the job on its own connection (the job timeouts, named `alphadeck-writer:workbench-ingest`).
  - `FWALK` Scoped ingest_thesis: The nightly's per-card unit, scoped to the new names, each under its company lock:
  - `FMARK` History Legs Clean?: Inside the job, as soon as the ingest returns (not when the user polls), for each new name with a pending row: legs that did not fail are checkpointed; when Form 4, 8-K and 13D/G all succeeded the row is `done`, with any failed tail leg noted in `last_error`.
  - `FRES` The Job's Result: Done: a summary of rows appended per leg.
  - `FSKIP` What the Fast Lane Skips: No split detection before the price leg, no gap fill (no gap source), no forced Yahoo re-pull, no fundamentals (companyfacts), no monitors and no call.
  - `FPEND` Not Finished Here: The row stays `queued` with whatever legs were checkpointed.
- **3. The staged onboarding job** (scripts/daily_cron.sh::onboard_loop · pipeline/onboarding.py::run_batch · pipeline/split_history.py)
  - `CRON` The Sidecar's Onboarding Loop: In the cron sidecar's background, started after its boot block: one run, then a wait of `ONBOARD_EVERY_S` (1800 s) after it ends, forever.
  - `GUARD` Outside the Window, Alone?: Refuses inside the nightly window (`onboard_window_before_min` before to `onboard_window_after_min` after `RUN_AT`, which is `cron_run_at`, 22:30 market time by default: so 21:30 to 23:30, every calendar day), when another batch holds the job's lock (advisory id 3), or when a pass holds the call-of-record lock (read from `pg_locks`, never taken).
  - `SPLITH` Split History for Joining Names: Before the queue, every run: each live basket member with no `security_split_history` row (or an incomplete one with fewer than 3 attempts) gets Massive.com's splits executed since `DEFAULT_SINCE` (2024-10-01), checked against its SEC filings with the nightly's matcher, appended to the split list under its company lock.
  - `WORK` Queued Names a Live Card Holds: Queued and in-progress rows whose company a live card holds, a resumed row first, then the oldest.
  - `REFUSE` Refused: The run ends at once with one printed line.
  - `LEGT` Filing Index, Price, Fund Shares, Fundamentals: The filing index (display only), the price leg (Yahoo, 2 years, forced re-pull, no gap source, so no gap fill and no split detection), fund shares for an ETF, and the companyfacts fundamentals.
  - `LEGH` Form 4 and 4/A, 8-K, 13D/G: Each leg runs in full (no `filed_since`): every Form 4 and 4/A the submissions JSON's recent list holds, the 8-K item tape, and every 13D/G about the company, across its CIK lineage.
  - `ONE` Onboard One Name: Takes the company's write lock without waiting (a held company is `busy`, skipped this run), re-reads the row, marks it `in_progress` (which counts toward the daily cap), and runs the legs not yet checkpointed in order, checking before each leg whether to stop.
  - `EXTRACT` Platform Values for New Companies: After every company lock is released, the run extracts share counts and cash for never-extracted companies on a live card, within what is left of its time budget.
  - `FINISH` Every History Leg Succeeded?: Yes: `done`, with any tail-leg failure noted in `last_error`.
  - `YIELD` Yielded or Busy: The batch stops at the stop reason and names it on the artifact.
- **4. The nightly meets a name not yet loaded** (pipeline/daily.py::_OnboardingPlan · domain/onboarding.py · editions/nightly.py)
  - `PEND` Names Not Yet Loaded: The nightly reads every `queued`, `in_progress` and `failed` row once.
  - `WIN` Recent Filings Only: Form 4 and 13D/G read only filings filed within `onboard_nightly_window_days` (30) of the as-of, and no 4/A (its original may not be stored yet).
  - `RGATE` Record, Marked Not Fresh: A name still onboarding is never an error and never withholds the call.
  - `CALLROW` Call Row with ingest_fresh=false: The call is assembled from whatever is stored, so a name with a partial history can still fire on its recent filings and prices.
  - `DEFER` Deferred Tonight: Listed as onboarding, but no leg runs: no lock, no fetch, no fundamentals and no fetch-ahead job.
  - `MONEX` Not Judged Yet: Missing closes excludes a name still onboarding (windowed or deferred).
  - `EDHOLD` Editions Hold the Card: The editions nightly builds no page for a card with any member whose row is not `done` (failed included), and an editions cut stops after its read while any roster member is still loading.
- **5. Where it shows, and when it is ready** (The per-card read · Admin Onboarding · the next full walk)
  - `UNOTE` The Card's Onboarding Read: Returns the card's slice of the queue with its counts and each name's status, failed included.
  - `ADMIN` Admin Onboarding Panel: Counts by status, the nightly window, the latest run and why it stopped; each pending name with its checkpoint.
  - `FAILED` Failed After Three Runs: The job stops trying; the nightly's retry takes over for a name a live card holds.
  - `READY` History Loaded: From the next nightly the name is walked like any member (incremental, with 4/A), its cards can record `ingest_fresh=true`, missing closes and the fundamentals-lag flag judge it, and the editions nightly builds its cards' pages.
  - `NRETRY` The Nightly Tries Again: Late in the cron's live pass, after the calls are recorded: names a live card holds whose row is `failed`, or still waiting 24 hours after it was queued.
  - `HAND` The Nightly Keeps It Current: From here the name is an ordinary member: the nightly pass's legs, split detection and gap fill keep it current, and its cards' calls are recorded and pushed.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Cold | A queued, in-progress or failed row, or no row and no other live card holds the name | Queued; counts toward the fast-lane limit | `PLAN` |
| Fast lane | No cold name, or at most the limit of cold names and outside the nightly window | Background ingest now, else wait for the job | `PLAN` |
| Global ingest cap | Fewer running ingest jobs than the cap, or this card already has one | Kick or merge, else wait for the job | `LANE` |
| Allowance | A plain user has one `price_pull` unit left per new name | Units taken and the job kicked, else none taken and wait; units come back if the job does not start | `LANE` |
| May it run | Outside the window, no other batch, no pass holding the call-of-record lock, and that lock readable | Run, else refused with one line | `GUARD` |
| Batch bounds | Names this run, wall time, names attempted today | Stop between names or legs; the rest resume next run | `WORK` |
| Done | Form 4, 8-K and 13D/G legs all succeeded | done; else re-queued, failed after the attempts | `FINISH` |
| Try the load again | On a live card; `failed`, or waiting over 24 h; under 3 nights used; not tried this night; the cron's live pass | Up to 5 names in 900 s, least-tried first; `failed` after the third night | `NRETRY` |
| Windowed walk | Row queued, in progress or failed; among the first names met | Form 4 and 13D/G since asof minus the window, no 4/A | `WIN` |
| Fresh | No error, no busy company and no onboarding name on the card | `ingest_fresh` true, else false | `RGATE` |
| Stalled | Names waiting, oldest past the limit, no finished run within it, daily cap not reached | Loud stalled line on Admin | `ADMIN` |

## Scenarios

1. A User Adds Three New Names at Midday: `ADD [new ids] -> PLAN [cold] -> QUEUE -> LANE [kick the job] -> FJOB -> FWALK [results] -> FMARK [job ends] -> FRES -> READY -> HAND`
2. Forty New Names Go to the Staged Job: `ADD [new ids] -> PLAN [cold] -> QUEUE [queued rows] -> WAITQ [next job run] -> CRON -> GUARD [runs] -> SPLITH -> WORK [per name] -> ONE -> LEGH [then] -> LEGT -> FINISH [done] -> READY -> HAND`
3. The Nightly Reaches a Name Still Loading: `ADD [new ids] -> PLAN [cold] -> QUEUE -> WAITQ [the nightly reads the queue] -> PEND [first 300] -> WIN [monitors] -> MONEX -> RGATE [records] -> CALLROW -> EDHOLD`
4. A Plain User's Daily Limit Is Spent: `ADD [new ids] -> PLAN [cold] -> QUEUE -> LANE [no room] -> WAITQ`
5. A History Leg Fails Three Runs: `WORK [per name] -> ONE -> LEGH [then] -> LEGT -> FINISH [3 failed runs] -> FAILED [Retry] -> ADMIN -> UNOTE`
6. The Job Runs Into the Nightly Window: `CRON -> GUARD [runs] -> SPLITH -> WORK [per name] -> ONE [stop or busy] -> YIELD -> REFUSE`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| The nightly's retry | `backend/pipeline/onboard_retry.py` | `run, is_due, due, retry_note, MAX_NIGHTS, MAX_NAMES_PER_NIGHT, BUDGET_S` | `NRETRY` |
| The one load lane for added companies | `backend/app/routers/workbench.py` | `start_member_load, _plan_lane, _kick_member_ingest, _run_member_ingest, get_thesis_onboarding, get_member_ingest_job` | `ADD` |
| Fast-lane jobs and the global cap | `backend/workbench/ingest_jobs.py` | `start_ingest_job, has_room, IngestCapReached, IngestJobError` | `FJOB` |
| Daily allowance | `backend/app/allowance.py` | `consume, take, exempt` | `LANE` |
| Queue, lanes, the job and the readout | `backend/pipeline/onboarding.py` | `plan_promote, cold_ids, enqueue_cold, mark_from_results, run_batch, onboard_one, _run_leg, finish, retry, readout, pending_status` | `WORK` |
| The legs | `backend/pipeline/ingest_thesis.py` | `ingest_thesis, _ingest_one, _form4_leg, _form8k_leg, _schedule13_leg, _filing_index_leg` | `LEGH` |
| Split history for joining names | `backend/pipeline/split_history.py, backfill_splits.py` | `fill, needing, DEFAULT_SINCE` | `SPLITH` |
| The nightly's treatment | `backend/pipeline/daily.py, backend/domain/onboarding.py` | `_pending_onboarding, _OnboardingPlan, print_onboarding, OnboardingWindow` | `PEND` |
| Who else reads the queue | `backend/pipeline/missing_closes.py, data_flags.py, backend/editions/nightly.py, cut.py` | `run_missing_closes, fundamentals_lags, loading_names, new_run` | `MONEX` |
| Steward readout and Retry | `backend/app/routers/admin_onboarding.py` | `get_onboarding, retry_onboarding` | `ADMIN` |
| The sidecar loop | `backend/scripts/daily_cron.sh` | `onboard_loop` | `CRON` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| A write that adds companies (Workbench save, Build Studio adds, fund and SPAC attach) | Any signed-in user, for a card in their workspace | `require_user`; the workspace caps; the `price_pull` allowance for the fast lane (a steward and the system principal are exempt) |
| `GET /workbench/theses/{thesis_id}/onboarding`, `GET /workbench/theses/{thesis_id}/ingest/jobs/{job_id}` | Any signed-in user, own card | `require_user`; the card must be in the caller's workspace; raw leg errors shown to a steward only |
| `GET /admin/onboarding`, `POST /admin/onboarding/{security_id}/retry` | Steward | `require_super_admin` on the router (`backend/app/main.py`) |
| `python -m pipeline.onboarding` (`--status`, `--enqueue-thesis`, `--retry-failed`) | The cron sidecar's loop; the operator | Refuses inside the nightly window, beside another batch, or while a pass holds the call-of-record lock |
| `python -m pipeline.split_history --apply` | The operator | Runs under the onboarding job's lock and rules (`run_split_history_now`) |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_ONBOARD_FAST_LANE_MAX`, `_WINDOW_BEFORE_MIN`, `_WINDOW_AFTER_MIN`, `_BATCH_MAX_NAMES`, `_BATCH_BUDGET_S`, `_DAILY_MAX_NAMES`, `_MAX_ATTEMPTS`, `_NIGHTLY_WINDOW_DAYS`, `_NIGHTLY_MAX_NAMES`, `_STALLED_AFTER_H` | `backend/domain/settings.py` | No |
| `ALPHADECK_ONBOARD_EVERY_S` (backend, for Admin Issues) and the sidecar's `ONBOARD_EVERY_S`, `ONBOARD_TIMEOUT_S` | `backend/domain/settings.py`; `backend/scripts/daily_cron.sh` | Yes (backend; cron from the same host variable) |
| `ALPHADECK_CRON_AT` (the window's anchor) | `backend/domain/settings.py` (`cron_run_at`) | Yes (backend, cron) |
| `ALPHADECK_INGEST_JOBS_MAX_RUNNING`, `ALPHADECK_ALLOWANCE_PRICE_PULL_PER_DAY` | `backend/domain/settings.py` | Yes (backend) |
| `ALPHADECK_INGEST_LOCK_WAIT_S`, `ALPHADECK_INGEST_JOB_RUNNING_TTL_S`, `ALPHADECK_INGEST_JOB_FINISHED_TTL_S` | `backend/domain/settings.py` | No |
| `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_YAHOO_RATE_PER_SEC`, `MASSIVE_API_KEY` | `backend/domain/settings.py` | Yes (backend, cron) |

## Known limits

- "History" is what the company's submissions JSON lists under `filings.recent`; the filing legs do not walk its older pages, so a heavy filer's oldest Form 4s are not loaded.
- Split history reaches back to 2024-10-01 (`DEFAULT_SINCE`), not the company's whole life, and needs `MASSIVE_API_KEY`.
- The fast lane runs no split detection, no gap fill and no fundamentals; a fast-lane name gets those from the next onboarding batch (split history) and the next nightly.
- A warm new name in a closed lane (window, cap or allowance) gets no load until the nightly. A write that adds only warm names takes the fast lane even inside the nightly window.
- The cold test takes another live card's membership as proof the history is loaded; a name added to that card by a path that queued nothing is the exception. `--enqueue-thesis` queues one by hand.
- A `failed` name keeps the windowed walk and `ingest_fresh=false` on every card holding it, and holds those cards' editions pages, until the nightly's retry or a steward's Retry loads it.
- A parked name (no live card holds it) is loaded by nothing, however long it waits; adding it to a card starts it.
- The fast-lane job's state is in the backend's memory: a restart loses the poll, though the queue rows resume in the staged job.
- Nothing gates a call on readiness: a partly loaded name is assembled into the call each night, marked only by `ingest_fresh=false`.

## Acceptance questions

1. A plain user saves a card at 14:00 adding three companies no other live card holds. Which lane loads them, what does that lane skip that the nightly runs, and when is each name `done`?
2. The same save at 22:00. What happens tonight and after?
3. A name's Form 4 leg fails on three onboarding runs. Where does anyone see it, and what does the nightly do with it meanwhile?
4. A batch of 400 cold names is queued. What does tonight's pass do with them?
5. A name's price leg fails in the onboarding job but its history legs succeed. Is it ready?

## Related

- Interactive flowchart: [onboarding.html](./onboarding.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Step detail: [price-data.md](./price-data.md) (the price leg, split history and detection, gap fill), [nightly-pass.md](./nightly-pass.md) (the pass's steps), [record-and-push.md](./record-and-push.md) (the recording gate and `ingest_fresh`), [submissions-json.md](./submissions-json.md), [form-4-and-4a.md](./form-4-and-4a.md), [form-8k.md](./form-8k.md), [schedule-13d-13g.md](./schedule-13d-13g.md), [companyfacts-xbrl.md](./companyfacts-xbrl.md), [periodic-filings.md](./periodic-filings.md) (the extraction step)
- Owning repo docs: `docs/INGEST.md`, `docs/WORKBENCH.md`, `docs/ADMIN.md`, `docs/AUTH.md`, `docs/FEED_LOOP.md`, `docs/PLATFORM_EXTRACTION.md`
