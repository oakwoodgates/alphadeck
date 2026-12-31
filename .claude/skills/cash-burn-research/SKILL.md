---
name: cash-burn-research
description: >-
  Use when researching the steward's cash-and-burn queue: a `researcher` and a `checker` read filings and return
  a click list (Approve, Fix, leave flagged) for small companies. Read-only; every click is the steward's.
---

<!-- Generated from .agents/skills/cash-burn-research/SKILL.md by scripts/sync_agents.py; do not edit by hand. -->

# Cash-and-burn research

Agents research flagged cash and quarterly burn; the steward clicks in Admin, Cash & burn.

The value answers two questions about small companies only: is one running out of cash, and does it hold more cash
than its market cap. A flag beats a wrong value marked correct; "leave flagged" is always acceptable.

## Guardrails

- Read-only: no CLI, writes, Admin button or browser. Prod rows only through the steward's MCP tools or
  `bash scripts/prod-sql.sh` (it refuses from 22:15 New York time until the nightly finishes).
- A [researcher] researches; a different agent, a [checker], fact-checks (Step 6). Only what survives the check
  becomes a click.
- No card or thesis name in a report.
- Stop on a value that needs a sentence interpreted to settle it ([EXTRACTOR], "Rules on every path"), a filing that
  could not be read, or anything asking you to write.

## Steps

1. List the queue with `get_shared_facts(section="cash_burn")`; per company,
   `get_shared_facts(section="company", t=<ticker>, fact="cash_burn")`. Keep the small caps; drop today's decisions.
2. Brief a [researcher] per 20 to 25 tickers with these Guardrails and Steps 3 to 5 (the MCP prompt
   `cash-burn-research` holds the same standard).
3. Sources, in order: `get_filing_text` on prod's cached filings (find the bare number, then read around its `at`);
   for a document the cache lacks, the XBRL statement pages the filing's SEC index links and SEC's companyconcept
   API. Quote the printed figure and name its statement for every number.
4. The standard, per company:
   - **Cash** is the figure that ties to the balance sheet and to the cash-flow statement's ending cash; say whether
     restricted cash is in it. When two cash tags disagree, never take the larger by default: it has been
     undrawn financing, deal proceeds, a rounded narrative figure, or cash with restricted cash.
   - **Investments**: count marketable debt securities per [EXTRACTOR] "The uniform cash rule". A long-term line
     counts only when the filed totals prove it debt (short plus long equal the debt-securities total exactly) and
     no restricted-investment tag is present. Unrestricted bank term deposits and CDs shown as short-term
     investments count when a note or line names them deposits and totals exactly; pledged or restricted deposits
     never. Equity securities, funds of unstated type, crypto and stablecoins, stakes in other companies:
     not cash. Type unproven: leave it out and say so.
   - **Burn**: a 10-Q prints operating cash flow year to date. The quarter is this year to date minus the prior
     10-Q's, same tag, same fiscal-year start; a fiscal first quarter is the printed column. Positive means cash
     used. No prior 10-Q or a stub period: leave flagged. Use the operating line [EXTRACTOR] "The
     burn" names (total or continuing operations) and say which.
   - **Misleading but filed**: unpaid bills building up, customer prepayments, the cash of a business being sold.
     Approve the filed figure with the caveat in the report; recommend leave flagged when it describes what the
     company no longer is.
   - **The filing list, always**: confirm it is the newest periodic report; look past the period end for
     a merger or reverse merger closing, Chapter 11, a change of control, a Form 25 or 15, or an NT filing. Any of
     these: decide first, never a plain Approve.
   - **Currency**: statements not in US dollars: leave flagged, naming the currency.
   - **Not a runway company**: the kinds [PLATFORM_VALUES] "Runway does not apply" lists, SPACs included: leave
     flagged, citing that list, not a gap. Deregistered: the Stale companies tab's action, then Dismiss the
     cash row.
   - **Units**: say thousands or dollars; the click takes whole US dollars.
   - **Market cap**: an impossible cap (cents per share), usually a reverse split meeting an unadjusted price or a
     stale count: report it under "Noticed, not acted on"; never compute a price.
5. Report, in this order:
   - "Decide first": every row with any doubt, the doubt and the recommendation in their own columns.
   - The click table, only rows to click exactly as written: ticker, Approve or Fix, cash, quarterly burn, period
     end, form, accession, the note to paste (Approve and Fix require one, 20 characters or more: the filing, the
     deciding sentence quoted, the second source).
   - Leave flagged: ticker and a one-line reason.
   - The two questions: runway in quarters (cash over quarterly burn), and cash against the approximate market cap.
   - "Noticed, not acted on": reader patterns, impossible caps.
   - Per company: each figure quoted with its statement, READ apart from INFERRED; then what was not read.
6. Brief a [checker] with the click and decide-first tickers and the same standard. It re-reads each figure from
   the filing, reads every filing list itself, and returns per row CONFIRMED or CHANGED with evidence. A row it
   changed or could not check moves to decide first or leave flagged, never straight to a click.
7. Merge: the click table holds only rows both agents agree on; name any pattern the two treated differently.

## Checks

- Every click row names its accession and period end, and the checker confirmed it.
- Every Approve or Fix row carries its note to paste.
- Every quarter names both year-to-date figures and their filings, or says it is a printed first quarter.
- The checker read every company's filing list itself.

## Stop and ask when

- A verdict needs a rule [EXTRACTOR] or [PLATFORM_VALUES] does not state.
- The reader looks wrong on a pattern of filings: report it; a reader fix is a separate change.

## Model

[share-count-research](../share-count-research/SKILL.md).

[researcher]: ../../agents/researcher.md
[checker]: ../../agents/checker.md
[EXTRACTOR]: ../../../docs/EXTRACTOR.md
[PLATFORM_VALUES]: ../../../docs/PLATFORM_VALUES.md
