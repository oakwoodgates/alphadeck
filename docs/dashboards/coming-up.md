# Coming Up

`coming-up` · a "now" view (no as-of dial) · rules: [DASHBOARDS](../DASHBOARDS.md)

## What it shows

What is ahead on the user's live cards, from the catalysts they wrote. An event is one or more catalysts with the same
timing, wording and kind group, listed once with every card it is on. Three views of one read:

- **Coming Up:** a lead, what is next, three weeks as a calendar from this week's Monday, the months after, the events timed by a range on a
  track, and "Needs your pencil": passed events and the ones with no place in time.
- **Runway:** one lane per card, its events over how long its signal stays valid (the entry window, then the exit-by).
  It is about signals and events, not a company's cash.
- **Month Wall:** a calendar per month, with the chosen day's events, windows and exit-bys beside it.

The view sits in the address. The filters (kind, playbook, wording or card name) hold across all three. The page says
how many events and cards they hide, and an event still shown keeps its own number of cards with the hidden ones counted. The [Catalyst Calendar](catalyst-calendar.md) lists the same catalysts line by line.

## Who counts

- Every live card of the caller's workspace, in any state; archived cards are out. A card with no catalysts, or with no
  recorded call, is counted in the foot line.
- Every catalyst of every live card is reachable on the Coming Up view. A list that is cut offers the rest, and the foot
  line's six counts add up to all of them.
- No names, so no Context or Bench; no prices, so no flagged histories.

## Data and code

| Piece | Where |
|---|---|
| Compute | `backend/dashboards/coming_up/` (pure): events and counts in `__init__.py`, `timing.py`, `kinds.py` |
| Route | `GET /dashboards/coming-up` (no params) |
| Shared readers | `card_names`; the recorded calls come from the Catalyst Calendar (`LatestCall`, `read_latest_calls`) |
| Cache key | none (a request is cheap and the page is not in `warm_dashboards.PAGES`) |
| Frontend | `frontend/src/dashboards/coming-up/` (`view.ts` works out each view, `words.ts` holds the sentences) |
| Tests | `backend/tests/dashboards/test_coming_up.py`, `test_coming_up_timing.py`, frontend `__tests__/` |

The browser works out the lead and the lists, because a filter changes which date the most cards share.

## As-of behavior

`asofAware: false`: the router passes `market_today()` in as `today`. Catalysts are edited in place with no history, so
there is no past view. A page left open reads again when New York's day changes. A card's state and deadlines are read from its latest recorded `calls` row, not recomputed.

## Timing words

A dated catalyst uses its date, and its words are shown as written. Without a date, `read_timing` reads the words as a
range. It reads the whole text or nothing:

| Words | Range |
|---|---|
| `2031` | the year |
| `early`, `mid`, `late 2031` | Jan to Apr, May to Aug, Sep to Dec |
| `year-end 2031`, `end of 2031` | December |
| `Q3 2031`, `third quarter of 2031` | the quarter |
| `H1 2031`, `1H 2031`, `first half of 2031` | the half |
| `spring`, `summer`, `fall 2031` | Mar to May, Jun to Aug, Sep to Nov |
| `May 2031` | the month |
| `early`, `mid`, `late May 2031` | days 1 to 10, 11 to 20, 21 to the last |
| `early to mid`, `mid to late` | both parts |
| a dash straight between any of these and its year: `Q3-2031` | the same as a space |
| `May 10-12, 2031` | the first day to the last |
| `A to B`, `A through B`, `A or B`, `A-B` | the first day of A to the last of B |
| `by`, `no later than` X | up to the last day of X |
| `by end of` X | the same as `by` X |
| `before` X | up to the day before X; refused for `before end of 2031`, where "end" has no first day |
| `no earlier than`, `not before`, `as early as`, `as soon as` X; X `at the earliest` | from the first day of X |
| `after` X | from the day after X |

In `A to B`, an A with no year takes B's year when both are periods or both are days: `Q1 to Q3 2031`, `Jan 5 to May 10,
2031`. The text is refused when B is only a year (`Q1 to 2032` does not say which year Q1 is in), when A would start or
end after B (`Oct to Feb 2031`), or when one is a period and the other a day.

Words that only mark an estimate are ignored: `about`, `around`, `approximately`, `roughly`, `expected`, `likely`,
`est.` and `~` before the timing; `target`, `targeted` and `expected` after it. Words that only say no date is set
(`TBD`, `unscheduled`) and empty words count as no timing. The rest cannot be placed, for one of three reasons: no year,
one day named in words, or not read (`winter 2031`, which lies in two years).

## Rules not visible in code

- Timing words never become a day. Words that name one day stay unplaced. Why: only a date on the card puts an event on
  the calendar, and the page does not ask the user to enter an approximate day as an exact one.
- A year is never guessed. Why: a wrong year would be an invented date.
- The lead is the date in the next `LEAD_DAYS` days that the most cards share, the soonest on a tie. The page prints the
  rule, and says beside the lead when filters are on. Why: a filtered lead is a different answer.
- A catalyst entered twice on one card is one event on one card, and the panel says it is entered twice. The totals
  still count both. Why: it must not win the lead, and the user can remove the extra one on the card.
- Two events merge only on the same wording. Why: joining similar wording would hide that two cards say different things.
- A lane does not draw a range over `LANE_RANGE_DAYS` days or with an open end. Why: a bar across the whole lane says
  nothing. The card's row counts them and opens the list.
- A range is drawn hatched or dashed and never as a mark on one day.
- Armed orange marks only an Armed card: its dot and its open entry window. Another card's window is gray.
- A passed entry window or exit-by is not listed. Why: they are the call's own clocks, so there is nothing to correct.
- A passed catalyst stays until the user changes it on its card. Why: a dashboard never writes (rule 1).

## Known limits

- "Now" only. Earlier versions of a catalyst's date are not kept.
- A deadline is as fresh as the card's latest recorded call.
- The same event worded two ways is two events.
- A kind missing from the table in `kinds.py` shows under "Other", with the kind as written in the panel.
