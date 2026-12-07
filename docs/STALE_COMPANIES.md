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
| The withheld count | `platform_values/state.py` (`read_states`), `DerivedState.withheld` in `domain/platform_values.py` |
| Routes | `app/routers/admin_stale_companies.py` |
| Screen | `frontend/src/admin/StaleCompanies.tsx`, words in `staleWords.ts` |

## How it works

**Who is listed.** Every company whose picked share count is past `ExtractorConfig.shares_max_age_days`, or that
shows no count while its newest candidate carries `no-current-sec-count`, while a live card holds it or a row of its
own applies. Three lists: To decide (a permanent reason, proposed or recorded), Decided (kept visible, WB#2) and No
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
| Withhold | No meter or user read shows the count (`meter_value` is None; the user read says `withheld`); the writers still see it |
| Point to successor | Names the successor: an exact security-master match on ticker or CIK, else the typed text, unresolved (invariant 11). Nothing is re-pointed |
| Reopen | The inverse of the company's standing row (WB#1) |

Keep, Withhold and Point to successor need a permanent reason and a note. When the reason matches the proposal, its
evidence is stored with the row. Nothing removes a company or touches a card, basket or workspace.

**One count, no timer.** The standing row is the company's newest unless it is a reopen. It applies only while the
share count it was made on (`count_fact_id`; none for a company with no count) is still the one picked
(`stale.applying`). A newer count ends it by itself, read on every request.

**One home for staleness.** A decided company is not listed under `past-age-limit`, and its value-less
`no-current-sec-count` candidate is not listed in the queue. A decision closes, as kept, each open audit finding on
the same count whose only check is `stale-18m`, with a note that keeps the finding's key, so the next audit lists the
count as kept after an audit ([VALUE_FLAGS](VALUE_FLAGS.md#audit-findings)). A finding with any other check stays
open. A reopen leaves a closed finding closed; the company page reopens it.

**Cash and burn.** The tab shows the cash figure's date beside the reason. No cash logic changes.

## Contracts

- `stale_company_decision` is DATA scope (`domain/scopes.py`), append-only (`no_update`), at most one reopen per row,
  a reopen names a row of the same company that is not a reopen (trigger). Nothing deletes.
- `read_states` reads the rows in one more query for share counts; its statement count stays fixed
  (`tests/platform_values/test_state_batched.py`).
- Withhold changes display readers that go through `platform_values/state.py` only. Readers that call `pick_current`
  over the point-in-time view themselves (the Workbench market cap, the dashboards' caps) still read the count. No
  call input changes: the dilution overhang reads the offering's own share basis (`fact_dilution`).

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

- Withhold reaches only the readers above; the Workbench cap and the dashboards still use the count.
- A proposal needs the company's filing index, which the nightly stores for basket companies only.
- A re-save of the same filing as a new version ends a decision, like a newer count.

## Related

[PLATFORM_VALUES](PLATFORM_VALUES.md), [VALUE_FLAGS](VALUE_FLAGS.md), [ADMIN](ADMIN.md),
[ADMIN_FACTS](ADMIN_FACTS.md), [FILINGS](FILINGS.md).
