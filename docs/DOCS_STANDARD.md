# Docs standard

How to write and edit the Markdown in this repo: the rules, the banned patterns, how prose should read, the doc
types with their templates, how to rename or delete a doc, and how to run the checker. Read it before you write
or edit a doc, a skill, an agent file or an `AGENTS.md`; it binds people and agents alike. Its
[Writing](#writing) section also covers docstrings, comments, test text, prompts and screen text.
[`scripts/check_docs.py`](../scripts/check_docs.py) enforces what it can; the reviewer checks the rest.

## Rules

| # | Rule | Why, where not obvious |
|---|---|---|
| 1 | Reference, not narrative: present tense, what is true now. No PR numbers, status tags, ship or decision dates, or workstream codenames (`F1`, `R8-B`, `W7a`). Stable ids stay: invariant numbers, WB#1-3, DASHBOARDS rule N, CALL_LOGIC section numbers, rule ids in `backend/domain/rule_log.py`. Dates that describe the data stay. | History lives in git and the rule log. |
| 2 | One home per concern. Each fact has one owning doc; others link to it. | Copies drift. |
| 3 | Point at code; do not transcribe it. Name the module, function or constant; never copy code tables, constants, defaults, wire shapes, UI strings or registry fields. Contract wording (recorded call-card text) is the exception: say so and name the constant. | A copy goes stale. |
| 4 | Lead with the answer: what it is, who uses it, when to read the doc. | |
| 5 | Plain words: see [Writing](#writing) and the banned patterns. | |
| 6 | Tables for enumerations; prose for reasoning. | |
| 7 | Status in one place. Open work lives in [ROADMAP](ROADMAP.md) only; a dashboard's status in its `entry.ts`; a switch's default in `domain/config.py` or `domain/settings.py` (a doc says "see the setting"). | |
| 8 | No word budgets. A doc, a skill or an agent file is as long as its facts need: technical, written for the reader who uses it (an agent, for a skill or an agent file), with no filler. | A word count cannot tell a needed rule from filler. |
| 9 | Say who can do it: a plain user, the steward, the machine (cron or a background job) or anyone signed in, for every route, control and CLI. Name the enforcing dependency (`require_super_admin`) and the test that pins it. | The most common drift. |
| 10 | A measured number stays only if it sets a dial or a threshold. Case studies, timings and row counts go to the PR description or the rule log. | |
| 11 | Cite headings or symbols, never line numbers. A heading that code cites is a contract: keep it verbatim or repoint every citer in the same PR. | Line numbers move. |
| 12 | Procedures live in skills: steps, checks and stop conditions. A doc owns the model, the contract and the reasons and names the skill once. If a section says what to type or check in order, it is a skill. | |
| 13 | A one-time runbook becomes an archive record in `docs/archive/` after it runs and is never updated. Docs never link to the archive; code may cite a record as evidence for a constant. | It describes a past state. |
| 14 | Commands run as written, with auth header, working directory and environment. A doc lists a CLI once, in one line; flags live in `--help`. | |
| 15 | Edit generated files at their source: `backend/openapi.json` and `frontend/src/api/types.gen.ts` come from docstrings, the `alphadeck-agent` recipe blocks from `backend/agent_tools/prompts/`. Do not cite docs in API-visible docstrings. | They ship in the API contract. |
| 16 | Vocabulary: "user" is a plain user and their workspace, "steward" the super-admin who curates platform data, "operator" only the person who runs the deployment. Never `v1` or `v2` for a feature; V2 is the SaaS release. One name per concept. | |
| 17 | Name the guards: a doc that tells someone to edit a data file or a guarded subsystem names the tests that constrain the edit. | |
| 18 | Plans are not reference; a plan lives in the PR description. No `Choices to confirm` sections. | |
| 19 | One "Known limits" list per doc, current residuals only. | |
| 20 | Re-check every kept claim against the code. A call-logic disagreement between doc and code is listed for the operator in the PR, never silently fixed either way. | The call logic is the product. |
| 21 | Prose in code follows this standard ([Writing](#writing)). Docstrings and comments are current (`backend/AGENTS.md`, "Docstrings and comments are current"); `scripts/check_docstrings.py` holds each file in `backend/` and `frontend/` to a baseline that only shrinks. | An agent that answers from a stale docstring disagrees with one that reads the code. |
| 22 | When two sources disagree (two docs, a doc and a docstring, a flowchart and the code), the code decides and every wrong source is fixed in the same PR. Check a doc or flowchart with the `two-reader-check` skill. | A source left wrong is read again tomorrow. |
| 23 | Agent memory is not documentation. A fact about the code goes in its owning doc or a short docstring, a procedure in a skill, an owed item in [ROADMAP](ROADMAP.md). Memory holds who the operator is and standing preferences, a few lines each, with no account of the incident behind them. | Memory loads into every session and nothing checks it against the code. |

## Banned patterns

| Pattern | Where | Checker |
|---|---|---|
| Status tags (`[BUILT]`, `[PROPOSED]`, `[PINNED]`) and any bracketed status in a heading | docs, not the archive | fail |
| PR references: `PR #123`, `#123` (three or more digits), `(#61)` | docs, not the archive | fail |
| Any path into the gitignored scratch folder for plans | all tracked Markdown | fail |
| A doc file name with a line number after a colon | all tracked Markdown | fail |
| A code file name with a line number after a colon | docs, not the archive | warn |
| Machine-local paths and database URLs that carry credentials | all tracked Markdown | fail |
| `MEASURED`, `Choices to confirm`, `Not yet rehearsed` | docs, not the archive | fail |
| `load-bearing`, `honest by construction`, `the spine` | docs, not the archive | fail |
| More than 3 em dashes per 100 words; lines stacking three or more bold or CAPS marks | docs, not the archive | warn |
| Letter-number codenames outside code spans (SEC form names such as 8-K, S-1, 13D/G, 10-K and DEF 14A are not codenames) | docs, not the archive | warn |
| `curl` to an app route other than `/health` without a credential | docs and skills, not the archive | fail |

A banned phrase inside a code span is a quotation, not a use: the phrase, PR-reference and codename checks
skip code spans.

## Writing

Every piece of prose in the repo has one reader doing one job, whether it is a doc, a skill, a role file, a
docstring, a comment, test text, a prompt, screen text, a commit message or a pull-request description. Length is
not the measure (rule 8). A passage passes when the answer to all three questions is yes:

1. **Use.** Does each sentence tell the reader something they act on or rely on?
2. **First read.** Can the reader follow it at first read, with nothing to guess or rebuild? A clipped sentence is
   fine when its meaning is whole. A term is in [GLOSSARY](GLOSSARY.md), or defined or linked where it first
   appears. A bracket holds one aside.
3. **Its own.** Does it leave to the code what the code already says: a value, a string, the steps of the body?

A passage that fails one is rewritten or deleted. The checkers catch what a pattern can decide; a
[reviewer](../.agents/roles/reviewer.md) reads the rest, on the prose a diff adds or changes (the
`invariant-review` skill, "Checks").

### How it goes wrong

| Name | What it looks like | Write this |
|---|---|---|
| Padding | A sentence the reader neither acts on nor relies on, a point said twice, a line that only announces or sums up | Nothing: delete it. |
| Voice | A common word in capitals for stress, a title in capitals, a slogan or wordplay as the closing line, a word that praises or blames the code (`honest`, `lie`) | The fact, once, in plain case. If it matters, say why. |
| History | A plan or slice label, a date, the name of a past fix, "used to", "now" | What is true today. Git holds the history; the case behind a constant goes to the rule log or the pull-request description (rule 10). |
| Packed | Words dropped until the meaning has to be rebuilt, an arrow or `=` doing the work of a verb, a bracket inside a bracket, a dash or a semicolon chaining three thoughts, a term only its author knows | The sentence written out. Two short sentences in place of one folded one. |
| Wall | One docstring or paragraph that covers every field of a reply or every branch of a function, so a reader after one fact must read them all | Each fact beside the thing it describes: a field's meaning on the field, or in a doc one table row for each. |
| Copy | A constant, a default, a UI string or the steps of the body, repeated in prose | The name of the constant or function (rule 3). |

Where a name stops:

- Voice: a contrast that states a rule stays (`display only, never a call input`). One written for its sound goes.
- Voice: a status or a value the code spells in capitals is a name, not stress.
- Packed: a value written as the code writes it (`n=0`) is a name.
- Voice: `quiet`, `loud` and `honest` are product terms for what a screen or a notification does (invariant 7,
  WB#3), in a comment on that code as much as in a doc. Anywhere else they are Voice.
- History: a commit message and a pull-request description describe a change, so what the code did before
  belongs in them.

The examples are quotations chosen for how they read, not a record of the code.

**Padding.** The first sentence is the reason the header does not sort. The second adds nothing to it.

```text
Status is a set of badges, not a value — ranking OPEN against CENSORED would invent an ordering the record
does not have. Plain header, deliberately.
```

**Voice.** The second sentence is a fact the reader needs. The title, the capitals and "the reason the surface
exists" are delivery.

```text
THE POOLED PANEL — the page's first and primary reading, and the reason the surface exists.
The unit is the ALGORITHM, never the thesis.
```

**History.** The reader learns how the field got here, not what it means today.

```text
HONEST authorship (Discovery cleanup S1): the tag reads who wrote the thesis-fit DESCRIPTION — a field is the
operator's only if the operator changed it. `operator_set` is RETIRED for basket members (the 0035 reset
re-based it; the old accept flipped authorship without changing the text
```

**Packed.** No word is wrong, and the sentence cannot be followed at first read.

```text
A live view reads the current roster; a past view the latest snapshot by `known_at`, today's standing in
before the first (noted).
```

**Copy.** Three constants are repeated with their values, and each goes stale when the module changes.

```text
or still waiting `STUCK_AFTER_H` (24) hours after they were queued: at most `MAX_NAMES_PER_NIGHT` (5),
least-tried first, inside `BUDGET_S` (900) and the pass's own time limit.
```

### By kind of text

| Kind | Its reader | It holds | It leaves out |
|---|---|---|---|
| Reference doc | Someone about to change or run the subsystem | The model, the contracts and the reasons the code cannot show (the templates below) | Procedures, history, copied constants |
| Skill, role file | An agent doing the job | Steps, checks and stop conditions it can follow in order. Many rules close together is fine; each still passes the second question | A reason the agent does not need in order to act |
| Docstring | Someone calling or changing the function | What it is for and the contract the code cannot show (`backend/AGENTS.md`, "Docstrings and comments are current") | A retelling of the body |
| Comment | Someone reading the lines under it | Why, where the code cannot show it | What the lines do |
| Test docstring or comment | Someone reading a failure | The scenario and the result expected | The case that led to the test |
| Product prompt, agent recipe | A model | The task, its limits and the shape of the answer, as plain statements | Capitals for stress, a warning said twice |
| Screen text | A user or the steward, in the middle of a task | What this is and what to do next, one idea to a sentence | Internal names, anything that needs the code to read |
| Commit message, pull-request description | The operator and the reviewer | What changed, why, and what was run | The route taken to get there |

Passages that pass, one per kind:

```text
Docstring    Create an account with a generated password, shown in this reply only and stored only as a hash.
             The user always gets a new workspace of their own with the default caps: this route never
             attaches an account to an existing workspace. 409 when the email already has an account
             (nothing is written). A steward's browser session only.

Comment      the gap is rounded to this many decimals (of a percent) before the band test, so 2.0% reads as
             2.0%, not 2.0000000000000018%

Test         Verdict held, nothing newly armed, one name de-armed: no push; the digest's "No longer armed"
             section names it with its reason. A second pass the same night adds nothing.

Screen text  Every month reads "at least": only part of each month's filers were shown by EDGAR, so each
             count is a floor.

Skill        The script checks both locks and the sweep before the backup and again just before the recreate.
             A refusal at the second check changed no container: run the same deploy again once it clears.
```

## Doc types

| Doc type | Template |
|---|---|
| `README.md` | What Alpha Deck is; core concepts; architecture; repo map; run and test; the docs table; one line of trust state |
| Root `AGENTS.md` | Safety rules; invariants one line each; interaction principles; how to work; conventions lint misses; naming guards; commands; where to look |
| `backend/AGENTS.md`, `frontend/AGENTS.md` | Rules for work under that folder |
| Subsystem reference | below |
| Catalog (DETECTORS, [DASHBOARDS](DASHBOARDS.md)) | Table-led |
| Dashboard doc | below |
| Skill | below |
| Agent file | below |
| Skill or agent description | Starts "Use when <trigger>." |
| Archive record | below |
| GLOSSARY | One or two lines per term plus the owner link |
| [ROADMAP](ROADMAP.md) | One line per item plus the owner link |

**Subsystem reference:**

```markdown
# <Name>
One paragraph: what it is, who uses it (user, steward, machine), when to read this doc.
## Code
| Piece | Module |
## How it works
Rules, each with one line of why when the reason is not in the code.
## Contracts
What other code relies on: tables, locks, exit codes, wire behavior.
## Who can do what
| Route, control or CLI | Who | Enforced by |
## Settings
| Knob | Owner | Passed by compose? |
## Known limits
## Related
```

A settings table never copies the default.

**Dashboard doc:** a title, then one line with the slug, the as-of behavior and a link to
[DASHBOARDS](DASHBOARDS.md), then six headings the checker requires: `What it shows`, `Who counts`,
`Data and code` (a table: compute module, route, shared readers, cache key, frontend folder, tests),
`As-of behavior`, `Rules not visible in code` (a rule and its why, one line each) and `Known limits`. No
status banner, sign-off line or timings. The Board's doc is `docs/BOARD.md`.

**Skill:** in `.agents/skills/<name>/SKILL.md`; front matter `name` equals the folder. Body headings:
`Guardrails`, `Steps`, `Checks`, `Stop and ask when`, `Model` (one link to the owning doc).

**Role file:** one role, in `.agents/roles/`; front matter `name` equals the file name and declares
`tier`, `capabilities` and `mcp`. A skill says how to do one job; a role says who does it: what the agent may
touch, what it is handed and what it returns. Body headings: `Guardrails`, `Steps`, `Report`,
`Stop and ask when`, `Model`. A skill names its role with a link, so the link check fails on a missing role.
`python scripts/sync_agents.py --write` compiles each role and skill into `.agents/INDEX.md` and the
harness-specific adapters (`.agents/agents/`, `.claude/agents/`, `.claude/skills/`); edit the canonical file
under `.agents/skills/` or `.agents/roles/`, never a generated copy.

**Archive record:** `What ran` (what, when, by whom), `Artifacts` (where they are), `Decisions`,
`Follow-ups` (links to ROADMAP), `Full runbook` (a git ref such as `git show <commit>:docs/<NAME>.md`).

## Rename, split or delete a doc

1. Find every citer (code comments, docstrings, scripts, tests, skills, docs): `git grep -n -F '<NAME>.md'`.
2. Repoint every citer in the same PR. A heading that code cites keeps its exact text, or all its citers
   move in the same PR; in a split, a moved heading keeps its name.
3. Never edit an applied migration, even a comment; keep the headings it cites.
4. If a citer is an API docstring, regenerate the contract pair: `python -m app.openapi_export`, then
   `npm run gen:api`.
5. Move content to its owner before deleting its old home.
6. Run the checker and `git diff --check`.

## Run the checker

From the repo root, with Python 3.11 or later:

```bash
python scripts/check_docs.py    # prints every finding; exit 1 on a fail finding
```

Standard library only: no database, no network. It reads the files git would track; CI runs it in the
`docs` job. Checks: `links`, `pointers` (every `docs/` path named in code or doc text exists, and a
cited heading or DASHBOARDS rule number matches; report only where noted below), `banned`,
`parity` (dashboard `entry.ts` files and their docs), `frontmatter` and `archive`.

`python scripts/sync_agents.py --write` regenerates `.agents/INDEX.md` and the harness adapters
(`.agents/agents/`, `.claude/agents/`, `.claude/skills/`) from `.agents/skills/` and `.agents/roles/`; CI
runs its `--check`.
`python scripts/flowcharts.py --write` regenerates each `docs/flowcharts/<slug>.md` from the data block of its
`.html`; CI runs its `--check`, which also fails when a chart names a backend module or symbol that does not exist
(known misses: `scripts/flowchart_symbol_baseline.json`) and when a chart's shown stamp state no longer matches
the code it cites (`docs/flowcharts/README.md`, "The verified stamp"). Edit a chart's data, never its `.md`.
`python scripts/check_docstrings.py` checks prose in code for history (rule 21); CI runs it in the same job.

| Where | What it reads | Plan labels, PR references | Full dates (`YYYY-MM-DD`), `MEASURED` |
|---|---|---|---|
| `backend/`, tests aside | Docstrings and comments | yes | yes |
| `backend/tests/` | Docstrings and comments | yes | no: test text is full of fixture dates |
| `frontend/`, tests aside | TypeScript, JavaScript and CSS comments | yes | yes |
| Frontend tests | Comments | yes | no |
| `backend/llm/prompts/`, `backend/agent_tools/prompts/` | The whole text | yes, but `Phase 2` is a trial phase there | yes |

- It counts every match and fails a file that has more than `scripts/docstring_baseline.json` allows.
- `--write-baseline` records today's counts after a file is cleaned, moved or split. It refuses when any rule's
  total across the repo rises, so it admits a move and not a new finding.
- Text in backticks is a name and is skipped: that is the way through for a share class or a fixture name that
  looks like a label. `Q1` to `Q4`, `H1`, `H2` and `V2` are never labels.
- It does not read applied migrations, `types.gen.ts`, test titles or other strings.
- The date rule reads a full day only: a month and a year, or a month's name, passes.
- Known limit: a `//` anywhere in the on-screen text of a TSX file is read as the start of a comment.
- `--list <path>` prints a path's findings with their lines. `--same-code <ref>` proves a cleanup changed no
  Python code.

`check_docs.py` has no baseline: each of its `fail` findings blocks the `docs` job, and a `warn` only prints. Fix a
finding in the PR that causes it, even a link to a doc a later PR adds.

A pointer is reported, never failed, under `REPORT_ONLY_PREFIXES` in the script: applied migrations (never
edited), the archive (a record) and `backend/pipeline/split_evidence/polygon_raw_2026-10.json`, whose bytes the
repair tool hashes into each repair's provenance record. Add a path there only
when its bytes must not change.
