# Extractor: annual reports

How the extractor reads a foreign private issuer's annual report (a 20-F or 40-F): the share count from the annual
cover, the statements check that confirms it, the ADS ratio, and cash and burn from the annual statements. Every
candidate here is a FLAG: the steward, or the machine under one narrow rule, decides what is stored. The periodic
(10-Q, 10-K) path, the tiers, the flags common to every path, purity and the explain seam are in
[EXTRACTOR](EXTRACTOR.md). Read this before changing the annual modules or any flag named below. What happens to a
share count or cash candidate: [PLATFORM_VALUES](PLATFORM_VALUES.md). Which classes count:
[SHARE_CLASSES](SHARE_CLASSES.md).

## Code

| Piece | Module |
|---|---|
| Annual cover shares, the form instruction, printed and tagged classes | `ingest/edgar/annual_shares.py` |
| The statements check | `ingest/edgar/cover_statements.py` |
| Each count's date | `ingest/edgar/cover_dates.py` |
| A newer tagged 6-K | `ingest/edgar/interim_6k.py` |
| The age limit | `ingest/edgar/share_age.py` |
| The ADS ratio and the count's share basis | `ingest/edgar/ads_ratio.py`, `domain/ads.py` |
| Annual statements cash and burn; the annual entry `annual_facts_for_security` | `ingest/edgar/annual_runway.py` |
| Where annual statements come from | `ingest/edgar/statement_sources.py` |
| Currency of a figure | `domain/cash_currency.py` |
| Dials | `ExtractorConfig` in `domain/config.py` |

## How it works

The rules that hold on every path (a candidate is never a fact row; locate, never invent; missing is not zero; one
observed condition, one flag; fail closed) are in [EXTRACTOR](EXTRACTOR.md) "Rules on every path".

## The annual-cover path

A foreign private issuer files a 20-F (or a 40-F) instead of a 10-K or 10-Q. `annual_shares.py` reads its share count
from the annual cover; `annual_facts_for_security` fetches the annual document once for both annual paths. The tests are the oracle: `tests/ingest/test_annual_shares.py` and `tests/fixtures/sec_extractor/annual/`.

- **FLAG only, by construction.** A 20-F cover is dated at the period end by form instruction, so the periodic AUTO
  gate (a cover dated after the period end) would pass a count a year old. The module never names AUTO
  (`test_annual_path_never_returns_auto`, a source scan); every candidate carries `annual-cover`. Whether the machine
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
  is often the issued count (GRFS). The document's printed outstanding and issued tags at the cover tags' date pair with the cover's
  classes (a one-count cover with an undimensioned figure, lettered classes summed or a sole class member; an omitted
  class: `statement-class-not-on-cover`). Equal at printed precision: `statements-agree`. Cover equals issued,
  outstanding lower: that outstanding count is offered (`statement-net-offered`). Cover equals a count less a tagged
  held count, exactly: `cover-unconfirmed`, the arithmetic in the note. Held shares beside an issued cover, or on
  a class the agreeing figure counts (its own; a one-count cover's sole class member, ELVR's 2025 treasury; any class
  a summed count is made of) with no issued count above that figure (a printed net count, CPA's 10-K):
  `own-shares-held`, no value. Held shares tagged with no class beside a lettered cover do the same unless every
  class has an issued count equal to its outstanding count (TIGR's shape) or above it. Other gaps: `statements-disagree`. No figure: `cover-unconfirmed`, the cover offered; companyfacts'
  same-accession row may confirm (rounded, and within `CF_ROUNDED_MAX_GAP`, 0.1%: `statements-agree-rounded`; an
  exact round row is not coarse rounding), never with held shares on file (`own-shares-held`), never be offered. Equity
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
  tie goes to the cover. Of two filings of one count on one filing date the amendment's row is read
  (`ingest/edgar/filing_order.py`). A disagreement flags `source-disagreement`. A count below `annual_implausible_floor_shares`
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

- **FLAG only.** Every candidate carries `annual-statements` and both rows (balance-sheet cash, operating-cash-flow
  total) as passages; no passage, no fact (`test_runway_path_never_returns_auto`). Annual cash and burn always wait
  for the steward. Positive operating cash flow is cash-generative: no runway, a negative burn, a note.
- **Span-normalize.** Burn per day is the operating cash flow over its span, so a 3-, 6- or 9-month column is never a year: an exact companyfacts row ending at the
  period of report (both ends counted: a calendar year is 365 days), else the period phrase, else a fiscal-year
  column on an annual form. A fresher companyfacts year to date becomes its quarter when the same tag's prior is on
  file (ARM: 1,109 - 902), never pro-rated.
- **One operating total.** Two un-prefixed operating rows with different figures in one statement (ELVA): no burn,
  both quoted, `operating-total-ambiguous`; a shared sign keeps the state. A continuing- or
  discontinued-operations figure for the same period that differs: kept as read, both named,
  `discontinued-operations` (companyfacts' figures only with the statement's currency and scale read). A dash in the
  operating total's report-year cell is no burn and no state, never the prior year's; the cash is still offered.
- **Unit scale** is the nearest marker in the row's own table header (`EUR’000` too), shared by one filing's
  statements; none anywhere flags `unit-scale-unread`, figures as printed.
- **The current column** matches the report year to the row's table header; a note-reference list ("17, 18",
  "4,11,25") is never a figure. A duplicated report-year header, or a bare one- or two-digit pick beside
  thousands, is `column-ambiguous`, no value; a sign shared by every column gives the state.
- **Currency is established, never guessed**: (1) a same-date companyfacts row equal to the figure (another header
  currency: `currency-mismatch`); (2) explicit header markers (`_CURRENCY_MARKERS`), a home currency beating a US$ convenience column
  (`convenience-column` when unconfirmed); (3) the filing's presentation-currency statement. A bare `$` names
  nothing (Canadian filers print it). Otherwise `currency-unread` (screens show `?`). Nothing converts figures
  (`domain/cash_currency.py`).
- **The consolidated statement, not a breakdown.** The cash row is the one companyfacts reproduces, else the first
  with no breakdown cue (`_BREAKDOWN_CUE_RE`), else the first, `table-unverified`. Without companyfacts a row is
  valued only when an operating total follows it with no other balance-sheet cash row between; otherwise (a note, a
  roll-forward, an associate's statements) `cash-unread` and `table-unverified`. A capitalized "Consolidated" makes
  a sentence-case heading a title. A notes line is never the total (`_OCF_NOTE_GUARD_RE`).
- **Cash is a closing balance, never a flow or restricted cash.** A row whose own label says restricted, customer,
  client, segregated, fiduciary, pledged, escrow, held in trust, held for or collateral is not the company's cash;
  an "(including …)" or "(excluding …)" parenthetical is a disclosure. A dash in the report-year cell is
  `cash-unread`, never the prior year. Two unrestricted rows in one table, or a label that cannot be delimited (one
  dash before a one-column row): `cash-row-ambiguous`, no value. A movement, exchange-rate or opening-balance row is never valued. The cash-flow
  closing line is the fallback when no balance-sheet row was read. A statement row beats a note or MD&A table.
- **Deposits (bank, term, time, fixed, fixed-term), short-term investments and marketable securities come only from the same
  statement**: a balance-sheet cash row, and the row its own current line on that column grid with a report-year
  value (a dash is empty; a row opening with dash cells is read or quoted, never skipped), in the cash currency:
  beside a convenience column, the cell in the cash value's own column, never another currency's figure. Otherwise
  quoted, not counted: `investments-unconfirmed`; so is any other current investment line ("Other financial
  assets"), with its amount and share of cash, and a short-term investments or securities row with a section heading
  or a non-current line between it and the cash row. **A deposits row is added only inside the current-assets block
  the statement shows**: after the cash row and before the next "Total current assets", or above the cash row under a
  "Current assets" heading, with no "Total assets", total line or non-current heading inside the block and "Total
  current assets" after the cash row. The cost: an unclassified balance sheet's deposits, and deposits printed above
  cash with no "Current assets" heading (Molecular Partners' 2025 20-F), are quoted for the steward. Long-term or non-current deposits and investments never count ("Long-term deposits" is never "term
  deposits", in any dash or spacing: "Long–term", "Long- term", "Long-term fixed"). An unmatched companyfacts deposits tag is stated neutrally.
- **The cross-check**: companyfacts on the statement's date must match exactly at the printed precision; a same-date
  row that reproduces nothing is `figures-disagree`, with both numbers; a deposits figure agrees only in its currency
  and concept family. No same-date row is "not cross-checked", never a pass; a lag is stated, not flagged. companyfacts wins a
  quantity only when its period ends after the period of report; figures all from one later filing (a 6-K) cite it.
- **Where statements come from** (`statement_sources.STATEMENT_SOURCES`, first hit wins): `main_doc_statements` (the
  document already fetched), then `exhibit_statements` (the 40-F wrapper shape: statements in an EX-99 exhibit),
  chosen by SGML header type, at most `exhibit_scan_max`. The winner must carry both statement rows
  (`has_statement_rows`); more than one is `exhibit-ambiguous`. Passages cite the winning document; cover shares always come from the primary document.
- **Runway empty states** (`runway_empty_reason`): `cash-generative` (a state, not a gap), `financials-in-exhibit`
  (a burning company whose statements were in no document read), `exhibit-ambiguous`, `statements-not-located`.
  Staleness is annual-calibrated: `stale-runway` fires only past `annual_stale_runway_days`.

## Contracts

- The candidates are `ExtractedFact` values in an `ExtractionResult` (`domain/extraction.py`). The machine writer
  (`platform_values/machine.py`) stores a candidate's `source`, `source_ref`, `event_date`, `note`, currency, ADS
  pair, `count_basis_date` and `ads_ratio_read_on`; whether it applies an annual count:
  [PLATFORM_VALUES](PLATFORM_VALUES.md) "The annual share-count rule".
- Annual flags join the lists the machine writer and the screens read (`ANNUAL_ONLY_FLAGS`,
  `STATEMENTS_AGREE_FLAG` in `domain/platform_values.py`; `MISSING_FLAGS` in
  `frontend/src/components/LocatedPassages.tsx`); a new flag joins `domain/extraction.py`.
- Every threshold is an `ExtractorConfig` dial. The extract routes write nothing.

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| `GET /workbench/securities/{id}/extract`, annual candidates | steward only; a plain user gets purity only and, for an annual filer, `purity-not-covered` | the route's `is_super_admin` branch (`tests/app/test_user_fetches.py`), `tests/ingest/test_extract_purity.py` |
| Background extraction; Extract now | machine; steward | [PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md) |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| Annual dials (ages, floors, `exhibit_scan_max`, `interim_scan_max`, the stale-runway age, the AUTO cases) | `ExtractorConfig` in `domain/config.py` | no |

## Known limits

- Held shares withhold an agreeing count when no issued figure shows it is net of them, and when the issued figure is
  printed too coarsely to tell the net from the gross: a correct net count then waits for the steward (fail closed).

- An ADS ratio change is read at the next annual filing or a 6-K stating it.
- An untagged 6-K is never read: its count is dated by a column header.
- Two small figures in adjacent columns of a table in millions can merge into one space-grouped number
  ("Cash and cash equivalents 812 945" reads 812,945 million), as on main.
- A total row that includes restricted cash is read as the cash when it is the only "cash and cash equivalents"
  label ("Unrestricted cash 10,000 12,345 Restricted cash 1,400 1,500 Total cash and cash equivalents 11,400
  13,845" reads 13,845), as on main.

## Related

[EXTRACTOR](EXTRACTOR.md), [SHARE_CLASSES](SHARE_CLASSES.md), [PLATFORM_VALUES](PLATFORM_VALUES.md),
[PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md), [DATA_SOURCES](DATA_SOURCES.md), [INVARIANTS](INVARIANTS.md).
