# Admin page

`/admin` is the steward's operations page: is the record current, did last night's pass work, what went wrong,
which platform-data decisions wait; plus two triggers, Run daily now and a backup. The company page,
`/admin/facts/<security_id>`, holds the share-count and cash/burn decisions. Only a steward reaches either (the
header hides the tab, `App.tsx` shows "stewards only", every `/admin/*` route answers 403). Read it before adding a
panel, status field or admin route; what each nightly monitor flags: [FEED_MONITORS](FEED_MONITORS.md).

## Code

| Piece | Module |
|---|---|
| The page: the tabs, the Overview cards, Run daily now, backups, run history | `frontend/src/admin/Admin.tsx` |
| The tab list, the owed count per queue and per tab, the folds and caps | `frontend/src/admin/tabs.ts`, `owed.ts`, `fold.tsx` |
| Panels | one file each in `frontend/src/admin/` (`SplitList.tsx`, `ModelRouting.tsx`) |
| The company page, the Facts & flags list views and pager | [ADMIN_FACTS](ADMIN_FACTS.md), "Code" |
| Routers | `app/routers/admin.py` and `app/routers/admin_*.py`, named for their panel |
| Schedule and coverage | `pipeline/schedule.py` (the session calendar from `domain/trading_days.py`), `pipeline/night_coverage.py`, `scoreboard/late.py` |
| Run daily now | `pipeline/daily_job.py`, `pipeline/bounded_pass.py` |
| Backups | `pipeline/backup.py`, `pipeline/backup_job.py` |

## How it works

### Rules of the page

- **Reads write nothing** (`test_admin_reads_write_NOTHING` in `tests/app/test_admin_api.py`). They read the run
  artifacts under `data/`, the backup directory and a few tables, and call no model.
- **Triggers fire on a click only,** never on a load or a poll.
- **Every write is a steward's decision on platform data:** an append-only row naming its author, with an exact
  undo that refuses (409) when the value it would restore has moved since. These routes act on the data tenant,
  never on the steward's workspace ([TENANT_SCOPES](TENANT_SCOPES.md)).
- **The exception: the Users tab's account writes,** session only, each with its inverse. Only the CLI attaches an
  account to an existing workspace: a private workspace stays private ([AUTH](AUTH.md), "The Users tab").
- **Loud only for what the steward must act on** (invariant 7). A list renders only when it has rows. A stopped feed
  pages once but never changes the cron verdict: the run did its job, a feed needs a repair.
- **Another workspace's card shows as ids,** `workspace <8 hex> · thesis <8 hex>` (`_NameGuard` in `admin.py`);
  tickers and security ids stay.
- **Not a restore surface, not the scheduler, not the dead-man's switch:** restore is CLI-only (the
  `backup-restore` skill), the cron sidecar schedules, and only the external heartbeat notices a machine that is off
  ([CRON_SIDECAR](CRON_SIDECAR.md)).

### Layout

Eleven tabs, one address each: `/admin/<tab>` (`tabs.ts`). `/admin` and an unknown tab go to the first
canonically; choosing a tab pushes, so Back walks tabs.

| Tab | Holds |
|---|---|
| Overview | Record freshness, Cron health, Owed (a line per queue: what it owes, linking to its tab), Steward decisions per week |
| Insiders | Insider amendments, Held insider rows, Insider history flags |
| Prices & splits | Price feed repairs, Company list conflicts, Splits |
| Facts & flags | Shared facts but cash and burn, Fact coverage, Data flags |
| Cash & burn | Shared facts' Cash and burn card |
| Stale companies | Stale companies |
| Onboarding | Onboarding |
| Runs & backups | Run daily now, Backups, Run history |
| Issues | Open now, Last 7 days, Facts, Failing fetches, Skipped filings (read-only, never owed) |
| Model routing | Model routing ([DATA_FLOW](DATA_FLOW.md)) |
| Users | Users, Workspaces |

A tab's label carries what its cards owe, loud, and no badge when nothing is owed (invariant 7). A queue whose read failed, on its own or with the whole status, reads "could not be read" on the Overview's Owed
card, never "nothing owed", and rows of it that could not be read are counted there. Each count is
its card's own, through that card's query (`useAdminOwed`, `owed.ts`; shared cache): Form 4/As
and held rows owed, the Price feed repairs lists, owed company-list conflicts, splits to review and
unlisted jumps, each Shared facts card's companies (the audit's must-see values included, each company once), Stale companies' To decide, failed onboarding names. Data flags (read-only, clearing
elsewhere) and Insider history flags add none; Issues owes nothing, so its label shows only a muted count of what
is open. Inside a queue card only the title's owed count is loud; a card with several owed lists heads each in
the plain color. The triggers' jobs live above the tabs: a run in flight survives a tab change.

An owed item in Insider amendments, Held insider rows, Price feed repairs or Splits keeps its header, summary and
choices (each saying what it does) in view; the evidence folds behind one summary with counts (`fold.tsx`). A
card's header opens or closes every fold; a fold's row list past `EVIDENCE_ROWS_SHOWN` shows its first rows and a
toggle. Folded is never removed (invariant 6).

Backups and Run history show the newest `LIST_SHOWN`; a long health note opens on a click. Both Shared facts tabs
keep their list view in the URL ([ADMIN_FACTS](ADMIN_FACTS.md), "Views in the URL").

### Record freshness

The first card, from `GET /admin/status`.

- **The edge** is the newest as-of in `calls` (`calls_repo.record_edge`) against the last expected run (the last
  session at `RUN_AT`, market clock): a Friday edge on Monday morning is current; `stale` means a run is missing;
  no edge is the quiet "never begun".
- **Holes.** `record.missed_asofs`: sessions in the last `admin_missed_window` scheduled runs, within the record's
  span, with no covering call of record, one recorded at or after that night's `RUN_AT` (`Settings.cron_run_at`). A
  night whose only row came from a daytime run is marked: a pre-open run reads the prior session's bars.
- **Partial nights** (`record.partial_nights`): some card on the night's roster (created before `RUN_AT`, not archived
  before it) has no covering row. The definition is the self-audit's (`pipeline/night_coverage.py`).
- **Two deliberate asymmetries with the Scoreboard.** A night `pipeline.backfill` reconstructed counts as recorded
  here, so the hole clears (listed quietly in `reconstructed_nights`), though the Scoreboard never scores it. A late
  row covers its night here while the Scoreboard sets it aside; a card-night recorded only late is listed in
  `late_only_nights`, judged by `scoreboard/late.py` so the two pages agree ([SCOREBOARD](SCOREBOARD.md),
  "Late-recorded rows").
- **One-line fields,** each only when it has something: splits needing review (loud, linking to Prices & splits);
  revenue rows the data-quality screen set aside (quiet); `data_tenant_theses`, cards no user can open, and
  `platform_rows_in_workspaces`, share counts or cash/burn under a workspace (each loud above 0); the editions job's
  line and, a week after an automatic cut, the cut's ([EDITIONS](EDITIONS.md)); the weekly company-list refresh, loud
  when it failed or could not refresh the fund list or keep SEC's file
  ([DATA_SOURCES](DATA_SOURCES.md), "Company list and identity"); the newest background-extraction run
  ([PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md)). A part whose own read failed is null and named in `status.unread`:
  one loud line lists those parts, so a missing line means "none" only without it. On Prices & splits a card takes the
  place of a Price feed repairs or Company list conflicts panel that could not be read.
- **A job's newest run cannot be shown.** The line shows the newest run whose record could be read, so when a newer
  record is damaged one loud line says so and that an earlier run is showing (`newer_unreadable`), or that a run could
  not save its record and when (`unsaved_at`). It stands under the editions, company-list and extraction lines and on
  Company list conflicts and Onboarding, until a later run saves a good record. With no readable record at all the part
  is in `status.unread`, never "has not run". For the nightly run (`runs_unreadable`) it stands on Cron health, above
  the stopped feeds and on Prices & splits. One helper reads and writes these files (`pipeline/run_files.py`).
- **Damaged rows of a run record** leave their list and are counted beside it, in one line shown only when there is one
  (`unreadable` and its variants): stopped feeds, missing closes, the cross-check, split-basis defects, failed
  passenger legs, successor and predecessor rows, company-list conflicts.
- **Stopped feeds** (`tape`): price tapes and ETF fund-shares samples past their threshold, from the newest finished
  live pass covering each card, with that pass's thresholds. Loud rows, one per security; closed tapes quiet. A plain
  gap is repaired by setting `security_master.price_symbol` ([DATA_SOURCES](DATA_SOURCES.md), "Prices (Yahoo)");
  renamed, never-priced and closed names move to Price feed repairs. An open price row says quietly what Massive.com
  lists for its symbol (`massive_ref`) once a pass has read it: evidence, never a class. `massive_traded` is on the
  API only: the cross-check line below names each stopped tape that traded
  ([FEED_MONITORS](FEED_MONITORS.md), "Massive.com's word on a stale row"). Rows of the pass's list that cannot be
  read are counted in one line (`tape.unreadable`, `tape.massive_unreadable`), shown with no stopped feed too.
- **Missing closes:** one quiet line each night; loud here only for a close still missing after the next session's
  pass; never a page. A night short of closes is loud on Cron health instead: a Nightly issues line and the verdict
  ([FEED_MONITORS](FEED_MONITORS.md), "Missing closes"). The line ends with SPY or IWM when either has no close or
  has Massive.com's. Under it, one line for the closes that came from Massive.com
  because Yahoo had none (`filled_line`), loud here and in Nightly issues past 10% of the companies. Then, always quiet, what reading the
  previous session's Massive.com file again changed (`reread_line`): bars updated, late closes filled, bars left alone, or
  that the read failed ([INGEST](INGEST.md), "Reading the previous session again").
- **The Massive.com cross-check** (`missing_closes.crosscheck`, `TapeCrossCheck.tsx`), under the missing closes: how
  many Yahoo prices disagree with Massive.com's, how many companies traded with no stored close and how many stopped
  tapes still trade, opening to a table that sorts, filters by finding and pages. One quiet line gives the count per
  class: agree with Yahoo's close, with its last price that day, disagree, from Massive.com alone, no trade. Plain, never
  loud; that line alone when it found nothing, is off or the night was not checked; loud when the check, or its re-check of earlier findings,
  failed. It is always the newest finished live pass's own, also when that pass's missing-closes check failed and the
  lines above are an older pass's. A finding from an earlier night stays in the table, with the night it was found, until Yahoo's stored
  close for it agrees or its company is on no card ([FEED_MONITORS](FEED_MONITORS.md), "The tape cross-check"). A stored result that is damaged reads
  `status: unreadable`, loud.
- **Split-basis defects:** loud rows per name and kind, marking those that paged; flaps no reader sees are one
  quiet settled line. They never change the verdict.

### Shared facts

The queue of shared values awaiting the steward, split over Facts & flags and Cash & burn, Fact coverage and the company
page: [ADMIN_FACTS](ADMIN_FACTS.md). The Audit findings card also shows the nightly share-count audit: when it ran,
the values that may show a wrong number (owed, with Raise as findings) and two quiet folds. A row opens its company in a side panel ("The side panel"); switching rows
with the Fix form open drops its unsaved draft ("Known limits").

### Stale companies

Companies whose share count is past the age limit, or shows none, with why: a proposed reason from a Form 15 or
Form 25 on file, then Keep as final, Withhold or Point to successor, each confirmed in two steps with a note, and
Reopen. To decide is open; Decided and No permanent reason are folded. Its own doc:
[STALE_COMPANIES](STALE_COMPANIES.md).

### Price feed repairs

The stopped-feed inventory's decisions, read live from the repair log; shown only when one exists or a row of the
successor scan could not be read, or the last pass's probe, successor scan or automatic adoption failed.

- **Renamed** (loud): a stopped tape EDGAR lists under another symbol, with the splice probe's verdicts.
  Adopt sets `price_symbol`; an unlisted symbol is 409 (use Set).
- **Never priced** (loud): Set price symbol (one vendor fetch into a throwaway cache; no bars is 422), Acknowledge
  (a reason, revocable) or the basket editor. Adopt takes another listed symbol the probe fetched with bars;
  another class needs `confirm_class` (setting `price_feed_cross_class_adopt`). A Form 15 filer EDGAR lists no
  symbol for shows the form, date and prior 8-K events with SEC's item titles; removal is recommended. A stored form
  or event that could not be read is said on the row.
- **Acknowledged, closed and in force** (quiet): acknowledged and closed names and standing Adopts or Sets
  whose tape healed, each with its inverse.
- **Failed automatic adoptions** (loud, no button): each company the newest finished live pass tried to move to its
  new symbol and could not, with the symbol and the error's class name, and one line when the whole step stopped.
  They leave with the next finished pass and add nothing to the owed count; the renamed row above keeps its Adopt.
- **Known feed limitations** (quiet): names whose vendor serves no history ([FEED_MONITORS](FEED_MONITORS.md), "Known
  feed limitations"): an API mark with a reason, 409 unless a vendor fetch shows bars but no history; it quiets
  nothing else and has an undo.
- **Successor CIK** (loud): Adopt CIK re-points `security_master.cik` (409 if another row holds it); Link
  appends a predecessor link. Each takes the recommended CIK (else 409; Link takes a typed one when none is), with
  an exact undo ([DATA_SOURCES](DATA_SOURCES.md), "Successor CIK", "Predecessor CIK").
- **Predecessor relevance** ([FEED_MONITORS](FEED_MONITORS.md)). A predecessor row is owed only when
  unlinked, unmarked and left loud by the rules. Quiet rows gray into a fold with the reason ("report older than
  4 years", from `predecessor_link_relevance_days`; "history already on this company's own SEC number"), still
  linkable. A member whose CIK filed a Form 15 or 25 on or after its report is **wrong direction** (loud, no
  Link) unless it kept reporting under a listed ticker. **No link needed** (reason required) grays any row until
  a new succession report; **Revoke** appends the inverse. Only owed rows page; the count is distinct names.
  Which to link: [SUCCESSION](SUCCESSION.md).

### Company list conflicts

The weekly refresh's unapplied changes ([DATA_SOURCES](DATA_SOURCES.md), "Company list and identity"). Owed rows
(a live basket, neither acknowledged nor renamed) are loud; the rest fold quietly, grayed once acted on.
Acknowledge takes a reason and is a flag (Revoke); Apply rename, offered only where a dead row holds the ticker,
confirms first (exact Undo). While the successor scan is not fully read, no rename is offered and the card says so: a
conflict may then be a company's successor. A row says when a holder or an id of its record could not be read.

### Insider amendments

Every Form 4/A the nightly stored, with its evidence (remarks, footnotes, the EDGAR index, each original's rows). The
system applies what the filer's own words settle ([FILINGS](FILINGS.md), "Form 4/A: stored apart, resolved at read"
and "The filer's words"); the steward decides only the rest.

- **Owed your decision** (its count loud in the title; items inside today's signal windows first): an ambiguous amendment (link it to a
  candidate), an unresolved row match, or a zero-row 4/A whose words retract a trade. The verdicts: use the
  correction, keep the original, add to the original. Each owed item pages once when new.
- **Resolved automatically** (quiet): the system's resolutions, each with its exact undo, including its sole-match
  links.
- **Quiet lists:** decided by the steward; historical (outside the review line, never paged); awaiting the nightly
  sweep; nothing to apply.

A card says when its filing claims to replace an earlier amendment, no date in that sentence removed one and an
earlier one still has a trade counting after the number match ([FILINGS](FILINGS.md), "The filer's words"), and
names the earlier filings, whether or not its own trades still count. Two verdicts settle it: Use the correction
on this filing, where the card offers it, replaces the original and every earlier amendment with this filing's
trades; Keep the original on the earlier one sets it aside, and the original's trades it had replaced count again
unless this filing or a later one replaces them. An earlier amendment that also amends another Form 4 keeps
counting there, and named here, until it is set aside. The effect line beside each button leaves the earlier
amendment's trades out.

When the company's stored filing list cannot be read, the evidence says its filing dates may be missing. Each card
first says whether any answer on it can change a row a live call or an edition page reads. One standing
link and one standing steward verdict per amendment at most (a second is 409).

### Held insider rows

Form 4 rows the ingest held because their transaction date cannot be true ([FILINGS](FILINGS.md), "Held rows: a
date that cannot be true"). Each row sits in one bucket judged by the same ladder the insider read runs
(`domain.insider_holds.hold_state`), so the panel never disagrees with a call:

- **Owed your decision** (its count loud in the title, the only loud bucket), with why the placement rule did not place it.
- Quiet: placed by rule, corrected by the filer, decided, dismissed, and held in a Form 4/A.

Each row shows the filing's own words and a date suggested from the filing, never a model
(`domain.insider_holds.suggest`; withheld, with the filing's date window, when contradicted). Peer filings of the
same trade (`peer_filings`) confirm only the filing's own date; contradicting peers remove agreement. A row held
under two securities names its copy. Approve takes a date (by default only an agreeing suggestion) that passes the
year rule and falls on or before the filing's market date (else 422). Dismiss needs a reason; undo restores the prior
state. A decision counts from when it was made, on the public clock. `GET /admin/status` carries `insider_holds_owed`.

### Splits

The split list, from Massive.com and SEC filings (`admin_splits.py`; [FILINGS](FILINGS.md), "Split filings").
Massive.com's label is evidence only. Any split names filings calling it off (settings `split_calloff_*`). A
steward's split newer evidence goes against (a call-off, a Massive.com withdrawal) carries a loud, owed
`needs_attention` line (`needs_attention_for`); only system rows are demoted ([FILINGS](FILINGS.md)).

- **Needs review** (the only loud list): a split one source cannot settle, the SEC passage beside
  Massive.com's row: confirm a source's values, or reject. When neither is right (POM: 10 ADSs -> 3 shares),
  confirm (or, for a jump or filing below, add) cited values: ratio, first session, required https URL, optional
  note. Unless overridden, the server refuses a factor outside the tape tolerance of the session's first-served step
  (never a Massive.com fill), a tape that stays put, no bar, or a factor near 1 (`tape_why`), recording URL and
  override. A plain Confirm is refused when no session within `STEP_WINDOW_SESSIONS` stepped by the ratio and the
  tape stayed put or moved by another ratio; a nearby matching step warns (`plain_confirm_why`).
- **Auto-confirmed, announced and set aside** (quiet; set-aside ones grayed). Revoke any confirmed split; Restore
  undoes a reject or revoke. An automatic set-aside (a distribution, [FILINGS](FILINGS.md)) restores to
  review; no run touches it after.
- **Split-shaped jumps with no split listed** (loud while one stands, never a page): jumps the split-night hold
  released.
- **Unplaced split filings** (quiet): the nightly's or long-window check's, each beside its nearest listed split.
  Dismiss a jump (a real move) or filing (not a split): display only, undoable.

Every action appends a version naming the steward and the version acted on (stale cards: 409). A confirm lifts
the split-night hold next night; the price leg and repair tool keep stored tapes on the list's scale. Nothing pushes.

### Data flags

The current "is this real?" flags across the steward's own workspace's active cards, computed on read from
`GET /data-flags` ([BOARD](BOARD.md), "Data flags"). Names whose
flags reach a Cockpit number come first. Read-only: each flag names what clears it. When a check could not be read,
one line says so, with no count, and points to Skipped filings, which counts and lists them.

### Onboarding

The staged cold-ingest queue ([INGEST](INGEST.md), "Cold names (onboarding)"), from `GET /admin/onboarding` and the
job's newest artifact. Shown once the queue has held a name.

- A quiet summary: counts by state, the nightly window the job yields to, and the latest run and why it stopped (one
  that could not tell whether a pass was running says so).
- **Failed** (loud, with Retry): a name whose history legs failed every allowed attempt, with the reason. The row
  says whether the nightly tries it again (and the nights used) or has stopped; it stays listed until a load
  succeeds. Retry requeues it with its checkpoint kept and its counts reset (409 not failed, 404 not queued).
- **Stalled** (loud): names waiting and no run finished for `onboard_stalled_after_h`, so the sidecar's onboarding
  loop is not running. A day at its cap reads as quietly paused.
- Waiting, loading and recently loaded names (quiet), each with its checkpoint; a name no live card holds is parked
  (`parked: true` on its row in the API and in `get_admin_onboarding` / `get_onboarding`): waiting on purpose, and
  loaded by nothing until a card holds it ([INGEST](INGEST.md)).

`python -m pipeline.onboarding --status` prints the same from the CLI.

### Cron health

The one-word verdict `cron.status`, its detail and alarms, and the last finished run's counts:

| Verdict | Meaning |
|---|---|
| `never_ran` | No finished pass, none running and no unreadable run record |
| `running` | A pass is in flight inside the run timeout and nothing else is wrong, including the very first pass; quiet |
| `unhealthy` | The last finished pass raised an alarm ([FEED_MONITORS](FEED_MONITORS.md), "The health page") or was short of closes, or a status alarm is up |
| `stale` | The edge missed an expected run |
| `gappy` | The edge is current and the last run clean, but a night in the window is a hole or partial |
| `healthy` | None of the above |

With a finished pass the order is `unhealthy`, `stale`, `gappy`, `running`, `healthy`; without one, `running` if the
first pass is in flight, `unhealthy` if a run record could not be read, else `never_ran`. The status alarms (`cron.alarms`): the cron's last pass ran with an unknown
`code_sha`, or one unlike the backend's (only for a cron pass started after this backend); the last live pass paged
through the log notifier or had no SEC User-Agent; the newest complete dump is older than `backup_stale_hours` in
schedule time; a run record newer than the last run shown could not be read; the newest pass did not finish in the run
timeout or crashed; a recorded night has no run artifact
(this and the backup alarm only where the history shows the cron, and this one not while a record is unreadable); the newest judged night was short of closes and
the last run does not say so itself. A finished pass is re-judged by its own
rule, so an old row never changes color. Records Run history could not read are counted above it. A run history line (`GET /admin/runs`) ends with where the pass spent its
time.

Below the last run, the **Nightly issues** block (`pipeline/nightly_issues.py`) lists what about the nightly pass is
true now, each line while true (a newly missing company can stay a week after a transient SEC 404), beside one quiet
line for companies SEC has no fundamentals for ([FEED_MONITORS](FEED_MONITORS.md), "Where the steward sees each
issue").

### Issues

What the platform noticed went wrong (`GET /admin/issues`, `admin_issues.py`). Read-only, plain, nothing owed.
**Open now**, each while true: a scheduled step that failed, is past its cadence or whose status file could not be read
(`pipeline/cron_steps.py`; only where the run history shows the cron); a change stamp that failed after the newest finished pass; one Cron health
line while its verdict, alarms or Nightly issues are not quiet (`cron_health`, the status route's builder); a
user whose last Slack delivery failed. **Last 7 days** (`?days=` up
to 30): the issue log ([OPERATIONS](OPERATIONS.md), "Issue log") less what is open, one line per kind of Slack
message that was not sent in full and why, a job that could not save its run record, and an undelivered failure alert. Sign-in and access events (pauses, refused tokens, account changes; [AUTH](AUTH.md), "Sign-in protections")
and degraded discovery runs (by user and counts; [DISCOVERY](DISCOVERY.md), "The run report") are listed here
only, never as open. **Facts**, folded: the newest dump on disk, steps off or refused, issue-log reports the backend process lost since it started. A user
shows as an email, a company as ticker and CIK, never a card.

### Failing fetches

Every nightly fetch still failing, one row per company and fetch: insider filings, 8-K filings, 13D/G filings, prices,
fund shares, the filing index, or a company missing from the company list (`GET /admin/failing-fetches`,
`admin_failing_fetches.py`, derived by `pipeline/failing_fetches.py`). Read-only, plain, never owed, never paged; it adds
no Open now line. Cron health's "newly failing" line names a failure on its first night only; this card keeps it.

- **When a row leaves:** once a pass that tried the fetch gets it clean, or no card it failed on still holds the company. A pass
  that did not try it changes nothing: a card a catch-up skipped or whose ingest raised, a company another job
  held, one onboarding deferred. "Last failed" is then older than the newest pass.
- **Passes running** counts the finished live passes in a row that tried the fetch and failed, a catch-up or a second
  run the same night each as one. It comes from the newest 20 run records, so it never passes 20; a failure that
  reaches the oldest of them reads "at least N", since "or earlier".
- **Prices** are listed too, linking to Prices & splits, where a stopped tape is repaired: a failing price fetch shows
  here before its tape counts as stopped. A 404 the pass expected (a closed or acknowledged name) is not a failure.
- **Why** is the HTTP status, or "no HTTP status; see the run record". The stored error text is not sent.
- **What could not be read is said:** run records, damaged rows, or no finished live pass among the records. The card is
  absent only when the records were read and nothing fails, or the nightly has never run.

Every column sorts, with a filter by fetch. Known limit: a record does not list the companies fetched clean, only the
failures. So a company on two cards that failed on one alone stays listed when a catch-up fetches it clean through the
other, until a pass covers the first.

### Skipped filings

The filings, prices and reported figures the nightly legs did not store, could not date or could not check, from the newest finished live pass, the listed companies Build
Studio discovery found that the shared company list does not have, the data-flag inputs that could not be read, and
the jobs' run records that could not be read
(`GET /admin/skips`, `admin_skips.py`, read by `pipeline/skip_list.py`). Read-only, nothing owed. One line per kind from the registry
(`skips/kinds.py`): its plain label, how many stand on the pass and how many are new (not skipped on the pass
before). Two tones:

| Kind | Tone | What it means |
|---|---|---|
| `form4_unparseable` | Loss | A Form 4 or 4/A that failed to fetch or parse; its trades are missing; retried nightly |
| `form4_rows_undated` | Loss | A Form 4 or 4/A stored without a trade the filing gives no transaction date. A stored filing is not read again, so it leaves after a night; the issue log keeps the count |
| `form4a_supersede_undated` | Loss | A Form 4/A that says it replaces an earlier amendment, with no date read in that sentence, so only the trades it reports again exactly are replaced ([FILINGS](FILINGS.md), "The filer's words"). Counted even when no earlier amendment is stored. Leaves after a night, as above; its Insider amendments card says so for as long as an earlier amendment's trade counts beside it |
| `schedule13_identity` | Loss | A 13D/G stored with no filer or stake because the filer could not be read; retried nightly |
| `schedule13_stake_unread` | Loss | A 13D/G whose first percent of class is not a number, stored with no stake or with a later filer's on the same cover. Leaves after a night, as above |
| `filing_date_unreadable` | Loss | A filing SEC's own list for the company gives no readable date, so whatever needs the date went without it; read again nightly |
| `index_date_unreadable` | Loss | A SPAC or fund filing SEC's daily index gives no readable date, so its radar left it out. Its company need not be on our list: the row then shows the CIK alone. It leaves once its day is out of the radars' window of three market sessions, read or not |
| `spac_items_unread` | Loss | A SPAC's 8-K stored without its item codes because SEC's filing list for the company could not be read. Leaves with its day, as above |
| `filing_list_unread` | Loss | A company whose SEC filing list could not be read, so the delisting, name-change, deregistration and succession checks went without it; read again nightly |
| `fund_shares_backup` | Loss | A fund whose share count came from a backup source because the first one failed or could not be read; asked again nightly |
| `price_close_refused` | Loss | A session Yahoo gave a close of zero or less for, one row each, SPY and IWM included. The close was not used, so the day counts as one with no close ([INGEST](INGEST.md), "The price write path"). Stays, known, while Yahoo serves it inside the history read nightly |
| `price_range_refused` | Loss | A session whose bar had an open, high or low of zero or less, a high below its low, or a close outside its range, one row each, naming Yahoo or Massive.com. The figures that cannot be trusted are not stored; the close is ([INGEST](INGEST.md), "The price write path"). A close outside the range usually means one bar holds two price scales, most often a split not yet applied: check Splits and the chart. A bar already stored keeps its figures. A Yahoo row stays, known, while Yahoo serves it inside the history read nightly |
| `price_fill_unread` | Loss | A session the price feed gave no close for, whose Massive.com row came back unreadable, so it still has no price. Asked again while the session is recent, then leaves, found or not |
| `price_scale_unread` | Loss | Prices before a listed split taken as the feed served them because nothing showed whether they were already adjusted for it. The row can leave the next night unchecked: compare the chart across the split |
| `price_protected_scale` | Loss | Prices kept from Massive.com ([INGEST](INGEST.md), "Protecting a Massive.com bar") left on their stored scale, in four kinds: their history made a move no listed split explains (unlisted), they lack a listed split and no observed move says to follow it (unclear), they carry a split factor the list no longer has (revised), or Yahoo's answers beside them were not recorded because their scale is not settled. Counts only; checked again nightly |
| `price_session_held` | Loss | A split leaves a company's stored price in question, SPY and IWM included: the two sources' prices are a split apart and no split in force explains it; a listed split has traded and still needs review; one traded before its listed first session; or Yahoo moved its history by the size of a split that is not listed. The reason says which ([INGEST](INGEST.md), "Whose bar tonight's session gets"). Only while `price_session_source` is `massive`; leaves once the split list explains the prices |
| `revenue_q4_rejected` | Loss | An annual report whose year is not above its first nine months, so the fourth quarter (the difference) is zero or less and is not stored; a year with no revenue at all is not listed. Read again nightly |
| `share_row_unread` | Loss | A share count SEC's data gives without a date, a number or a filing, so it was left out. Read again nightly |
| `discovery_no_entry` | Loss | A company a Build Studio search or radar found that has a ticker at SEC and no company-list entry, so it never reached an Inbox |
| `flag_fundamentals_unread` | Loss | A company's cached SEC filing list or fundamentals file, or its stored fundamentals, could not be read, or the list gives a report that may be its latest no readable date or no accession number |
| `flag_predecessor_unread` | Loss | A company's or its predecessor's cached fundamentals file could not be read |
| `flag_feed_stop_unread` | Loss | The nightly run's reason a price feed stopped could not be read |
| `flag_split_fix_unread` | Loss | A record of re-scaled price history could not be read |
| `flag_run_record_unread` | Loss | A nightly run's own record, or a row in it, could not be read |
| `run_file_unread` | Loss | The record of a job's newest run is damaged or cannot be opened, so the job's line shows the run before it |
| `form4_other_issuer` | Correct | A Form 4 the company filed as reporting owner of another issuer; it belongs to that issuer |
| `schedule13_outbound` | Correct | A 13D the company filed about another company; it belongs to that company |
| `laggard_other_session` | Correct | A company left out of a card's laggard check: its last price is for another session than most of the card's ([DETECTORS](DETECTORS.md), "`laggard`"). Only while a breakout on the card is live |

Only a new loss is loud, here and as one Nightly issues line per kind linking to this card; a standing loss is
plain and a correct skip is quiet under its own heading (invariant 7). "show list" opens a kind's list, filtered,
sorted and paged on the server (`GET /admin/skips/{kind}`): company, CIK, form, filed date, accession (linked to
its EDGAR index), why (a loss) or the company it belongs to (a correct skip), and new. Every column sorts; the
filters are company (ticker, CIK or accession), form, a filed-date range and new only. The view lives in the URL
(`?sk.*`, `admin/skipView.ts`). A row links to the company page; nothing on the card changes data, and a loss
leaves the list once a later pass reads the filing (`form4_rows_undated`, `form4a_supersede_undated`, `schedule13_stake_unread`, `index_date_unreadable`, `spac_items_unread`, `price_fill_unread` and `price_scale_unread` aside). A pass written before the list existed shows its counts and
says the list starts with the next run. A pass that walked only some theses (a catch-up skipped the rest, or
their ingest raised) holds only their skips: the card flags it above the counts ("Partial pass: this run walked N of M theses") and on the list, and the next
full pass lists them all.

The five `flag_*` kinds have their own heading: "Data flag checks that could not be read". The nightly checks every
active card's companies once (`pipeline/flag_inputs.py`), so each input counts once however many cards hold the
company; new means not unread on the check before, and the first check reads every row as new. A kind with nothing
unread has no line, a newer check that failed says so beside the older rows, and there is no Nightly issues line. The
list shows company, CIK, the file or record, why, and new; it filters by company or file and by new. The company's own
flags say the same on a card ([BOARD](BOARD.md), "Data flags").

`run_file_unread` has its own heading, drawn only when there is one, and is loud while it stands. It is read from disk
when the card is (`pipeline/hidden_runs.py`: the editions, extraction, company-list, onboarding and term-mentions
jobs), so a later good run clears it. The list shows the job, the day the run started and the file; all three sort,
and it filters by job or file. The nightly run's own record is on Cron health instead; the card says when the pass it
reads is not the newest.

`discovery_no_entry` has its own heading and needs no nightly pass. It merges every discovery run's list
(`workbench/discovery_skip_log.py`), one row per company: name, ticker, CIK, the searches that found it, the newest
run that did, and a filing it was found in. New means first found by the newest run. A company is listed only when
SEC's ticker file (the cached copy the company-list refresh writes; opening the card asks SEC for nothing) shows a
ticker for its exact CIK (invariant 11), and it leaves once the company list has it. Every other filer found is in
one quiet count with no list: subsidiaries, private issuers, funds, people, and a fund launch known only by symbol,
which has no CIK to match. When the file is missing or unreadable the card says it could not check, in place of both.
The file is read when the card is, so a filer that lists later shows without another run, but not as new. The
steward sees the company, never the card, the user or the term (invariant 12), and it adds no Nightly issues line.
Runs from before the list existed gave counts only, so their companies show after the next run that finds them.

### Run daily now

`POST /admin/run-daily` starts the cron's unit of work (`run_daily_pass`: live ingest, the call of record, the
artifact, the health page) as a background job (202, a job id to poll); 409 while a pass runs, the slot is busy or
the day is no session; 503 with the database down. A child process runs it, bounded by `cron_run_timeout_s`: past
it the child stops, its artifact reads crashed and one crash page goes out. The job's result is the run's record,
with the side steps that failed after it was written (`passenger_failures`). The run history is the authority over a
lost job. A run before that night's `RUN_AT` does not satisfy the catch-up ([FEED_LOOP](FEED_LOOP.md), "Missed and
late nights").

### Backups

`POST /admin/backup` starts a read-only `pg_dump` as a background job (202; 409 while one runs); the list
(`GET /admin/backups`) and the last snapshot's age are reads ([CRON_SIDECAR](CRON_SIDECAR.md), "Backups").

## Contracts

Wire shapes: `backend/openapi.json`. Every route below is steward-only.

| Route | Panel | What it does |
|---|---|---|
| `GET /admin/status` | Record freshness, Cron health | the summary; writes nothing |
| `GET /admin/runs` | Run history | finished passes, newest first |
| `GET /admin/issues` | Issues | open now, the last days, facts; writes nothing |
| `GET /admin/failing-fetches` | Failing fetches | every nightly fetch still failing, from the newest 20 run records; writes nothing |
| `GET /admin/skips`, `GET /admin/skips/{kind}` | Skipped filings | one line per kind, the listed companies discovery found with no company-list entry, the unread data-flag inputs and the jobs' unreadable run records included; the list under a kind, filtered, sorted and paged; writes nothing |
| `GET /admin/stale-companies`, `POST /admin/stale-companies/{security_id}/decide`, `POST /admin/stale-companies/decisions/{decision_id}/reopen` | Stale companies | the tab; record a reason or decide; reopen |
| `POST /admin/run-daily`, `GET /admin/run-daily/jobs/{job_id}` | Run daily now | start and poll |
| `POST /admin/backup`, `GET /admin/backup/jobs/{job_id}`, `GET /admin/backups` | Backups | start, poll, list |
| `POST /admin/price-feed/{security_id}/adopt`, `/set-symbol`; `POST /admin/price-feed/changes/{change_id}/undo` | Price feed repairs | adopt a listed symbol, set a validated one; undo |
| `POST /admin/price-feed/{security_id}/acknowledge`, `POST /admin/price-feed/acks/{ack_id}/revoke` | Price feed repairs | keep unpriced; revoke |
| `POST /admin/price-feed/{security_id}/limited-history`, `POST /admin/price-feed/limitations/{mark_id}/revoke` | Price feed repairs | mark a known limitation; undo |
| `POST /admin/price-feed/{security_id}/adopt-cik`, `/link-predecessor`; `POST /admin/price-feed/cik-changes/{change_id}/undo`, `/predecessor-links/{link_id}/undo` | Price feed repairs | adopt a successor CIK, link a predecessor; undo |
| `POST /admin/price-feed/{security_id}/no-predecessor`, `POST /admin/price-feed/predecessor-acks/{ack_id}/revoke` | Price feed repairs | No link needed (`predecessor_link_ack`, 0234); revoke |
| `POST /admin/company-list/conflicts/acknowledge`, `/rename`; `/acks/{ack_id}/revoke`, `/renames/{change_id}/undo` | Company list conflicts | acknowledge, rename; undo |
| `GET /admin/insider-amendments` | Insider amendments | the buckets |
| `POST /admin/insider-amendments/{security_id}/{accession}/apply`, `/keep`, `/add`, `/link`, `/undo-pick` | Insider amendments | verdicts, link, undo the system's pick |
| `POST /admin/insider-amendments/decisions/{decision_id}/revoke` | Insider amendments | undo a decision |
| `GET /admin/insider-holds` | Held insider rows | the buckets |
| `POST /admin/insider-holds/{hold_id}/approve`, `/dismiss`; `POST /admin/insider-holds/decisions/{decision_id}/revoke` | Held insider rows | date, dismiss, undo |
| `GET`/`POST /admin/insider-history-flags`, `/{flag_id}/undo` | Insider history flags | set; undo |
| `GET /admin/splits` | Splits | the list, unlisted jumps, unplaced filings |
| `POST /admin/splits/{version_id}/confirm`, `/reject`, `/revoke`, `/restore` | Splits | decide a split; undo |
| `GET /admin/splits/{version_id}/tape-step`, `/tape`, `/securities/{security_id}/tape-step` | Splits | a session's step beside an entered ratio; nearby bars |
| `POST /admin/splits/{version_id}/confirm-values`, `POST /admin/splits` | Splits | confirm or add with cited values; revoke undoes |
| `POST /admin/splits/jumps/{security_id}/{step_date}/dismiss`, `/unplaced/{security_id}/{accession}/dismiss`, `/jumps/dismissals/{dismissal_id}/undo`, `/unplaced/dismissals/{dismissal_id}/undo` | Splits | dismiss; undo |
| `GET /admin/onboarding`, `POST /admin/onboarding/{security_id}/retry` | Onboarding | the queue; retry a failed name |
| `/admin/platform-values/*` | Shared facts, Fact coverage, company page | fourteen routes: [ADMIN_FACTS](ADMIN_FACTS.md), "Contracts" |
| `GET /admin/filings/...` | agent tools | cached filing text |
| `GET /admin/queue-decisions` | Steward decisions per week | per queue, decisions made and undone per week, twelve weeks, from the decision rows (users' flags and audit findings on rows of their own, `value_flags` and `audit_findings`); an uncountable queue says why (`admin_queues.py`) |
| `/admin/llm/routes`, `/{seam}`, `/{seam}/check` | Model routing | read; `PUT` route; `DELETE` clear; `POST` check |
| `/admin/users`, `/admin/workspaces/{workspace_id}/caps` | Users | six routes: [AUTH](AUTH.md), "The routes" |

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| The Admin page, the company page and every `/admin/*` route | steward; the Users tab from a browser session only | `require_super_admin` on each admin router (`app/main.py`); `tests/app/test_auth_gate.py` |
| The explanation on the company page (`POST /workbench/facts/explain`) | steward | `require_super_admin` on the route; `STEWARD_PATHS` in `tests/app/test_auth_gate.py` |
| The Data flags panel's read (`GET /data-flags`) | anyone signed in, their own workspace | `require_user`, `get_workspace` |
| The steward's agent tools ([AGENT_STEWARD](AGENT_STEWARD.md)) | a steward's token | the tool scope ([AGENT_TOOLS](AGENT_TOOLS.md)) |
| The artifacts the page reads | machine (the nightly and its jobs) | the cron sidecar |
| Restore | operator, by hand | no route exists |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `admin_missed_window` (`ALPHADECK_ADMIN_MISSED_WINDOW`; 0 disables the hole scan) | `domain/settings.py` | yes, backend |
| `cron_run_at` (`ALPHADECK_CRON_AT`), `cron_run_timeout_s` (`ALPHADECK_CRON_RUN_TIMEOUT_S`) | `domain/settings.py` | yes, both services |
| `backup_stale_hours` | `domain/settings.py` | no |
| `onboard_stalled_after_h`, `onboard_daily_max_names`, `onboard_max_attempts` | `domain/settings.py` | no |
| `onboard_every_s` (the cron's interval, for Issues) | `domain/settings.py` | yes, both services |
| `insider_amendment_review_horizon_days` (pins the review line) | `domain/settings.py` | no |
| `insider_hold_one_row_por_agrees` | `domain/settings.py` | yes, backend |
| `predecessor_link_relevance_days` (`ALPHADECK_PREDECESSOR_LINK_RELEVANCE_DAYS`; 0 keeps every row loud) | `domain/settings.py` | yes, both services |
| The job time-to-live settings (`daily_job_*_ttl_s`, `backup_job_*_ttl_s`) | `domain/settings.py` | no |

The feed thresholds are in [FEED_MONITORS](FEED_MONITORS.md); why "no" means the code default holds is in
[OPERATIONS](OPERATIONS.md), "Settings".

## Known limits

- A card archived and later restored reads as expected on the nights it sat archived (`archived_at` is one stamp).
- The loud `platform_rows_in_workspaces` line names `pipeline.v2_cutover move-platform-facts`, which refuses the
  production database; on prod a non-zero count needs a repair decision instead.
- The `--adopt` CLI and the company-list finalize write `price_symbol` without a change row, so an undo on the price
  card refuses rather than overwrite them.
- The Skipped filings list rides every live run artifact (one compact row per filing, a few hundred KiB a night at
  today's counts), so a read that parses the newest twenty artifacts parses twenty lists; only the newest is shown.
  A filing's first-seen date is not kept: "new" means only "not on the pass before".
- The discovery lists are never pruned: the card reads every run's file, so the read grows with the number of runs.

## Related

[FEED_MONITORS](FEED_MONITORS.md), [FEED_LOOP](FEED_LOOP.md), [CRON_SIDECAR](CRON_SIDECAR.md),
[PLATFORM_VALUES](PLATFORM_VALUES.md), [FILINGS](FILINGS.md), [EDITIONS](EDITIONS.md), [SCOREBOARD](SCOREBOARD.md),
[OPERATIONS](OPERATIONS.md). Skills: `cron-health`, `backup-restore`.
