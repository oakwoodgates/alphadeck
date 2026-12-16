# SEC document processing flowcharts

Portable reference set tracing every SEC document family Alpha Deck fetches, parses, stores, and turns
into signals or operational evidence. Each document ships as a pair: an interactive browser flowchart
(`<slug>.html`) for people and a Markdown companion (`<slug>.md`) for agents and code review. The data block in
the `.html` is the one source; `scripts/flowcharts.py` generates the `.md` from it, so the two cannot drift.
Open [index.html](./index.html) in any browser (works directly over `file://` or HTTP with no build step).
Owning subsystem docs live in `docs/FILINGS.md`, `docs/INGEST.md`, `docs/DATA_SOURCES.md`,
`docs/DETECTORS.md`, `docs/EXTRACTOR.md`, and `docs/EXTRACTOR_ANNUAL.md`.

## Inventory

| Document family | Role | Interactive HTML | Agent Markdown | Primary storage / output |
|---|---|---|---|---|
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

## Directory layout and portability

```text
flowcharts/
  index.html              # Interactive hub (relative links only)
  README.md               # This file (agent entry point and template guide)
  _assets/
    flowchart.css         # Shared Alpha Deck dark-theme styling
    flowchart.js          # Zero-dependency SVG renderer, pan/zoom, inspector, scenario stepper
  <slug>.html             # Thin data shell loading ./_assets/flowchart.css and ./_assets/flowchart.js
  <slug>.md               # Generated companion: Mermaid diagram, every node's text, reference tables
```

All internal links use `./` relative paths, and all JS/CSS loads via classic `<link>` and `<script>` tags
so the folder can be opened directly from disk or hosted over HTTP without changing any path. Markdown
files cite owning repo docs by repo-relative path in backticks (for example `docs/FILINGS.md`) and follow
`docs/DOCS_STANDARD.md` (`python scripts/check_docs.py`).

## Editing a chart

Edit the `window.FLOWCHART_DATA` block in `<slug>.html`, never the `.md`. Then, from the repo root:

```bash
python scripts/flowcharts.py --write    # regenerate every <slug>.md from its data
python scripts/flowcharts.py --check    # what CI runs: a stale .md or a missing symbol fails
```

The renderer reads `meta`, `overview`, `stats`, `stages`, `nodes`, `edges`, `scenarios`, `dataRows`,
`decisionRows` and `codeRows`. The `doc` key holds the text only the `.md` shows, and the page ignores it:
`title`, `lead` (paragraphs), `dataColumn` (the third header of the Data extracted table), `access` and
`settings` (tables as `head` and `rows`), `limits` and `related` (Markdown bullet lines).

`--check` also looks up every module path and symbol a chart names: each node's `code` entries
(`backend/x.py::name`), each `codeRows` module and symbol, and every `.py`, `.sql`, `.sh` or `.ts` path in
backticks. A miss already known is listed in `scripts/flowchart_symbol_baseline.json`; a new miss fails, and so
does a listed miss that now resolves (run `--write-baseline` after fixing one). `--symbols` lists every miss.

## Authoring a new document flowchart

1. Verify every branch, extracted field, storage column, config knob, and downstream consumer directly
   against the backend source.
2. Create `<slug>.html` by copying the thin shell from [schedule-13d-13g.html](./schedule-13d-13g.html)
   and populating `window.FLOWCHART_DATA`, `doc` included (Settings name knobs and owners, no copied
   defaults). Verify zero node overlaps and zero out-of-stage bounds; the generator fails on a dangling
   edge ID.
3. Run `python scripts/flowcharts.py --write` to create `<slug>.md`, then `--check`.
4. Flip the entry's `status` from `"planned"` to `"ready"` in [index.html](./index.html) and add the
   relative links to the Inventory table above.
