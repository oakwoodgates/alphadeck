# Editions flowchart

> **Code changed since last check** (verified 2026-12-30). Changed since then: `backend/domain/rule_log.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

What an edition is and how one is made, traced from the code: the engine and its fingerprint, the operator's Edition 1, when the nightly job runs and when it tries a cut, the substance comparison that decides whether to cut (a text-only difference cuts nothing), what a cut writes, the operator's reset into a new generation and the purge with its guards, and what a reader sees after each. Read this companion beside the interactive chart, [editions.html](./editions.html); the owning doc is `docs/EDITIONS.md`.

In one line: a stored edition is a frozen public-clock re-run that grows one page a night; it is replaced only when a rules change or a data repair changes a call in substance, at most once a market day, and nothing deletes from the store but the operator's purge of retired editions.

Upstream, [record-and-push.md](./record-and-push.md) writes the `calls` log an edition is checked against; [scoreboard.md](./scoreboard.md) is how a read scores an edition.

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [editions.html](./editions.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

An edition is a frozen re-run of today's call rules over one workspace's history, stored beside the record and scored by the Scoreboard. Edition 0 is the `calls` log itself and is never stored; Edition N >= 1 re-runs every thesis from the night each company joined its basket, on the public clock, never past its cut. The operator publishes a workspace's Edition 1 by hand. Every night after a finished live pass, `editions.run nightly --apply` first runs the automatic cut: when the engine fingerprint changed or a data repair changed rows since the current edition was last checked, it re-runs and compares on substance (the comparison "What changed" uses: states, verdicts, armed companies and their grades and `exit_by`, arm episodes). A change of substance cuts Edition E+1, closes E and inks E's open scores; a text-only difference records `trial_no_change` on E and cuts nothing. Then the job appends tonight's page to the current edition, inks matured episodes once and checks tonight's page against tonight's recorded call. A reset retires a workspace's editions without deleting a row; the operator's purge is the one delete, of retired editions only.

- The editions store (WORKSPACE scope, append-only): `edition` (number, generation, parent, label, causes, engine fingerprint, cut), `edition_entry` join dates, `edition_call` pages (`rerun`, `nightly`, `catchup`), `edition_event` (`published`, `paged`, `trial_no_change`, `closed`), `edition_outcome` ink, `edition_cause`.
- `edition_reset` (one row per reset, starting a generation) and `edition_purge` (one row per purge); both are never updated or deleted (`no_update` and `no_delete` triggers on each).
- A run artifact per workspace in `data/edition_runs/` carrying the one Admin line, and a run directory per trial or cut in `data/editions/runs/`.
- Never a `calls` row: an edition only reads the log.
- Starts a trial: The engine fingerprint (or its version) differs from the last one checked for the current edition, or a journaled repair that changed at least one row was applied since
- Cuts a new edition: A change of substance: thesis state or card verdict, a company armed or watched, an armed company's verdict, grades or `exit_by`, an episode appearing, moving or vanishing, or a lost thesis
- Cuts nothing: Text, evidence or scores alone: E records `trial_no_change` and tonight's page goes on E
- At most: One new edition per market day per workspace; a loading company defers it
- Invariants: #1 No lookahead, #6 Explainability, #7 Inverse loudness, #12 Two tenant scopes, #13 Pure assembler

## Path

- **1. The Engine, Join Dates and the Fingerprint** (editions/engine.py · editions/entry.py · editions/fingerprint.py · domain/rule_log.py)
  - `ENGINE` The Editions Engine: Every input is read in one REPEATABLE READ snapshot into a DuckDB mirror on the public clock, cut at `known_by`.
  - `JOIN` Join Dates: Exact: a company first appearing in a later basket snapshot joined when it was taken.
  - `FP` The Engine Fingerprint: Hashes the `CallConfig`, the logic of every engine module (`signals`, `calls`, `domain`, `replay`, `editions` and a listed set of others) as an AST with docstrings and comments dropped, and the values of `market_tz` and `price_settle_time`.
  - `CALLS` The calls Log (Read Only): An edition never writes `calls`.
  - `RULELOG` The Rule Log: A call-logic PR appends an entry.
- **2. Edition 1: Trial and Publish (the operator's)** (editions/run.py::run_trial · run_publish · store_edition)
  - `TRIAL` A Trial Run Into a Directory: Re-runs one workspace (default the founding one) at `--known-by` (default now) through `--end` (default its latest recorded night) and writes cards, join dates, frozen thesis bodies, a self-check and a preview against the record, all to a run directory.
  - `PREVIEW` Self-Check and Preview: The last night's re-run card against that night's recorded call (match, mismatch, no page), and the re-run's episodes and returns beside the record's.
  - `D_PUB` Publish Refused?: Refused (exit 2, nothing run or written) when the workspace already holds Edition 1 or an edition at the same cut in its current generation, has no live card, or (without `--end`) has no honest recorded night yet.
  - `PUB_REF` Nothing Run or Written: One sentence names why.
  - `STORE` store_edition, One Transaction: The edition row (in the workspace's current generation), its join dates, one `rerun` page per thesis-night, the `published` event with the frozen thesis bodies, and for a cut the causes and the parent's close.
  - `STORE_T` edition · edition_entry · edition_call · edition_event: Each page carries the edition's cut and engine fingerprint.
- **3. When the Nightly Job Runs** (backend/scripts/daily_cron.sh::editions_nightly · editions/nightly.py::pass_gate · pipeline/run_lock.py)
  - `CRON` editions_nightly After the Backup: Runs once per wake right after the post-pass backup, bounded by `EDITIONS_TIMEOUT_S`, off when `EDITIONS_NIGHTLY=0`.
  - `MANUAL` A Cut by Hand: Runs the same cut outside the nightly, in the cron container, at the database's now.
  - `D_GATE` Newest Run a Finished Live Nightly Pass?: Reads the newest run artifact: it must be a nightly pass, finished, not `--no-live`, with a readable as-of.
  - `GATE_SKIP` No Page Tonight: Nothing runs, not even the cut.
  - `D_LOCK` Editions Lock Free, No Pass Running?: The job takes the editions lock (shared by nightly, cut, reset and purge) and only probes the call-of-record lock, so it never delays a pass.
  - `LOCKED` Another Job Holds a Lock: Nothing written for the refused workspace, and no artifact.
- **4. The Automatic Cut: Events and Trials** (editions/cut.py::run_cut · detect · rules_trial · new_run)
  - `D_EVENT` A Current Edition, and an Event Since Its Check?: The current edition E is the newest in the current generation, not closed.
  - `REPAIRJ` data_repair: Each `--apply` or `--revoke` of a repair CLI that rewrites fact history (`pipeline.repair_shares_cover_dates` among them) journals one row with its rows changed and a summary; a dry run journals nothing.
  - `NOEVENT` No Edition, or No Event: No current edition (nothing published, or a reset retired them all): no trial and, below, no page; the Admin line reads "Editions · no open edition to add pages to".
  - `D_ONE` E Published Today?: At most one new edition per market day: when E was created on today's calendar date in market time (`market_tz`), by hand or by a cut, the trial waits for the next run.
  - `REFNIGHT` No Trial Tonight: Nothing written; tonight's page still goes on E, computed and stamped by today's engine, so E can then hold pages from two engines.
  - `RULES` The Rules Trial: Today's engine over E's `rerun` pages only, at E's cut, with E's frozen join dates and thesis bodies, so data and roster are held fixed and only the rules differ.
  - `NEWRUN` The New Run: Runs when a repair is pending or P changed: today's engine at now through tonight's night, with E's join dates carried over, compared with every page E holds through E's last night.
  - `D_LOAD` A Member's History Still Loading?: If any company on N's rosters has an onboarding row that is not done (queued, running or failed), the run stops after the read and the cut waits: an edition computed on a partial history would be frozen wrong.
  - `DEFER` A New Edition Is Due but Waits: Nothing written and N's directory removed; tonight's page still goes on E, and the next run tries again.
- **5. The Substance Comparison and the Cut** (editions/cut.py::substance · scoreboard/diff.py::diff_thesis · count · store_edition)
  - `SUBST` Substance, Never Card Text: Per thesis, on the nights both sides cover: nights where the thesis state or card verdict differs; a company armed or on the watch list in one side only; an armed company's verdict, entry grade, conviction grade or `exit_by`; arm episodes matched, moved, appearing or vanishing; and a thesis E holds that the run has no page for.
  - `NOTCOUNTED` Not a Change of Substance: The card-by-card page report still counts these pages (money within a cent matches) and records them as `text_only`, but they decide nothing.
  - `D_SUBST` A Thesis Changed?: P changing a thesis on a re-run night cuts; so does N changing one on a night E covers while a repair is pending.
  - `NOCHANGE` No New Edition: The Admin line says what was tried and, when text differed, on how many pages.
  - `NOCH_STORE` trial_no_change Event: Records the fingerprint, rule ids and repairs checked, so the same change is never tried again, plus the pages whose text differed in each trial.
  - `CUT` Label, Causes and the Re-Checks: The edition's causes: `rule_change` when P changed with a declared rule, `code_drift` without one; `data_repair` for a repair cut or a deleting repair beside P.
  - `CUT_STORE` N Stored, E Closed and Inked: N's row (parent E), N's join dates and rerun pages, the `published` event, P's proven changes as `edition_cause` rows, E's `closed` event, and ink for every E episode not inked yet: `matured` if its `exit_by` passed, else `running_at_close`.
  - `ANNOUNCE` The Cut Is Announced: One quiet Slack line with the number, label and company-nights changed; an unexplained change pages through the health channel instead, counts only, never a thesis name.
- **6. Tonight's Page, the Ink and the Self-Check** (editions/nightly.py::plan_pages · _write_pages · plan_ink · _self_check)
  - `PLAN` The Missing Sessions: For each live thesis in the workspace: every real session after its newest page through tonight's night, with frozen join dates kept and a derived one added for a new company.
  - `BEHIND` Owed More Than One Run's Nights: The oldest 30 are paged tonight and the rest next run, so a long catch-up always makes progress inside the cron's timeout.
  - `HOLD` A Member Is Still Loading: A thesis with any member still onboarding gets no page: on the public clock it would be computed on a partial filing history and then frozen.
  - `ARCHIVED` Archived Thesis: An archived thesis gets no new page; its earlier pages stay.
  - `APPEND` Pages Appended to E: New join dates, tonight's `nightly` page and any `catchup` pages, each stamped with the job's cut and fingerprint, and one `paged` event.
  - `INK` The Ink: An episode whose `exit_by` has passed is inked once the market has printed a session past it and its window reads complete (not truncated, with prices).
  - `SELFCHECK` Tonight's Page vs Tonight's Recorded Call: Each thesis's page for tonight against its latest honest recorded row by the cut: full canonical equality, else money within a cent.
  - `MISMATCH` Self-Check Mismatch: On `--apply`, a real mismatch pages: "Edition N's page differs from the recorded call for M of K theses".
  - `ARTIFACT` data/edition_runs Artifact: Carries the one plain-English line the Admin page shows ("page for &lt;night> added · N theses · self-check passed"), the cut's result and the counts before and after.
- **7. Reset, Purge and What a Reader Sees** (editions/reset.py · editions/purge.py · editions_repo.current_generation · app/routers/scoreboard.py::_resolve_edition)
  - `RESET` Back to Edition 0: Retires every current edition of the one named workspace; it never runs for every workspace.
  - `D_RESET` A User Workspace With a Current Edition?: An unknown tenant or the data tenant is refused.
  - `RESET_ROW` edition_reset: Generation + 1: One appended row starts the next generation and names the editions it retired.
  - `PURGE` Delete the Retired Editions: The editions store's one delete.
  - `D_PURGE` Every Guard Holds?: Refused (exit 2, nothing written) for an unknown or data tenant, an `--apply` without the same id in `--confirm-workspace`, or a current edition whose parent is retired.
  - `PURGE_REF` Nothing Deleted: The sentence names the guard that failed.
  - `PURGE_DEL` Retired Editions Deleted, One edition_purge Row: The retired `edition` rows go, with their events, join dates, pages, ink and causes.
  - `READER` After a Cut, a Reset and a Purge: After a cut: the default read moves to N, E stays readable by number, and the notice line shows for seven days.
  - `NOTICE` The Cut Notice: One quiet line under the switcher with a "see what changed" link, built from the number, cut day, company-nights changed and the unexplained flag; Edition 1 and older cuts carry none.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Publish refused | Edition 1 or the same cut already held (current generation); no live card; no honest recorded night (without --end) | Exit 2, nothing run or written | `D_PUB` |
| Pass gate | Newest run artifact is a nightly pass, finished, not --no-live, with an as-of | Page through its as-of, else skip | `D_GATE` |
| Locks | Editions lock free; call-of-record lock not held and readable (probed at start and before each write) | Run, else exit 75 | `D_LOCK` |
| Event | Fingerprint or its version differs from the last checked; or a changed-row repair journaled after the last check, by the cut | Try, else no_event | `D_EVENT` |
| One per night | E published on today's market date | Refused until the next run | `D_ONE` |
| Onboarding hold | A member of N's rosters with an onboarding row not done | Deferred, nothing written | `D_LOAD` |
| Substance | P changed a thesis; or a repair is pending and N changed one on a night E covers | Cut E+1, else trial_no_change | `D_SUBST` |
| Unexplained | P changed, no declared rule, no deleting repair | Label "unexplained change", cause code_drift, a health page | `CUT` |
| Hold | A thesis member still onboarding | No page tonight; caught up later | `HOLD` |
| Ink | Matured, not inked, market printed past exit_by, window complete | edition_outcome matured, else waiting | `INK` |
| Reset | A user workspace with a current edition | edition_reset row; else refused (2) or nothing | `D_RESET` |
| Purge guards | User workspace; --confirm-workspace matches; no current edition parented on a retired one; trigger: transaction names the workspace and the row is retired | Delete retired editions, else exit 2 | `D_PURGE` |

## Scenarios

1. A rule change that only rewords evidence: `CRON -> D_GATE [a finished live pass] -> D_LOCK [the cut runs first] -> D_EVENT [an event] -> D_ONE [rules] -> RULES [P vs E, no repair] -> SUBST -> D_SUBST [no] -> NOCHANGE [--apply] -> NOCH_STORE [tonight's page goes on E] -> PLAN [--apply] -> APPEND -> INK -> SELFCHECK -> ARTIFACT`
2. A declared rule change moves an arm: `CRON -> D_GATE [a finished live pass] -> D_LOCK [the cut runs first] -> D_EVENT [an event] -> D_ONE [rules] -> RULES [changed, or a repair] -> NEWRUN -> D_LOAD [N vs E] -> SUBST -> D_SUBST [yes] -> CUT [--apply] -> CUT_STORE [a cut: self-check only] -> ANNOUNCE -> SELFCHECK -> ARTIFACT`
3. A data repair that changes no call: `D_EVENT [an event] -> D_ONE [repair only] -> NEWRUN -> D_LOAD [N vs E] -> SUBST -> D_SUBST [no] -> NOCHANGE [--apply] -> NOCH_STORE [tonight's page goes on E] -> PLAN`
4. An ordinary night: `CRON -> D_GATE [a finished live pass] -> D_LOCK [the cut runs first] -> D_EVENT [none] -> NOEVENT -> PLAN [--apply] -> APPEND -> INK -> SELFCHECK -> ARTIFACT`
5. A company still loading defers the cut: `D_EVENT [an event] -> D_ONE [rules] -> RULES [changed, or a repair] -> NEWRUN -> D_LOAD [loading] -> DEFER`
6. The nightly pass did not finish: `CRON -> D_GATE [no] -> GATE_SKIP`
7. The operator publishes a new workspace's Edition 1: `ENGINE -> TRIAL [publish] -> PREVIEW -> D_PUB [--apply] -> STORE -> STORE_T`
8. The operator resets a workspace, then purges: `RESET -> D_RESET [--apply] -> RESET_ROW [next read: Edition 0] -> READER -> PURGE -> D_PURGE [--apply, confirmed] -> PURGE_DEL`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| The engine | `backend/editions/engine.py` | `prepare, build_job, assemble_night, run_jobs, night_cap, latest_recorded_night, consistent_snapshot` | `ENGINE` |
| Join dates | `backend/editions/entry.py` | `derive_all, estimate_entries, load_first_cards` | `JOIN` |
| The engine fingerprint | `backend/editions/fingerprint.py` | `engine_fingerprint, source_hash, settings_hash, ENGINE_SOURCES, EXCLUDED_SOURCES, ENGINE_SETTINGS, FINGERPRINT_VERSION` | `FP` |
| Declared rule changes | `backend/domain/rule_log.py` | `rule_ids, declared_since` | `RULELOG` |
| CLI, trial, publish and the one store path | `backend/editions/run.py` | `run_trial, finish_run, run_publish, publish_plan, store_edition, _main_nightly, _main_cut, _main_reset, _main_purge` | `STORE` |
| Self-check and preview | `backend/editions/selfcheck.py, backend/editions/preview.py` | `live_edge, cards_match, recorded_rows_at, compare_to_record` | `SELFCHECK` |
| The cron step | `backend/scripts/daily_cron.sh` | `editions_nightly, EDITIONS_NIGHTLY, EDITIONS_TIMEOUT_S` | `CRON` |
| The nightly job | `backend/editions/nightly.py` | `run_nightly, pass_gate, plan_pages, plan_ink, ink_running_at_close, classify, admin_line, MAX_NIGHTS_PER_RUN` | `PLAN` |
| The automatic cut | `backend/editions/cut.py` | `run_cut, detect, checked_state, one_per_night_refusal, rules_trial, new_run, substance, compose_label, edition_cause_rows` | `D_EVENT` |
| The substance comparison | `backend/scoreboard/diff.py` | `diff_thesis, count, NIGHT_FIELDS, EPISODE_FIELDS, edition_diff` | `SUBST` |
| The store, generations, ink, causes, notice | `backend/repositories/editions_repo.py` | `publish_edition, current_edition, append_pages, append_entries, append_event, ink_outcomes, append_causes, cut_notice, current_generation, reset_workspace` | `STORE_T` |
| The repair journal | `backend/repositories/data_repair_repo.py` | `pending` | `REPAIRJ` |
| Locks | `backend/pipeline/run_lock.py` | `acquire_editions_lock, LOCK_ID_EDITIONS` | `D_LOCK` |
| Reset and purge | `backend/editions/reset.py, backend/editions/purge.py` | `run_reset, ResetRefused, run_purge, PurgeRefused` | `D_PURGE` |
| The purge trigger and the reset table | `backend/db/migrations/0243_edition_purge.sql, backend/db/migrations/0242_edition_reset.sql` | `edition_purge_only, edition_reset` | `PURGE_DEL` |
| Which edition a read serves | `backend/app/routers/scoreboard.py` | `_resolve_edition, _default_edition, get_scoreboard_editions, get_scoreboard_edition_diff` | `READER` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| `editions.run nightly --apply` | Machine: the cron sidecar, after the nightly backup (prod only) | `daily_cron.sh` and `EDITIONS_NIGHTLY`; the locks |
| `editions.run cut`, `editions.run publish` (with `--apply`) | Operator, in the cron container | Dry run by default; the locks; the publish refusals |
| `editions.run reset --workspace <id>` (with `--apply`) | Operator, after a backup | Dry run by default; one named workspace; the editions lock |
| `editions.run purge --workspace <id>` (with `--apply --confirm-workspace <id>`) | Operator, after a backup; never an agent outside the test suite | The confirmation; the editions lock; the 0243 trigger |
| `editions.run trial` | Operator or developer; no database row | Read-only connection |
| `GET /scoreboard/editions`, `GET /scoreboard/editions/diff`, `edition=` | Anyone signed in, own workspace | `require_user`, `get_workspace` |

## Settings

| Setting or flag | Owner | Read by |
|---|---|---|
| `EDITIONS_NIGHTLY`, `EDITIONS_TIMEOUT_S` | Operator, cron service env | `daily_cron.sh` `editions_nightly` |
| `ALPHADECK_SCOREBOARD_DEFAULT_EDITION` (`Settings.scoreboard_default_edition`) | Operator, backend service env | `_default_edition` |
| `market_tz`, `price_settle_time` (`domain/settings.py`) | Operator, env | Hashed into the fingerprint by value |
| `DEFAULT_CONFIG` (`domain/config.py`) | Operator, by PR with a rule-log entry | The engine and the fingerprint's config hash |
| `--max-nights`, `--workers`, `--trial-workers`, `--keep-mirror`, `--end` | Cron or the operator | `editions.run nightly` and `cut` |

## Known limits

- A new workspace's Edition 1 is published by hand; until then its default view is Edition 0.
- The rules trial re-tests only E's re-run pages; a repair trial cannot separate a repair from data that arrived late, and "What changed" says so in the cause.
- When an edition closes, every un-inked episode is inked at once: a matured one as `matured` without the nightly ink's check that its closes are all in.
- A lock refusal for one workspace ends the whole nightly command, so the workspaces after it get no page until the next night.
- An undeclared rules change that rides a deleting repair is stored as `code_drift` and `data_repair` and pages nobody.
- The deploy script checks only the call-of-record lock, so a cron deploy kills a running hand cut (nothing partial lands).

## Acceptance questions

1. A PR edits only docstrings and comments under `signals/`. Does tonight's job try a cut?
2. A rule change rewords evidence on several pages but moves no state, verdict, armed company, grade, `exit_by` or episode, and no repair is pending. What is written?
3. A share-count repair changed rows this morning and N arms a company on a night E covers. What is cut, with which cause?
4. Edition 3 was cut by hand this morning; tonight the fingerprint moves again. What happens?
5. After `reset --apply` on a workspace, what does `GET /scoreboard?edition=2` return, and what does the nightly do there?
6. Can the purge delete a current edition?

## Related

- Interactive flowchart: [editions.html](./editions.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Upstream: [record-and-push.md](./record-and-push.md) (the `calls` log); how a read scores an edition: [scoreboard.md](./scoreboard.md)
- Owning repo docs: `docs/EDITIONS.md`, `docs/SCOREBOARD.md`, `docs/REPLAY.md`, `docs/CRON_SIDECAR.md`, `docs/INVARIANTS.md`
