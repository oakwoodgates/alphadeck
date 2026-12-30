# Docs standard

How to write and edit the Markdown in this repo: the rules, the banned patterns, the doc types with their
budgets and templates, how to rename or delete a doc, and how to run the checker. Read it before you write
or edit a doc, a skill, an agent file or an `AGENTS.md`; it binds people and agents alike.
[`scripts/check_docs.py`](../scripts/check_docs.py) enforces what it can; the reviewer checks the rest.

## Rules

| # | Rule | Why, where not obvious |
|---|---|---|
| 1 | Reference, not narrative: present tense, what is true now. No PR numbers, status tags, ship or decision dates, or workstream codenames (`F1`, `R8-B`, `W7a`). Stable ids stay: invariant numbers, WB#1-3, DASHBOARDS rule N, CALL_LOGIC section numbers, rule ids in `backend/domain/rule_log.py`. Dates that describe the data stay. | History lives in git and the rule log. |
| 2 | One home per concern. Each fact has one owning doc; others link to it. | Copies drift. |
| 3 | Point at code; do not transcribe it. Name the module, function or constant; never copy code tables, constants, defaults, wire shapes, UI strings or registry fields. Contract wording (recorded call-card text) is the exception: say so and name the constant. | A copy goes stale. |
| 4 | Lead with the answer: what it is, who uses it, when to read the doc. | |
| 5 | Plain words; see the banned patterns. | |
| 6 | Tables for enumerations; prose for reasoning. | |
| 7 | Status in one place. Open work lives in [ROADMAP](ROADMAP.md) only; a dashboard's status in its `entry.ts`; a switch's default in `domain/config.py` or `domain/settings.py` (a doc says "see the setting"). | |
| 8 | Size budgets per doc type (below) are guidance: the checker warns. They fail only for what a session loads whole: the `AGENTS.md` files, skills and agent files. The aim is a reference with no essays, not a word count. | Long docs go unread; every session pays for the rule files. |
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
| 21 | Prose in code follows this standard. Docstrings and comments under `backend/` are short and current (`backend/AGENTS.md`, "Docstrings and comments are short and current"); `scripts/check_docstrings.py` holds each file to a baseline that only shrinks. | An agent that answers from a stale docstring disagrees with one that reads the code. |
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

## Doc types and budgets

A word is a whitespace-separated token with a letter or a digit in it. The checker warns over the soft
budget and fails over the hard one.

| Doc type | Soft / hard | Template |
|---|---|---|
| `README.md` | 1,300 / 1,600 | What Alpha Deck is; core concepts; architecture; repo map; run and test; the docs table; one line of trust state |
| Root `AGENTS.md` | 2,500 / 3,000 | Safety rules; invariants one line each; interaction principles; how to work; conventions lint misses; naming guards; commands; where to look |
| `backend/AGENTS.md`, `frontend/AGENTS.md` | 1,000 / 1,200 | Rules for work under that folder |
| Subsystem reference | 1,500 to 3,500 / 4,000 | below |
| Catalog (DETECTORS, [DASHBOARDS](DASHBOARDS.md)) | 4,500 / 5,000 | Table-led; each entry 300 words or fewer |
| Dashboard doc | 400 / 500 | below |
| Skill | 300 to 700 / 900 | below |
| Agent file | 700 / 900 | below |
| Skill or agent description | 40 / 60 | Starts "Use when <trigger>." |
| Archive record | 600 / 800 | below |
| GLOSSARY | 1,200 / 1,500 | One or two lines per term plus the owner link |
| [ROADMAP](ROADMAP.md) | 1,500 / 2,000 | One line per item plus the owner link |
| Always loaded: root `AGENTS.md` plus every description | 3,200 / 3,300 | Every session pays for these words |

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

**Skill:** front matter `name` equals the folder. Body headings: `Guardrails`, `Steps`, `Checks`,
`Stop and ask when`, `Model` (one link to the owning doc).

**Agent file:** one role, in `.claude/agents/`; front matter `name` equals the file name. A skill says how to do
one job; a role says who does it: what the agent may touch, what it is handed and what it returns. Body headings:
`Guardrails`, `Steps`, `Report`, `Stop and ask when`, `Model`. A skill names its role with a link, so the link
check fails on a missing role. The body names the role's tier, and front matter `model` is this harness's model
for that tier; the `oversee-build` skill says what each tier is for.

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
`budgets`, `parity` (dashboard `entry.ts` files and their docs), `frontmatter` and `archive`.

`python scripts/skills_index.py --write` regenerates `.claude/skills/INDEX.md`, the list of skills and roles; CI
runs its `--check`.
`python scripts/flowcharts.py --write` regenerates each `docs/flowcharts/<slug>.md` from the data block of its
`.html`; CI runs its `--check`, which also fails when a chart names a backend module or symbol that does not exist
(known misses: `scripts/flowchart_symbol_baseline.json`) and when a chart's shown stamp state no longer matches
the code it cites (`docs/flowcharts/README.md`, "The verified stamp"). Edit a chart's data, never its `.md`.
`python scripts/check_docstrings.py` checks docstrings and comments under `backend/` (rule 21); CI runs it in the
same job. `--list <path>` prints a path's findings and `--same-code <ref>` proves a cleanup changed no code.

There is no baseline: every `fail` finding blocks the `docs` job; a `warn` only prints. Fix a
finding in the PR that causes it, even a link to a doc a later PR adds.

A pointer is reported, never failed, under `REPORT_ONLY_PREFIXES` in the script: applied migrations (never
edited), the archive (a record) and `backend/pipeline/split_evidence/polygon_raw_2026-10.json`, whose bytes the
repair tool hashes into each repair's provenance record. Add a path there only
when its bytes must not change.
