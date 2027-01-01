---
name: test-verify
description: >-
  Use when asked to run the backend tests, to say whether tests pass, or before claiming a change is tested.
  Provisions this checkout's venv, runs the suite on the per-worktree test database and reports real counts.
---

<!-- Generated from .agents/skills/test-verify/SKILL.md by scripts/sync_agents.py; do not edit by hand. -->

# Test verify

A "tests pass" claim is honest only when the database-backed tests ran. They error while the tests' Postgres is
down, and a large skipped count is not a pass. This skill is the one home for the test procedure; the `builder`
agent adds only its own wait rules.

## Guardrails

- Skipped is not passed. `tests/conftest.py` (`_migrated`) fails every database-backed test at setup when the tests'
  Postgres cannot be reached, and names the fix; the summary line must show them executed.
- Never point `DATABASE_URL` at a real database to make tests run, and never run a CLI, script or REPL with it
  unset: `db/session.py` defaults to prod (`localhost:5544/alphadeck`). Only pytest is safe. The
  `pytest_configure` hook in `tests/conftest.py` swaps in `alphadeck_test_<hash>` per worktree on the
  tests' own server, and `db/testdb.py` raises on any name that does not start with `alphadeck_test` and on any
  connection to a real stack's port (5544 to 5553). A test file outside `backend/tests` gets the same from a pytest
  plugin installed in the venv (`db/pytest_guard.py`), so re-run `ensure-venv.sh` after a merge. Work with it,
  never around it.
- `ALPHADECK_TEST_DB` pins one name for a serial run only, never with `-n`: a pin skips the per-worker suffix, so
  every worker shares one database and wipes the others' rows. CI leaves it unset.
- Each checkout has its own venv. Never borrow a sibling's or the main checkout's: its editable install points at
  the other tree, and the sibling can be pruned mid-run.
- One pytest run at a time in a worktree, since every run there empties the same databases. A second one stops before
  it connects, with exit code 4 and `refusing to start the test run: another pytest run is in flight`, and names the
  holder's pid, start time and command (`db/run_lock.py`). A pinned `ALPHADECK_TEST_DB` changes nothing. A
  `--collect-only` run is exempt: it empties no table.
- An idempotency test counts the table, not the read. The as-of read dedups, so a duplicate append hides behind a
  correct read; assert `count(*)` or the `list_*` length before and after a re-run.

## Steps

1. From the checkout root run `bash scripts/ensure-venv.sh` (PowerShell: `.\scripts\ensure-venv.ps1`; or
   `make venv`). It is idempotent, creates a missing venv and installs `-e ".[dev,replay,mcp]"`, what CI installs:
   pytest-xdist, pytest-timeout, the pinned linters, and duckdb and pyarrow so the replay tests run. It ends
   `OK:` or `FAIL:`. `unrecognized arguments: -n` means a lean venv: run the helper, never drop `-n`.
2. `bash scripts/test-db.sh up` from the checkout root: it creates, starts or confirms the tests' own Postgres on
   port 5599 and returns once it answers. Any agent may run it. It is one container apart from every stack, shared
   by all worktrees, so never `stop` or `reset` it for one run's sake (both refuse while a session is connected).
3. Full suite, from `backend/`: `.venv/Scripts/python.exe -m pytest -n 6 --dist worksteal`. CI runs `-n 4`. The
   `--dist` lets an idle worker take tests from one still on the slow files. The `database resets:` line above the
   summary counts how the tables were emptied before each test (`tests/db_reset.py`); it names a test that needed the
   slow truncate, which is not a failure.
4. Between full runs, scope it: `pytest tests/<area> -n 6 -m "not slow"`. `slow` marks the replay, backtest and
   editions sweeps. When the change touches the point-in-time, replay or signal path (`db/bitemporal.py`,
   `db/public_clock.py`, `signals/`, `calls/`, `replay/`, `backtest/`, `editions/`, `pipeline/core.py`), run the
   full suite including `slow` on every iteration: the sweeps are the only day-by-day, zero-forward-knowledge
   runs of the real pipeline (the fast parity and lookahead guards in `tests/replay` run either way). Any other
   change: scoped tests locally; the draft PR's CI run is its one full run. Never merge on red.
5. Waiting. The orchestrator runs the full suite in the background with output redirected to a file outside the
   repo, then waits for the completion notice; it never polls in a loop. A dispatched `builder` runs it in the
   foreground with an explicit 600000 ms timeout instead, because nothing can wake it.
6. pytest-timeout is the only hang guard (`timeout` and `timeout_method = "thread"` in `backend/pyproject.toml`;
   the `slow` tests override it). A `+++ Timeout +++` stack dump is a hang: report it verbatim.
7. A refused run: wait for the holder to end, or stop it if you started it, then run again. After a killed run,
   the next one is refused while a worker of the killed run, or a run that one of its tests started, is still alive
   and can write to the databases (`a worker of a killed run is still alive`, with pids): wait for it to exit, or
   stop it if it is yours.
8. Read the summary line, not the exit code alone: passed, failed, skipped.
9. Lint, from `backend/`: `ruff check .` then `black --check .`.

## Checks

- The report quotes the summary line verbatim ("N passed, M skipped") with the wall time, or the failures verbatim.
- The database-backed and replay test files executed rather than skipped.
- `ruff check .` and `black --check .` exit 0.

## Stop and ask when

- `scripts/test-db.sh up` ends `FAIL:`, or the database tests error or skip and you cannot make them run.
- The name guard raises `refusing to run the DB suite against ...`.
- pytest ends `refusing to start the test run: a test file holds a statement that reaches past its own test
  database` (`tests/server_wide_guard.py`): that statement needs the operator's go. Do not reword it to pass.
- pytest ends `refusing to start the test run: another pytest run is in flight` and the holder is not yours: another
  session is testing in this worktree.
- A worker of a killed run does not exit and is not yours to stop.
- pytest ends `refusing to start the test run: its lock file cannot be used` and the restore it names does not help.
- Stale test databases pile up: dropping them is the operator's (the `prune-stale` skill;
  `python -m db.drop_test_dbs --dry-run` lists them).

## Model

[OPERATIONS], "The stacks".

[OPERATIONS]: ../../../docs/OPERATIONS.md
