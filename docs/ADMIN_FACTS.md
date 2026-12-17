# Admin: Facts & flags and Cash & burn

The steward's Facts & flags tab on `/admin/facts-flags`, its Cash & burn tab on `/admin/cash-burn` and the company
page `/admin/facts/<security_id>`: the queue of shared share counts and cash/burn awaiting a decision, Fact coverage,
and the page where each decision is made. Read it before you change how the queue lists, pages or opens a company. The page around it (tabs, owed
counts, the other queues): [ADMIN](ADMIN.md). The values themselves and the decisions' rules:
[PLATFORM_VALUES](PLATFORM_VALUES.md).

## Code

| Piece | Module |
|---|---|
| The queue cards and the Discovered-pen list | `frontend/src/admin/SharedFacts.tsx` |
| The share-count audit on the Audit findings card | `frontend/src/admin/AuditRun.tsx`; `useShareAudit`, `useRaiseAuditFindings`; `app/routers/admin_share_audit.py` |
| Fact coverage | `frontend/src/admin/FactCoverage.tsx` |
| Each card's view in the URL; the shared pager | `frontend/src/admin/queueView.ts`, `Pager.tsx` |
| The company page | `CompanyFacts.tsx`, `CorrectForm.tsx`, `FlagsFromUsers.tsx`, `FactSearch.tsx` |
| The side panel, row selection and stepping | `FactsPanel.tsx`, `panelRows.ts`; `escapeLeavesFields` in `frontend/src/components/Drawer.tsx` |
| Decided rows held in place | `heldRows.ts`; `useRecentCompanyWrites` in `frontend/src/api/hooks.ts` |
| The reads and writes | `usePlatformQueue`, `usePlatformCoverage` and the steward writes in `frontend/src/api/hooks.ts`; `app/routers/admin_platform_values.py` |

## How it works

### Shared facts

The steward's way into shared share counts and cash/burn, from `GET /admin/platform-values/queue`.

- Facts & flags: a company search above up to three separate queue cards in order (Share count, User flags, Audit
  findings), each rendered only when non-empty (invariant 7), carrying its loud owed count in the card title and
  paged independently. A card shown once stays while the tab is open: at 0 it reads a quiet "nothing owed now", so
  the steward's last decision does not pull the card out from under them. When nothing awaits, one quiet card holds
  the calm line ("Nothing awaits you here") and search. While cash and burn waits, a quiet line counts it and links
  to Cash & burn. Its head read is `section=facts`: everything but cash and burn, each company once.
- Cash & burn: the search above the Cash and burn card (`section=cash_burn`, `SharedFacts scope="cash_burn"`), the
  same table, pills, paging and panel, then two quiet folds: the mid and large companies, then the pen-only ones.
  The card lists `size_group=small_caps` (nano, micro, small and every unknown cap, so nothing unknown is folded
  away), smallest first (`sort=size`), each row with a quiet tier chip and an approximate cap. The fold
  (`size_group=rest`) reads "N mid and large companies: not needed for runway or cash-above-market-cap questions"
  and holds the same rows and actions (WB#2). The cap is the dashboards' own rule (`platform_values.market_cap`,
  which `dashboards.market_cap` re-exports: the latest close times the count shown, over the ADS ratio), one
  batched read for the section (`live_caps`; the page alone on a request that neither sorts nor groups by size).
  Only `section=cash_burn` and `section=all` carry a cap: every other section's `cap_usd` and `cap_tier` are null,
  and a size sort or group there reads every cap as unknown. The bars are read narrow (`d`, `close`, `volume`, the
  same rows the dashboards' price view reads). Each company's cell is kept in the API process
  (`platform_values.cap_cache`) and served again while its change stamp (`db.change_stamp`), the market day and the
  hard generation (the newest cron run and data repair, `pipeline.cache_generation`) stand; any of them moving
  recomputes it. No timer: every writer of a cap input (price bars, the share count with its ADS ratio and basis,
  the split list, a withhold) stamps the company. The route's statement count is the same whatever the cache holds.
  A withheld count, no close in 14 days, an unread ADS ratio, an unsettled basis, a split awaiting review, or the
  data flags' own price holds (the split-night hold, mixed-scale history reaching a price reading, a count dated
  before an unapplied split or step) leave it unknown, and the row says which ("size unknown" plus a short reason,
  the specific one on hover: `cap_gap`, `cap_note`). The company page shows the cap, or "Market cap withheld:"
  (inputs held back) or "Market cap unknown:" (no recent close or count, or the read failed) and the reason;
  plain-user payloads do not carry it. Bars that switch scale between nightly pulls are not read. The small card's pills count
  its own group (`flag_counts` follow `size_group`, whatever the flag, sort, page or page size), taken from the
  card's own page read; the fold has none. Display only (invariant 4).
- A company waiting on several kinds appears in each matching card, on its tab. A user's flag or an audit finding
  lists under the value it is about: a cash and burn one on Cash & burn. Facts & flags' badge is
  `section_counts.facts` (each company once); Cash & burn's is `section_counts.cash_burn`.
- Old links: `/admin/facts-flags` with a `cb.*` param or `from=cb` redirects to `/admin/cash-burn`, query kept.
- Share count and Cash and burn offer reversible flag filter pills with live counts (`All`, flag slugs, `newer filing`,
  `held by your pin`, `past the age limit`: shown, over 18 months old) via `section` and `flag`.
- Rows sit in a sortable table (Ticker, Company, Cards, Details, Waiting; `sort` and `order` on the server) naming what
  waits (open-flag count, open-finding count, flagged candidate, or newer filing beside the shown value with flags)
  and wait age. User flags holds users' flags only; Audit findings holds what the share-count audit raised
  ([VALUE_FLAGS](VALUE_FLAGS.md#audit-findings)), and a company with only a finding counts in the owed number.
  A finding on a share count since replaced (the as-of read now shows another fact) is never owed: it sits in a
  quiet fold at the foot of the Audit findings card, "On a value since replaced (N)", collapsed by default, muted
  and never a badge (WB#3); opened, each row says the value the finding was about and the value shown now
  (`section=superseded_findings`, Discovered-pen-only companies included). The card shows while the fold has a
  row, even with nothing owed. The finding stays open and is closed on the company page as any finding is (WB#2).
- The share-count audit on the Audit findings card (`GET /admin/share-audit`, the nightly run's stored result;
  [VALUE_FLAGS](VALUE_FLAGS.md#audit-findings)). Under the title, one line in the server's words: when it last ran
  and its counts, or plainly "The share-count audit has not run since ..." (no run, or none in 4 days), and "Found
  by an earlier version of the audit" when the run's code is not the server's; no badge. Then "May show a wrong
  number (N)": each value whose shown number may be wrong with no open finding on it, with the company (a link that
  opens the side panel), the value and date the audit read, the reason and a closed "evidence" fold. N counts the
  owed ones and joins the card's count and the tab's badge (`section_counts.audit_must_see`; `facts` counts each
  company once). A value listed but not owed stays, grayed, saying why: changed since the audit, kept since, a
  user's flag open, on no card, only in a Discovered pen (WB#2). Over 200 rows, "and N more". **Raise as findings**
  shows only while something can be raised, disabled with the reason beside it on a stale run or one by an earlier
  version; after a click it says "N raised: they are in the findings below" and what it skipped, and the raised rows
  list in the card's table. Under the superseded fold, two quiet folds, collapsed, never owed, each read when
  opened and paged: "Needs a reader (N)" and "Could not be checked (N)"; the nightly pass fetches a filing a steward
  cited that is missing from the cache ([FEED_LOOP](FEED_LOOP.md), leg j), so the audit after it can read it. The card shows while the audit has any row
  or has not run; a fresh run with nothing listed is one quiet line in the calm card.
  Discovered-pen-only companies stay uncounted in a quiet folded card below (`pen=only`), each tab's of its own
  section (`facts` or `cash_burn`).
- "Massive.com disagrees", after Audit findings, is its own read (`GET /admin/platform-values/vendor-disagrees`):
  the companies whose share count shown differs from Massive.com's latest stored reading, largest gap first. A
  share-count row with a reading carries a closed fold, "Evidence · Massive.com's reference", which also links
  the SEC filings the vendor's number appears in when it was searched. Steward evidence only; it decides nothing ([VENDOR_SHARE_CHECK](VENDOR_SHARE_CHECK.md), "Where it shows").
- "Replaced by a newer filing", after it, is its own read (`GET /admin/platform-values/replaced`): each share count
  or cash and burn the steward set that the machine has since replaced from a newer filing, newest first, with the
  steward's value, the value shown now, its filing and when. A quiet collapsed fold with its count, shown only when
  it lists something, never owed: the machine followed the rule ([PLATFORM_VALUES](PLATFORM_VALUES.md), "The
  machine writer"). A company leaves it once the steward sets the value again. Read-only.
- Fact coverage, under the queue, lists every live-card company with each value's state. It is quiet and asked for
  only when opened ([PLATFORM_VALUES](PLATFORM_VALUES.md), "Fact Coverage").

### Views in the URL

Each list (the four queue cards, the Discovered-pen list, Fact coverage) keeps its view in the URL, one prefix per
card: `sc` Share count, `uf` User flags, `af` Audit findings, `afs` its fold of findings on a value since replaced (sorted by wait), `anr` and `aun` its
audit folds (open, page and size), `vd` Massive.com disagrees (page and size only), `rv` Replaced by a newer filing (open, page and size), `cb` Cash and burn, `cbr` its mid and large fold, `pen`, `fc`. A card's sort, order, flag filter, page and
page size are `<card>.sort`, `.order`, `.flag`, `.page`, `.size` (`cb` and `cbr` sort by size by default);
`pen.open`, `afs.open`, `rv.open`, `anr.open`, `aun.open`, `cbr.open`, `fc.open`, `fc.value` and `fc.state` hold the rest. Back, a reload and a shared link restore the exact view.

- A default is written by deleting its param, and a malformed value reads as the default (the `?asof=` rule).
- Every change replaces the history entry, like the Cockpit's `?name=`: each has its inverse on screen (WB#1), and
  Back walks pages, not clicks. A tab change pushes and drops the card params; Back restores them.
- One pager serves every list: plain pages with the server's range and total, and 25, 50 or 100 rows a page (25 by
  default). A sort, filter or flag change goes to page 1; a size change keeps the first row shown on screen.
- A page that arrives empty (a stale link, a page the data moved out from under) steps back to the last page with
  rows. A page emptied by the steward's own decisions does not: its rows stay, grayed ("Decided rows").
- The head read (offset 0, the pens excluded) keeps the default page size, so it shares one cache entry with the
  tab's owed count (`useAdminOwed`).
- A company link carries the view in `?back=`, so the company page's "Back to Admin" returns to it. Only an
  `/admin/` path is honored (`safeAdminBack` in `nav.ts`); anything else falls back to the tab.

### The company page

It shows each value's state, versions, decisions and candidates with the located filing passage. A flag candidate
offers a plain-English explanation that never supplies a value (`POST /workbench/facts/explain`). The decisions
(Approve, Fix as `correct`, Dismiss, Undo, Pin, Unpin) follow [PLATFORM_VALUES](PLATFORM_VALUES.md), "The steward".
Approve and Fix each take a required note (at least 20 characters: the filing, the sentence that decides it, the
second source; the button stays disabled until it is filled); the decision list shows it as plain text, and "no note
recorded" on an older decision. It is stored only on the decision, so no user sees it. Value flags close or reopen
here ([VALUE_FLAGS](VALUE_FLAGS.md), "The steward's side"). Extract now runs extraction's per-company step on a
click, a steward attempt with no undo
([PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md)); each value's history lists recent attempts. Every write refreshes
the queue and Fact coverage.

### The side panel

A row click (or Enter or Space on a focused row) opens the company in a non-modal side panel, the Cockpit pattern:
the list stays live beside it. The selection is in the URL, `?company=<security_id>&from=<card>`, and replaces the
history entry like the card params; the selected row is tinted, and a second click on it closes the panel.

- ↑ and ↓ on a row move the focus to the row above or below in the same list and, when the panel was opened from
  that list, step the panel with it. Past the page's last row they turn the page and land on its first row (its last
  row going up).
- A click with a modifier key, or a middle click, still opens the full company page in a new tab: the ticker and name
  are real links.
- The panel holds the company page's body (`CompanyFacts` with `variant="panel"`): the same decisions and the same
  writes. It leads with the share count on Facts & flags and with cash and burn on Cash & burn (`lead`); the other
  value's block stays below it (WB#2). The full page opened from Cash & burn leads the same way. "Open full page" goes to `/admin/facts/<security_id>` with the current view as `?back=`.
- The company search on the tab opens its pick in the panel with no `from`, so nothing steps. The search on the full
  company page still navigates.
- Esc closes the panel, but Esc in a field inside it (the Fix form) only leaves the field; a second Esc closes. This is
  the Drawer's opt-in `escapeLeavesFields`; the Cockpit and the Scoreboard keep the plain Esc.
- At 1280 px wide and over, the lists narrow to make room for the panel; below that it overlays them.

### Decided rows

A company the steward decides drops out of the server's queue at the next read. On screen it stays where it was,
grayed, with the quiet words "decided just now" in its Waiting cell (WB#2), until the view changes (a sort, filter,
page or size). A row that leaves with no write of the steward's since the view was seeded reads "moved off this page"
instead. The steward's writes are told apart by their mutation key (`useRecentCompanyWrites`), so a pending write
counts.

- Rows that slide up from the next page are appended under the held ones, so Next does not skip them.
- The counts stay the server's: the owed count drops when the decision lands, while the row stays.
- A row whose company returns to the read is un-grayed in place.

## Contracts

Every route is steward-only; wire shapes: `backend/openapi.json`.

| Route | Panel | What it does |
|---|---|---|
| `GET /admin/platform-values/queue` | Shared facts, Cash & burn | the queue; `limit` up to 200 |
| `GET /admin/platform-values/coverage` | Fact coverage | each live-card company's value states; `limit` up to 200 |
| `GET /admin/platform-values/vendor-disagrees` | Massive.com disagrees | share counts shown that differ from the vendor's stored reading; `limit` up to 200 |
| `GET /admin/platform-values/replaced` | Replaced by a newer filing | steward-set values the machine has since replaced; `limit` up to 200 |
| `GET /admin/platform-values/awaiting` | none (API only) | flagged candidates waiting, newest first |
| `GET /admin/platform-values/{security_id}` | Company page | a company's values, flags, findings and split list |
| `POST /admin/platform-values/candidates/{candidate_id}/approve`, `/dismiss` | Company page | decide a candidate |
| `POST /admin/platform-values/{security_id}/correct` | Company page | a steward value |
| `POST /admin/platform-values/decisions/{decision_id}/undo` | Company page | undo a decision |
| `POST /admin/platform-values/{security_id}/pin`, `/unpin` | Company page | pin or unpin the shown value |
| `POST /admin/platform-values/flags/{flag_id}/close`, `/reopen` | Company page | close or reopen a user's flag |
| `POST /admin/platform-values/{security_id}/extract` | Company page | Extract now |

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| The tab, the company page and every route above | steward | `require_super_admin` ([ADMIN](ADMIN.md), "Who can do what") |
| The explanation (`POST /workbench/facts/explain`) | steward | `require_super_admin`; `STEWARD_PATHS` in `tests/app/test_auth_gate.py` |

## Known limits

- Paging is by offset: a company that enters or leaves the queue between two page reads shifts the rows after it.
  Held rows cover the steward's own decisions on the page in view; a change made elsewhere can still shift a row onto
  a page already left.
- Switching rows while the panel's Fix form is open drops the unsaved draft. Nothing is written, and no dialog asks
  first.

## Related

[ADMIN](ADMIN.md), [PLATFORM_VALUES](PLATFORM_VALUES.md), [VALUE_FLAGS](VALUE_FLAGS.md),
[PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md), [AGENT_STEWARD](AGENT_STEWARD.md) (the steward's MCP reads of the
same queue).
