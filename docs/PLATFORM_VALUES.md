# Platform values

A platform value is a company's share count or its cash and burn: one value per company for everyone, stored in
the data tenant (invariant 12), never in a workspace. The machine applies clean values from filings, the steward
decides the rest, and a plain user reads each value with its state and may flag it. The values feed the market
cap, the runway meter and the Peer Table, and for display only Build Studio's rows, the data flags' market-cap
flag and the steward queue's live cap; neither is a call input. Read this before you change
`backend/platform_values/`, `domain/platform_values.py`, or any reader or writer of `fact_shares_outstanding` or
`fact_cash_burn`. When the machine runs: [PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md). A user's flag:
[VALUE_FLAGS](VALUE_FLAGS.md). How a number is parsed from a filing: [EXTRACTOR](EXTRACTOR.md).

## Code

| Piece | Module |
|---|---|
| Pure rules: pick, state, correction rule, machine's rule, annual share-count rule | `domain/platform_values.py` |
| The one reader | `platform_values/state.py` |
| The machine writer; the steward writer | `platform_values/machine.py`; `platform_values/steward.py` |
| The user's read and its words | `platform_values/user_view.py`, `platform_values/words.py` |
| The cross-workspace card count | `platform_values/cards.py` |
| Store; routes | `repositories/platform_value_repo.py`; `app/routers/admin_platform_values.py` (steward), `app/routers/platform_values.py` (user) |
| Currency label; year-to-date pace | `domain/cash_currency.py` (frontend twin `components/currency.ts`); `domain/burn_pace.py` |
| Screens | steward: `frontend/src/admin/SharedFacts.tsx`, `CompanyFacts.tsx` ([ADMIN_FACTS](ADMIN_FACTS.md)); user: `frontend/src/workbench/SharedValues.tsx` |

## Storage

| Table | Migration | Holds |
|---|---|---|
| `fact_shares_outstanding`, `fact_cash_burn` | fact tables | the values: append-only versions |
| `extraction_candidate` | 0200 | a flagged or "nothing" extraction result; never a fact |
| `steward_pin` | 0201 | pin and unpin events |
| `platform_value_decision` | 0205 | the steward's approve, correct, dismiss and undo |
| `platform_extraction_attempt` | 0207 | one row per extraction attempt |
| `value_flag` | 0202, 0210, 0211, 0228, 0233 | users' flags, audit findings; 0233 adds `seen_withheld` (the flagged count was withheld) |
| `vendor_share_reading`, `vendor_share_filing_search` | 0230, 0231 | [VENDOR_SHARE_CHECK](VENDOR_SHARE_CHECK.md): evidence |
| `stale_company_decision` | 0232 | [STALE_COMPANIES](STALE_COMPANIES.md): why a count is old |

All but `value_flag` are in the DATA scope (`domain/scopes.py`); `value_flag` is user-keyed (`UNSCOPED_TABLES`). The
Admin status counts share or cash rows left under a workspace (`platform_rows_in_workspaces`): nothing reads them,
so it should be 0.

**Who set it.** Migration 0206 limits `ratified_by` on new rows: `auto` or NULL is the machine, `operator` a V1 row
carried over, an email the steward. The check was added `NOT VALID`; the V2 cutover (`pipeline/v2_reset.py`)
validates both constraints. `domain.platform_values.ratifier_kind` maps a stored value to `machine`, `carried` or
`steward`.

**Cash columns.** What `cash_usd` includes: [EXTRACTOR](EXTRACTOR.md#the-uniform-cash-rule). Migration 0208 adds
`currency` (the statement's ISO code; the `*_usd` columns hold that currency's figures, never converted) and
`investments_usd` (the investment part inside `cash_usd`); 0209 adds the stored year-to-date pace
(`ytd_quarterly_burn_usd`, `ytd_burn_days`, both or neither). NULL means not recorded, never an invented `USD` or 0;
there is no backfill. Every write path sets them on a new version's insert only. One label rule
(`domain.cash_currency.currency_symbol` and its frontend twin): `?` for an annual-statements value with no currency,
`$` for a quarterly or V1 value with none. One pace reader (`domain.burn_pace.stored_pace`: the columns, else the
note's segment on an older row). A correction that states no pace stores none and drops the machine's pace from
the note (`drop_pace`). The pace caveat is computed on read and never changes a tier.

**Share basis and ratio read day** (0229; rules: `domain/ads.py`). `count_basis_date`: the count's share basis;
unset, a split between the count and its filing withholds the cap until the steward sets it. A basis after the
count's date and up to five sessions before a listed split is that split's legal date: the cap is withheld. Only a
basis on another split's listed day is exempt; other days near a second split stay withheld. The window is a net: a legal date further back is not caught. Nor can the reader tell a
post-split count with no basis, filed before the split's first session, from a pre-split one, so the writers stop
it (`platform_values/basis.py`, the live split list, in review included). The machine (`machine.settle`, which
every reader of a plan sees) stores the listed date; holds the count (`count-basis-unread`) while that date is
after today or when no listed split is near, and (`count-basis-open`) a count with no basis before a split when it
has no acceptance, when the split is not yet in force, or when the split was already listed at the filing's
acceptance (its first version recorded by then; unknown counts as listed), in force or not.
A held plan reads as flagged. A filing on file is never re-saved: one stored with no basis gets a
`count-basis-open` flag for a Fix (its cap may meanwhile be off by the ratio). The steward: Approve of a held candidate is refused
(`no_basis`), and so is any count with no basis while a split is not yet in force, acceptance or not, or one whose
acceptance came after the split was listed (`split_listed_at_acceptance`, the machine's rule too).
`ads_ratio_read_on`: the ratio's filing date; a later split by the count's date withholds the ratio.
A count dated past the last close (the price tape behind) with a live split between withholds the cap too
(`basis_unsettled`): a split not rejected or revoked, its first session after the close and on or before the count's
basis day (`count_basis_date`, else the count's date). The count is post-split and the close pre-split; the reader
never scales it back by inverting the split. It clears when the tape reaches the split. The five-session window and
the filing-after-split rule also read the live splits the tape has not reached, so a row is never priced before a
split and withheld after it.

## The one pick

The as-of read returns one row per filing (`source_ref`; the newest version, set-aside versions skipped).
`domain.platform_values.pick_current` chooses the value shown:

1. the latest `valid_from` wins;
2. on a date tie the newest write wins: `recorded_at`, then `id`;
3. a row dated after today is never picked.

Every reader that shows "the value" calls it; `tests/dashboards/test_one_pick.py` fails on a reader with its own
key. Why: readers once kept the first row of a date tie, so the alphabetically first filing URL won.

## The four states

`platform_values.state.read_states(conn, security_ids, fact_type)` reads, in the data tenant and exactly as the
meters do (record clock, today's market date), the picked value, the newest candidate per company, the flag that
waits, their standing decisions and the newest pin event. `domain.platform_values.derive_state` gives the state:

| Picked value | Candidates | State |
|---|---|---|
| set by the machine | any | `from_filing` |
| set by the steward or carried | any | `verified` |
| a value | a waiting flag dated after it | the value's state, plus `pending` |
| none | a waiting flag | `awaiting_steward` |
| none | none | `no_value`, reason `not-extracted` |
| none | newest is a "nothing" candidate | `no_value`, the candidate's reason |
| none | newest is a dismissed flag | `no_value`, reason `dismissed` |

**The flag that waits** (`domain.platform_values.open_flag`): the newest flag candidate, while no standing approve,
correct or dismiss closes it (an undone decision does not count). A newer flag supersedes an older one. A newer
"nothing" does not: a rescan, a retry or an Extract now that found nothing never takes a flag off the steward's
queue. The one exception is a "nothing" whose reason is a determined state of the company, not a failed read
(`SETTLED_NOTHING_REASONS`: only `cash-generative`), written after the flag and dated on or after the flag's own
date (`settles`): a settled read of an older period, or one with no date, closes nothing. Today the machine writes
no dated "nothing", so the `cash-generative` exception closes no flag yet. Every other reason, and
any reason not named yet, leaves the flag waiting. The queue's rows (`platform_value_repo.awaiting`) apply the same rule in SQL, so the queue lists
exactly what the state says waits (`tests/platform_values/test_state.py`).

A candidate is never a fact: it is in no as-of read and no replay mirror
(`tests/db/test_v2_schema.py::test_a_candidate_is_not_a_fact`), and `DerivedState.meter_value` returns only the
picked value, so a value awaiting the steward never reaches a meter.

`read_states` runs a fixed number of queries for any set; `read_state` is `read_states` for one company
(`tests/platform_values/test_state_batched.py`). Never loop over `read_state`. `read_company` adds stored versions
(with `set_aside`), recent candidates, decisions and the pin event. Per company and type, `read_states` reads the
newest candidate, the newest flag and the newest settled "nothing" that may close it (Known limits). A count withheld on the Stale companies tab reads `withheld`: no `meter_value`.

## Who writes

A value is written by the machine writer (`ratified_by='auto'`) or the steward writer (the steward's email), and
otherwise only by the exceptions below. Both writers take the company write lock
(`db.write_lock.acquire_company_lock`), re-read the state under it, append, stamp the company changed
(`db.change_stamp.mark_changed`) in the same transaction, and commit. Any SEC fetch happens before the lock.

`tests/ingest/test_platform_value_writers.py` reads the source (no database) with five rules: only named files call
`ingest_shares_outstanding` or `ingest_cash_burn`; only named files write either table directly; only
`pipeline/seed.py` stamps `operator`; the appends to the candidate, decision, pin and stale-company tables
(`append_candidate`, `append_decision`, `append_pin`, `stale_company_repo.append`) are called only by the writer
that owns them (the machine writes candidates, the steward the rest) and defined only in `platform_value_repo.py`
and `stale_company_repo.py`. A stale entry fails too. The allowed exceptions for the two fact tables:

| File | Why it may write |
|---|---|
| `pipeline/seed.py` | the demo seed's fixtures |
| `db/bitemporal.py`, `ingest/shares.py`, `ingest/cash_burn.py` | the generic `append_fact` and the two ingest functions (`require_write_tenant`, append, stamp) |
| `pipeline/repair_shares_cover_dates.py`, `pipeline/repair_filing_dates.py` | repairs bound by the rules below |
| `pipeline/v2_move.py` | the one-time move of workspace rows into the data tenant |
| `pipeline/dedup_identical_versions.py` | listed so a new writer still fails (Known limits) |

**The repair rules** (`pipeline/platform_repair_guard.py`):

1. Data tenant only: a row under another tenant is listed `outside_data_tenant`, never judged or written.
2. The steward's decisions stand: a fact any version of which a decision names (standing or undone), or which has a
   set-aside version, is listed `steward_decision` and never written.
3. Each company an `--apply` appends to is stamped inside the repair's own transaction, because a repair holds the
   repair lock, not the company lock whose release stamps.

Also guarding: `tests/ingest/test_platform_write_tenant.py` (the ingest functions refuse a workspace tenant) and
the card-count guard (below).

## The machine writer

`platform_values/machine.record_extraction(conn, security_id, result, *, wait_s, ...)` is the only code that turns
the extractor's parse into a value. It takes an already-fetched `ExtractionResult` and, per value type:

| Extractor result | Written |
|---|---|
| AUTO | `machine_action` decides: nothing (`after_today`, `already_on_file`, `older_than_on_file`); else a `flag` candidate flagged `pinned` for a pinned company, once per filing; else apply a fact |
| an annual share count the annual rule accepts | treated as AUTO |
| FLAG, AUTO with no number, or a predecessor's value | a `flag` candidate with raw values, flags, filing, date and located passages |
| no value | a `nothing` candidate with the extractor's reason |
| an exception | nothing; the caller records a failed attempt |

`already_on_file` counts every stored version of the filing, set-aside ones too, so an undone approve is never
re-applied. The filing is matched by its accession as well as its URL (`domain/filing_refs.py`), so a Fix citing it
under another URL form is the same filing. A strictly newer filing replaces a verified value unless the company is pinned:
approval settles a value for its filing; a pin holds a value across filings. Admin lists each steward's value replaced
this way (`state.replaced_steward_values`, `GET /admin/platform-values/replaced`; the newest steward version and the
first newer machine version after it, while the value shown is the machine's). A pinned company's reading of a filing
already offered (a flag candidate cites it, by `filing_on_file`) writes nothing while that candidate waits, a standing
decision closes it, or another flag dated on or after it waits; one left hidden behind an older-dated flag is offered
again. A candidate identical
to the newest one is not written again, nor one identical to a candidate a standing decision closes (approve,
correct or dismiss): a dismissed reading never re-queues. Once that decision is undone, the reading queues again. Only the extractor's own parse is read: a fact with an `estimate_source` is
ignored and the module imports nothing from `llm` (invariant 3;
`tests/platform_values/test_machine.py::test_the_writer_imports_no_model_code`). Callers: background extraction
and the steward's Extract now, through `platform_values.extraction.extract_one`, with the request lock wait
(`ingest_lock_request_wait_s`) so one busy company cannot spend a run's budget.

### The annual share-count rule

An annual foreign filer's cover count (20-F or 40-F) always carries the FLAG tier. The machine applies it as AUTO
when `domain.platform_values.annual_shares_auto_eligible` holds: source `annual-cover`, a finite count, the
filing's financial statements confirming it (`statements-agree`), other flags only from `ANNUAL_ONLY_FLAGS` (never a fractional, changed or terminated ADS
ratio: each carries an `ads-*` flag), an ADS ratio `known` (at least 1) or absent, and an as-of date 0 to `ExtractorConfig.annual_shares_auto_max_age_days` days
old. Anything else, and a pinned company, still queues. The applied fact keeps its real as-of date and acceptance,
and its note says it was applied as an annual figure. Share counts only: annual cash and burn wait for the
steward. Tests: `tests/domain/test_platform_values.py`, `tests/platform_values/test_machine.py`.

**Two sources, never the cover alone** (operator 2026-11-30): a 20-F cover's "outstanding" is often its issued count,
treasury included. The extractor checks it against the same filing's statements
([EXTRACTOR_ANNUAL](EXTRACTOR_ANNUAL.md) "The annual-cover path"); an
unconfirmed cover (`cover-unconfirmed`), a rounded match (`statements-agree-rounded`) or a later companyfacts count is
offered, never applied. Statements showing the cover is issued offer their outstanding count; an unexplained gap, own
shares held (`own-shares-held`) or inclusive wording offers no value. The audit's dry run rechecks stored annual
covers (`audit.recheck_annual_cover`): findings only.

**The age limit** (operator default 2026-11-30): a share count more than
`ExtractorConfig.shares_max_age_days` (548, about 18 months) old is never offered (the extractor's
`no-current-sec-count`, [EXTRACTOR](EXTRACTOR.md)). A value already shown that passes it stays shown, never dropped:
the steward's queue lists it as `past-age-limit` (`state.aged_share_counts`, the row's `aged_shares`) while a live card
holds the company, until a newer count arrives, the steward enters one or decides it
([STALE_COMPANIES](STALE_COMPANIES.md)). A 6-K count (`interim-6k`) is never applied:
it waits beside the value shown.

**The same-day annual tie** (`annual_cover_replaces`): when the value shown is the machine's own quarterly-cover
count (`10-q-cover`) dated the same day as an accepted annual cover count, the machine appends the annual count,
and the pick shows it as the newest write. Never over a steward's or carried value. The new row keeps its own date
and acceptance, so nothing becomes public earlier (invariant 1).

### Which share classes count

Only the classes that share in the listed company's earnings, each weighted by the filing's own words; a class the
words leave undecided leaves no value: [SHARE_CLASSES](SHARE_CLASSES.md).

## The steward

`platform_values/steward.py` holds the steward's six actions: approve a candidate (its own value),
correct a value (the Admin page's **Fix**: the steward's value citing a filing, `source='ratified'`, optionally
closing a candidate; the action key and route stay `correct`), dismiss
a candidate (with a reason), undo a decision, pin and unpin (every newer filing reading of a pinned company waits, once
per filing; one on file, dated on or before the value shown, or dated after today writes nothing, as for any company). Each
takes the company lock, re-reads the state, checks its rule, appends the fact then the decision or pin event,
stamps and commits. `ratified_by` and `decided_by` are the signed-in steward's email, never a request body's. An
action refuses a connection with an open transaction, so its write is the company's newest.

**The note.** Approve and Fix need a note, at least `DECISION_NOTE_MIN` (20) characters
(`decision_note`, 422): the filing, its deciding sentence, the second source. It is only the decision's `reason`:
users' meters show the fact's note, which stays the candidate's. Older decisions: "no note recorded".

**The correction rule** (`correction_wins`): approve and correct write only a value that will be shown. Its date
must be on or after the value shown from any other filing and not after today; correcting the shown filing itself
replaces it. After the write, inside the transaction, the meter's own pick is re-read and the write rolls back if
the new row is not it (`not_shown`).

**When a share count counts from** (invariant 1). History views count a share-count version from its filing's
SEC acceptance (`filing_accession` and `filing_accepted`, `db/public_clock.py`), else from when it was written.
Versions share an acceptance only when they make one statement (`_SAME_STATEMENT`). Writers find the filing with
`ingest.shares.shares_publication`, from the EDGAR cache only. A filing qualifies only when it states exactly this
count on this date: a companyfacts cover row; the cited filing's own inline cover (its figure, a tagged total or one
class's count, dated the same, on either class axis); or the cited 20-F or 40-F's printed cover (`cited_text_publication`: one printed
count that `cover_dates` pairs with exactly this date, for the covers no inline XBRL dates; an undated count gets
nothing). The cited filing must be listed in the company's cached submissions index and not filed before the
cover's date. The earliest wins. The acceptance is the listed time when trusted, else the filing's cached header, else the end of its filing
date in ET. The machine writer stores it on AUTO values and FLAG candidates alike. Approve keeps the candidate's,
else looks one up. Fix inherits it only when it keeps the candidate's count, date, ADS and basis fields, else
looks one up from the cited Filing URL. A looked-up filing is kept only when the ratio's read day and the basis are
on or before that filing's own day (after 17:30 ET, the next weekday, no holiday slack); a stated future ratio change does not
count, and a known ratio with no read day keeps it only when the found filing is the cited one.
Changing only the ADS or basis fields of a count on file (set-aside versions aside) takes none; a
derived count (weighted, fractional, net of treasury) matches none: both count from the save, late, never early. The Admin
page shows the filing beside the Fix form's date and each version's "counts from". `pipeline.share_publication_report` lists, read-only, the steward-set
counts saved before this that a filing on file now dates (tests: `tests/ingest/test_share_publication.py`,
`tests/platform_values/test_share_publication.py`). The audit lists, never loud, a value whose `source_ref` names
another filing than its `filing_accession` (`source-ref-other-filing`): an amendment does so legitimately.

**Undo** sets aside the fact version an approve or correct wrote (`db/set_aside.py`), so every read (both clocks,
the basket prefetch, the replay mirror) falls back to the version it replaced. Nothing is deleted. An undone
approve or dismiss reopens its candidate; an undo cannot be undone. A decision that wrote no fact has a NULL
`fact_id`, which the registered SQL filters out: a `NOT IN` over a NULL would blank every read
(`tests/db/test_platform_value_set_aside.py`).

Refusals: `LookupError` 404, `PlatformValueConflict` 409, `PlatformValueInvalid` 422, `CompanyLockBusy` 409, each
kind with one sentence in `app.errors.PLATFORM_VALUE_SENTENCES`; the steward also sees the blocking date and filing.

**Routes** (`/admin/platform-values`, mounted with `require_super_admin`; bodies in `backend/openapi.json`): the
awaiting list, the queue, the company read, the replaced list, the six actions, Extract now, and a flag's close and reopen. Every
write answers the company's new state. A plain user gets 403 on each
(`tests/app/test_admin_platform_values_api.py`, real sign-ins). `POST /workbench/facts` also takes the steward's
share-count and cash confirm, through `correct`.

**The queue** lists one row per company with a candidate waiting (`state.awaiting_companies`), an open user flag or
audit finding (counts only), or a share count shown past the age limit (`state.aged_share_counts`). Order:
pen-only companies last, then the requested `sort` (`cards`, the default, most first; `waiting`, `ticker`,
`name` or `size`, the approximate market cap) in its `order`, then tie-breakers ending in the id. Its
query count is fixed (`tests/app/test_admin_platform_values_queue_api.py`).

**Extract now** (`POST /admin/platform-values/{security_id}/extract`) runs background extraction's per-company step
with run kind `steward` on the recurring SEC client (`app.deps.get_platform_sec_client`), holding no lock or
transaction across the SEC call, and answers the attempt and the company's new state. 404 for an unknown company
or no CIK, 422 for an ETF, 409 when busy (`tests/app/test_admin_platform_values_extract_api.py`).

### The card count

`platform_values/cards.card_counts(conn, security_ids)` gives, in one statement, how many live cards in any
workspace hold each company (every link included; a card counts once) and whether every row is the Discovered pen
(`pen_only`); `live_card_counts(conn)` is the same read over every company on a live card. It is the one platform-value read that crosses workspaces, so it returns those two numbers only and
logs nothing. `tests/app/test_card_count_guard.py` allows three callers: the steward router (the queue order and Fact Coverage), the Stale companies router
(`app/routers/admin_stale_companies.py`) and `platform_values/extraction.py` (the extraction work order, never served). A new caller joins that guard's
`ALLOWED` with the reason it is steward-side.

### Fact Coverage

`GET /admin/platform-values/coverage` (steward; `FactCoverage.tsx`, a quiet card read when
opened) lists every company on a live card with each value's state, ratifier, age in days, pending candidate and
open flags and findings; state totals cover the whole set. Thirteen statements whatever the page, uncached. Tests:
`tests/app/test_admin_platform_values_coverage_api.py`.

## What a user sees

### The user's read

| Route | Who | Answers |
|---|---|---|
| `GET /platform-values/{security_id}` | anyone signed in | both values of any company in the master; 404 for an unknown id |
| `GET /platform-values/theses/{thesis_id}` | anyone signed in, own workspace | every company on the card; another workspace's thesis is 404 |

Each value (`UserValueOut`) carries the state and its words, who set it as a kind, the applied value with its
filing, an annual line, a pending line when a newer filing waits, the passages of a value awaiting the steward, and
`my_flag`, the caller's own flag. `platform_values/user_view.values_for` builds it from `read_states` in a fixed
number of statements (`tests/platform_values/test_user_view.py`). Every user screen and agent tool reads it. It is
current, with no as-of: a dated view must not use it to explain an old meter.

- **No parked number reaches a user.** A value awaiting the steward, or a pending newer filing, carries the filing's
  link, date and passages, never a candidate figure, flag name or note.
- **No email reaches a user.** No plain user's response and no agent tool names who set a value by email; the scored
  read, the Filing Stream, Ticker Lookup and the Evidence Ledger say a kind (`machine`, `steward`, `carried`, or
  `you` for the user's own purity; `tests/app/test_no_steward_email_for_users.py`). The steward's routes still show
  emails.
- **The words** live in `platform_values/words.py`, outside `domain/`, so a wording change does not move the
  editions fingerprint (`tests/platform_values/test_words.py`).

A user never writes a share count or cash: the Workbench rail's Shared values block is read-only, and the purity
panel (`FactsPanel.tsx`) is the user's own.

### Flags

A user may flag a value in any state as wrong or missing; the flag tells the steward and never changes the
value. Only the user and the steward see it ([VALUE_FLAGS](VALUE_FLAGS.md)).

## The vendor share check

Evidence only, never a value: [VENDOR_SHARE_CHECK](VENDOR_SHARE_CHECK.md).

## Runway does not apply

A runway (cash divided by quarterly burn) means nothing for a bank, insurer, broker, exchange, asset manager,
lender, fund trust or SPAC: its cash moves with customer money, loans or fund flows, or sits in a trust that
cannot fund operations.

- **The rule:** `securities.business_type.runway_applies(*, sector, ticker, instrument_kind)`, pure. False for every
  ETF and for a ticker or SIC description in `backend/securities/business_type/runway_not_meaningful.csv`;
  true otherwise, including no SIC. It keys on the SIC string, never the business-type leaf: the finance leaf also
  holds crypto miners and treasury companies, whose runway is real. Contract and tests:
  [the business-type README](../backend/securities/business_type/README.md).
- **Who asks it:** the Workbench scoring (`workbench/scoring.py`: the scored read, the Cockpit name panel,
  `get_triage`), the Peer Table (`dashboards/peer_table.py`) and the user's read.
- **What changes:** no runway pips, months or pace; the scored runway carries `runway:not-applicable` and the fit no
  funding risk; the Peer Table gap is `not_applicable`; the user's read adds `runway_not_applicable`. Screens show a
  quiet "n/a" with `platform_values.words.RUNWAY_NOT_APPLICABLE`, never a warning (invariant 7).
- **What does not change:** cash and burn are still extracted, stored, shown and flaggable.

Display only: the call path never imports it.

## Narrowed fetches

- **A user's extract is purity only.** For a plain user, `GET /workbench/securities/{id}/extract` (own card, the
  extract allowance) runs `ingest.edgar.extract.extract_purity_for_security`: the submissions index, companyfacts and
  one 10-K or 10-Q, never the values filing, an annual document or an exhibit. A 20-F or 40-F filer answers
  `purity-not-covered`. The steward gets the full extract (`tests/ingest/test_extract_purity.py`,
  `tests/app/test_user_fetches.py`).
- **Steward-only:** `POST /workbench/facts/explain`, `POST /workbench/securities/{id}/ingest-prices`, the ETF resolve
  and the business-type re-tag (`require_super_admin`; `tests/app/test_auth_gate.py`, `STEWARD_PATHS`).
  `POST /workbench/facts` refuses a share count or cash from a plain user (403) and the retired catalyst form (409).
- **A fund or SPAC attach loads like a promote:** `POST /radar/funds/attach` and `POST /radar/spac/attach` call
  `app.routers.workbench.start_member_load` when they added a company.

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| `GET /platform-values/...` | anyone signed in | `require_user` (`_USER`, `app/main.py`) |
| `/admin/platform-values/*` (15 routes) | steward | `require_super_admin` (`_STEWARD`); `test_admin_platform_values_api.py` |
| `POST /workbench/facts`, share count or cash | steward | the route's `is_super_admin` check |
| Nightly and onboarding extraction | machine | [PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md) |
| `pipeline.extract_values`, the two repair CLIs | operator | by hand; dry run by default |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_INGEST_LOCK_REQUEST_WAIT_S` (every action's lock wait) | `domain/settings.py` | no |
| `annual_shares_auto_max_age_days` | `ExtractorConfig` in `domain/config.py` | no (a domain dial) |
| Extraction settings, the kill switch | [PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md) | yes |
| The flag allowance, the steward's Slack webhook | [VALUE_FLAGS](VALUE_FLAGS.md) | yes |

## Known limits

- `pipeline/dedup_identical_versions.py` deletes duplicate versions in every tenant and follows none of the repair
  rules; the writer guard lists it so a new writer still fails and calls its V2 rules a follow-up.
- Any older undecided flag waits in no queue once a newer flag exists, whether that newer flag is decided or not:
  only the newest flag is read.
- A company fixed by a same-day annual tie is not retaken by the nightly until a new periodic filing (its attempt
  is `done`); the steward presses Extract now.
- The user's read is current only.
- Cash and burn stores no filing: it counts from when it was written on history views (`fact_cash_burn` has no
  acceptance column).

## Related

[PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md), [VALUE_FLAGS](VALUE_FLAGS.md),
[EXTRACTOR](EXTRACTOR.md), [WORKBENCH_SCORING](WORKBENCH_SCORING.md), [ADMIN](ADMIN.md),
[AUTH](AUTH.md) (allowances), [TENANT_SCOPES](TENANT_SCOPES.md), [INVARIANTS](INVARIANTS.md).
