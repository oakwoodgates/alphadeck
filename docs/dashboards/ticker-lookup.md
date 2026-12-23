# Ticker Lookup

`ticker-lookup` · follows the as-of dial · rules: [DASHBOARDS](../DASHBOARDS.md)

## What it shows

What the platform holds about one company at the as-of. Each section is a reading another page makes, scoped to
one `security_id`; nothing is new or ranked. Also linked from the `CompanyDrawer`. Sections, each with its n:
identity (the approximate cap and tier, the data flags on its price); price and events chart (`PriceSparkline`:
`3M` to `ALL` spans, a filterable `EventLedger`, a `vs IWM` toggle); tape; fundamentals and dilution (Workbench
meters; shared values with provenance; a quiet age line on a share count over 183 days old); cards (one row per card
holding it, with the name's place on the call in effect); the record's triggers on it; filings; catalysts
(countdowns, `live` markers); the user's logged decisions. The ticker rides the URL as `?t=`; Enter resolves an
exact ticker first.

Chart bars and lines come from the indicator read ([INDICATORS](../INDICATORS.md)), daily or weekly; event chips
from `price-window`. Default: close, SMA 50 and 200. EMA, Bollinger, RSI, MACD and ATR are opt-in chips, numbers
editable within the catalog with "Reset to defaults"; nothing is stored.

## Who counts

- Cards are the counted cards at the as-of (`baskets.cards_as_of`); two links are one row. Context and Bench
  show tagged and read "not counted". Folds list archived cards that held it and counted cards that exclude
  it. A company on no counted card shows identity, tape and filings only.
- A recorded call that would not load is said to be unread, never "no recorded call yet" and never replaced by an
  older night: the card's state and the name's place read unknown, and the triggers section counts such nights.
- A flagged price history keeps the page: price figures gray, the cap withheld, a quiet line names the flag.
- Decisions come from the caller's own workspace cards only.

## Data and code

| Piece | Where |
|---|---|
| Compute | `backend/dashboards/ticker_lookup.py` |
| Route | `GET /dashboards/ticker-lookup/{security_id}`; `.../{security_id}/price-window`; `.../indicators` (catalog and per company); `.../resolve?t=` |
| Shared readers | `baskets`, `filings`, `series.aligned`, `market_cap.cap_cell` (the shared cap rule) |
| Cache key | `(str(security_id), clock)`, plus the counted cards as `("cards", clock)`. Not warmed |
| Frontend | `frontend/src/dashboards/ticker-lookup/` |
| Tests | `test_ticker_lookup*.py`, `test_indicator_surfaces.py`, frontend `__tests__/` |

## As-of behavior

Every section reads at the as-of: roster snapshot, call in effect, public-clock tape, filings public by then. A
decision counts from `decision_date` and, on a past view, only once logged by that view's instant. A catalyst's
"passed" counts from the countdown origin.

## Rules not visible in code

- A trigger's identity is the Trigger Log's ([What a row is](trigger-log.md#what-a-row-is)), read only from cards
  the company sits on at the as-of (`trigger_id`). Why: the whole log is too many `calls` rows for one lookup.
- The place on a card: armed beats watch beats trigger-bearing beats none. A risk signal alone does not make a
  name trigger-bearing; it shows as a count.
- Decisions, card catalysts and exclusions are read on every request (`read_live_entries`). Why: they move no
  cache event (rule 7).

## Known limits

- Event chips come from `price-window`: each bar's newest version, no split view-scale.
- At a past as-of the card catalysts and exclusions are today's.
- A trigger's key reads its kind (`turns_key`), not the revenue-acceleration exception the Trigger Log keeps by
  provenance; they agree under the default `revenue_accel_key`.
- A trigger that lapsed between recorded nights is absent.
