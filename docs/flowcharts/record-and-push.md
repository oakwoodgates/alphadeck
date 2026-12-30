# Record and push flowchart

> **Verified against code, 2026-12-29.** The 14 backend files this chart cites are unchanged since that check (docstrings, comments and whitespace aside).

What happens to an assembled call, traced from the code: which nights and theses a pass records, the recording gate, what `calls_repo.record_if_changed` counts as a change, how a state or verdict move, a newly armed name or an Armed first call becomes a loud, quiet or never-posted push, the pass-end digest, where each workspace's pushes go, and how the live card, the record and the user's decision log relate. Read this companion beside the interactive chart, [record-and-push.html](./record-and-push.html); the owning docs are `docs/FEED_LOOP.md` and `docs/BOARD.md`.

In one line: a healthy night appends one row per thesis (a same-night re-run appends only when the card changed); a push follows a state or verdict move, a name newly armed on an Armed card or an Armed first call, after the commit, and only a move into Armed, an Armed first call or an armed upgrade is loud; a move to a non-Armed state is never posted as its own push, and leaving Armed is told only as a line in the quiet digest.

Upstream, the `call-assembly` chart covers everything before the `CallCard`; [breakout-to-call.md](./breakout-to-call.md) follows one signal family through to the card.

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [record-and-push.html](./record-and-push.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

What happens to a `CallCard` once it is assembled. The nightly pass (`pipeline.daily`) decides whether a night runs at all and whether a thesis's ingest was healthy enough to record; it assembles the card without writing, reads the latest call of record at or before the night as the baseline, and appends to the immutable `calls` log only when that night holds no row yet or the card differs in substance from the night's latest row. After the commit, a state or verdict move against the baseline, a name newly armed on a card Armed on both, or an Armed first call becomes a `TransitionEvent` that the pure push policy sorts into loud (into Armed, an Armed first call, or an armed upgrade), quiet (another armed-to-armed move) or record-only (every move to a non-Armed state); names newly armed inside a card that stayed Armed and not listed by a loud push, and every thesis that left Armed, go into one quiet digest per workspace at the end of the pass. Each workspace's pushes go to its users' own Slack webhooks, else the operator's channel when the workspace holds an enabled super admin, else the log. Separately, `GET /theses/{id}/call` recomputes the card live and never writes `calls` (it fills only the call cache), the Board's record view reads the row in effect, and a user's take, pass, close or void (a take on a card that is not Armed is the gate override) appends to the decision log, which the next read turns into a position.

- The `calls` log of record: one appended row per thesis per recorded night (more only when a same-night re-run changes the card), with `ingest_fresh`, `ingest_errors`, `config_hash`, `code_sha` and `run_kind` stamped beside the card.
- Pushes: a `TransitionEvent` per state or verdict move, newly armed name on an Armed card, or Armed first call (loud `armed` / `upgrade`, quiet `downgrade` / `mixed` / `changed`, never-posted `record_only`), and one quiet pass-end digest per workspace of names newly armed in already-Armed cards and of theses that left Armed.
- The decision log (`operator_decision`): append-only take, pass, close and void rows, each carrying the state and verdict of the call that stood for its date.
- When a night records: A session night, not refused, not a catch-up no-op; per thesis, not skipped by a catch-up and not withheld (`--no-live`, or an ingest that raised or errored on every name)
- What "changed" means: No row yet for (thesis, as-of), or `_canonical(card)` differs from that night's latest row; the provenance stamps are never compared
- Loud: Into Armed from any state, an Armed first call, or Armed to Armed with grade or armed-name count up and nothing down
- Never sent: Any move to a non-Armed state (a de-arm, a lapse, Armed to Managing; leaving Armed is a digest line), a first call that is not Armed, a withheld or no-live pass, a backfill
- Invariants: #1 No lookahead, #5 Advisory only, #6 Explainability, #7 Inverse loudness, #12 Two tenant scopes, #13 Pure assembler

## Path

- **1. Which Nights and Theses Run** (pipeline/daily.py::main · _catch_up_is_noop · cron_run_log.already_ran_live · night_coverage.on_time_theses)
  - `IN_PASS` A Pass for Night D: The cron sidecar runs `python -m pipeline.daily --run-kind cron --late-ok` for the night it slept toward, and `--catch-up` at boot and after a long sleep.
  - `D_ASOF` Past or Non-Session As-Of?: A hand-typed `--asof` older than the last expected night is refused (exit 2), because the pass would assemble that night with today's knowledge and append a scored row.
  - `REFUSED` No Lock, No Artifact, No Row: The pass never starts: no call of record, no run artifact, no push.
  - `D_CATCHUP` Night Already Run, or Pass Busy?: A `--catch-up` is a no-op when a finished live pass for the night, started at or after that night's `RUN_AT`, already recorded for some thesis.
  - `NOOP` Catch-Up Not Needed or Pass Already Running: The night's record stands as the earlier pass wrote it.
  - `D_ONTIME` Thesis Already Holds an On-Time Row?: Read once before the loop: a thesis with a non-reconstructed row for the night recorded inside its on-time window (from `RUN_AT` to EDGAR's next open, 06:00 market time on the next weekday) is skipped outright on a catch-up: no ingest, no card, no row, no push.
  - `SKIPPED` Thesis Left Alone: The honest on-time row stays the night's record; nothing later may supersede it.
- **2. Recording Gate, Card and Baseline** (pipeline/daily.py::_run_daily_loop · call_for_thesis(record=False) · calls_repo.latest_at_or_before)
  - `D_GATE` Ingest Good Enough to Record?: After the thesis's ingest, the gate withholds the night for this thesis when the pass is `--no-live`, when the ingest raised, or when names existed and every one errored.
  - `WITHHELD` Night Not Recorded for This Thesis: A thesis withheld for a real reason is missing from the night.
  - `CARD` Assembled CallCard for Night D: The card is assembled without writing, by the same `assemble_from_pit` every read uses; the `call-assembly` chart covers everything up to here.
  - `PRIOR` Latest Record At or Before D: One read serves both the transition check and the record compare: the newest row with `asof <= D` (by as-of, then `seq`), reconstructed rows included. `<=`, never `<`, so a second pass on the same night compares with the first pass's row and never re-announces its move.
  - `STAMPS` Ingest Health and Run Identity: `ingest_fresh` is true only when no name errored, none was held past another writer's company lock and none is still onboarding; `ingest_errors` counts the errored names. `config_hash` is the pass's one `CallConfig`, `code_sha` the image's `ALPHADECK_IMAGE_SHA` (null when unknown), `run_kind` the flag.
- **3. Record If Changed** (repositories/calls_repo.py::record_if_changed · _canonical · append)
  - `D_SAMEASOF` A Row for (Thesis, D) Already?: The first pass of a night always appends: the change compare runs only against a row for the same as-of.
  - `D_CANON` Card Differs in Substance?: Both cards are dumped to JSON with dict keys sorted, every list's elements sorted and floats rounded to 9 places, then compared as strings.
  - `NOROW` Same-Night Re-Run, Same Card: Nothing is appended.
  - `APPEND` Insert One calls Row and Commit: One `INSERT` of the card (jsonb) with its state, verdict and the stamps, then the thesis's own commit.
  - `CALLS_LOG` calls: The accountability log under the thesis's workspace.
- **4. Transition, Push Policy and Digest** (pipeline/push_policy.py · notify/policy.py::classify · notify/__init__.py::TransitionEvent)
  - `D_MOVE` An Event vs the Baseline?: An event exists when the state or the verdict differs from the baseline, when the baseline and the card are both Armed and a name is armed now that was not armed on the baseline, or when there is no baseline and the card is Armed.
  - `NOPUSH` Recorded, No Push: No transition push and no `TRANSITION` log line: the appended row is the move's trace.
  - `D_CLASS` Which Push Class?: Not into Armed: `record_only`.
  - `RECORD_ONLY` Any Move to a Non-Armed State: The notifier writes one `TRANSITION` log line and posts nothing.
  - `LOUD` Red Header, Every Armed Name: The compact company-level push: the thesis header, every armed name (ticker, else company name, else security id), then each name's trigger kinds and grade.
  - `QUIET` Still Armed, Weaker or Mixed: Line 1 states what moved ("core → flip", "3 → 2 names"; a grade rise appears only inside a mixed move), the verdict arrow (the verdict alone when it held) and any timing note; line 2 the card-carried reasons: each name no longer armed with its breakdown label, and the confirmation detail when that grade moved.
  - `DIGEST` Digest Lines: Newly Armed, Left Armed: When the baseline and the new card are both Armed, the names armed now that were not armed on the baseline become this thesis's digest line, in card rank order, unless a loud push already listed them.
  - `SEND_DIGEST` The Quiet Digest: After the loop, each workspace with any lines gets one quiet digest: the newly armed names first, then the theses no longer armed.
- **5. Where a Push Goes** (notify/__init__.py::notifier_for_workspace · SlackNotifier · LogNotifier · user_meta_repo.webhooks_by_workspace)
  - `DEST` The Workspace's Notifier: Read once before the loop: every enabled user's own Slack webhook from the Settings page, deduplicated; else the operator's `SLACK_WEBHOOK_URL`, only when the workspace holds an enabled super admin; else the log only.
  - `SLACK` One POST per URL: Every push the class allows is posted once to each of the workspace's URLs; one bad URL never starves the next.
  - `LOGLINE` The Log Record: Every transition and every digest is logged once, before the notifier decides whether to post, whatever the class and however many URLs; so in every scenario this line comes before any Slack post.
  - `DELIV` user_meta.slack_last_*: After each armed-call push (loud or quiet) or digest POST to a user's own webhook, the pass records the outcome for every enabled user who saved that URL, in its own short commit and only when the connection is idle.
- **6. Live Read, Record Read and the Decision Log** (app/routers/theses.py::get_call · list_theses · post_decision · repositories/decisions_repo.py)
  - `LIVE` The Live Card: Recomputed from the facts on every read; it writes only the call cache, never `calls`.
  - `RECREAD` The Record in Effect: The nightly call of record in effect at D for each thesis: the row with the greatest (asof, seq) on or before D, one query, never recomputed.
  - `DECIDE` Log a Take, Pass, Close or Void: Logs a decision the user made elsewhere; nothing routes or blocks.
  - `D_OVERRIDE` A Take While the Card Is Not Armed?: The server has no override action and never checks the state: a take is accepted in any state.
  - `OVERRIDE` Take with a Not-Armed Stance: Like every decision row, the take stores the state and verdict of the call that stood (reconstructed rows included), not the live card the user was looking at: the newest call of record for a take dated today, else the newest one for a night before its date, as recorded by the end of that date.
  - `DLOG` operator_decision: One row per decision under the thesis's workspace: action, `decision_date` (valid time), security, shares, price, reason, `voids`, the stance and `recorded_at`.
  - `POSITION` Open Position -> Managing: The latest non-voided take or close with `decision_date <= asof` and `recorded_at <= known_at` decides: a take is an open position, a close none.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| As-of allowed | Not older than the last expected night (unless --catch-up, --late-ok or --no-live); a market session (unless --no-live or --allow-non-session) | Run, or refuse (exit 2) / sidecar no-op (exit 4) | `D_ASOF` |
| Catch-up guard | A finished live pass for D started at or after RUN_AT recorded for some thesis (and, with --retry-partial, missed none) | No-op, else run under the lock | `D_CATCHUP` |
| Catch-up skip | A non-reconstructed row for D recorded inside its on-time window | Skip the thesis entirely | `D_ONTIME` |
| Recording gate | --no-live; the ingest raised; every name errored | Withheld: no card, row or push | `D_GATE` |
| Record if changed | No row for (thesis, D), or `_canonical` differs from the newest one | Append one row; else nothing | `D_SAMEASOF` |
| Transition | State or verdict differs from the baseline; or both Armed and a name newly armed; or no baseline and the card Armed | TransitionEvent, sent after the commit | `D_MOVE` |
| Push class | Target state; grade and armed-name directions on an armed-to-armed move | record_only, armed, upgrade, downgrade, mixed, changed | `D_CLASS` |
| Digest line | Baseline and card both Armed; a name armed now and not on the baseline; not already listed by a loud push | One name on the workspace's pass-end digest | `DIGEST` |
| Left-armed line | Baseline Armed and the card neither Armed nor Managing; or both Armed, no event built, and a name de-armed | One line under the digest's "No longer armed" heading: the move (or "still armed") and each name with its breakdown label | `DIGEST` |
| Destination | Users' own webhooks; else the operator's URL if the workspace has an enabled super admin; else the log only | Slack adapter or log only | `DEST` |
| Decision validity | Date not in the future and not before the card's latest take or close; take needs flat, close needs open; the company is on the card; a void needs a real, unvoided, non-void target, and for a take or close the latest one | Row appended, else 422 | `DECIDE` |

## Scenarios

1. A card moves into Armed on tonight's pass: `IN_PASS -> D_ASOF [allowed] -> D_CATCHUP [run, lock held] -> D_ONTIME [no: ingest the thesis] -> D_GATE [record] -> CARD -> PRIOR -> D_SAMEASOF [none for D] -> APPEND [committed] -> CALLS_LOG -> D_MOVE [an event] -> D_CLASS [armed / upgrade] -> LOUD -> DEST [always] -> LOGLINE -> SLACK [a user's own URL] -> DELIV`
2. A second pass the same night, card unchanged: `IN_PASS -> D_ASOF [allowed] -> D_CATCHUP [run, lock held] -> D_ONTIME [no: ingest the thesis] -> D_GATE [record] -> CARD -> PRIOR -> D_SAMEASOF [row for D exists] -> D_CANON [identical] -> NOROW`
3. The last armed name de-arms: `IN_PASS -> D_ASOF [allowed] -> D_CATCHUP [run, lock held] -> D_ONTIME [no: ingest the thesis] -> D_GATE [record] -> CARD -> PRIOR -> D_SAMEASOF [none for D] -> APPEND [committed] -> CALLS_LOG -> D_MOVE [an event] -> D_CLASS [record_only] -> RECORD_ONLY [logged, never posted] -> DIGEST [pass end] -> SEND_DIGEST -> DEST [always] -> LOGLINE -> SLACK [a user's own URL] -> DELIV`
4. A second name arms, verdict unchanged: `IN_PASS -> D_ASOF [allowed] -> D_CATCHUP [run, lock held] -> D_ONTIME [no: ingest the thesis] -> D_GATE [record] -> CARD -> PRIOR -> D_SAMEASOF [none for D] -> APPEND [committed] -> CALLS_LOG -> D_MOVE [an event] -> D_CLASS [armed / upgrade] -> LOUD -> DEST [always] -> LOGLINE -> SLACK [a user's own URL] -> DELIV`
5. A cache-only run on a dev stack: `IN_PASS -> D_ASOF [allowed] -> D_CATCHUP [run, lock held] -> D_ONTIME [no: ingest the thesis] -> D_GATE [withhold] -> WITHHELD`
6. A catch-up after the host was off: `IN_PASS -> D_ASOF [allowed] -> D_CATCHUP [run, lock held] -> D_ONTIME [yes] -> SKIPPED`
7. The user logs an early entry on a Warming card: `DECIDE -> D_OVERRIDE [yes] -> OVERRIDE -> DLOG -> POSITION [next read] -> LIVE`
8. The live card and the record disagree: `CARD [same assembly, record=False] -> PRIOR -> D_SAMEASOF [none for D] -> APPEND -> CALLS_LOG [row in effect at D] -> RECREAD -> LIVE`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Pass entry, refusals, catch-up guard, lock | `backend/pipeline/daily.py` | `main, past_asof_refusal, non_session_refusal, _catch_up_is_noop, EXIT_NOT_A_SESSION` | `D_ASOF` |
| On-time window and the night's runs | `backend/pipeline/night_coverage.py, backend/pipeline/cron_run_log.py` | `on_time_theses, read_on_time_theses, night_timing, is_late, already_ran_live, night_fully_recorded` | `D_ONTIME` |
| Per-thesis loop: gate, assemble, baseline, record, push, digest | `backend/pipeline/daily.py` | `_run_daily_loop, _catch_up_skip_set, _WorkspaceNotifiers, _send_transition, _push_timing, _delivery_recorder, _failed_to_record, _partial_night` | `D_GATE` |
| Assembly without writing | `backend/pipeline/call_for_thesis.py` | `call_for_thesis, _position` | `CARD` |
| The call of record | `backend/repositories/calls_repo.py` | `record_if_changed, _canonical, append, latest_at_or_before, latest_for_thesis, in_effect_for` | `D_SAMEASOF` |
| Transition enrichment and the digest | `backend/pipeline/push_policy.py` | `pushable, transition_event, armed_ids, covers_names, newly_armed, digest_entry, left_entry, ever_armed, split_rearms, send_digest` | `D_MOVE` |
| Push class | `backend/notify/policy.py` | `classify, LOUD_KINDS, grade_rank` | `D_CLASS` |
| Events, notifiers, delivery | `backend/notify/__init__.py` | `TransitionEvent, DigestEvent, DigestLeft, SlackNotifier, LogNotifier, notifier_for_workspace, deliver` | `DEST` |
| Destinations and last delivery | `backend/repositories/user_meta_repo.py` | `webhooks_by_workspace, record_slack_delivery` | `DELIV` |
| Live read, record read, decisions | `backend/app/routers/theses.py, backend/app/decision_log.py` | `get_call, read_call, list_theses, post_decision, list_decisions, lock_card, check, standing_call` | `LIVE` |
| Live card cache | `backend/app/call_cache.py` | `CallCache` | `LIVE` |
| Serve clock | `backend/domain/market_time.py` | `serve_view, serve_decisions_asof, market_clock` | `LIVE` |
| Decision log and position | `backend/repositories/decisions_repo.py` | `append, list_for_thesis, derived_position, effective_position` | `DLOG` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| The nightly record and push (`pipeline.daily`) | Machine (cron sidecar, prod only); a manual run by the operator | `_run_daily_loop`; `calls_repo.record_if_changed`; `notify.policy` |
| `GET /theses/{id}/call` (live card) | The card's user, own workspace | `get_thesis_or_404`; writes nothing |
| `GET /theses?with_call=true&asof=` (record in effect) | The user, own workspace | `calls_repo.in_effect_for` |
| `POST /theses/{id}/decisions` (take, pass, close, void; the override) | The card's user, own workspace | `post_decision`; append only |
| Own Slack webhook | Each user, Settings page | `user_meta.slack_webhook_url`; `notifier_for_workspace` |
| Operator's channel (`SLACK_WEBHOOK_URL`) | Operator, by env; reached only by a workspace with an enabled super admin | `notifier_for_workspace` |

## Settings

| Setting or flag | Owner | Read by |
|---|---|---|
| `ALPHADECK_CRON_AT` (`Settings.cron_run_at`) | Operator, compose env | Past-as-of refusal, catch-up guard, on-time window |
| `SLACK_WEBHOOK_URL` (`Settings.slack_webhook_url`) | Operator, compose env | `notifier_for_workspace`, `get_notifier` |
| `ALPHADECK_IMAGE_SHA` (`Settings.image_sha`) | Image build | `calls.code_sha` |
| `user_meta.slack_webhook_url` | Each user, Settings page | `webhooks_by_workspace` |
| `--run-kind`, `--catch-up`, `--retry-partial`, `--late-ok`, `--allow-non-session`, `--no-live` | Cron sidecar or the operator | `pipeline.daily.main` |
| `DEFAULT_CONFIG` (`domain/config.py`) | Operator, by PR with a rule-log entry | The pass's one `cfg` and `calls.config_hash` |

## Known limits

- With the verdict held, an Armed card builds an event only when a name newly armed: a grade change alone is not pushed at all, and a dropped name alone reaches the user only as a digest line.
- The names direction compares counts, so a name swapped in for one that de-armed is a quiet `changed` push; the new name reaches the user through the digest.
- A first call is judged against no row at or before its as-of: an Armed one is pushed loud, any other is not.
- Every move to a non-Armed state is record-only; leaving Armed reaches the user only as a digest line, save Armed to Managing after a logged take, which only the card and the record show.
- A push is sent after its record commits; a process that dies in between loses that push, and the next pass does not resend it (the baseline is the committed row).
- The decision row's stance is a recorded row, which can lag the live card the user acted on until the next pass. A back-dated decision takes the row that stood for its date; a date alone cannot place a fill before or after that night's pass.
- The server has no override action and never checks the state on a take; the gate is the UI's friction copy plus the stance on the row.
- The live card is never the record: it reads today's knowledge for a live as-of and can differ from the night's row.

## Acceptance questions

1. The card was Warming last night and is identical tonight. Does tonight's scheduled pass write a row?
2. An Armed card gains a second armed name and its verdict stays `core_entry`. What is sent?
3. A card goes from Armed to Warming after a breakdown. Is anyone told?
4. A workspace has no user webhook and no super admin. Where does its loud push go?
5. A user logs a take on a Warming card. What is stored, and what changes?
6. Does `GET /theses/{id}/call` ever write to `calls`?

## Related

- Interactive flowchart: [record-and-push.html](./record-and-push.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Upstream: the `call-assembly` chart (everything before the `CallCard`); [breakout-to-call.md](./breakout-to-call.md)
- Owning repo docs: `docs/FEED_LOOP.md`, `docs/BOARD.md`, `docs/CRON_SIDECAR.md`, `docs/SCOREBOARD.md`, `docs/INVARIANTS.md`
