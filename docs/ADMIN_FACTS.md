# Admin: Facts & flags

The steward's Facts & flags tab on `/admin/facts-flags` and the company page `/admin/facts/<security_id>`: the
queue of shared share counts and cash/burn awaiting a decision, Fact coverage, and the page where each decision is
made. Read it before you change how the queue lists, pages or opens a company. The page around it (tabs, owed
counts, the other queues): [ADMIN](ADMIN.md). The values themselves and the decisions' rules:
[PLATFORM_VALUES](PLATFORM_VALUES.md).

## Code

| Piece | Module |
|---|---|
| The queue cards and the Discovered-pen list | `frontend/src/admin/SharedFacts.tsx` |
| Fact coverage | `frontend/src/admin/FactCoverage.tsx` |
| Each card's view in the URL; the shared pager | `frontend/src/admin/queueView.ts`, `Pager.tsx` |
| The company page | `CompanyFacts.tsx`, `CorrectForm.tsx`, `FlagsFromUsers.tsx`, `FactSearch.tsx` |
| The reads and writes | `usePlatformQueue`, `usePlatformCoverage` and the steward writes in `frontend/src/api/hooks.ts`; `app/routers/admin_platform_values.py` |

## How it works

### Shared facts

The steward's way into shared share counts and cash/burn, from `GET /admin/platform-values/queue`.

- A company search above up to three separate queue cards in order (Share count, User flags, Cash and burn), each
  rendered only when non-empty (invariant 7), carrying its loud owed count in the card title and paged independently.
  Multi-kind companies appear in each matching card. When nothing awaits, one quiet card holds the calm line and
  search.
- Share count and Cash and burn offer reversible flag filter pills with live counts (`All`, flag slugs, `newer filing`,
  `held by your pin`, `past the age limit`: shown, over 18 months old) via `section` and `flag`.
- Rows sit in a sortable table (Ticker, Company, Cards, Details, Waiting; `sort` and `order` on the server) naming what
  waits (open-flag count, flagged candidate, or newer filing beside the shown value with flags) and wait age.
  Discovered-pen-only companies stay uncounted in a quiet folded card below (`pen=only`).
- Fact coverage, under the queue, lists every live-card company with each value's state. It is quiet and asked for
  only when opened ([PLATFORM_VALUES](PLATFORM_VALUES.md), "Fact Coverage").

### Views in the URL

Each list (the three queue cards, the Discovered-pen list, Fact coverage) keeps its view in the URL, one prefix per
card: `sc` Share count, `uf` User flags, `cb` Cash and burn, `pen`, `fc`. A card's sort, order, flag filter, page and
page size are `<card>.sort`, `.order`, `.flag`, `.page`, `.size`; `pen.open`, `fc.open`, `fc.value` and `fc.state`
hold the rest. Back, a reload and a shared link restore the exact view.

- A default is written by deleting its param, and a malformed value reads as the default (the `?asof=` rule).
- Every change replaces the history entry, like the Cockpit's `?name=`: each has its inverse on screen (WB#1), and
  Back walks pages, not clicks. A tab change pushes and drops the card params; Back restores them.
- One pager serves every list: plain pages with the server's range and total, and 25, 50 or 100 rows a page (25 by
  default). A sort, filter or flag change goes to page 1; a size change keeps the first row shown on screen.
- A page that arrives empty (a stale link, a page the data moved out from under) steps back to the last page with
  rows.
- The head read (offset 0, the pens excluded) keeps the default page size, so it shares one cache entry with the
  tab's owed count (`useAdminOwed`).
- A company link carries the view in `?back=`, so the company page's "Back to Admin" returns to it. Only an
  `/admin/` path is honored (`safeAdminBack` in `nav.ts`); anything else falls back to the tab.

### The company page

It shows each value's state, versions, decisions and candidates with the located filing passage. A flag candidate
offers a plain-English explanation that never supplies a value (`POST /workbench/facts/explain`). The decisions
(Approve, Fix as `correct`, Dismiss, Undo, Pin, Unpin) follow [PLATFORM_VALUES](PLATFORM_VALUES.md), "The steward";
value flags close or reopen here ([VALUE_FLAGS](VALUE_FLAGS.md), "The steward's side"). Extract now runs
extraction's per-company step on a click, a steward attempt with no undo
([PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md)); each value's history lists recent attempts. Every write refreshes
the queue and Fact coverage.

## Contracts

Every route is steward-only; wire shapes: `backend/openapi.json`.

| Route | Panel | What it does |
|---|---|---|
| `GET /admin/platform-values/queue` | Shared facts | the queue; `limit` up to 200 |
| `GET /admin/platform-values/coverage` | Fact coverage | each live-card company's value states; `limit` up to 200 |
| `GET /admin/platform-values/awaiting` | none (API only) | flagged candidates waiting, newest first |
| `GET /admin/platform-values/{security_id}` | Company page | a company's values |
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

## Related

[ADMIN](ADMIN.md), [PLATFORM_VALUES](PLATFORM_VALUES.md), [VALUE_FLAGS](VALUE_FLAGS.md),
[PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md), [AGENT_STEWARD](AGENT_STEWARD.md) (the steward's MCP reads of the
same queue).
