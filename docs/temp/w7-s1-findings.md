# W7 S1: a common-stock Form 4 row on GS-PA and GSCE (findings, parked)

Status: PARKED by the orchestrator (2026-11-30). Nothing here is built. Moving or deleting rows changes the rows a
call reads, shifts past replays and needs a rule-log entry: a call-input decision for the operator. Written by the
W7 build agent from its phase-1 plan, unchanged in substance.

## What was found

- Nothing chooses a security. `pipeline/ingest_thesis.py:378-421` (`_form4_leg`) fetches the submissions by
  `sec.cik` and calls `ingest_form4(conn, sec.id, ...)`. `ingest/edgar/form4.py:669-744` writes every row of the
  filing under that `security_id`: facts at :700-744, holds through `write_hold` at :675. Every ingested security
  of a CIK therefore gets a full copy of every Form 4 of that CIK.
- The row's `securityTitle` is parsed (`form4.py:413`) and never compared with the security. The filing's
  `issuerTradingSymbol` is not read at all.
- The GS filing is already committed, unedited:
  `backend/tests/fixtures/edgar/held/form4_impossible_year_no_stored_acceptance.xml` (0001900188-25-000010).
  It has 4 rows titled "Common Stock, par value $0.01 per share"; row 1 is held (`0025-07-25`, the year rule);
  the issuer symbol is GS; no foreign symbol is declared. Its 3 good rows sit as facts on GS-PA and GSCE too, not
  only the held row. GS probably has none because GS itself is never ingested (not verified).
- The guard "the CIK has exactly one common security" cannot be computed from the master. The master cannot tell
  GSCE (an ETN) from a common stock: `securities/sec_tickers.py:53-63` `_class_rank` reads GSCE as common (rank 0),
  because "CE" is not a derivative suffix. Goldman's CIK lists GS, GSCE, GS-PA, GS-PC and GS-PD, so "exactly one
  common" counts GS and GSCE and the row would stay held. The only per-CIK pick is `is_primary`
  (`securities/master.py:693-695`), which is a ranking, not a statement that a line is common stock.

## Proposed design

A new pure `domain/insider_attach.py` `attach_target(...) -> (security_id | None, why)`. A filing moves only as
a WHOLE, and only when all of these hold:

- (a) Every row's title is plain common: "Common Stock" or "Common Shares", optionally with a par-value tail or
  an issuer-name prefix. Any class, series, preferred, warrant, option, unit, depositary or parenthesized symbol
  fails.
- (b) The filing declares no `issuerForeignTradingSymbol`, and the CIK is enriched with no 20-F or 40-F
  (`recent_foreign_form` NULL and `enriched_at` set).
- (c) `issuerTradingSymbol` exactly equals one master ticker of the CIK (invariant 11, exact).
- (d) That security is the CIK's `is_primary` and is shape-common.
- (e) The member is a different, non-primary line.

If any check fails, nothing moves (today's behavior) and the leg prints why. A mixed filing stays whole, so a
preferred row is never dragged along and the filing's balance chain stays intact. This replaces "exactly one
common security" with the filing's own symbol, the primary flag and the title, for the reason above.

Leg mechanics for a move: read the symbol in a separate ET pass, like `other_issuer_cik`; take the target's company
lock on the same session (always member to primary, so no cycle; a busy lock skips the filing for the night);
call `ingest_form4` under the target and `mark_changed` the target. `existing_accessions(member)` also counts the
target's accessions whose stored or held rows all pass (a); otherwise a moved filing is re-read every night.

Open: the 4/As of a moved filing. Built as above, the member's 4/A leg finds no original and leaves the 4/A
unlinked: visible in the 4/A queue, not silent. Route 4/As by the same rule, or later?

Alternative (simpler, no cross-company writes): the member skips such filings as a counted skip (like the R8-A
other-issuer screen), and the primary stores them only when it is itself ingested. GS would then get nothing
unless it becomes a member.

"Says why": an `attach_note` on a common-titled hold that sits on a non-primary line, in the queue item. That
needs the API, the MCP view and the frontend, plus a contract regen.

## Instances: not counted

The count needs a database read, which the build agent may not make outside pytest. Read-only query:

```sql
WITH m AS (SELECT tenant_id, cik FROM security_master WHERE cik IS NOT NULL GROUP BY 1, 2 HAVING count(*) > 1)
SELECT sm.ticker, p.ticker AS primary_t,
       count(DISTINCT (f.accession, f.txn_seq)) AS row_count, count(DISTINCT f.accession) AS filings
  FROM fact_insider_txn f
  JOIN security_master sm ON sm.id = f.security_id AND sm.tenant_id = f.tenant_id
  JOIN m ON m.tenant_id = sm.tenant_id AND m.cik = sm.cik
  JOIN security_master p ON p.tenant_id = sm.tenant_id AND p.cik = sm.cik AND p.is_primary
 WHERE NOT coalesce(sm.is_primary, false)
   AND f.security_title ~* '^\s*common (stock|shares)\M' AND f.security_title !~* 'class|series|\('
 GROUP BY 1, 2 ORDER BY 3 DESC;
```

Repeat it on `insider_txn_hold` with `h."row"->>'security_title'` in place of `f.security_title`. Also check
`SELECT ticker, is_primary FROM security_master WHERE cik LIKE '%886982'`: guard (d) rests on GS being the
primary. A prior figure from memory, not re-run: in 2026-08, 53 CIKs had more than one master row carrying
code-P rows.

## Rule zero: risks and tests

- Attaching a row to the wrong line. Each guard gets a test:
  - the GS fixture: all 4 rows land on GS and none on GS-PA or GSCE; a re-run leaves `count(*)` unchanged;
  - the same fixture does not move when the symbol is unknown, when GS is not primary, or when the CIK is
    un-enriched;
  - the real `form4_tsm_mixed.xml` (foreign symbol 2330.TW) and `form4_pbr_ordinary.xml` never move;
  - a real "Class A Common Stock" fixture from `tests/fixtures/edgar/form4a/` never moves;
  - a mixed-title filing stays whole.
- Hiding rows (invariant 9): a test that the moved rows exist on the target, row for row.
- Rule zero check 4: a read-only before/after over every multi-line CIK on dev before deploy.

## Repair CLI (needed)

`pipeline.repair_insider_attach`, run by the operator after a backup (the `data-repair` contract):

- Dry run by default; re-parses the cached Form 4 only (a cache miss is reported and the filing left alone);
  the same `attach_target`.
- On apply: append to the target (idempotent), then delete the member's copies the way
  `repair_impossible_txn_dates` does: rowcount-checked, one transaction, journaled.
- A member hold with a standing steward decision is never deleted or copied (rule zero 5, invariant 10). It is
  listed, and the target's new hold is owed a decision.
- Deleting GS-PA facts changes replays of past GS-PA calls; editions are untouched. Keep-and-screen is the
  alternative.

Proposed rule-log entry, since the rows a call reads change: `2026-12-form4-common-rows-attach-to-common-line`.

## Decisions for the operator

1. The replacement guard (filing symbol + `is_primary` + title) in place of "exactly one common".
2. Move (cross-company lock) or the skip alternative.
3. Route 4/As in the same change?
4. The `attach_note` in the queue: in scope?
5. Repair: delete or keep-and-screen?
