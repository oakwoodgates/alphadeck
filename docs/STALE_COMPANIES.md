# Stale companies

Why a company's share count is old or missing, and what the steward decided about it. A share count past the age
limit waits in the steward's queue as `past-age-limit` until a newer count arrives ([PLATFORM_VALUES](PLATFORM_VALUES.md),
"The machine writer"); for a company that stopped reporting to SEC none ever will. The machine proposes a reason, the
steward confirms it on the Admin tab Stale companies and keeps the count, withholds it or names a successor. One
reason per company covers the share count and the cash and burn. Read this before you change
`platform_values/stale.py`, the stale-company actions in `platform_values/steward.py` or the tab.

## Code

| Piece | Module |
|---|---|
| Reasons, the proposal, the standing row, the tab's read | `platform_values/stale.py` |
| The writer (`stale_decide`, `stale_reopen`) | `platform_values/steward.py` |
| Store | `repositories/stale_company_repo.py`; table `stale_company_decision` (migration 0232) |
| The withheld count | `stale.withhold_rows` and `stale.withholds` (the one rule); `platform_values/state.py` (`read_states`), `DerivedState.withheld` in `domain/platform_values.py` |
| Routes | `app/routers/admin_stale_companies.py` |
| Screen | `frontend/src/admin/StaleCompanies.tsx`, words in `staleWords.ts` |

## How it works

**Who is listed.** Every company whose picked share count is past `ExtractorConfig.shares_max_age_days`, or that
shows no count while its newest candidate carries `no-current-sec-count`, while a live card holds it or a row of its
own applies (so a decided company on no card stays listed). Three lists: To decide (a permanent reason, proposed or recorded), Decided (kept visible, WB#2) and No
permanent reason (none, or a temporary one).

**The reasons** (`stale.REASONS`). Permanent: deregistered (Form 15 or 15F), delisted (Form 25), wound down or
bankrupt, replaced by a successor. Temporary: late filer, reports counts rarely. A temporary reason labels the
company's row in the share-count queue (`stale_reason`); it stays there.

**The proposal** (`stale.propose`). From the company's stored filing index (`fact_filing_index`, which the nightly
legs fill from the submissions index they already fetch: no SEC request), the newest Form 15 proposes deregistered,
else the newest Form 25 proposes delisted, with the form, filing date, accession and EDGAR link. Only a filing on or
after the count's date counts: a company that kept reporting past an earlier one is not proposed. A Form 25 can
remove one class only, such as warrants; the steward reads it before confirming. Computed on read, never stored, so
it changes nothing until the steward acts (invariant 10). Bankruptcy and wind-down have no single form: the steward
picks them.

**The actions**, each appending one row under the company write lock, stamped and committed:

| Action | Effect |
|---|---|
| Record the reason | Stores the reason only |
| Keep as final | The count stays shown; the company leaves the share-count queue |
| Withhold | No `meter_value`: users see no count in the values block (the user read says `withheld`), and the share-count queue, the vendor share check and the split rescale do not use it. On a live view the count is read as none everywhere else a user sees it, and so is any market cap from it (Contracts). Track Record's market-cap tier at a past arm date is unchanged: it measures the company at the event. The Admin company page and this tab still show it, labeled Withheld. The writers still see it |
| Point to successor | Names the successor: an exact security-master match on ticker or CIK, else the typed text, unresolved (invariant 11). Nothing is re-pointed |
| Reopen | The inverse of the company's standing row (WB#1): the row before it, when one still stands, stands again; a reopened decision returns the company to the share-count queue. Shown for every standing row, a recorded reason included |

Keep, Withhold and Point to successor need a permanent reason and a note. Recording the reason and note that already
stand appends nothing. When the reason matches the proposal, its
evidence is stored with the row. Nothing removes a company or touches a card, basket or workspace.

**One count, no timer.** The standing row is the company's newest row that is not a reopen and that no reopen names.
It applies only while the share count it was made on (`count_fact_id`; none for a company with no count) is still
the one picked and no share-count version of the company was written after it (`stale.applies`, read on every
request). A newer count ends it by itself, and it stays ended if that count is later undone or set aside: the stored
version still dates the end.

**One home for staleness.** A decided company is not listed under `past-age-limit`, and its value-less
`no-current-sec-count` candidate leaves every waiting list (`state.awaiting`: the queue, the awaiting route, the
extraction rescan and the vendor sweep's queue). A decision closes, as kept, each open audit finding on
the same count whose only check is `stale-18m`, with the decision's note. The next audit lists the count as kept
after an audit through the finding's own keyed note ([VALUE_FLAGS](VALUE_FLAGS.md#audit-findings)). A finding with
any other check stays open. A reopen leaves a closed finding closed; the Reopen step links the company page, which
reopens it.

**Cash and burn.** The tab shows the cash figure's date beside the reason. No cash logic changes.

## Contracts

- `stale_company_decision` is DATA scope (`domain/scopes.py`), append-only (`no_update`), at most one reopen per row,
  a reopen names a row of the same company that is not a reopen (trigger). Nothing deletes. The successor and the
  count are plain ids with no foreign key, so another company's master row going never updates a row here.
- The two repair CLIs (`pipeline/platform_repair_guard.py`) never restate a count a standing decision applies to:
  it is listed `steward_decision` with the steward's other facts, because a restating version would end it.
- `read_states` reads the rows in one more query for share counts; its statement count stays fixed
  (`tests/platform_values/test_state_batched.py`).
- Withhold has one rule, `stale.withholds`: the standing row is a `withhold` and still applies to the picked count.
  `read_states` asks it, and so does every reader that calls `pick_current` over the point-in-time view itself,
  after one `stale.withhold_rows` read per request or batch (no query per company):
  - the Workbench market cap (`workbench/scoring.py`, through `app/routers/workbench.py` and Ticker Lookup): no
    cap, no share count in its provenance, and a `market-cap:share-count-withheld` entry with the note
    `words.CAP_SHARES_WITHHELD`. The meter reads "share count withheld";
  - the dashboards' caps (`dashboards/market_cap.py`: `workbench_shares`, then `cap_cell` with gap `withheld`): the
    Hot Board, Peer Table, Ticker Lookup, Market Map and Insider Tracker show their blank cap with "share count
    withheld by the steward"; the Theme Leaderboard counts the name as blank. On the Market Map no filing-cover
    count stands in;
  - the filing rows (`dashboards/filings.py`): the withheld count's row stays, its figure replaced by
    `SHARES_WITHHELD_LINE`;
  - Build Studio (`app/routers/build_studio.py::_batch_shares`): no share count and no cap. The inbox sub-tier then
    reads no cap, so a core name is never `1b` (large cap) on a withheld count;
  - the data flags (`pipeline/data_flags.py`): the market cap's flag reads no count and raises nothing.
- A history view applies no withhold (invariant 1). Live is the record clock (`serve_view`'s `"record"`, the
  `clock` every reader already threads); the public clock at a past as-of, Track Record's cap at an arm date,
  replay, backtest and editions read the count as it was. A cached dashboard piece carries the withhold row's id in
  its variant.
- No call input changes: calls and signals do not read `fact_shares_outstanding`. The dilution overhang reads the
  offering's own share basis (`fact_dilution`), and share creep reads the filing covers' series (`fact_fundamentals`).

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| `GET /admin/stale-companies`, `POST .../{security_id}/decide`, `POST .../decisions/{decision_id}/reopen` | steward | `require_super_admin` (`app/main.py`); `tests/app/test_admin_stale_companies_api.py` |
| The proposal | machine, on read | nothing stored |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `shares_max_age_days` | `ExtractorConfig` in `domain/config.py` | no (a domain dial) |

## Known limits

- The machine can apply an `annual-cover` count beside a same-day `10-q-cover` count with no new filing
  (`annual_cover_replaces`, [PLATFORM_VALUES](PLATFORM_VALUES.md)): that write ends a decision.
- The research and triage read still says "awaiting the steward" for a decided company with no count: its
  value-less candidate is left out of the waiting lists only.
- A proposal needs the company's filing index, which the nightly stores for basket companies only.
- Any share-count version written after a decision ends it, a re-save of the same filing included.
- Recording the same reason again appends no row but still stamps the company changed.

## Related

[PLATFORM_VALUES](PLATFORM_VALUES.md), [VALUE_FLAGS](VALUE_FLAGS.md), [ADMIN](ADMIN.md),
[ADMIN_FACTS](ADMIN_FACTS.md), [FILINGS](FILINGS.md).
