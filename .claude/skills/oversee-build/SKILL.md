---
name: oversee-build
description: >-
  Use when the operator asks the main session to build, implement, fix or refactor product code: plan it,
  brief a `builder` and a `reviewer`, verify on dev and bring the operator in once. Not for a dispatched
  builder.
---

<!-- Generated from .agents/skills/oversee-build/SKILL.md by scripts/sync_agents.py; do not edit by hand. -->

# Oversee a build

The main session plans, briefs and verifies. A `builder` writes the code and a `reviewer` reads the diff: nobody
checks their own work.

## Guardrails

- Do not edit `backend/` or `frontend/` source yourself. One exception: a one-line fix for a finding from the
  review, which you name in the report. Anything else that seems too small to dispatch: ask.
- Every dispatch names its `model` unless its role file sets one; a builder with none inherits the session's.
  Strong (`opus`): call logic, read paths, invariant-sensitive code. Standard (`sonnet`): mechanical builds,
  research, dry runs, docs, UI walks. Light (`haiku`): only to fetch, list or convert; never to read, check,
  review or decide a deletion. Top, the session's model, needs a one-line reason, said to the operator.
- At most three builders at once, and never two on the same files.
- Builders commit and never push. You push a branch after you reviewed it.
- No card name, and no ticker tied to a card, in a brief's outputs: commit messages, PR text, tracked docs.
- The operator never carries messages between agents. A second opinion runs from this session.
- A different agent checks any research or cleanup; the agent that did the work never signs it off.
- A brief never asks a builder for a server-wide Postgres statement or for load on the tests' server (provoking
  autovacuum, using up connections): every worktree's tests run on that server (root `AGENTS.md`, Safety rules).
  An experiment that needs one goes to the operator first.
- One pytest run per worktree at a time, yours included: run a suite in a builder's worktree only after the
  builder has stopped. pytest refuses a second run (`test-verify`), so one of yours would block the builder's.
- A part of the build that runs in a session of its own, not as a dispatched builder, takes approvals from the
  operator only: one you pass along does not count there. The operator answers in that session, or the part runs
  from this session with a builder. Its diff gets the same review before you push.

## Steps

1. Agree the goal with the operator. Say the workflow in one line: one PR with a commit per step, a stack, or
   an integration branch (`land-pr`).
2. Write the brief. It is short, about 150 words plus any evidence, and holds only what the builder cannot
   find in the repo:
   - the goal in the operator's terms, and why it matters;
   - what done looks like, as something the builder can check;
   - limits this task adds: files another builder owns, a decision the operator already made;
   - the base sha with "if HEAD is not `<sha>`, run `git merge --ff-only <sha>`", its own worktree
     (`isolation: worktree`), and the absolute path of any gitignored spec.
   Leave out what `AGENTS.md`, `builder.md` and the skills already say (style, contract regeneration, test
   commands, the report format), and leave out which files to change and how. Finding the route is the
   builder's job and often turns up what you missed. If you are writing file-by-file steps, you have done
   the discovery already: stop and cut the brief to the goal, or hand over your findings as evidence.
3. Send an isolation dispatch alone in its message, with no git command of your own beside it.
4. Plan first. The builder investigates and returns a plan with no code. Have it create its branch and an empty
   commit before it reports: an isolation worktree with no change is deleted when the agent stops. Approve,
   edit or deny the plan, then it builds.
5. Once the builder has stopped, dispatch a [reviewer](../../agents/reviewer.md) with its brief and the diff
   (base and head sha, worktree). Anything the reviewer runs, it runs with that worktree's own venv, never
   another checkout's: say so in its brief. Open the code for each finding before you act on it. When the
   change decides how stored data is applied or hidden, run the builder's function on real rows and read the
   source text of each case it hides.
6. Test the charts the change touched. A builder's stamp says it read a chart, not that the chart is true: a
   stamped chart has kept lines its change made false. For each chart in
   `git diff --name-only <base>...<sha> -- docs/flowcharts/*.html`, when the change alters what the flow does,
   run the flow's acceptance test (`two-reader-check`, "As a flow's acceptance test"): one reader sees only
   the chart, one only the code, and the code settles a disagreement. Correct the chart on the builder's
   branch before you push. Skip it for a change that alters no behavior (a rename, a test, wording), and say
   in the report which charts were tested and which were only stamped.
7. Before the first review round, state when review stops: ship when no open finding can store a wrong value
   with no person looking. Other findings go on a follow-up list, not into another round.
8. Preview on dev and walk the changed screens (`deploy`). For a well-scoped goal the operator's one review
   is the finished change working on dev. A call-logic or invariant decision goes to them before the build.
   A change with no screen and no route (tests, scripts, CI, agent files) has nothing to preview: skip the
   preview and say so in the report. Its check is the test run, and for an edit to the CI workflow the PR's own
   CI run.
9. Push, open the PR when it is ready to merge, wait for CI with one background `gh pr checks <n> --watch`,
   then land it (`land-pr`).

## Checks

- Each builder dispatch carried a `model`, a base sha and a worktree of its own.
- `python scripts/agent_tree.py` shows no agent below level 2 and no builder with sub-agents its brief did
  not allow. A builder's own token count leaves out its sub-agents: read the tree's totals.
- Every claim you pass to the operator came from a command you ran or a diff you read, not from a builder's
  or reviewer's report alone.
- Every chart the change touched was put through the acceptance test, or the report says why it was only
  stamped.
- The stop rule for review was stated before round one.
- The pushed commits and the PR text name no card.

## Stop and ask when

- A builder reports that it got around a tool guard or a refused permission: tell the operator.
- A permission check or a tool guard refuses a builder's command and the work cannot finish without it. Do not
  make that change yourself and do not hand it to another agent: give the operator the exact change, and carry on
  with what does not depend on it.
- The work needs a call-logic rule `docs/CALL_LOGIC.md` does not state.
- A builder goes quiet twice. First check that its pytest is not still running, since a run a nudge starts
  beside it is refused; then take its commits and verify them yourself.

## Model

[builder](../../agents/builder.md).
