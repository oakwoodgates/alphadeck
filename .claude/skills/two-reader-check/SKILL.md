---
name: two-reader-check
description: >-
  Use when agents disagree about how something works, or when a doc, flowchart or docstring must be checked
  against the code: one `reader` sees only the docs, one only the code, then compare and fix the sources.
---

<!-- Generated from .agents/skills/two-reader-check/SKILL.md by scripts/sync_agents.py; do not edit by hand. -->

# Two-reader check

Two agents read the same question from different sources. Where they agree, the answer is settled. Where
they differ, a source is wrong, and that source is what gets fixed.

## Guardrails

- Read-only until the compare step. Each reader is a [reader]: its role file keeps it to the sources you name,
  with no edit, test, database or CLI.
- The code decides. A docstring or comment is a claim, not proof.
- Each reader gets the question and its sources, never the other reader's answer or your own guess.
- A reader needs judgment: it runs on the strong tier, which its role file sets.
- No card name, and no ticker tied to a card, in a report or a fix.

## Steps

1. Write one concrete question a person would ask, with a start and an end: "A company files X. What
   happens to it until Y?" A vague question gets two vague answers that seem to agree.
2. Dispatch two [reader]s in one message so they run together.
   - **Docs reader:** `docs/`, `README.md` and the `AGENTS.md` files only. It reports the steps with a
     file and heading for each, every place two docs disagree (both sentences quoted), every gap, and
     text that reads like a plan or a past state.
   - **Code reader:** `backend/` or `frontend/` source only, no Markdown. It reports the steps with a
     file and function for each, every place the code has two ways to do one step and which one runs,
     and every docstring that says something the code under it does not do.
3. To check an existing doc or chart instead, give one reader the doc and the code and have it mark each
   claim correct, wrong (with the code location) or could not verify, and list what the code does that
   the doc leaves out. Ask for counts first.
4. Compare. For each difference, open the code yourself and settle it before you tell anyone. A reader's
   finding you did not check is passed on as "reported, not checked".
5. Fix every wrong source in one change: the doc, the chart (its `.html` data, then
   `python scripts/flowcharts.py --write` regenerates the `.md`), and the docstring. A different agent than the readers makes the fix, and confirms each finding in code
   before changing the text.
6. Tell the operator the settled answer in plain words first, then what was wrong and where.

### As a flow's acceptance test

A flowchart keeps its questions in its data (`doc.questions`, three to six, each with a start and an end),
with no answer in the question. Any model answers sit apart, in `docs/flowcharts/_answers/<slug>.json`.

- **Chart reader:** the chart's `.md` and `.html` only (the page's Questions tab lists them). Never the
  `_answers/` folder, the code or another doc.
- **Code reader:** `backend/` or `frontend/` source only, with the questions pasted in its brief.
- **Comparer** (you): both reports and the `_answers` file. The flow passes when every answer agrees and
  the code confirms it; then stamp the chart (`python scripts/flowcharts.py --stamp <slug>`,
  `docs/flowcharts/README.md`). A disagreement, or a model answer the code contradicts, is fixed first, in
  the chart's data. Never stamp a chart whose questions the readers answered differently.

## Checks

- Each reader's report says how many claims or steps it covered out of how many exist.
- Every fix names the code location it was checked against.
- Nothing was "fixed" by changing code to match a doc.
- The answer you gave the operator is the one both readers and the code agree on.

## Stop and ask when

- The two readers and the code leave a call-logic rule undecided, or the code looks wrong against the
  operator's stated intent: list it for the operator; do not change the doc or the code.
- A doc and the code disagree about who may do something (a route's gate, a steward-only action).
- The readers disagree and the code path cannot be traced to its end.

## Model

[DOCS_STANDARD](../../../docs/DOCS_STANDARD.md).

[reader]: ../../agents/reader.md
