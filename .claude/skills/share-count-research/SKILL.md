---
name: share-count-research
description: >-
  Use when researching the steward's share-count queue: `researcher` agents read filings and the
  Massive.com evidence and return a click list (Approve, Fix, Close as kept, leave flagged).
  Read-only; every click is the steward's.
---

<!-- Generated from .agents/skills/share-count-research/SKILL.md by scripts/sync_agents.py; do not edit by hand. -->

# Share-count research

Agents research flagged share counts; the steward clicks in Admin, Facts & flags.

## Guardrails

- Read-only. Prod rows only through `bash scripts/prod-sql.sh "SELECT …"`. It
  refuses from 22:15 New York time on a weekday until the nightly work finishes: wait
  (`--operator-override` is the operator's). No CLI, no writes, no Admin button, no browser unless asked.
- A flag beats a wrong value marked correct: thin evidence means leave flagged, with the numbers.
- Massive.com is evidence, never the decider ([VENDOR_SHARE_CHECK]).
- The filing's words, quoted, decide which classes count ([SHARE_CLASSES]); knowledge of the company
  never does.
- No card or thesis name in a report.
- One ticker, one agent. A second reader gets the filing, not the first verdict. Resume an agent a
  transient API error stopped.

## Steps

1. List the queue. Per ticker, by `security_id`: the latest `extraction_candidate`
   (`fact_type='shares_outstanding'`; `note` lists the cover classes and the EPS base), the latest
   `fact_shares_outstanding` (the count shown; `valid_from` is its as-of date), `vendor_share_reading`,
   `vendor_share_filing_search` (the filing that prints Massive.com's number; it misses a sum, a
   difference or a quotient), open `value_flag` rows, `security_split` rows near the count's date.
   Drop today's decisions (`platform_value_decision`).
2. Group: candidate agrees with Massive.com; count differs and the vendor number is in a filing; shown
   count queued for an audit finding only; the rest. US filers on live cards first.
3. Brief a [researcher](../../agents/researcher.md) per 15 to 25 tickers, groups in parallel, each with these
   Guardrails and Steps 4 to 6.
4. Filings: prod's cache first, `ls` and `cat` only:
   `MSYS_NO_PATHCONV=1 docker exec alphadeck-backend-1 cat /data/edgar_cache/forms/<accession>/<document>`
   through a local tag-stripper. sec.gov only for a document the cache lacks; list those, and mark their
   quotes "confirm at the link".
5. The standard, per ticker:
   - Approve or Fix: the company's own dated count plus a second source: Massive.com within 1% in the same
     units (an ADS company's figure is in ADS units: divide the ordinary count by the ratio first), or a
     second company filing that agrees, which settles a Massive.com gap just over 1%. A holder's 13D or 13G
     is not a company statement. A count printed rounded is fine when it is the only dated figure; say
     "rounded".
   - Several classes: quote the sentence deciding each. The 10-Q is often silent; read the latest 10-K.
     No sentence: leave flagged. Partnership or subsidiary units exchangeable into the listed shares stay
     out.
   - A foreign annual cover often prints issued shares: enter outstanding. Printed issued and treasury
     only: a normal Fix row, the difference labeled derived. Employee-trust shares stay in unless the
     filing prints a count without them.
   - ADS: the count is ordinary shares. Quote the ratio in force on the count's date and show the
     division; after a ratio change the prefilled ratio is the old one.
   - Split after the count's date: give it and the "Share basis of" date (the count's date if pre-split);
     say Fix, as Approve refuses it.
   - Leave flagged, with the value: a planned ("after this offering"), "approximately" or undated count;
     a dated count followed by an offering or consolidation no filing has counted.
   - One filing, no vendor count: "one source", the steward's call.
   - Audit finding: Close as kept, or Fix then Close as fixed. A count since replaced by a standing
     Approve or Fix: Close as fixed. "Statements disagree" often compares another date's number. Deregistered or delisted, stale-only: Close as kept, the note naming
     the Form 15, 15F or 25 (the Stale companies tab owns this, [STALE_COMPANIES]).
6. Report, clicks first, one table per action:
   - Fix: ticker, count in digits, as of, share basis, ADS status and ratio, full filing URL or "same as
     prefilled", note.
   - Approve: ticker, the candidate's count, note. Close as kept, Close as fixed: ticker, note.
   - Each row's note to paste (required, 20 characters minimum): the filing, the deciding sentence
     quoted, the second source.
   - A click table holds only rows to click as written. A row with any doubt goes in a "decide first"
     table above it, never a footnote. Any difference on a row is a column in that row.
   - Then "Vendor differs, count is right" (filings verify it; no click) and "Noticed, not acted on"
     (missing splits, reader bugs, wrong price symbols).
   - Then per ticker: the quote, its document, the second source. Then what was not read or decided.
7. Brief a [checker](../../agents/checker.md) with every Fix, multi-class, ADS and "one source" row and Step 5. A
   plain Approve where the candidate and Massive.com agree within 1% skips it: two sources that never saw each
   other already agree. A row it changed or could not check moves to decide first.
8. Merge the reports; name any pattern two agents treated differently.
9. After the clicks, first name the table and tickers checked; if "check the N" fits two lists, check the
   one not yet verified and say so. Compare the stored rows with the list: count, `valid_from`,
   `count_basis_date`, the ADS fields, `source_ref`, each finding's close and note. Answer correct or not
   first; for a wrong one, only the box and its right value.

## Checks

- Every Approve or Fix names two sources or says "one source".
- Every Approve or Fix row carries its note to paste.
- Every multi-class verdict quotes a sentence and names its document.
- The checker confirmed every Fix, multi-class, ADS and "one source" row.
- Counts and dates are exact as the filing prints them; no ticker is in two reports.
- Each report lists the filings read outside the cache.

## Stop and ask when

- A verdict needs a rule [SHARE_CLASSES] does not state.
- A filing's cover and notes disagree, or a count moved several times over unexplained.
- The reader looks wrong on a pattern of filings: report it; a reader fix is a separate change.
- The price symbol looks wrong (a warrant or unit for a common share).

## Model

[VENDOR_SHARE_CHECK].

[VENDOR_SHARE_CHECK]: ../../../docs/VENDOR_SHARE_CHECK.md
[SHARE_CLASSES]: ../../../docs/SHARE_CLASSES.md
[STALE_COMPANIES]: ../../../docs/STALE_COMPANIES.md
