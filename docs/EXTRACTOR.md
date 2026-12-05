# Extractor

The extractor reads a company's SEC filings and returns one candidate per scoring fact: the share count, cash and
burn, and purity. Each candidate carries a tier, the flags it observed, a note on how it was read, and the filing
passages behind it. It is deterministic and decides nothing; the machine writer, the steward or the user decides what
is stored. Read this before changing
`ingest/edgar/extract.py`, the annual modules, what counts as cash, or a flag. What happens to a
share count or cash candidate: [PLATFORM_VALUES](PLATFORM_VALUES.md).

## Code

| Piece | Module |
|---|---|
| The candidate model: `Tier`, `ExtractedFact` (every flag listed in its comments), `LocatedPassage`, `ExtractionResult` | `domain/extraction.py` |
| Routing and the periodic (10-Q/10-K) path: `extract_with_annual_fallback`, `extract_for_security`, `extract_facts`; the user's entry `extract_purity_for_security` | `ingest/edgar/extract.py` |
| Annual cover shares (20-F, 40-F); each count's date; a newer tagged 6-K | `ingest/edgar/annual_shares.py`, `cover_dates.py`, `interim_6k.py` |
| The age limit | `ingest/edgar/share_age.py` |
| Annual statements cash and burn; the annual entry `annual_facts_for_security` | `ingest/edgar/annual_runway.py` |
| Where annual statements come from | `ingest/edgar/statement_sources.py` |
| The year-to-date pace | `domain/burn_pace.py` |
| Dials | `ExtractorConfig` in `domain/config.py` |
| Model seams (prompts in `llm/prompts/`) | `llm/flag_explanation.py`, `llm/purity_estimate.py` |
| Screens | user: `frontend/src/workbench/FactsPanel.tsx`; steward: `frontend/src/admin/CompanyFacts.tsx` |

## Rules on every path

- **A candidate or estimate is never a fact row**: the as-of read feeds the detectors with no ratifier filter
  ([invariant 3](INVARIANTS.md#3-the-model-augments-it-never-sources-a-number-or-a-firing)).
- **It locates; it never invents.** A value is a filed number or a sum of filed numbers of one date. A gap is never
  filled by subtraction, and a check line is never an addend.
- **Missing is not zero.** A missing input is its own flag with no value; a missing component is said missing in the
  note, never "$0.0M".
- **One observed condition, one flag.** A flag marks an exception that needs judgment; composition (a derived
  quarter, the tags that make up cash) rides the note. A flag true of almost every filer carries no information.
- **Fail closed, on the conservative side.** No exact match means no value, never a looser fallback; between two
  plausible sources it withholds. Understated cash reads a shorter runway, never a longer one.

## Callers

| Caller | Who | Entry | Gets |
|---|---|---|---|
| Background extraction, Extract now (`platform_values.extraction.extract_one`) | machine; steward | `extract_with_annual_fallback(..., values_only=True)` | every candidate; purity from the values filing (unused) |
| `GET /workbench/securities/{id}/extract` | steward | `extract_with_annual_fallback` | every candidate, both paths |
| the same route, and the `get_extract` agent tool on a user's token | plain user | `extract_purity_for_security` | purity only |

A plain user's extract reads one document (the latest 10-K, else 10-Q); an annual filer answers
`purity-not-covered` (`tests/ingest/test_extract_purity.py`).

## Routing: which path, which filing

- **The path** (`_takes_annual_path`): the latest 10-Q, 10-K, 20-F and 40-F are compared by when each became public.
  A 20-F or 40-F newest, or no 10-Q or 10-K at all, takes the annual path; otherwise, ties included, the periodic
  path. Forms match exactly: an amendment, 8-K or 6-K never decides. Why: a company that moved to 20-Fs once had its
  20-F numbers applied as AUTO under an old 10-Q's link.
- **The values filing** (`_newer`): the share count and cash and burn cite the newer of the latest 10-Q and 10-K by
  public time (trusted acceptance, else the end of the filing date; never the period of report), so link, period and
  passages belong to the filing whose numbers companyfacts serves. A tie keeps the 10-Q. Purity prefers the 10-K's
  segment note (`tests/ingest/test_extract_newest_filing.py`).
- Each document is read once, only when a role needs it; `values_only` never reads a second one.
- A candidate's `event_date` is the value's own valid time (the cover's as-of date, the burn period's end), never the
  filing date. When it became public is `db/public_clock.py`'s rule.
- **Empty results say which nothing**: `empty_reason` is `no-annual-filing` (nothing on EDGAR, the only true
  "nothing"), `cover-not-located` (a filing exists, unread) or `purity-not-covered`; `runway_empty_reason` is the
  annual runway leg's own state (below).

## The three tiers

| Tier | Meaning | Used for |
|---|---|---|
| AUTO | one clean value from companyfacts, or a confirmed inline reading | a current single-class cover count; a clean quarter of cash and burn |
| FLAG | the raw value (or none), the flags observed, the located passages | whatever cannot be established; every annual candidate |
| HUMAN | located only, never valued | purity, always |

A FLAG may carry no value (`no-companyfacts`, a dual-class cover with fewer than two class counts): a flag never
anchors a person to a wrong number.

## Shares on the periodic path

- **AUTO** needs one distinct `dei:EntityCommonStockSharesOutstanding` value on the latest cover date, dated on or
  after the period of report (`reportDate`), never the filing date (a 10-Q cover is dated before it), from the cited
  filing's row; another filing's is FLAG, `cover-row-other-filing`.
- **`dual-class`**: more than one value on that date, or two or more per-class counts on the cover (companyfacts
  drops the class dimension). Each class is weighted by the filing's own words
  ([SHARE_CLASSES](SHARE_CLASSES.md)); fewer than two classes read: no value. Classes read from the cover text take
  their printed date, else the period end and `count-undated`.
- **`stale-cover`**: one count older than the period; offered, dated by its own as-of date.
- **`no-companyfacts`**: located only.
- **`cover-after-filing`** (`screen_cover_rows`): a cover count dated after its own filing is refused (a count is
  never public before its filing) and named in the note, beside the condition flag on any tier. The bound is the
  filing date; the annual reader applies it too (`tests/ingest/test_cover_dates.py`). `pipeline.repair_shares_cover_dates` re-dates stored versions
  (`data-repair` skill).
- **The printed cover date** (`_printed_date`): a count whose printed "as of" date differs from its tag's is dated
  by the print, FLAG, `cover-date-disagrees`.
- **The filing's own cover** (`_inline_shares`, `ingest/edgar/inline_xbrl.py`): companyfacts also misses combined
  filings for months, so a FLAG count is re-read from the raw document already fetched; AUTO when the EPS share base
  confirms it ([PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md)). Counted: the cover facts at their latest instant,
  scaled, undimensioned or per class-axis member (us-gaap or IFRS; zero dropped); never another registrant's (`dei:LegalEntityAxis`),
  an ADR line, a preferred class, warrants or exchangeable units, and a count equal to the others' sum is their total.
  Two or more classes: the weighted count, dated by the cover, `dual-class`; one count newer than companyfacts':
  `companyfacts-behind`; the passage is the printed counts.
- **The EPS share base check** (basic weighted average, per-class facts first, a SPAC's doubled facts counted once):
  `eps-base-disagrees` over `cover_eps_tolerance`; `eps-base-unscaled` when the base is the count over 1,000 or
  1,000,000 (with no value, the note names that scale); `class-weight-unconfirmed` when another choice of whole
  classes is as near. Why that base: the inline fact is the printed number, not a second reading.

## Cash and burn on the periodic path

### The uniform cash rule

`cash_usd` is one "cash and short-term investments" number: cash and equivalents, plus short-term investments, plus
long-term marketable debt securities, from one balance sheet. `CallConfig.cash_runway_basis` states it; the scorer
trusts `cash_usd` as stored. Why one basis: liquid Treasuries count however the filer classifies them, and mixed
bases made runways incomparable. The investment part rides as `investments_usd` (None: none tagged, never 0). The
tag lists are constants in `ingest/edgar/extract.py`, pinned by
`tests/ingest/test_cash_composition.py::test_the_tag_lists_as_built`:

| Constant | Role |
|---|---|
| `_CASH` | cash and equivalents; the newest label wins, list order breaks a tie; the restricted-cash total is last and the note says when it is used |
| `_STI`, `_LT_MARKETABLE` | counted investments, read at the cash date; per role the largest, never the sum (the tags restate one another); the `DebtSecurities` pair per `debt_securities_counted` |
| `_DEBT_TOTALS` | unsplit debt-securities totals: a check beside their own parts; named, not counted, beside other tags; alone, counted only when the `_COMBINED` line equals cash plus the total |
| `_NOT_CASH` | generic long-term investments, often stakes in other companies: never cash, named in the note |
| `_COMBINED` | the combined cash-and-short-term line: a check, never an addend |

- A balance sheet is one date: an investment tag that stopped before the cash date is left out and named, no flag.
- Never read: equity securities, restricted investments, `AvailableForSaleSecurities` and `MarketableSecurities` (they
  can hold equity stakes), `DepositsAssetsCurrent` (it also holds deposits paid to vendors).
- A lone total is not added: tags cannot tell it from cash equivalents or restricted holdings, so the offer is the
  low one and the note asks for the eligible part.

| Flag | Condition |
|---|---|
| `cash-tags-disagree` | two cash tags of the cash date contradict their nesting (`_CASH_NESTING`) |
| `investments-unreconciled` | cash plus short-term investments miss the combined line by more than `investments_reconcile_tolerance`; an unsplit total smaller than its parts; a lone total unconfirmed |
| `investments-off-date` | an investment tag sits only on a newer balance sheet than the cash |

### The burn

- **Operating cash flow** is read under its most current label (`_OCF` or `_OCF_CONTINUING`; on a tie the plain
  total).
- **One quarter of the cited filing.** A year-to-date column minus the same-tag, same-start prior is a derived
  quarter: AUTO, stated in the note. Else a same-tag prior starting at most `ytd_start_slack_days` (7) days away (a
  52/53-week year) is subtracted, flagged `ytd-derived-across-filings`; else the plain total's of the same start,
  flagged `ytd-derived-across-tags`, only with no discontinued concept tagged and both tags agreeing on a shared
  period (`_across_tags_prior`; KULR stays `ytd-raw`); else the raw year to date, flagged `ytd-raw`. The span must lie within `quarterly_span_min_days` to
  `quarterly_span_max_days` (`burn-span`) and end on the cited period (`burn-off-period`); the cash must be of that
  date (`stale-cash` older, `cash-after-period` newer). Each failure offers the value as found; nothing turns a flag
  into AUTO.
- **The filing's own cash** (`_cash_candidate`, `tests/ingest/test_extract_inline_cash.py`): when companyfacts' newest
  cash or operating cash flow predates the cited period (combined filings lag for months), the raw document's
  undimensioned USD rows at the period end join it and the checks above run on them: flag `companyfacts-behind`, or
  AUTO when all pass ([PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md)). A FLAG's note names a quoted total equal to the
  cash-equivalents fair value (AMGN).
- **`possible-one-time`**: a non-routine reconciliation line of at least `one_time_line_fraction` of the operating
  cash use; the note names each such line's tag and figure, and a passage each printed line. Routine working-capital
  lines (`_ROUTINE_WC`, the aggregate line too) never trip it: category, not size. Backing it out is a person's call
  ([WORKBENCH_SCORING](WORKBENCH_SCORING.md) "The recurring-vs-one-time burn pattern").
- **Missing inputs** carry no value: `no-companyfacts`, `no-cashflow-column`, `no-cash-instant`. Screens show them as
  data gaps, not warnings (`MISSING_FLAGS` in `frontend/src/components/LocatedPassages.tsx`).
- `source` names the cited form (`10-q` or `10-k`); the note dates every input; `statement_currency` is `USD`.

### The pace caveat

For a burn inside the quarter window, `domain/burn_pace.py` takes the same tag's year to date ending on the burn's
end (at most `pace_ytd_max_days`, the earliest-filed row) as a quarterly pace. `pace_divergence` calls it `opposite`
(opposite signs) or `divergent` (outside `pace_ratio_low` to `pace_ratio_high` times the pace). It adds
`ytd_quarterly_burn_usd`, `ytd_burn_days`, `pace_caveat` and a note segment, never a flag or a tier change. A first
fiscal quarter has none. Storage: [PLATFORM_VALUES](PLATFORM_VALUES.md) "Storage".

## The annual-cover path

A foreign private issuer files a 20-F (or a 40-F) instead of a 10-K or 10-Q. `annual_shares.py` reads its share count
from the annual cover; `annual_facts_for_security` fetches the annual document once for both annual paths. Oracle tests: `tests/ingest/test_annual_shares.py` and `tests/fixtures/sec_extractor/annual/`.

- **FLAG only, by construction.** A 20-F cover is dated at the period end by form instruction, so the periodic AUTO
  gate (a cover dated after the period end) would pass a count a year old. The module never names AUTO
  (`test_annual_path_never_returns_auto`); every candidate carries `annual-cover`. Whether the machine
  applies a confirmed one: [PLATFORM_VALUES](PLATFORM_VALUES.md) "The annual share-count rule".
- **The cover is located by the form instruction, strictly**: the class enumeration ("issuer" or "registrant"), else
  the direct-count phrasing. No match: no value, never a looser pattern (`cover-not-located`). Why: an EPS note
  ("number of outstanding shares, basic and diluted") deep in a large filing is a confident wrong match; both
  instructions need "the issuer's" or "the registrant's".
- **Never sum the printed numbers on an annual cover.** "N shares, including M ADSs" names a subset; more than one
  number flags `multi-value-cover` and the first is offered. The exception: two or more classes of common stock,
  printed beside their counts (`_printed_classes`) or tagged per class (`_inline_classes`), are weighted like a
  quarterly cover, still `multi-value-cover`; never a preferred class, an ADR line (AZN) or a count the one before
  "includes" (TOYO). A 40-F's class terms are also read from its financial-statements exhibit.
- **The statements check** (`cover_statements.py`, `tests/ingest/test_cover_statements.py`): a cover's "outstanding"
  is often the issued count. The document's outstanding and issued tags at the cover tags' date pair with the cover's
  classes (a one-count cover with an undimensioned figure, lettered classes summed or a sole class member; an omitted
  class: `statement-class-not-on-cover`). Equal at printed precision: `statements-agree`. Cover equals issued,
  outstanding lower: that outstanding count is offered (`statement-net-offered`). Cover equals a count less a tagged
  held count, exactly: `cover-unconfirmed`, the arithmetic in the note. Held shares beside an issued cover:
  `own-shares-held`, no value. Other gaps: `statements-disagree`. No figure: `cover-unconfirmed`, the cover offered;
  companyfacts' same-accession row may confirm (rounded: `statements-agree-rounded`), never be offered. Equity
  columns never confirm. Wording including treasury, own, unvested, escrow or reserved shares:
  `cover-includes-nonoutstanding`, no value unless the net is offered. Printed classes off the cover's tag:
  `cover-tags-disagree`, no value.
- **Each count is dated by its own sentence** (`cover_dates.py`): "as of", "as at" or an opening "On"; "the day of
  the filing" is the filing date (`date-from-filing-day`). The newest reading is offered, and the statements read, at
  its date. Unpairable dates: `count-date-ambiguous`; a date after the filing is refused. A bare count takes the cover
  tags' date, else the period end: `count-undated` unless the statements there agree. companyfacts dating a printed
  count elsewhere: `cover-date-disagrees` (SCAG).
- **A newer tagged 6-K** (`interim_6k.py`): the newest 6-K whose row says `isXBRL`, its period after the offered
  count, gives its tagged outstanding counts at that period (index headers plus up to `interim_scan_max` documents;
  a press release is never tagged). Classes are weighted like the cover's; issued only or conflicting tags: no value.
  FLAG, `source` `interim-6k`; unreadable: the cover candidate flags `interim-unread`.
- **The age limit** (`share_age.py`, `shares_max_age_days`, both paths): an older count is never offered (no value,
  `no-current-sec-count`, the old count in the note).
- **The later as-of date wins** between the cover and companyfacts' `dei` row (a later one: `cover-unconfirmed`); a
  tie goes to the cover. A disagreement flags `source-disagreement`. A count below `annual_implausible_floor_shares`
  flags `implausible-count`, never dropped; one older than `annual_stale_cover_days` flags `stale-cover`.
- **The ADS ratio** (`ads_ratio.py`, `domain/ads.py`): `known` divides the cap by the exact ratio in force on the
  reading's date (a dated change beats a stale row), with its filing date (`ads_ratio_read_on`); a 6-K stating another ratio:
  `unread`, `ads-ratio-stale`. A post-split cover count with its split's date sets `count_basis_date` (else
  `count-basis-unread`). `unread` (`ads-ratio-unread`), or a
  close before a dated termination, withholds it, never 1:1. No ADR evidence:
  1:1 (`tests/workbench/test_scoring.py::test_domestic_10q_market_cap_unchanged`); an F-6 is positive evidence only.

## The annual-statements runway path

`annual_runway.extract_annual_runway` reads cash and a span-normalized operating cash burn from the annual statements.
The tests are the oracle: `tests/ingest/test_annual_*.py`, `test_statement_sources.py` and their fixtures.

- **FLAG only.** Every candidate carries `annual-statements` and both rows as passages; no passage, no fact. Annual
  cash and burn always wait for the steward. Positive operating cash flow is cash-generative: no runway.
- **Span-normalize.** Burn per day is the operating cash flow over its span: an exact companyfacts row ending at the
  period of report (both ends counted: a calendar year is 365 days), else the period phrase, else a fiscal-year
  column on an annual form. A fresher companyfacts year to date becomes its quarter when the same tag's prior is on
  file (ARM: 1,109 - 902), never pro-rated.
- **One operating total.** Two un-prefixed operating rows with different figures in one statement (ELVA): no burn,
  both quoted, `operating-total-ambiguous`; a shared sign keeps the state. A continuing- or
  discontinued-operations figure for the same period that differs: kept as read, both named,
  `discontinued-operations`.
- **Unit scale** is the nearest marker in the row's own table header (`EUR’000` too); none flags
  `unit-scale-unread`, figures as printed.
- **The current column** matches the report year to the row's table header; a note-reference list ("17, 18",
  "4,11,25") is never a figure. A duplicated report-year header, or a bare one- or two-digit pick beside
  thousands, is `column-ambiguous`, no value; a sign shared by every column gives the state.
- **Currency is established, never guessed**: (1) a same-date companyfacts row equal to the figure (another header
  currency: `currency-mismatch`); (2) explicit header markers, a home currency beating a US$ convenience column
  (`convenience-column` when unconfirmed); (3) the filing's presentation-currency statement. A bare `$` names
  nothing. Otherwise `currency-unread`. Nothing converts figures.
- **The consolidated statement, not a breakdown.** The cash row is the one companyfacts reproduces, else the first
  with no breakdown cue (`_BREAKDOWN_CUE_RE`), else the first, `table-unverified`. Without companyfacts a row is
  valued only when an operating total follows it with no other balance-sheet cash row between; otherwise (a note, a
  roll-forward, an associate's statements) `cash-unread` and `table-unverified`. A capitalized "Consolidated" makes
  a sentence-case heading a title. A notes line is never the total (`_OCF_NOTE_GUARD_RE`).
- **Cash is a closing balance, never a flow or restricted cash.** Two unrestricted rows in one table:
  `cash-row-ambiguous`, no value. The cash-flow closing line is the fallback.
- **Deposits (bank, term, time, fixed), short-term investments and marketable securities come only from the same
  statement**: a balance-sheet cash row, and the row its own current line on that column grid with a report-year
  value (a dash is empty; a dash-first cell is read), in the cash currency. Otherwise quoted, not counted:
  `investments-unconfirmed`; so is any other current investment line ("Other financial assets"), with its amount
  and share of cash. Long-term investments never count. An unmatched companyfacts deposits tag is stated neutrally.
- **The cross-check**: companyfacts on the statement's date must match exactly at the printed precision; a same-date
  row that reproduces nothing is `figures-disagree`, with both numbers; a deposits figure agrees only in its currency
  and concept family. No same-date row is "not cross-checked"; a lag is stated, not flagged. companyfacts wins a
  quantity only when its period ends after the period of report; figures all from one later filing (a 6-K) cite it.
- **Where statements come from** (`statement_sources.STATEMENT_SOURCES`): the document already fetched, then an EX-99
  exhibit (the 40-F wrapper), at most `exhibit_scan_max`, which must carry both rows (more than one:
  `exhibit-ambiguous`). Passages cite the winning document; cover shares always come from the primary document.
- **Runway empty states** (`runway_empty_reason`): `cash-generative`, `financials-in-exhibit`, `exhibit-ambiguous`,
  `statements-not-located`. `stale-runway` fires only past `annual_stale_runway_days`.

## Located passages

A `LocatedPassage` is deterministic retrieval over the cleaned filing text, an anchor and a fixed window (`_locate`),
never a model's reading; its `kind` names the place (cover, statements, class-economics, balance-sheet, cash-flow,
segment, business-description), with the filing's link. Purity passages are wider and ranked by how many financial figures they hold (`_segment_passages`).
The annual cover passage is purpose-built (`annual_cover_segment_chars`). A passage is cut from the visible text
(`converts.visible_text`), never the hidden inline-XBRL header (VPG). Screens show passages inline
(`LocatedPassages.tsx`): reading the passage is the decision.

## Purity: what a plain user's extract returns

Purity is the user's own judgment. With annual revenue on file the candidate locates the segment note (`source`
`10-k-segment`); without, the Item 1 business description (`10-k-business-description`). The extractor never values
it. With `thesis_id`, `propose_purity` proposes an on-thesis percentage read only from the located passages, tagged
`estimate_source='llm_proposed'`; a proposal not grounded, outside 0 to 100 or naming no segment is discarded, and any
model failure leaves the candidate HUMAN. Fake-client tests prove the plumbing only; groundedness takes a live run.

The user confirms or overrides in `FactsPanel.tsx` (`POST /workbench/facts`, their workspace; `vouched` is
provenance, never a scoring input): [WORKBENCH](WORKBENCH.md) "Purity and shared values".

## The explain seam

`explain_flag` drafts at most two sentences on what a FLAG candidate's figure is made of, grounded in its passages
(the Explain button, `POST /workbench/facts/explain`). It can never become a fact: the route writes nothing and no
ratify request has an explanation field (`tests/app/test_workbench_api.py::test_explaining_writes_no_fact`). The prompt
allows components and direction, never the adjusted value. Fail-open: no key, a timeout or an ungrounded draft returns
200 with `grounded: false`.

## Contracts

- `ExtractedFact` inside `ExtractionResult`; wire shapes in `backend/openapi.json`. The machine writer
  (`platform_values/machine.py`) and the steward's approve store a candidate's `source`, `source_ref`, `event_date`,
  `note`, currency, investment part, pace and ADS pair.
- `quarterly_burn_usd` is positive when cash was consumed (`domain.extraction.QUARTERLY_BURN_SIGN`, copied into the
  agent tools' descriptions).
- Flag strings are read by the machine writer (`ANNUAL_ONLY_FLAGS`, `STATEMENTS_AGREE_FLAG` in
  `domain/platform_values.py`) and the screens
  (`MISSING_FLAGS`); a new flag joins the list in `domain/extraction.py`.
- Every threshold is an `ExtractorConfig` dial. The extract and explain routes write nothing.

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| `GET /workbench/securities/{id}/extract` | plain user: a company on one of their cards, purity only, one extract allowance unit; steward: any company, uncounted | `require_own_security`, `allowance.charge("extract")`, the `is_super_admin` branch (`tests/app/test_user_fetches.py`) |
| `POST /workbench/facts/explain`, the Explain button | steward | `require_super_admin` (`tests/app/test_auth_gate.py`, `STEWARD_PATHS`) |
| `POST /workbench/facts`, purity | anyone signed in, own workspace | `require_user` |
| `POST /workbench/facts`, share count or cash | steward; 403 for a plain user | the route's `is_super_admin` check |
| `POST /workbench/facts`, `catalyst` | nobody: 409, the form is retired | `CATALYST_FORM_RETIRED` (`tests/app/test_thesis_lists_api.py`) |
| Background extraction; Extract now | machine; steward | [PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md) |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| Extractor dials (spans, one-time fraction, reconcile tolerance, pace, annual ages and floors, `exhibit_scan_max`, the AUTO cases) | `ExtractorConfig` in `domain/config.py` | no |
| `ALPHADECK_LLM_MODEL`, `_MAX_TOKENS`, `_TIMEOUT_S` (explain); `ALPHADECK_LLM_PURITY_*` (purity estimate) | `domain/settings.py` | no |
| `ANTHROPIC_API_KEY` (absent: both seams return nothing) | `domain/settings.py` | yes |
| `ALPHADECK_USER_AGENT` (SEC requires it) | `domain/settings.py` | yes |

## Known limits

- An ADS ratio change is read at the next annual filing or a 6-K stating it.
- An annual filer gets no purity candidate. An untagged 6-K is never read: its count is dated by a column header.
- The periodic cover-date bound is the filing date, not the acceptance.

## Related

[PLATFORM_VALUES](PLATFORM_VALUES.md), [PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md), [WORKBENCH](WORKBENCH.md),
[WORKBENCH_SCORING](WORKBENCH_SCORING.md), [DATA_SOURCES](DATA_SOURCES.md) (EDGAR etiquette, the cache),
[ADMIN](ADMIN.md), [INVARIANTS](INVARIANTS.md).
