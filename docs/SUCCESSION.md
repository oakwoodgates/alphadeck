# Succession

Which earlier SEC number's filings belong to a company that now files under another one, and which do not. The
nightly pass lists a successor issuer whose lineage names no predecessor; the steward decides each row on Admin,
Prices & splits, Price feed repairs: Link a predecessor's CIK, or No link needed. This doc holds the rules for that
decision, numbered by scenario, and what a link does. Read it before deciding a predecessor row, briefing an agent
to research them (the skill and MCP prompt `predecessor-research`), or changing what a link reads. How the
lineage is read and the detector's relevance rules are owned elsewhere: [DATA_SOURCES](DATA_SOURCES.md),
"Company list and identity", and [FEED_MONITORS](FEED_MONITORS.md).

## Code

| Piece | Module |
|---|---|
| The lineage: the current CIK, each standing successor-CIK adopt's prior CIK, each standing link | `securities/cik_lineage.py` |
| The detector: the predecessor row, its candidates, its relevance rules (`quiet_reason`, `wrong_direction`, `owed`) | `pipeline/successor_cik.py` (`PredecessorRow`) |
| Succession, exit and periodic forms; the context around the newest succession report | `ingest/edgar/succession.py` (`succession_context`) |
| The link log (`security_predecessor`, migration 0225) | `repositories/predecessor_link_repo.py` |
| "No link needed" (`predecessor_link_ack`, migration 0234) | `repositories/predecessor_ack_repo.py` |
| The successor-CIK Adopt, which re-points the master row | `repositories/cik_change_repo.py` |
| Companyfacts over the lineage and the share-basis proof | `ingest/edgar/lineage_facts.py` |
| Which lineage CIK the extractor reads | `ingest/edgar/extract.py` (`lineage_filer`, `from_predecessor`) |
| The company-list refresh | `securities/master_refresh.py` |
| Routes | `app/routers/admin_price_feed.py` |
| Screen | `frontend/src/admin/PredecessorLinks.tsx` |
| The research prompt | `agent_tools/prompts/predecessor-research.md` |

## How it works

### The principle

Prices follow the ticker, whatever the SEC number. A link moves only filings: Form 4s, 8-Ks, 13D/Gs, the filing
index and companyfacts. A link has no date. So filings should follow the business, and the anchor for "the
business" is the older company the successor's own financial statements name as its predecessor.

### What a link does

- **Filings join the security.** Every filing leg (Form 4, 8-K, 13D/G, the filing index) walks the lineage, the
  current CIK first (`pipeline/ingest_thesis.py`, `_filers`), and the insider reader counts a linked predecessor's
  Form 4s as the security's own (`db/insider_resolution.py`). Each joined filing keeps its own filing date and
  counts from its own SEC acceptance, so a link adds no lookahead (invariant 1).
- **No date bounds it.** The lineage reads every standing link with no date (`STANDING_LINK_SQL`). Anything the
  older number files after the link joins too, and the replay mirror reads the same standing links
  (`replay/export.py`), so a link made today changes what a replay or a re-cut edition reads for earlier dates.
- **Numbers.** Companyfacts merge over the lineage, the current CIK first (`merge_companyfacts`). A predecessor's
  rows in a share unit (counts and per-share figures) join only when `share_basis` is `proven`: a filing of the
  current CIK restates one of its share instants at the same count, and no pair differs. Otherwise they are held out and the
  `predecessor_share_basis` data flag says why. Its revenue and other USD rows join with no such guard. Revenue
  reads only the us-gaap tags (`REVENUE_CONCEPTS` in `ingest/edgar/extract.py`), so an IFRS filer's revenue is
  not read and a us-gaap filer's is.
- **Extraction.** The extractor reads the current CIK whenever it lists a 10-Q, 10-K, 20-F or 40-F, else the
  predecessor with the newest such filing; every value read from a predecessor carries `PREDECESSOR_FILING` and
  is FLAG, never AUTO.
- **The master row does not move.** A link writes one append-only row; Undo appends its inverse. The filings it
  brought in stay stored and leave every reader through the lineage.
- **What it refuses.** `predecessor_link_repo.link` refuses a security with no CIK, a master whose CIK moved since
  the pass, the security's own CIK and a CIK already in its lineage. The route also refuses any CIK but the
  recommended one when the pass recommended one. Nothing checks an active "No link needed".

### The look-backs a link can reach

A link moves a live call only through filings inside a detector's window. The windows are `CallConfig` dials in
`domain/config.py`; read the values there:

| Filing | Dial |
|---|---|
| An open-market insider buy | `insider_core_alpha_liveness_days` (core), `insider_flip_alpha_liveness_days` (flip) |
| An insider sale | `insider_sell_liveness_days` |
| A 13D | `activist_13d_liveness_days` |
| The call view's Form 4 read | `activist_13d_liveness_days` plus `activist_insider_lookback_days` |
| An 8-K risk item | `corporate_event_items`, each risk item's `liveness_days` and `score` |
| An 8-K entry item | `corporate_event_items`, the entry item's `liveness_days` |

Items 4.02 and 1.03 carry the longest windows, and their scores are at or above `risk_block_severity`, so one
joined from a predecessor withholds the go-signal for the whole window. Older filings change only history and
display.

### The scenarios

The number is a stable id: reports and the prompt cite it. "Owed" is the detector's word for a row the steward
still has to answer.

| # | Scenario | Action | The filed fact that identifies it |
|---|---|---|---|
| 1 | Same SEC number; the company keeps filing (an exit form retired a class of securities) | Nothing to link | A periodic report after the newest exit form, and a listed ticker |
| 2 | Same business in a new legal wrapper on a new number | Link | The old number's Form 25 or 15 within days of the successor's succession report; the old number printed in that report |
| 3 | The company ended | No link needed | What holders received (a person reads it) |
| 4 | Absorbed by another listed company | No link needed; never link into the acquirer | An already listed acquirer files no succession report |
| 5 | The platform's number is a new shell that went silent; the company files under its older number | Link the older number | The older number keeps filing after the succession report, which prints that number for future filings |
| 6 | Merger onto a new number; the older registrant was a shell | Link, after the check below | The shell checkbox (`dei:EntityShellCompany`) on the older number's last annual report cover |
| 7 | Merger onto a new number; the older registrant was an operating business | Link only when the successor's financial statements name it predecessor; else No link needed | The predecessor (the accounting acquirer) named in the successor's financial statements |
| 8 | Merger where the company kept its number | Nothing to link; No link needed when owed | The member's own number filed periodic reports before the succession |
| 9 | A re-wrap onto a new number on top of an earlier merger | Link | The older number holds an earlier combination |
| 10 | Two listed operating companies combine under a new parent | Judgment, anchored as in 7 | How many listed predecessors filed a Form 25 or 15 |
| 11 | Spin-off | No link | None: a Form 10 spin-off files no succession report, so no row appears |
| 12 | A ticker reused by an unrelated company | Never join; accept an older number only when a filing of the new company prints it, else judgment | The number printed in the new company's own filing |
| 13 | Several stocks on one SEC number | Nothing to link | None |

Who decides: scenario 1 is usually automatic (an owed one is answered No link needed); every other row is the
steward's. Notes per scenario:

- **1.** The row goes quiet by the detector's own rules: a succession report older than
  `predecessor_link_relevance_days` (`stale_report`), or a periodic report on the member's own CIK before it
  (`own_history`). The exit-form stand-down (`reporting_after_exit`) only clears the wrong-direction flag; the row
  then falls through to those two rules. A row whose only succession report is an amendment stays loud (the
  own-history anchor reads originals only) and is answered with No link needed.
- **3.** A company that only stopped reporting can come back, so it is not "ended".
- **4.** A link would count the target's insider filings toward the acquirer's signals inside the look-backs and
  join its revenue with no guard.
- **5.** After the link the share count and cash arrive as flagged candidates (the extractor reads the older
  number, which is a predecessor) only when the shell's own number lists no 10-Q, 10-K, 20-F or 40-F; otherwise
  the extractor keeps reading the shell. Either way the predecessor's share series stays held out: the silent
  shell files
  nothing that could prove the basis.
- **6.** First, when the shell filed anything in the last 12 months, read its 8-Ks for items 4.02 and 1.03 and
  its Form 4s: a link has no date, so those would count inside the windows above. The platform does not parse
  the shell checkbox. The SIC code (EDGAR's is current-state and can be re-coded) and Item 5.06 (it can sit on a
  separate 8-K) do not decide it.
- **12.** No guard is built.
- **13.** A plain second share class needs nothing. `insider_history_mixed` is a steward-set flag with one cutoff
  date (`domain/insider_history_flag.py`).

### Rules on every row

- Every Link names a CIK verified against a filed fact. The detector's `recommended` (a sibling master row holding
  the ticker on a CIK SEC's map no longer lists) is a lead, not that fact; with none, the steward types the CIK. A
  company name found by search discovers a number, never decides it (invariant 11).
- A stored "No link needed" is Revoked before a Link on the same row. Link does not check it, so an undone link
  later would bring the row back quiet, not owed.
- A card member left on the dead registrant after a closed merger, the combined company trading under a new ticker
  on its own master row, is not a link case. The member is swapped in the basket editor, the user's decision; the
  new row is then judged by these rules. When the member's CIK filed a Form 15 or 25 on or after its succession
  report, the detector marks the row `wrong_direction` and the panel offers no Link, unless that CIK kept reporting
  under a listed ticker (`reporting_after_exit`).
- A row that fits no scenario, or two: say so and bring both readings; do not pick.
- Words raise a flag; numbers settle a value. A filed fact from the table decides the scenario, never a press
  release's wording.

## Rules not visible in code

| Rule | Why |
|---|---|
| Filings follow the business, anchored on the predecessor the successor's financial statements name | A link has no date and moves insider and event history into live windows |
| SEC sources that disagree with each other are reason enough to flag | A flag beats a wrong value marked correct |
| An "ended" mark is only for shares canceled or cashed out, and must be undoable | A Form 15 alone does not end a company that keeps trading |

## Contracts

- `security_predecessor` and `predecessor_link_ack` are append-only; each write locks the master row first, and
  each has an exact inverse (Undo, Revoke). Nothing deletes from either.
- "No link needed" is keyed by the security, its CIK and the newest succession accession: a new succession report
  reopens the row by itself.
- No call input moves on "No link needed". A link changes call inputs only through the filings it joins.

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| `POST /admin/price-feed/{security_id}/link-predecessor`, `POST /admin/price-feed/predecessor-links/{link_id}/undo` | steward | `require_super_admin` on the router (`app/main.py`); `tests/app/test_auth_gate.py`, `tests/app/test_admin_predecessor_link_api.py` |
| `POST /admin/price-feed/{security_id}/no-predecessor`, `POST /admin/price-feed/predecessor-acks/{ack_id}/revoke` | steward | the same; `tests/app/test_admin_predecessor_relevance_api.py` |
| The predecessor rows | machine (the nightly pass) | `run_successor_scan` |
| The prompt `predecessor-research` | steward scope | `PROMPT_SCOPES`; `tests/agent_tools/test_predecessor_research.py` |
| Swapping a card member to the successor | the user, in the basket editor | the workspace ([TENANT_SCOPES](TENANT_SCOPES.md)) |
| `pipeline.backfill_predecessor_filings` | operator | the `data-repair` skill |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `predecessor_link_relevance_days` | `domain/settings.py` | yes, both services |
| The look-back dials above | `CallConfig` in `domain/config.py` | no (domain dials) |

## Known limits

- An "ended" mark for a company whose shares were canceled or cashed out is not built: it touches a user's card, and
  users cannot be notified yet. Such a row is answered "No link needed".
- A company that only stopped reporting belongs to Stale companies, which lists it only once its share count is
  past `shares_max_age_days` or its newest candidate carries `no-current-sec-count`
  ([STALE_COMPANIES](STALE_COMPANIES.md), "Who is listed"); until then it shows nowhere.
- Pointing a card member at an acquirer (scenario 4) is not built, for the same reason. Stale companies' Point to successor records
  the name only; nothing is re-pointed.
- Making the filing number the platform's main number (scenario 5) is not built: the successor-CIK Adopt refuses
  when another master row holds that number, and the company-list refresh applies SEC's ticker file as it stands.
- The shell checkbox (scenario 6) is not parsed; a person reads the cover.
- A kept number (scenario 8) keeps the earlier registrant's revenue and insider history with no marker.
- A re-wrap on top of an earlier merger (scenario 9) brings the unrelated older years along, revenue included,
  with no dated boundary.
- No guard stops a reused ticker joining an unrelated company (scenario 12).
- `insider_history_mixed` has one cutoff date; it cannot mark two stocks on one number that keep coexisting.
- The platform's `recommended` rests on a sibling master row, not a filed fact; a person verifies every Link
  against a filing.

## Related

[DATA_SOURCES](DATA_SOURCES.md), [FEED_MONITORS](FEED_MONITORS.md), [ADMIN](ADMIN.md),
[STALE_COMPANIES](STALE_COMPANIES.md), [INVARIANTS](INVARIANTS.md), [AGENT_STEWARD](AGENT_STEWARD.md). Skill:
`predecessor-research`.
