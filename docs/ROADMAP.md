# Roadmap

What is open: a decision waiting on the operator, defects that are known and unfixed, work not yet built, and what
is deliberately not planned. It also holds the one statement of how far to trust the calls. Behavior lives in the
owner docs; history lives in git and `backend/domain/rule_log.py`. An idea nobody has committed to is not listed
(`git log -p -- docs/ROADMAP.md` holds the earlier backlog). One line per item, with its owner.

## Trust state

> No dial has been fitted to outcomes. Defaults are priors; the one tuning pass changed nothing; pre-registered
> backtests promoted nothing; the forward record has accrued since 2026-07-10. The nightly pass feeding itself is
> a data loop, not forward validation. Setup strength (wire field `confidence`) is experimental and not a
> probability until matured Scoreboard outcomes support calibration. The Scoreboard's `n >= 10` gate only stops a
> tiny sample being over-read; passing it is not evidence.

The verdict of each pass is in `docs/archive/BACKTEST_PASSES.md`. How a dial may change:
[CALL_LOGIC](CALL_LOGIC.md), "Changing a rule or a dial". The gate: [SCOREBOARD](SCOREBOARD.md), "Setup strength
and the n >= 10 gate". Other docs link here and do not restate it.

## Open decision

- **`revenue_accel_key`.** The dormant dial would move the revenue re-acceleration screen between Key 1 and Key 2.
  A recorded `TriggerRef` carries no key and no catalyst `type`, so a past trigger's key is read from today's
  config: the Trigger Log follows the dial, while Ticker Lookup and Hot Board read the kind sets and ignore it.
  Decide before anyone flips it: record the key on the card (a `CallCard` change with a rule-log entry; every card
  holding a catalyst trigger re-records) or give those pages the config in force each night.
  [CALL_LOGIC](CALL_LOGIC.md), section 1.

- **The stored business-type re-tag.** Nothing writes `security_master.business_type`, and prod held no stored re-tag
  on 2027-01-01. Remove the read path, the `business_type_override` field and the "your tag" label (a contract
  change), or keep them. [Business-type taxonomy](../backend/securities/business_type/README.md).

## Known defects

Call logic ([CALL_LOGIC](CALL_LOGIC.md), "Known limits"):

- A company in several links counts once per link. Only the lists repeat today, but raising
  `warming_min_entry_triggers` above 1 would let one trigger in two links warm a card. The fix (dedupe by
  `security_id` at the seam) re-records cards.
- A held name moved into a silent link stays Managing, but its own triggers and risks no longer reach the card.
  Whether to exempt it is open.

Access and safety:

- `GET .../extract` charges the daily allowance, so another site can spend a signed-in user's units by navigation
  ([AUTH](AUTH.md), "The cookie and CSRF"). Make it POST.
- Four repair CLIs (`backfill_accepted`, `backfill_aff10b5_1`, `repair_activist_misattribution`,
  `repair_adr_insider_misattribution` in `backend/pipeline/`) say in `--database-url` help that the default is "the
  dev default". It is prod (`db/session.py`).
- The database refuses `UPDATE` on `calls`, `call_annotation` and the `edition*` tables but not `DELETE`; that
  nothing deletes from them rests on review ([INVARIANTS](INVARIANTS.md), "Known gaps").

Records and deploys:

- `/backtest` labels every run "public clock" while `backtest.run` defaults to the record clock
  ([BACKTEST](BACKTEST.md), "Known limits"). Default the CLI to public, or make the label follow the run.
- `editions.run publish` takes no editions lock, so `deploy.sh` cannot see one running
  ([OPERATIONS](OPERATIONS.md), [EDITIONS](EDITIONS.md)).
- `pipeline.run` appends a `calls` row outside the call-of-record lock, with no `reconstructed` mark, and accepts a
  past date ([FEED_LOOP](FEED_LOOP.md), "Known gaps"). Decide whether the CLI should write at all.
- Market Map is not in `warm_dashboards.PAGES`, so its first read after each nightly is cold
  ([market-map](dashboards/market-map.md)).

Admin ([ADMIN](ADMIN.md)):

- Price feed repairs names a card in another user's workspace and offers "Remove from basket", which opens the
  steward's own Build Studio. A steward with no cards lands on the new-thesis wizard, so the hint's steps (open the
  card, Chain & Basket, Retire) cannot be followed from there. Decide what the row offers for a card the steward does
  not own.

Foreign filers (display wording only: the flag is never a call input, and the Form 4 ingest skips no one by filer form):

- The screens and `backend/securities/filer_coverage.py` say a 20-F or 40-F filer files no Form 3, 4 or 5, so its
  insider read is "structurally unavailable, not quiet". Since 2026-03-18 directors and officers of a foreign private
  issuer with a registered equity class report under Section 16(a); ten-percent holders do not. An SEC order of
  2026-03-05 exempts, on conditions, issuers organized in Canada, Chile, the EEA, Korea, Switzerland and the UK. So
  for an issuer organized elsewhere "no Form 4" may be quiet, not unavailable. Checked on 2027-01-01 against an SEC
  fact sheet and law-firm summaries, not the rule text.
  Owed: the operator's rule for what the screens say, by jurisdiction and date, confirmed against the SEC's rule text
  and order; then every place that makes the claim: `filer_coverage.py` and a comment in `backend/app/schemas_api.py`;
  in `frontend/src/`, `workbench/format.ts`, `cockpit/DisplaySignalsSection.tsx`, `components/CallCard.tsx` and
  `dashboards/insider-tracker/trackerView.ts`; and `docs/dashboards/insider-tracker.md`. The company drawer's missing
  note for a foreign filer with no indicators waits on this.

## Open work

Operations ([OPERATIONS](OPERATIONS.md), [SECURITY](SECURITY.md)):

- **The server move.** Prod runs as the local Compose stack on the operator's machine. A move needs TLS in front
  (hosted `/mcp` and OAuth need an https origin off localhost), the Content-Security-Policy enforced (it is
  report-only), port 8000 unpublished and `set_real_ip_from` set in nginx.
- A durable fix for the 502 after a backend recreate: an nginx `resolver` with a variable `proxy_pass`. Today
  `deploy.sh` restarts the frontend.
- The operator removes the `v1-pre-v2` image tags and the V1 dumps. This is safe because V2 is approved and will not
  be rolled back.
- The operator clears the old test databases from prod's server with `python -m db.drop_test_dbs --prod-server`, once
  every live branch has main (an older commit still makes them there). Then retire that flag.
- Retire or keep the sig stack, which duplicates what a fork does and has no branch of its own.

Scoring and calls:

- Setup strength that fades with a conviction's age. The give-back after a signal's peak is a shape problem, not a
  liveness dial ([CALL_LOGIC](CALL_LOGIC.md), section 7).
- Run or retire the registered 52-week and laggard session ladders (`backend/backtest/overlays/`), and measure
  `catalyst_max_horizon_days`, which no pass has tested ([BACKTEST](BACKTEST.md)).
- A new workspace's Edition 1 is published by hand; decide whether to automate it ([EDITIONS](EDITIONS.md)).
- Signal and filing gaps are listed where the code lives, for example the DOE loans award group is not queried,
  large fund or affiliate code-P blocks count as insider buys, a joint 13D filing stores its lead filer only, and a
  spouse's duplicate Form 4 row is not collapsed ([DETECTORS](DETECTORS.md), [FILINGS](FILINGS.md), "Known limits").

Indicators ([INDICATORS](INDICATORS.md), "Not built"):

- The Scoreboard and company-drawer charts read `price-window`: the newest stored version of each bar, with no
  split view-scale, so at a past as-of they can differ from the Ticker Lookup chart. Move them to the
  point-in-time read.
- Notes that pair a fact with a tape event, and the outcome study of indicator events.
- A combined rating; custom numbers on cross-name pages (the Board and Cross Radar stay on defaults).
- Detectors on the kernel: each needs `indicators` in the editions fingerprint sources first.

Upkeep:

- Frontend toolchain majors: the `npm audit` findings left after the non-major fixes (a separate PR), in build and
  test tools. The upgrade changes the production bundler, so it needs a dev preview and a check of Node 20
  ([image](../frontend/Dockerfile), [CI](../.github/workflows/ci.yml)).
- Styles of the removed company rail that look unused (`ddcard`, `dd-head`, `dd-segctl`, `dd-seg-opt`,
  `dd-seg-silent` in `frontend/src/index.css`): check each and remove the dead ones.
- The two-reader acceptance test for the 18 charts stamped on a mechanical check (the files of commit `5afdc9db`)
  ([flowcharts](flowcharts/README.md), "Re-verify a chart").
- Decide which one-off repair CLIs are spent and can go with their tests ([CLI](CLI.md)).
- The `stack-recovery` skill should say to wrap its probes in a timeout: when Docker's engine is wedged, a `docker`
  command can hang for minutes instead of failing ([skill](../.agents/skills/stack-recovery/SKILL.md)).
- `GET /admin/status` took 7 to 9 seconds on prod on 2027-01-01, and on a full page load every Admin tab shows
  "Reading the run record…" until it answers. There is no earlier timing to compare it with ([ADMIN](ADMIN.md)).

Every other doc's "Known limits" lists its own residuals. Vendors looked at and not used: FINRA short interest,
on-chain data, Stooq and Tiingo prices, paid borrow and options data ([DATA_SOURCES](DATA_SOURCES.md)).

## Not planned

- Trade execution, brokerage writes, position sizing and portfolio-risk management: the firm's systems own them
  ([INVARIANTS](INVARIANTS.md), 5).
- Not built and not scheduled, but not ruled out (propose them like any other work): intraday or streaming data,
  options-gamma and paid borrow-data signals, crypto, commodities and prediction markets, a separate graph
  database, teams or shared workspaces, user-login SSO and impersonation. A private workspace per user is built
  ([AUTH](AUTH.md), [TENANT_SCOPES](TENANT_SCOPES.md)), and so is OAuth sign-in for agent connectors
  ([CONNECTORS](CONNECTORS.md)).
- **Row-level security.** Not planned. Tenant isolation is the scope map and its tests; a raw query that names the
  wrong tenant would leak ([TENANT_SCOPES](TENANT_SCOPES.md), "Known limits").
