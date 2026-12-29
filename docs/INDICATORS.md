# Indicators

The indicator kernel and the per-name indicator read: technical indicators (SMA, EMA, RSI, ATR and ATR%, MACD,
Bollinger bands and width) computed by deterministic code from one company's stored end-of-day bars, daily or
grouped into weeks. Anyone signed in reads them on the Ticker Lookup chart, through two MCP tools and, at default
numbers, as three display members in the name panel. They state the tape and nothing more: never a call input,
never an instruction (invariants 3, 5). Read this before you add an indicator, change a window or a rounding, or
read the kernel from new code.

## Code

| Piece | Module |
|---|---|
| The math and the warm-up rule (`SEED_EFOLDS`) | `backend/indicators/kernel.py` |
| The catalog: specs, parameter ranges, lines, guides; `parse_spec`, `bind`, `describe` | `backend/indicators/catalog.py` |
| Daily bars to weekly bars | `backend/indicators/resample.py` (`to_weekly`, `week_start`) |
| One pure entry point: lines, events, states, notes, basis | `backend/indicators/serve.py` (`serve`, `SCALE_NOTE`) |
| The two routes, the read and its wire models | `backend/app/routers/dashboards/ticker_lookup.py` (`ticker_lookup_indicator_catalog`, `ticker_lookup_indicators`, `read_indicators`, `indicator_floor`, `last_week_complete`) |
| Request bounds | `backend/domain/text_types.py` (`IndicatorSpecIn`, `INDICATOR_SPECS_MAX`, `INDICATOR_POINTS_MAX`) |
| Display members on the kernel | `backend/signals/display/sma.py`, `rsi.py`, `atr.py` |
| Tape figures on the page | `backend/dashboards/ticker_lookup.py` (`_SPECS`) |
| MCP tools and views | `backend/agent_tools/server.py` (`list_indicators`, `compute_indicator`); `backend/agent_tools/views/indicators.py` |
| The chart | `frontend/src/dashboards/ticker-lookup/` (`indicatorView.ts`, `IndicatorControls.tsx`, `IndicatorNumbers.tsx`); `frontend/src/scoreboard/PriceSparkline.tsx` (optional `lines`, `panes`) |

## How it works

### The package is a leaf

`backend/indicators/` imports only the standard library and itself. Nothing under `calls/`, `pipeline/`,
`editions/`, `replay/`, `backtest/` or `signals/` outside `signals/display/` imports it. So an indicator value can
reach a display member, a route or a tool, and never a detector, a call or the `calls` log.

### The warm-up rule

A value at bar t is a pure function of exactly the L bars ending at t. Nothing carries from one bar to the next:
a recursive indicator (EMA, Wilder's average, RSI, ATR, MACD) recomputes each bar from its own window, seeded with
the simple mean of the first p values of that window and run forward to t.

- L = p + ceil(`SEED_EFOLDS` / -ln(1 - alpha)), with Wilder alpha = 1/p and EMA alpha = 2/(p + 1). After that
  many steps the seed weighs at most e^-`SEED_EFOLDS`; `SEED_EFOLDS` is 4, so the seed weighs under 2%.
- RSI and ATR read a one-bar difference (a change, a true range), so their window holds one bar more. MACD's
  signal line is an EMA of MACD values: its L is the slow EMA's L plus the signal EMA's L, less one.
- SMA and Bollinger read exactly p bars with `math.fsum`; Bollinger uses the population standard deviation.
- With fewer than L bars a slot is `null` with the note "n/a: k/L bars". A bar missing an input the indicator
  reads blanks every window that holds it, with a note naming the input and the day. A value is never filled.

Why: the same L bars give the same float whether the read held 100 bars or 10,000, so a value cannot depend on
the chart span, the read bound, the surface or the as-of. The windows the code computes at the defaults, for
reference (the catalog route's `default_window` is the source): RSI(14) and ATR(14) 69 bars, MACD(12,26,9) 104
(its MACD line 78), EMA(20) 60, EMA(50) 150, EMA(200) 600; an SMA or Bollinger band of p bars needs p.

The windowed seed is why a value can differ in its last decimal from a charting site that runs one recursion from
the start of its history. The measured cost of 4 e-folds is about 0.4 RSI points at most against a full-history
RSI(14), on one real large-cap name over 261 days (measured 2026-11-29).

### Rounding and units

Rounding happens once, in the kernel (`round_value`), at each line's own decimals (`Line.decimals`, served as
`decimals`). A price-unit line carries `unit: "price"`; a scale-free line (RSI, ATR%, Bollinger width) carries
`unit: null`, so every surface prints the same string. Events and states compare the rounded values a person
sees, so a stated crossing always matches the printed numbers.

### The scale rule across as-ofs

At one as-of every surface agrees. Across as-ofs the scale-free lines always agree; a price-unit line moves by the
split factor when a listed split falls between the two as-ofs, because each read puts the bars on its own as-of's
split view (invariant 1). Each side is rounded once, so the two printed values agree with the factor within the
last decimal. The basis carries this as `scale_note` (`SCALE_NOTE`).

### Weekly bars

`to_weekly` groups the daily bars Monday to Sunday: the first open, the highest high, the lowest low, the last
close and the summed volume, dated by the week's last session present, with `week_start` and `sessions`. A field
any session lacks is `null` for the week. The read floors at a Monday so the first week is whole.

Only the last week can be partial. The router decides it (`last_week_complete`): the week is complete when the
last bar is its week's final session on the session calendar (the next session falls in a later week, so a week
whose Friday is a market holiday ends on its Thursday), or when the as-of is in a later week than the last bar.
Otherwise it is partial, and its `label` says so with its session count. A Friday as-of whose Friday bar is not
stored yet reads partial. A caller of `to_weekly` that passes no answer gets the Friday rule.

### Events and states

An event is a dated crossing on the drawn bars ("RSI(14) crossed below 30"): the close across an SMA, an EMA or a
Bollinger band, RSI across its guide levels, MACD across its signal line. A state is a relation holding on the last
bar with the date its run began ("RSI(14) below 30", `since`); `since_open_ended` says the run reaches back to the
start of the data or a gap. A crossing is never stated across a gap. The wording is literal: it names the line,
the level and the direction, and never says what a reading means. ATR is a volatility reading only: no level, stop,
target or size is derived from it.

### The routes

- `GET /dashboards/ticker-lookup/indicators`: the catalog, each indicator's parameters with their ranges, lines,
  guides, default spec and default window, the timeframes and the read's limits. Static, no database read.
  Declared before the `/{security_id}` routes.
- `GET /dashboards/ticker-lookup/{security_id}/indicators?asof=&tf=&points=&spec=`: one to `INDICATOR_SPECS_MAX`
  specs, each a catalog name with optional numbers in catalog order (`rsi(14)`, `macd(12,26,9)`); numbers left off
  take their defaults. `tf` is `daily` or `weekly`; `points` (up to `INDICATOR_POINTS_MAX`) is how many of the
  newest bars to draw. It returns the drawn bars, one line per output aligned to them, the events, the states, the
  basis (numbers by name, each window, bars used, the read window, a stale note when the last bar lags the as-of (`STALE_DAYS`), or "no price bars")
  and `flag`, the price data flag reaching the company at the as-of. A spec outside the catalog is a 422 whose
  detail is the catalog's sentence naming the range; an unknown id is a 404.

Custom numbers apply to that one read and are never stored.

### The read

`read_indicators` builds one `PointInTimeData` for the one company on the request's `serve_view(asof)` pair: the
same point-in-time view the display members read, its price bound widened to `indicator_floor` (the drawn points
plus the largest window, in calendar days, moved back to a Monday). A past as-of reads each bar version as it was
public by then, on that view's split scale; a live read is the current record. The kernel then computes on every
bar held and draws the last `points`, so a short read is the tail of a long one value for value. No cache: each
request computes. It answers for any company in the security master, on a card or not; a company never pulled
reads "no price bars", because a lookup fetches nothing (DASHBOARDS rule 1).

### The display members

`sma_position` computes its 50 and 200 bar averages with the kernel's SMA (`_sma_series` is a thin wrapper Cross
Radar also imports). `rsi` states RSI(14) and the last crossing of each guide level in the kernel's own words.
`atr` states ATR(14) in price units and ATR% with `unit: null`. `rsi` and `atr` emit no headline and no Board
column; their figures show in the name panel, the company drawer, the Ticker Lookup tape and `get_display_signals`
([DISPLAY_SIGNALS](DISPLAY_SIGNALS.md)).

### The chart

The Ticker Lookup chart reads its bars and lines from the indicator route in both timeframes; `price-window` still
supplies its event chips. The default look is the close with its 50 and 200 bar SMAs. Every other indicator is an
opt-in chip (WB#3): EMA and Bollinger over the price, RSI, MACD and ATR in panes under it. A pane is emulated inside
the one chart with an overlay price scale. The price axis prints nothing beside a pane; the pane labels its own
guide levels (drawn as gray lines), or else its top and bottom values. Its legend states the last value and the
numbers, naming the spec once. A `null` value breaks a line. A warm-up note shows only when the line is blank now
or its first value is in the span. A flagged read draws every indicator line
gray. One fetch per timeframe; the span buttons move the visible range only. In weekly mode an event chip sits on
the week that holds it.

The "Numbers" disclosure lists one row per drawn indicator, one input per catalog parameter, bounded by the catalog.
A number applies on Enter or blur and refetches; a refused one prints the route's sentence on its row. "Reset to
defaults" shows on a row whose numbers differ (WB#1). Numbers live in the page's state only.

### The MCP tools

`list_indicators` is the catalog, compact, with `asof: null`. `compute_indicator` reads one spec for one ticker:
up to three numbers in catalog order, daily or weekly, an `asof`, and a small number of points. The view copies the
read's values and computes none: numbers by name, window, bars used, read window, each line's `[date, value]`
pairs and last value, the states, the last ten events, the notes and the flag. A cut reply drops the oldest points
first. Both descriptions say the reply is tape context, never a call input or an instruction
([AGENT_TOOLS](AGENT_TOOLS.md)).

## Contracts

- The leaf rule, both directions: `tests/indicators/test_imports.py`
  (`test_kernel_imports_only_the_stdlib_and_itself`, `test_the_call_path_does_not_import_indicators`).
- The warm-up property: every catalog indicator at its default, smallest and largest numbers gives the identical
  float on every shared bar of many slices of one series, and `null` exactly where fewer than L bars precede;
  weekly slices from different Mondays agree (`tests/indicators/test_consistency.py`).
- The math against references written in exact rational arithmetic (`tests/indicators/test_kernel.py`); the
  once-per-series changes and true ranges bit-identical to the per-window code (`test_kernel_pairwise.py`); the
  weekly grouping (`test_resample.py`).
- The wording guard: no catalog, event, state or tool string holds a word from `BANNED`
  (`tests/indicators/test_wording.py`); the members' own tests (`tests/signals/display/test_rsi.py`,
  `test_atr.py`).
- The display SMA moved onto the kernel without changing a headline, an event or a state
  (`tests/signals/display/test_sma_kernel_parity.py`).
- The route: a past as-of ignores a bar version recorded after it, a short read is a long read's tail, the 422 and
  404 shapes, the weekly labels and the partial rule (`tests/dashboards/test_ticker_lookup_indicators.py`).
- The cross-surface test: one bar's RSI, ATR, ATR% and SMAs are the identical wire number on the route, the
  display-signals and member-panel routes, the page's tape figures and the MCP view; an earlier as-of reads every
  shared bar the same; a split between two as-ofs moves only the price-unit lines
  (`tests/dashboards/test_indicator_surfaces.py`).
- The tools: `tests/agent_tools/test_indicator_views.py`. The chart: `frontend/src/dashboards/ticker-lookup/__tests__/`
  and `frontend/src/scoreboard/__tests__/PriceSparkline.panes.test.tsx`.
- The wire models live in the router; `backend/openapi.json` and `frontend/src/api/types.gen.ts` are generated.

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| `GET /dashboards/ticker-lookup/indicators` | Anyone signed in | `require_user` on the `/dashboards` mount (`app/main.py`); `tests/app/test_auth_gate.py` |
| `GET /dashboards/ticker-lookup/{security_id}/indicators` | Anyone signed in; the price flag is read in their workspace | the same; `tests/app/test_request_bounds_guard.py` |
| The chart's chips, timeframe and Numbers | Anyone signed in; nothing is stored | the routes above |
| `list_indicators`, `compute_indicator` | Anyone signed in, `read` scope | `agent_tools/server.py` (`SCOPES`); `tests/agent_tools/test_server.py` |

## Settings

None: the parameter ranges, windows and decimals are catalog constants, and `SEED_EFOLDS` is a kernel constant.

## Known limits

- End-of-day bars only.
- A company with no stored bars reads "no price bars"; a lookup fetches nothing.
- A value can differ in its last decimal from a charting site, because of the windowed seed.
- Long windows (EMA 200 needs 600 bars) read n/a on a two-year tape.
- Stored open, high and low are scaled with the close. A new bar whose range cannot be right is stored without it
  ([INGEST](INGEST.md), "The price write path"), so ATR, which rests on the high and low, reads n/a while such a
  bar is in its window. They are not re-read on their own the way close and volume are, and a gap-filled bar can
  come from the second vendor, Massive.com.
- The Scoreboard and company-drawer charts still read `price-window` (the newest stored version of each bar, no
  split view-scale), so at a past as-of they can differ from the Ticker Lookup chart.
- The read floor is counted in calendar days, so a tape with many missing sessions can read n/a at the left edge of
  a short read.
- Nothing here feeds a call.

## Not built

Open work is in [ROADMAP](ROADMAP.md); this is the boundary of what exists.

- Notes that pair a fact with a tape event.
- The outcome study of indicator events.
- A combined rating.
- Custom numbers on cross-name pages (the Board and Cross Radar stay on defaults).
- Detectors on the kernel. One would need `indicators` added to the editions fingerprint sources
  (`editions/fingerprint.py`, `ENGINE_SOURCES`); `test_the_call_path_does_not_import_indicators` fails first.

## Related

[DISPLAY_SIGNALS](DISPLAY_SIGNALS.md), [ticker-lookup](dashboards/ticker-lookup.md), [AGENT_TOOLS](AGENT_TOOLS.md),
[DASHBOARDS](DASHBOARDS.md), [INVARIANTS](INVARIANTS.md) (1, 2, 3, 5, 6, 7).
