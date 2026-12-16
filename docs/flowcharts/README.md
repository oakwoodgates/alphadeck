# Alpha Deck flowcharts

How the product works, traced from the code. Read the map first, [product-map.md](./product-map.md): the whole
product in the order data moves, each box naming the chart that owns it. Then that stage's chart, then a filing
type's chart. Each chart pairs an interactive page (`<slug>.html`, the one source) with a generated overview for
agents (`<slug>.md`) and carries a stamp saying whether it still matches the code it was checked against. Open
[index.html](./index.html) in any browser, over `file://` or HTTP. Owning docs: `docs/FEED_LOOP.md`,
`docs/FILINGS.md`, `docs/INGEST.md`, `docs/CALL_LOGIC.md`, `docs/EXTRACTOR.md`.

## Inventory

| Chart | Role | Interactive HTML | Agent Markdown | Primary storage / output |
|---|---|---|---|---|
| Product map | Map, read first | [product-map.html](./product-map.html) | [product-map.md](./product-map.md) | Every stage, who starts it, the stores it reads and writes |
| Schedule 13D and 13G | Ingest leg | [schedule-13d-13g.html](./schedule-13d-13g.html) | [schedule-13d-13g.md](./schedule-13d-13g.md) | `fact_activist_stake`, `activist_stake` detector |
| Submissions JSON | Ingest hub | [submissions-json.html](./submissions-json.html) | [submissions-json.md](./submissions-json.md) | `fact_filing_index`; feeds Form 4, 8-K, 13D/G, companyfacts filing check |
| Form 4 and Form 4/A | Ingest leg | [form-4-and-4a.html](./form-4-and-4a.html) | [form-4-and-4a.md](./form-4-and-4a.md) | `fact_insider_txn`, `insider_txn_hold`, `insider_amendment*` |
| Form 8-K family | Ingest leg | [form-8k.html](./form-8k.html) | [form-8k.md](./form-8k.md) | `fact_corporate_event`, `security_split` |
| Companyfacts JSON (XBRL) | Fundamentals | [companyfacts-xbrl.html](./companyfacts-xbrl.html) | [companyfacts-xbrl.md](./companyfacts-xbrl.md) | `fact_fundamentals`, cover share counts |
| 10-Q, 10-K, 20-F, 40-F, 6-K | Extractor | [periodic-filings.html](./periodic-filings.html) | [periodic-filings.md](./periodic-filings.md) | `fact_shares_outstanding`, `fact_cash_burn`, `extraction_candidate`, `security_business_profile`, `security_split` |
| Form 25 / 25-NSE and Form 15 | Tape health | [form-25-and-15.html](./form-25-and-15.html) | [form-25-and-15.md](./form-25-and-15.md) | Delisting / deregistration evidence (`pipeline/tape_health.py`) |
| Form N-PORT | ETF holdings | [form-nport.html](./form-nport.html) | [form-nport.md](./form-nport.md) | Response-only Workbench overlap and Build Studio `thesis_candidate` (`ingest/edgar/nport.py`) |
| SEC Daily Index | Radars | [daily-index.html](./daily-index.html) | [daily-index.md](./daily-index.md) | `fact_spac_event`, `fact_spac_match`, `fact_fund_*`, `security_business_profile` |
| SEC Ticker Files | Master | [sec-ticker-files.html](./sec-ticker-files.html) | [sec-ticker-files.md](./sec-ticker-files.md) | `security_master`, `security_ticker_history`, conflict/CIK logs, `fact_fund_symbol` |
| SEC EFTS | Discovery | [sec-efts.html](./sec-efts.html) | [sec-efts.md](./sec-efts.md) | `thesis_candidate`, `thesis_term`, `fact_term_mentions`, `vendor_share_filing_search` |
| Price data | Prices | [price-data.html](./price-data.html) | [price-data.md](./price-data.md) | `fact_price_eod`, `security_split`; ends where a detector reads settled bars |
| Breakout to call | Call logic | [breakout-to-call.html](./breakout-to-call.html) | [breakout-to-call.md](./breakout-to-call.md) | The two keys, grades, `exit_by`, the risk veto, the card's state |
| Call assembly | Call logic | [call-assembly.html](./call-assembly.html) | [call-assembly.md](./call-assembly.md) | Every detector and risk, the grades, confidence, the counter-case, the gate; ends at the `CallCard` |
| Record and push | Call logic | [record-and-push.html](./record-and-push.html) | [record-and-push.md](./record-and-push.md) | The recording gate, the `calls` log, notifications, logged decisions |
| The nightly pass | Nightly | [nightly-pass.html](./nightly-pass.html) | [nightly-pass.md](./nightly-pass.md) | Every step of a night in order, what fails open, where a failure shows |
| Discovery to basket | Thesis and basket | [discovery-to-basket.html](./discovery-to-basket.html) | [discovery-to-basket.md](./discovery-to-basket.md) | Blueprint, the five nets, the Inbox, triage; ends at a basket add |
| Onboarding | Thesis and basket | [onboarding.html](./onboarding.html) | [onboarding.md](./onboarding.md) | The fast lane and the staged job, from a basket add to a loaded member |
| Scoreboard | Score | [scoreboard.html](./scoreboard.html) | [scoreboard.md](./scoreboard.md) | Computed when read from the `calls` log or an edition |
| Editions | Score | [editions.html](./editions.html) | [editions.md](./editions.md) | The cut decision, what a cut writes, reset and purge |
| Platform values | Steward and Admin | [platform-values.html](./platform-values.html) | [platform-values.md](./platform-values.md) | The machine's actions, the steward queue, value flags, the audit; display only |
| Monitors to Admin | Steward and Admin | [monitors-to-admin.html](./monitors-to-admin.html) | [monitors-to-admin.md](./monitors-to-admin.md) | Each post-loop scan, its Admin block, the steward's click |
| Views and decisions | Views and access | [views-and-decisions.html](./views-and-decisions.html) | [views-and-decisions.md](./views-and-decisions.md) | What each screen is built from; the dashboard cache; logged decisions |
| Sign-in and workspaces | Views and access | [sign-in-and-workspaces.html](./sign-in-and-workspaces.html) | [sign-in-and-workspaces.md](./sign-in-and-workspaces.md) | Sessions, tokens, OAuth, the two tenant scopes, allowances |
| Side flows | Beside the main path | [side-flows.html](./side-flows.html) | [side-flows.md](./side-flows.md) | Radars, the Gardener, weekly jobs, Playbooks, backtests, repairs |

## Directory layout and portability

```text
flowcharts/
  index.html              # The hub: the map first, then every chart
  product-map.html        # The map: the whole product, each box linked to its chart
  README.md               # This file (agent entry point and template guide)
  _assets/
    flowchart.css         # Shared Alpha Deck dark-theme styling
    flowchart.js          # Zero-dependency SVG renderer, pan/zoom, inspector, scenario stepper
    stamps.js             # Generated: each chart's stamp state, read by the pages and the index
  _answers/
    <slug>.json           # Model answers to the acceptance questions, for the comparer only
  <slug>.html             # Thin data shell loading the two assets and stamps.js
  <slug>.md               # Generated overview: lead, path, decisions, scenarios, code, settings, limits
```

Links are `./` relative and assets load through plain `<link>` and `<script>` tags, so the folder works from
disk or over HTTP. The `.md` files follow `docs/DOCS_STANDARD.md` (`python scripts/check_docs.py`).

## Editing a chart

Edit the `window.FLOWCHART_DATA` block in `<slug>.html`, never the `.md`. Then, from the repo root:

```bash
python scripts/flowcharts.py --write    # regenerate every <slug>.md and _assets/stamps.js
python scripts/flowcharts.py --check    # what CI runs: a stale .md, stamp state or missing symbol fails
```

The page reads `meta`, `overview`, `stats`, `stages`, `nodes`, `edges`, `scenarios`, `dataRows`,
`decisionRows` and `codeRows`. The `.md` is an overview: it leaves out each node's details and code list, the
Data extracted table and the edges, and cuts each step to its first sentence (at most 18 words); those stay in
the page. The `doc` key holds the text only the `.md` shows, and the page ignores it: `title`, `lead`
(paragraphs), `dataColumn` (the third header of the page's Data extracted table), `access` and `settings`
(tables as `head` and `rows`), `limits` and `related` (Markdown bullet lines), `intro` (replaces the line naming
the page) and `questions` (the chart's acceptance questions, which the page also lists on its Questions tab).
`verified` is the stamp; only `--stamp` writes it. The map adds a node's `chart` (the chart that owns its detail;
`--check` fails when no other chart has that slug) and a stage's `trigger`, `reads` and `writes`; a reference tab
with no rows is hidden.

A question carries no answer. A chart's model answers, if it has them, go in `_answers/<slug>.json` as
`{"questions": [{"question": ..., "answer": ...}]}`, one entry per question in the chart's order. No page or
`.md` reads that folder, so the reader who answers from the chart alone never meets them; `--check` fails when an
entry's question is not the chart's word for word, or its answer is empty. A chart with no file is valid.

A scenario is walked as the page walks it: its `steps` in order, with only its own `edges` lit. `--check` fails on
a step no lit edge enters from an earlier step, unless no lit edge enters it at all (a side input, such as a second
trigger or a store the next step reads) and one of its lit edges feeds the next step. Fix a gap in the step list
first (reorder, add the skipped node, or light an edge the chart already has); add an edge only where the code has
that path.

`--check` also looks up every module path and symbol a chart names: each node's `code` entries
(`backend/x.py::name`), each `codeRows` module and symbol, and every `.py`, `.sql`, `.sh` or `.ts` path in
backticks. A miss already known is listed in `scripts/flowchart_symbol_baseline.json`; a new miss fails, and so
does a listed miss that now resolves (run `--write-baseline` after fixing one). `--symbols` lists every miss.

## The verified stamp

A chart's `verified` key records the day it was last checked against the code and a hash of each backend file
it cites: a node's `code` path and a `codeRows` module (a cited folder counts only its files that define a
symbol the row names). The hash drops docstrings, comments and whitespace, so a comment edit or a reformat
leaves the chart verified; any other change to a cited file does not. The page header, the index card and the
first lines of the `.md` show the state: "Verified against code, <date>" or "Code changed since last check",
with the files that changed.

`--check` fails when the shown state is not the true one, not when a chart is stale. A PR that changes code
under a chart does one of two things in the same change: re-verifies the chart and runs `--stamp <slug>`, or
runs `--write`, which marks the chart "Code changed since last check" in plain view. The second costs one
command, so a small refactor never waits on a chart, and the stale mark stays until someone re-verifies.

## Re-verify a chart

1. Read the changed files the stale mark lists (or `git diff` since the stamp's date) and check the chart's
   claims about them with the `two-reader-check` skill: its acceptance questions, if the chart has them, and
   the steps that cite the changed files. The chart reader opens only `<slug>.md` and `<slug>.html`, the code
   reader only the code; only the comparer opens `_answers/<slug>.json`.
2. Fix every wrong claim in the `.html` data.
3. Run `python scripts/flowcharts.py --stamp <slug>` (it also runs `--write`), then `--check`. Stamp only a
   chart you checked; `--stamp all` is for a sweep that checked every chart.

## Authoring a new document flowchart

1. Verify every branch, extracted field, storage column, config knob, and downstream consumer directly
   against the backend source.
2. Create `<slug>.html` by copying the thin shell from [schedule-13d-13g.html](./schedule-13d-13g.html)
   (it loads `./_assets/stamps.js`) and populating `window.FLOWCHART_DATA`, `doc` included (Settings name
   knobs and owners, no copied defaults). Verify zero node overlaps and zero out-of-stage bounds; the generator fails on a dangling
   edge ID.
3. Run `python scripts/flowcharts.py --stamp <slug>` to stamp it and create `<slug>.md`, then `--check`.
4. Flip the entry's `status` from `"planned"` to `"ready"` in [index.html](./index.html) (`--check` fails on
   a chart the index does not list) and add the relative links to the Inventory table above.
