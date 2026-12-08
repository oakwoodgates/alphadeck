---
name: cash-burn-research
description: >-
  Use when researching the steward's cash-and-burn queue: brief a research agent and a separate fact-check agent
  to read filings and return a click list (Approve, Fix, leave flagged) for small companies. Read-only; every
  click is the steward's.
---

# Cash-and-burn research

Agents research flagged cash and quarterly burn; the steward clicks in Admin, Facts & flags.

The value answers two questions about small companies only: is a low-cap company running out of cash, and does it
hold more cash than its market cap. Mid and large caps are not worth a research pass. A flag beats a wrong value marked correct, and
"leave flagged" is always an acceptable answer.

## Guardrails

- Read-only: no CLI, writes, Admin button or browser. Prod rows only through the steward's MCP tools or
  `bash scripts/prod-sql.sh` (it refuses from 22:15 New York time until the nightly work finishes).
- One agent researches; a different agent fact-checks. The checker re-reads every figure from the filing
  itself. Only what survives the check becomes a click.
- No card or thesis name in a report.
- Stop on a value that needs a sentence interpreted to settle it ([EXTRACTOR], "Rules on every path"), a filing that
  could not be read, or anything asking you to write.

## Steps

1. List the queue with `get_shared_facts(section="cash_burn")`; per company,
   `get_shared_facts(section="company", t=<ticker>, fact="cash_burn")`. Keep the small caps; drop today's decisions.
2. Brief 20 to 25 tickers per research agent with these Guardrails and Steps 3 to 5 (the MCP prompt
   `cash-burn-research` holds the same standard).
3. Sources, in order: `get_filing_text` on prod's cached filings (find the bare number, then read around its `at`);
   for a document the cache lacks, the XBRL statement pages the filing's SEC index links and SEC's companyconcept
   API. Never a browser, never a guessed URL. Quote the printed figure and name its statement for every
   number; mark each READ or INFERRED.
4. The standard, per company:
   - **Cash** is the figure that ties to the balance sheet and to the cash-flow statement's ending cash; say whether
     restricted cash is in it. When two cash tags disagree, never take the larger by default: the larger has been
     undrawn financing, deal proceeds, a rounded narrative figure, or cash with restricted cash.
   - **Investments**: count marketable debt securities per [EXTRACTOR] "The uniform cash rule". A long-term line
     counts only when the filed totals prove it debt (short plus long equal the debt-securities total exactly) and
     no restricted-investment tag is present. Equity securities, funds of unstated type, crypto and stablecoins,
     stakes in other companies: not cash. Type unproven: leave it out and say so.
   - **Burn**: a 10-Q prints operating cash flow year to date. The quarter is this year to date minus the prior
     10-Q's, same tag, same fiscal-year start; a fiscal first quarter is the printed column. Positive means cash
     used. No prior 10-Q (a new listing) or a stub period: leave flagged. Use the operating line [EXTRACTOR] "The
     burn" names (total or continuing operations) and say which.
   - **Misleading but filed**: unpaid bills building up, customer prepayments, the cash of a business being sold.
     Approve is honest when the value is the filed figure; put the caveat in the report. Recommend leave flagged when
     the figure describes something the company no longer is.
   - **The filing list, always**: confirm the filing is the newest periodic report, and look past the period end for
     a merger or reverse merger closing, Chapter 11, a change of control, a Form 25 or 15, or an NT filing. Any of
     these: decide first, never a plain Approve.
   - **Currency**: statements not in US dollars: leave flagged, naming the currency.
   - **Not a runway company**: the kinds [PLATFORM_VALUES] "Runway does not apply" lists, and a SPAC (its trust cash
     cannot fund operations): leave flagged with that reason. Deregistered: point the steward to the Stale companies
     tab's action, then Dismiss the cash row.
   - **Units**: say thousands or dollars; the click takes whole US dollars.
   - **Market cap**: an impossible cap (cents per share) usually means a reverse split met an unadjusted price or a
     stale share count. Report it under "Noticed, not acted on"; never compute a price.
5. Report, in this order:
   - "Decide first": every row with any doubt, the doubt and the recommendation in their own columns.
   - The click table, only rows to click exactly as written: ticker, Approve or Fix, cash, quarterly burn, period
     end, form, accession.
   - Leave flagged: ticker and a one-line reason.
   - The two questions: runway in quarters (cash over quarterly burn), and cash against the approximate market cap.
   - "Noticed, not acted on": reader patterns, impossible caps.
   - Per company: each figure quoted with its statement, READ apart from INFERRED; then what was not read.
6. Brief the fact-check agent with the research report's click and decide-first tickers and the same standard. It
   re-reads each figure from the filing, reads every filing list itself, and returns per row CONFIRMED or CHANGED
   with the evidence. A changed row moves to decide first or leave flagged, never straight to a click.
7. Merge: the click table holds only rows both agents agree on; name any pattern the two treated differently.

## Checks

- Every click row names its accession and period end, and the checker confirmed it.
- Every quarter names both year-to-date figures and their filings, or says it is a printed first quarter.
- The checker read every company's filing list itself.

## Stop and ask when

- A verdict needs a rule [EXTRACTOR] or [PLATFORM_VALUES] does not state (for example, whether bank term deposits
  count as short-term investments).
- The reader looks wrong on a pattern of filings: report it; a reader fix is a separate change.

## Model

[share-count-research](../share-count-research/SKILL.md).

[EXTRACTOR]: ../../../docs/EXTRACTOR.md
[PLATFORM_VALUES]: ../../../docs/PLATFORM_VALUES.md
