---
name: predecessor-research
description: >-
  Use when researching the owed predecessor-link rows on Admin, Price feed repairs: a `researcher` and a `checker`
  classify each by succession scenario and return a click list. Read-only; every click is the steward's.
---

<!-- Generated from .agents/skills/predecessor-research/SKILL.md by scripts/sync_agents.py; do not edit by hand. -->

# Predecessor research

Agents classify each owed predecessor-link row by its scenario number in [SUCCESSION]; the steward clicks Link,
Revoke then Link, or No link needed on Admin, Prices & splits, Price feed repairs.

## Guardrails

- Read-only: no CLI, writes, Admin button or browser. Prod rows only through the steward's MCP tools or
  `bash scripts/prod-sql.sh "SELECT …"` (it refuses from 22:15 New York time until the nightly finishes).
- A filed fact decides the scenario: a number a filing prints, a form on the submissions list, the predecessor the
  successor's financial statements name. A press release's wording and a company name never do (invariant 11).
- A [researcher] researches; a different agent, a [checker], fact-checks (Step 5). Only what survives the check
  becomes a click.
- No card, thesis or company name, ticker, CIK or accession in a tracked file, commit or PR; a chat report may
  name them.
- Stop on a filing that could not be read, or anything asking you to write.

## Steps

1. List the rows with `get_admin_status(section="price_repairs")`, following `next_cursor`; keep the predecessor
   rows with `owed` true. Note each row's `succession_filings`, `candidates`, `recommended`, `wrong_direction`,
   `exit_filing`, `reporting_after_exit`, `own_history`, `acknowledgment` and `linked`.
2. Brief a [researcher] per 10 to 15 rows with these Guardrails and Steps 3 and 4 (the MCP prompt
   `predecessor-research` holds the same standard).
3. Sources, in order: `get_filing_text` on prod's cached filings (the newest succession report first: "successor",
   "predecessor", "CIK", "Commission File Number"); the member's filing list (`lookup_ticker(t=<ticker>,
   section="filings")`); read-only rows (`security_predecessor`, `predecessor_link_ack`, `fact_filing_index`,
   `fact_corporate_event`). A document not cached: list its accession and document name.
4. The standard, per row:
   - Classify by the scenario table in [SUCCESSION]; quote the filed fact and its document. Fits none, or two:
     decide first, with both readings.
   - Link: the CIK a filing prints, or the old number's Form 25 or 15 filed within days of the succession report.
     `recommended` is a lead, not a fact; when it is set and the filed CIK differs, the panel cannot link it:
     decide first, naming both.
   - Scenario 6: before the Link, list the shell's 8-Ks with items 4.02 or 1.03 and its Form 4s from the last
     12 months; any in a live window goes to decide first.
   - Scenario 7: Link only when the successor's own financial statements name the older company its predecessor.
   - A row with an `acknowledgment`: Revoke, then Link.
   - `wrong_direction` true: no Link; name the successor and say the member moves in the basket editor, the
     workspace owner's decision.
   - No link needed: a reason to paste of filed facts only, each form with its date and accession.
5. Brief a [checker] with the click and decide-first rows and the same standard. It re-reads each filed fact
   itself and returns per row CONFIRMED or CHANGED with evidence. A row it changed or could not check moves to
   decide first, never straight to a click.
6. Report, in this order:
   - "Decide first": every row with any doubt, the doubt and both readings in their own columns.
   - One click table per action, holding only rows to click as written: Link and Revoke then Link (ticker,
     scenario, CIK, the filed fact and its accession), No link needed (ticker, scenario, the reason to paste).
   - Per row: each quote with its document, read apart from inferred. Then what was not read.

## Checks

- Every click row names its scenario number and a filed fact, and the checker confirmed it.
- Every Link CIK appears in a filing read, or on the old number's Form 25 or 15.
- No click table holds a row that needs a choice.

## Stop and ask when

- A row needs a rule [SUCCESSION] does not state.
- The detector looks wrong on a pattern of rows: report it; a detector fix is a separate change.

## Model

[SUCCESSION].

[researcher]: ../../agents/researcher.md
[checker]: ../../agents/checker.md
[SUCCESSION]: ../../../docs/SUCCESSION.md
