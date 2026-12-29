# Feed monitors: what the nightly pass checks and reports

After the per-thesis loop, the nightly pass ([FEED_LOOP](FEED_LOOP.md)) judges its own feeds and its own
record: monitors over the price tapes, the company identities and the filings it just loaded, a self-audit of
the rows it wrote, a run artifact, and one health page. The machine runs them; the steward reads and acts on
the results on the Admin page ([ADMIN](ADMIN.md)). Read this doc before you add a monitor, change what pages,
or change the run artifact.

## Code

| Piece | Module |
|---|---|
| Each monitor | `pipeline/` (the table below) |
| The carried baselines and the run artifact | `pipeline/cron_run_log.py` (`carried_inventory`, `write_cron_run_log`) |
| The self-audit | `pipeline/self_audit.py` (`DEFAULT_CHECKS`) |
| The health page | `pipeline/daily.py` (`assess_health`), `notify/__init__.py` (`HealthEvent`) |
| Admin's verdict, re-derived from the artifacts | `app/routers/admin.py` |

## How it works

### The monitor rule

Every monitor here follows one discipline, and a new one must too:

- **Never a call input.** A monitor imports nothing from `calls/` and no detector, and neither `calls/` nor
  `signals/` imports it. Two read helpers come from `signals/`: the jump scan reads through
  `signals.base.PointInTimeData`, and the split-basis scan takes its window from `signals.horizons`. It
  cannot fire, arm, veto or grade. Its output rides the run result, the artifact, the
  printed report, the health page and Admin, never the CallCard. Why: a day-varying card field would flap
  `record_if_changed` and break the pass's idempotency.
- **Pure judgment.** The judgment takes the as-of and the facts as parameters; the facts are read by the
  ingest or by one read-only query. Time is never ambient.
- **Fail-open for the pass, loud for the steward.** Each monitor runs on its own connection; a fault becomes
  an `error` on its block and a loud report line, and the pass goes on. Admin draws the fault for the
  split-basis scan, missing closes, the tape cross-check, the rename probe, the auto-adopt and the successor-CIK scan
  on their own panels, and for the call-off check, the jump scan, the Form 4/A sweep and scan, the held-row scan and
  the Massive.com reference read on Nightly issues (`failed_steps`). The items those last panels list stay visible
  too, because the panels read their tables live.
- **Page once.** Each monitor pages only what is new since the previous evaluated pass, read from the carried
  artifacts (`cron_run_log.carried_inventory`). A known item is one quiet line. A pass covers a thesis
  unless a `--catch-up` skipped it or its whole ingest raised (`thesis_covered`); a call step that failed after
  the ingest still counts. An uncovered thesis keeps its items from the last pass that covered it, so neither
  case re-pages or silences anything.
- **Nothing on `--no-live`.** A cache-only pass makes no monitor fetch and is never a baseline.

### The monitors

| Monitor | Module | Flags | Loudness |
|---|---|---|---|
| Name errors | `pipeline/name_errors.py` | Each name's failed ingest leg, one row per name and leg | Newly failing names page; every one still failing stays on Admin, Issues, Failing fetches ([ADMIN](ADMIN.md)) |
| Stale feeds | `pipeline/tape_health.py`, `domain/feed_kinds.py` | A price tape `tape_stale_days` behind the as-of; an ETF sleeve's fund-shares sample `fund_shares_stale_days` behind | Newly stale pages once |
| Stopped-tape classes | `tape_health.classify_stop`, `ingest/edgar/form25.py` | A stale price tape is closed, renamed, unpriceable or a plain feed gap | Closed is quiet; the others are loud until repaired |
| Expected price misses | `pipeline/price_feed.py` | A vendor 404 on a name classified closed or acknowledged unpriceable | Quiet; removed from the name's errors |
| Rename probe and auto-adopt | `pipeline/rename_probe.py` (`run_rename_probe`, `run_auto_adopt`) | A splice-verified successor symbol for each renamed tape, and a same-class fresh one for an unpriceable name; adopts only for a name the company-list refresh pinned | Recommendation on Admin; one quiet line; a failed adoption is loud on Admin, never paged |
| Successor CIK | `pipeline/successor_cik.py`, `ingest/edgar/succession.py` | A member whose company now files under a new CIK; a successor issuer whose predecessor's CIK is not linked (with the recommended predecessor, or none), quiet when its report is old or its history is on its own CIK, wrong direction after its own Form 15 or 25 unless it kept reporting under a listed ticker | New owed ones page once; quiet ones are one line |
| Split-basis defects | `pipeline/split_basis.py` | A stored tape that mixes two split bases (island, cliff, flap); a flap no reader sees is settled and named, never a defect | New ones page once |
| Split-shaped jumps | `pipeline/split_jumps.py` | A jump the split-night hold released with no split listed | Admin Splits panel and one quiet line; never a page |
| Missing closes | `pipeline/missing_closes.py` | A company with no close for the night's session; a night short of closes (more than `SHORT_NIGHT_SHARE`, 10%, of the judged companies have none) | Quiet on a normal night. One company: loud on Admin once still missing after the next session's pass. A short night: loud the same night in the cron log, Nightly issues and the Cron health verdict. Never a page |
| Tape cross-check | `pipeline/tape_crosscheck.py`, `ingest/massive_bars.py` | What Yahoo answered for tonight against Massive.com's raw bars; a stale price row whose symbol traded tonight; the earlier findings, re-checked | One quiet line, one line per stale row that traded, one naming the earlier findings still open; never a page. Admin, Record freshness: counts over a list, one quiet line when it found nothing |
| Stale-row reference | `pipeline/massive_evidence.py`, `ingest/massive_reference.py` | What Massive.com says of an open stale price row's symbol | Evidence on the row, drawn on Admin; one quiet line; never a page |
| Form 4/A inventory | `pipeline/insider_amendment_scan.py` | Amendments owed a steward decision; amendments the system applied | New owed items page, named; system applications are one quiet count |
| Held insider rows | `pipeline/insider_hold_scan.py` | Rows held for an impossible transaction date, by bucket | New rows the read does not count page; the rest are quiet |
| SEC freshness | `pipeline/edgar_coverage.py` | Fewer than `freeze_completed_floor` of the EDGAR-eligible companies got a completed SEC fetch | Pages (the freeze alarm) |
| Skipped filings | `pipeline/ingest_skips.py`, `skips/kinds.py` | Filings a leg skipped, by kind, diffed against the thesis's last covering pass | A new skip prints its accession; a known one is counted. Admin's Skipped filings card lists every one; a new loss adds a Nightly issues line; never a page |
| Timings | `pipeline/pass_timings.py`, `ingest/instrument.py` | Where the pass spent its time, requests and memory, by leg and thesis | The `timings` block and one report line |

What the Form 4/A inventory owes the steward, and how the hold buckets are read: [FILINGS](FILINGS.md). How a
split-shaped jump is held on the card: [CALL_LOGIC](CALL_LOGIC.md).

#### Stopped price tapes

A tape whose vendor series stops returns zero new bars and no error, which reads like a market holiday, so
only the recency rule can see it. A stale tape is classified on read from the submissions the ingest already
cached (`classify_stop`, nothing persisted):

- **Closed** (quiet): a SEC delisting form filed within the `tape_closed_before_days` and
  `tape_closed_after_days` window around the last bar, on or before the as-of, and EDGAR lists no other ticker
  for the company. A Form 25 counts only when it removed this class of security; one naming warrants, units,
  rights, notes or preferred is passed over. An unreadable class still counts and prints a warning.
- **Renamed** (loud): EDGAR's current tickers hold neither the master `ticker` nor `price_symbol`. The rename
  probe fetches each candidate once into a throwaway cache and splices it against the stored tape; it is
  verified only on enough shared closes at a ratio near 1, which rejects another class such as warrants. The
  probe writes nothing.
- **Unpriceable** (loud): no stored bar ever, neither closed nor renamed. When EDGAR lists another symbol for
  it, the same probe fetches each once and marks its class by convention (an EDGAR name ending /ADR; the OTC
  fifth letter, Y an ADR, F a foreign ordinary). Only a same-class candidate with a fresh tape is recommended.
  When EDGAR lists no symbol and the company filed a Form 15, the row carries that filing and the 8-K events
  of the 45 days before it (items 1.03, 2.01, 3.03 or 5.01, or an 8-K15D5), worded only with SEC's item titles.
  The row stays loud; removing the name in the basket editor is the recommended action.
- Otherwise a **stale** repair row.

The repair is the steward's, because an automatic rename-follower could file another company's tape under a
member, which is worse than a visible gap. One narrow exception: the weekly company-list refresh pins a renamed
name to its old ticker, and the nightly adopts SEC's new ticker only on an exact splice
([DATA_SOURCES](DATA_SOURCES.md), the company list). A price-leg 404 on a closed or acknowledged name is
expected (`ExpectedPriceMiss`): it leaves the name's errors so `ingest_fresh` stays meaningful, and stays one
quiet line. The fetch still runs for those names, so a relisted name or a vendor that starts serving is
noticed. A renamed name not yet adopted, an unacknowledged unpriceable name and every non-404 failure stay
loud.

#### Missing closes

The market calendar (`domain/trading_days`) decides whether a night is judged: every scheduled session whose closes
were settled at the run is, with or without a SPY or IWM close, because a vendor outage empties those too. A
holiday, a weekend and a run before `price_settle_time` are not judged, and the quiet line says which.

A short night's line reads "Closing prices missing: 996 of 1780 companies had no close for Dec 17 at the night's
run, so that night's calls used the prior close for them". It makes the verdict `unhealthy` and marks the run row,
and stands until a pass judges a later session or a full pass for the same session finds the closes. A catch-up
does not clear it, because the calls it skips stay on the prior close. A catch-up's own count is out of the night's
companies, not the few it walked.

A close the price leg took from Massive.com because Yahoo had none is stored, so it is not missing. The check counts
those companies from `price_bar_fill` and keeps them on the block (`filled`), an earlier pass's for the same session
included. One line under the missing closes says how many of how many and names the first few. Past the same 10% it is
loud in the cron log, on Record freshness and in Nightly issues (`filled_closes`) until a later session is judged; the
verdict and the run row stay as they are, because the calls used that night's close.

The quiet line also names a benchmark (SPY, IWM) with no close for the session, or whose close came from Massive.com
("the SPY and IWM close came from Massive.com, because Yahoo had none"). A missing one carries its reason, "SPY had none (Massive.com's file shows no trade)": a fixed
phrase (`BENCHMARK_WHY`) for the code on the block (`benchmark_reasons`), never a fault's text. It is never loud: no call reads a benchmark.

Judged leaves out companies on a stale tape, still onboarding, or with no stored bar (`excluded` on the block). A
vendor outage long enough to age tapes past `tape_stale_days` moves its companies out of the count and onto the
stale-feed page.

#### The tape cross-check

One Massive.com request a night: the grouped raw bars of the as-of session (`ingest/massive_bars.py`, cached
compact per session, paced on the shared Massive.com limiter), fetched before the per-thesis loop and judged
after it. A file with no bars is never cached, and on a scheduled session it is a failed read; only a day the
market was closed, run by hand, reads as one with no bars. The judged set is the missing-close check's. Each
company's session is judged on what Yahoo itself answered that night, never on a close the price fill took from the
same file:

| Class | Massive.com | Yahoo |
|---|---|---|
| agree (`agree`) | traded | its close agrees |
| checked by its last price (`by_quote`) | traded | no close; the last price in the same answer traded that day and agrees |
| `disagree` | traded | its close, or that last price, disagrees |
| one source (`one_source`) | traded | no close, and no last price from that day |
| `no_trade` | no trade or no row | a close (a halt placeholder, or a symbol Massive.com writes differently, as it writes preferreds) |
| neither (`no_close`) | no trade or no row | no close |
| `unmapped` | no symbol to look up | not judged |

- Yahoo's word is the close it served this pass, else the stored close when Yahoo wrote it, else the last price
  (`regularMarketPrice`, `regularMarketTime`). The price leg carries them to the check (`VendorAnswer`) and stores
  nothing from them. The last price counts at any hour of the session's market date, because a thin name's last trade
  can be hours before the close; one from another day never counts.
- Two prices disagree when they are more than `tape_crosscheck_tolerance` apart in log terms and more than a cent.
  `split_shaped`: the ratio sits near a listed split's factor.
- Beside its class, a company Massive.com traded with nothing stored is a `vendor_gap`.
- A company whose row in the file could not be read is counted (`massive_unreadable`), and so is a last price from
  Yahoo that could not be (`quote_unreadable`).

A stale price row whose symbol traded tonight gets its own line, "a vendor gap, not a rename", naming the split on the
list after its edge: Yahoo nulls sessions around some splits (SNDK, SCNI), so the stale advice to look for a rename is
wrong there.

With no key, `ALPHADECK_TAPE_CROSSCHECK=false`, a session Massive.com has not served yet (a 403) or a failed read, the
block carries the status, the line says the check is off or the night was not checked, and nothing is judged. The switch
turns off the check, not the file, which is still read while the price fill is on. The check never writes the tape; the
price leg's fill does, from the same grouped day ([INGEST](INGEST.md)). One quiet line gives the count per class,
leaving out a class with none. Admin shows it with the newest finished live pass's findings and the earlier ones still open
([ADMIN](ADMIN.md), "Record freshness").

A `disagree`, a `vendor_gap` or a stopped tape that traded stays open until our stored close for the night it was
found agrees with the Massive.com close read that night, or until its company is on no card (SPY and IWM, priced on no
card, stay followed): the run record then lists it under `tape_crosscheck.left`. Every live pass, one with no grouped day included, re-checks
the open findings and writes the ones still true to the artifact's `tape_crosscheck.carried`, the next pass's list
(`open_findings`, `recheck`). The re-check makes no Massive.com request:

- It compares with the as-traded close kept from that night, put on the split list's current scale. The next pass reads
  that session's file again ([INGEST](INGEST.md), "Reading the previous session again") and, where the close changed,
  judges the finding on the new one. The row then says what Massive.com first said (`first_raw`), and the run record counts
  the findings judged again and those that closed. A revision after that second read is not seen.
- The re-read never settles a finding on a bar that is itself Massive.com's: the stored bar follows the same file, so
  the two always agree. Such a finding stays open, showing the updated close beside Yahoo's last price, unless Yahoo's own
  close is recorded beside the bar. Yahoo's close, stored or recorded, is always what is judged; its last price is judged
  again only while no close is stored for the session.
- A session that agreed on its own night is not judged again when its close changes.
- A disagreement found by Yahoo's last price stays until Yahoo's own close is stored and agrees; the fill's close, which
  is Massive.com's, never settles it.
- While Massive.com's bars are protected ([INGEST](INGEST.md), "Protecting a Massive.com bar"), Yahoo's newest
  recorded close is judged against the Massive.com close recorded beside it, both on one scale, and one that disagrees joins the list even if no earlier night found it.
- A close that arrives wrong turns a `vendor_gap` into a `disagree`. A stopped tape is one finding, under its first
  night; if the tape resumes without filling that night it becomes a `vendor_gap`.
- A finding stays when its company leaves every basket, and no click closes it. A failed re-check keeps every finding
  and says so (`carried_error`). One finding whose stored row cannot be read is no longer followed: that pass counts
  it (`carried_unreadable`), prints one line, and Admin shows the count until the next pass.
- `no_trade` and `unmapped` rows are not carried: neither says a stored close is wrong, and a company with no symbol
  is named again each night it is judged.

#### Massive.com's word on a stale row

Each open stale price row (closed rows excluded) carries `massive_ref`: whether Massive.com lists its symbol,
`active`, its `type` code and delisting date from the ticker overview (`/v3/reference/tickers/{T}`), and
`traded_on` from tonight's grouped day (no request). The overview is read once per row an earlier pass did not
read, at most `massive_reference_max_names` (5) a night, newest stale first, cached per symbol and market day;
the next pass carries the read from the artifact. Evidence, never a class: OTC warrants (ACLEW), a delisting
(INDV) or a vendor gap (SNDK) leave each row in its list. A failed read stops the night's reads; the rest wait.
Admin draws it on every open stale row that has a read: under a plain stopped tape in the Overview's stopped feeds,
and in the evidence fold of a renamed or never-priced row in Price feed repairs. `GET /admin/status` and the steward
MCP carry it too. No row moves lists because of it. The cross-check's line also names each stopped tape that traded.

#### Known feed limitations

A vendor that serves one bar per pull for a name (no history) gives the price leg no overlap to restate, so a
provisional close is never corrected and a missed night is a permanent hole. The steward can mark such a feed
as a known limitation: an append-only `price_feed_ack` row with `action = 'limited_history'` (migration 0056),
a required reason, and the one vendor pull that evidenced it. The endpoint refuses a feed that returns no bars
or more than a handful. It is a separate action value because every quieting reader selects
`action = 'acknowledge'`, so a limitation can never make a stale row quiet or excuse a 404. Only two readers
note it: the named-bar repair (`pipeline/repair_benchmark_bars.py`) labels an unrepairable bar as a known
limitation, and the Cockpit name panel shows a quiet "price history limited" note (display only).

OTC closes often arrive a night late: at `RUN_AT` the vendor's candle for the day can carry a null close,
which the parser skips, and the next pull gets it. The missing-close monitor marks a company the master lists
on the OTC venue "OTC · known issue" instead of the usual-late marker. Logged, not fixed.

### The self-audit

At the end of a pass, after the loop has committed, `pipeline/self_audit.py` runs `DEFAULT_CHECKS`. Each
returns ok, failed or not applicable; not applicable is never read as a pass. A failed check pages
(`HealthEvent.audit_failed`) and Admin re-reads the list from the artifact:

| Check | Holds when |
|---|---|
| `on_time_rows` | Every thesis on the night's roster has a non-reconstructed `calls` row for the as-of recorded at or after `RUN_AT`. It counts the table, never the pass's own results (`night_coverage`) |
| `code_sha_known` | The pass's `code_sha` is known |
| `every_thesis_finished` | Every thesis the pass started reached its outcome, appended or unchanged; a `--no-live` withhold counts as finished |
| `split_defects_flagged` | The split-basis scan ran. It reports the defect count and fails only when the scan could not run |
| `no_unsettled_bars` | No `fact_price_eod` row for day d was recorded before d's settle instant, judged over the rows recorded since the previous judging pass |
| `splits_applied` | Every split in force on the list is applied to its stored tape. A recent unapplied split (never applied, or undone by a vendor revert) fails; an older one is the repair backlog, named and passed. Each name carries its own command, `python -m pipeline.repair_split_basis --ticker X` (dry run, then `--apply`). A split the tape cannot judge is named "not verified". A confirmed split whose first-served price stepped by its factor on no session within `STEP_WINDOW_SESSIONS` of its first session, and moved under halfway to it across them (`domain.splits.bracket`), fails, named (`self_audit.stepped`); one that stepped a few sessions away is named and passes; one whose window has not closed, or whose history was loaded after it, is "cannot check", never "applied". The price leg never leaves one half-applied: a pass that cannot put every pre-split bar on one scale writes none of them and names the company in the pass summary and the artifact's `split_reads` ([INGEST](INGEST.md), "The price write path", step 6), so this check keeps failing until the repair |

A new check is a pure `check_x(ctx: AuditContext) -> AuditResult` appended to `DEFAULT_CHECKS`.

### The health page

`assess_health` (`pipeline/daily.py`) builds one `HealthEvent` per pass (`notify/__init__.py`); a healthy pass
sends nothing. It goes to the env notifier, never a workspace's webhook. Two classes:

| Class | What | Admin verdict |
|---|---|---|
| Alarm | The pass crashed; SEC data froze (zero completed EDGAR fetches, or below the ratio floor); a total ingest failure withheld a call; a thesis errored; the benchmark refresh failed; a self-audit check failed | `unhealthy` |
| Benign | A `--no-live` withhold; newly failing names; newly stale feeds; new split-basis defects; new split call-offs; new successor CIKs; new owed Form 4/As; new held insider rows; companies failing the fundamentals refresh two nights running; theses whose refresh step newly failed; companyfacts newly missing | Unchanged: the run did its job and a feed needs a repair |

The fundamentals refresh item is saved on the artifact like the others, so the Admin run row re-derives it as a
benign `problems` line. A company pages on the pass where it has failed on two listed as-of dates running (the
walk below), so a one-night timeout or a same-night retry never pages and a chronic failure pages once. A thesis
whose whole step raised pages as a count, never a name, the first pass it happens. A company that refreshed
clean on its previous listed as-of and 404s tonight pages once as "companyfacts newly missing" (an outage 404, a
changed CIK) and carries the `fundamentals_newly_missing` flag while it stays a 404. The row also counts the night's
failures as new and known (`fundamentals_refresh`).

Alarms come first on the page. The freeze verdict reads completed fetches (a 2xx body,
`EdgarClient.live_completed`) per company across the pass, because each thesis has its own client and a
company fetched minutes earlier is a cache hit for the next thesis. A company another writer held, or with no
CIK, is not eligible. A pass that dies outside the per-thesis isolation sends a crash page (`run_daily_pass`; `main` pages
only when taking the lock fails for another reason than a running pass) and leaves its start artifact. A missing pass is the sidecar heartbeat's to catch ([CRON_SIDECAR](CRON_SIDECAR.md)).

### Where the steward sees each issue

A page or a log line is a notice; the Admin page is where each issue stays visible while it is true. Nightly
issues is the block on Overview, Cron health ([ADMIN](ADMIN.md), "Cron health"); Issues is its own tab
([ADMIN](ADMIN.md), "Issues").

| Issue | Where it stays visible |
|---|---|
| A passenger leg failed (raised or item errors) | Nightly issues, with passes running; the run row |
| Massive.com's split list failed or was read in part, or the check for canceled splits failed | Nightly issues (`failed_steps`), with passes running, until a later pass runs it clean |
| The jump scan, the Form 4/A sweep or scan, the held-row scan or the Massive.com reference read failed | Nightly issues (`failed_steps`), with passes running and what that night lost, until a later pass runs it clean |
| A catch-up could not read which theses were already recorded, so it ran every one | Nightly issues (`failed_steps`), while that catch-up is the newest pass |
| Part of a run's record, or the non-session record, could not be written | Issues, Last 7 days (the issue log, `run_record_not_saved`), by part and reason |
| The company-list refresh could not refresh the fund list or keep SEC's file | Overview, the company-list line, loud, until the next refresh |
| The late steps did not finish on the newest pass (past `cron_run_timeout_s` from its start) | Nightly issues |
| A thesis's whole fundamentals step failed | Nightly issues (a count and the as-of); the run row |
| The fundamentals refresh check did not run | Nightly issues, since which as-of |
| A company's fundamentals refresh failed | `fundamentals_refresh_failed` flag; Nightly issues lists it |
| A company's fundamentals refresh was skipped: another job held the company | `fundamentals_refresh_skipped` flag; Nightly issues lists it, with who held it; never a page |
| A company's companyfacts newly 404 after a clean read, or with stored fundamentals | `fundamentals_newly_missing` flag; Nightly issues lists it |
| The same, for a company the steward decided gone (a standing permanent Stale companies reason) | No flag; the quiet line, with "decided: <reason>"; a reopen brings the flag back |
| A company has no SEC companyfacts at all | One quiet line beside Nightly issues (a fact, not an alarm) |
| `ALPHADECK_CRON_AT` is not a valid `HH:MM` (the sidecar runs at 22:30) | Nightly issues |
| A catch-up or scheduled-shape run met a non-session date (exit 4) | Nightly issues, seven days, naming sidecar or person (`data/cron_non_session.json`) |
| A Form 4 or a trade in it, the date of the amendment a 4/A replaces, a 13D/G filer or stake, a filing's date, a company's SEC filing list or a SPAC 8-K's item codes could not be read, a fund's share count came from a backup source, Yahoo sent a close of zero or less, a bar's open, high or low could not be right, or a price, a price's split scale, a fourth quarter or a share count could not be settled, new since the pass before (a loss kind) | Nightly issues, one line per kind, linking to Issues, Skipped filings |
| A company's nightly fetch keeps failing (a leg, or the filing index) | Issues, Failing fetches, with passes running, until a pass gets it clean; the first night also on the run row and the page (the filing index aside) |
| Any skipped filing, standing or new, loss or correct skip | Issues, Skipped filings: one line per kind, the list under it |
| A company discovery found has a ticker at SEC and no entry in the shared company list | Issues, Skipped filings, until it has one; loud when the newest discovery run found it first |
| SEC's cached ticker file is missing or unreadable, so those companies could not be told from unlisted filers | Issues, Skipped filings: "Could not check" |
| A data flag's input could not be read | Issues, Skipped filings, one line per kind; "could not read" on the company's own flags |
| More than 10% of the judged companies had no close at the run | Nightly issues; the Cron health verdict; the run row |
| Part of the block could not be read | Nightly issues says so in one line |
| A scheduled step failed, is past its cadence or its status file could not be read (on a stack whose run history shows the cron) | Issues, Open now (`data/cron_steps`) |
| The nightly run's newest record could not be read | A Cron health alarm; one line on each panel read from that run |
| Another job's newest run record could not be read | One line under that job's; Issues, Skipped filings lists the file |
| A job could not save its run record | One line under that job's; Issues, Last 7 days (the issue log) |
| The Cron health verdict or alarms are not quiet, or Nightly issues holds anything | Issues, one Open now line linking to the card |
| A company's change stamp failed after the newest finished pass | Issues, Open now, until a pass finishes |
| A user's newest Slack delivery to their own webhook failed | Issues, Open now, by email |
| A model call failed or was cut short, or its answer could not be read | Issues, Last 7 days (the issue log), by seam |
| The steward's model choice could not be read or used, so the default stood in | Issues, Last 7 days (the issue log), by seam |
| The backend could not record an issue | Issues, Facts: how many since the process started |
| A Slack message that was due did not go, or went without part of itself (an Armed push, a digest or one of its lines, a health or crash page, a SPAC, edition or repeated-failure line, or every workspace's messages) | Issues, Last 7 days (the issue log), by message kind and reason |
| The failure alert itself was not delivered | Issues, Last 7 days, for seven days, with why |
| A step is off or refused; the newest dump on disk; step files with no scheduler | Issues, Facts (records, not issues) |
| The tape cross-check found a disagreement, a missing close or a stopped tape that traded; or could not run | Overview, Record freshness, until the stored close for that night agrees or the company is on no card; a check that could not run, until the next pass |
| An automatic adoption of a renamed company's new symbol failed, or the whole step did | Prices & splits, Price feed repairs, until the next finished pass |
| Massive.com's word on an open stopped tape | The row itself, on Overview or in Price feed repairs, once read |

## Contracts

### The run artifact

Each pass writes `data/cron_runs/<YYYYmmddTHHMMSSZ>.json` (the start instant) (`pipeline/cron_run_log.py`): `running` at start,
`finished` at the end, with every leg's block, the per-thesis results, `audit` and `timings`. A pass killed
before it finishes leaves `running`, or `crashed` when the pass caught its own exception; Admin and the
catch-up guard never read either as a finished night. The artifact is the baseline every monitor diffs
against and the record Admin re-derives its verdict from. It holds counts, ids, tickers and accessions,
never a thesis name or card content.

The fundamentals refresh (step 1b, `pipeline/fundamentals_failures.py`) writes, on a live pass,
`fundamentals_evaluated: true`, `fundamentals_failures` (per company, deduped across theses: security id,
ticker, CIK, the error on one bounded line, `first`, `paged`), `fundamentals_clean` and `fundamentals_absent` (a
404, fresh or cached: no companyfacts, never a failure; a predecessor's 404 only means it adds nothing). A company
another job held, at the refresh or already at the ingest walk before it, is in none of these: when no later thesis
of the pass reached it, it goes on `fundamentals_skipped` (security id, ticker, CIK, `held_by`), which the walk and
the page never read. It saves what paged: `fundamentals_failed_new`,
`fundamentals_thesis_errors_new` and `fundamentals_missing_new` (with `fundamentals_missing_new_ids`). Each thesis entry carries `fundamentals_error` when its whole step raised. The
walk: per company, over the finished live evaluated artifacts newest first, the passes that list it are its
history (failed, clean or absent); one that lists it in none says nothing. The data flag reads the newest listing
(failed = flagged; absent after an earlier clean listing, failures between passed over = newly missing). The skipped
flag reads the newest skip: it ends when a later pass lists the company, and is not raised when another pass of the
same as-of did. The page
reads the two newest distinct as-of dates, the newest pass deciding each; tonight's earlier passes are not history,
and what one of them paged is not paged again. The flags are read from the newest 20 artifacts, so a company dropped
from every basket keeps its flag until its pass leaves that window. A company that is a 404 on every listing there
is newly missing when it has stored `fact_fundamentals` rows (it had companyfacts before the window) and otherwise
counts as having no SEC fundamentals. A stored row does not record the CIK it came from, so a successor whose
history came through a predecessor counts as having rows: a flag beats a silent stale value. The newly-missing flag
can outlast a transient SEC 404 by up to a week: the cached 404 is re-asked on a new filing or the weekly backstop
([DATA_SOURCES](DATA_SOURCES.md), "Cache freshness").

The passenger legs after the artifact (the shell sweep, the SPAC radar, the fund radar, the audit's missing filings,
the data flags' inputs, platform extraction) add a `passenger_failures` block to the finished artifact when one raised or reported item
errors: per leg, whether it raised (with the one-line error), its item error count and the first few item
errors. The Admin run row shows it
on its own field, never as a `problems` line. A first failure never pages. A leg that raised on the previous
finished live pass too sends one plain line to the env webhook, once: the entry records `repeat_paged`, and a leg
that keeps raising sends nothing more until it recovers. A platform-extraction block with `status: error` counts
as the leg failing.

The pass's own steps that failed while it carried on are read by `pipeline/failed_steps.py`: the split sources from
`split_detect` (`polygon`, `called_off_error`), the insider scans from `insider_amendments` (`error`, `sweep_error`)
and `insider_holds` (`error`), and any other step from `failed_steps`, step to one-line error (the catch-up's read of
the theses already recorded, the jump scan, the Massive.com reference read). The insider, jump and reference steps
show only the error's class name (`error_class`), and the last two store only that; the cron log has the full text.
Never a page, never a verdict.

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| The monitors, self-audit, artifact and health page | Machine (the nightly pass) | Run only inside `run_daily_pass` |
| `GET /admin/status`: the cron verdict, freshness, feeds, monitors, missing closes | Steward | `require_super_admin` on the admin router (`app/main.py`); `tests/app/test_auth_gate.py` |
| Price feed repairs: `/admin/price-feed/...` adopt, set-symbol, acknowledge, limited-history, adopt-cik and their undo or revoke | Steward | Same |
| Splits panel: `/admin/splits/...` confirm (a source's or cited values), reject, revoke, restore, jump dismiss and undo | Steward | Same |
| Form 4/A and held-row queues: `/admin/insider-amendments/...`, `/admin/insider-holds/...` | Steward | Same |
| The Cockpit data flag and the "price history limited" note | Any signed-in user, for their workspace's theses | `require_user`; display only |

Every steward decision here is an append-only row with an undo, and the pass applies none of them. The pass
writes two things on its own: the auto-adopt of a pinned rename (`security_master.price_symbol`, through the
Adopt path, with its Undo) and the shell sweep's `security_master` sector.

## Settings

| Knob | Owner | Passed by compose to cron? |
|---|---|---|
| `ALPHADECK_TAPE_STALE_DAYS`, `ALPHADECK_FUND_SHARES_STALE_DAYS` | `domain/settings.py` | No |
| `ALPHADECK_TAPE_CLOSED_BEFORE_DAYS`, `ALPHADECK_TAPE_CLOSED_AFTER_DAYS` | `domain/settings.py` | No |
| `ALPHADECK_FREEZE_COMPLETED_FLOOR` | `domain/settings.py` | No |
| `ALPHADECK_TAPE_CROSSCHECK`, `ALPHADECK_TAPE_CROSSCHECK_TOLERANCE` | `domain/settings.py` | Yes, and to the backend |
| `ALPHADECK_MASSIVE_REFERENCE_MAX_NAMES` | `domain/settings.py` | Yes, and to the backend |
| `ALPHADECK_PREDECESSOR_LINK_RELEVANCE_DAYS` | `domain/settings.py` | Yes, and to the backend |

## Known limits

- The ratio floor pages when a freeze is partial, but a catch-up running right behind a killed pass reads the
  killed pass's fetches as cache hits and can page once. A repeat page, never a silenced freeze.
- A close the vendor never serves while later bars keep arriving stays loud indefinitely, because the tape
  never reads stale. The fix is a decision: a known-limitation mark or an age-out.
- The `--adopt` CLI and the master's finalize self-heal write `price_symbol` without a `price_symbol_change`
  row, so an Admin Undo refuses rather than clobber what they wrote.
- Lone downward cliffs are never flagged as split-basis defects: a crash on heavy volume has the same shape as
  an unadjusted forward split. The flap check and `splits_applied` still catch a listed one.
- After a successor CIK is adopted, the card's filing links are built from the current CIK
  (`schemas_api.edgar_url`), so an older filing's link names the successor's CIK. EDGAR resolves the filing by
  accession whatever the CIK segment, so the link works; only the segment is wrong. A Form 4 row's link names
  its own issuer CIK, so a linked predecessor's Form 4 links to the predecessor.
- A predecessor link is recommended only when a sibling master row holds the member's ticker on a CIK SEC's
  map no longer lists. A company the master never held under its old CIK reads "predecessor unknown", and the
  steward types the CIK. Which rows to link: [SUCCESSION](SUCCESSION.md).
- The predecessor relevance rules read only EDGAR's `recent` list. A filer with older pages whose list starts after
  its succession report stays loud (never guessed quiet). An exit form (Form 15 or 25) stops marking a row wrong
  direction only when the CIK filed a periodic report (no amendment) strictly after its newest exit form and its
  own submissions still list a ticker: a holding-company reorganization or redomicile that keeps the CIK retires
  the old shares, warrants or notes there while the company keeps reporting. An exit too fresh for the next report
  (a move between exchanges included) stays wrong direction and loud until that report is filed. A delisted company
  that keeps an OTC symbol and keeps reporting also stands the flag down: it is still a reporting company.

## Related

[FEED_LOOP](FEED_LOOP.md), [INGEST](INGEST.md), [CRON_SIDECAR](CRON_SIDECAR.md), [ADMIN](ADMIN.md),
[FILINGS](FILINGS.md), [DATA_SOURCES](DATA_SOURCES.md), [INVARIANTS](INVARIANTS.md).
