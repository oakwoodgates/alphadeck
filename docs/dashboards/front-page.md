# Front Page

`front-page` · follows the as-of dial, with its own `since` selector · rules: [DASHBOARDS](../DASHBOARDS.md)

## What it shows

What happened last night, and why. The changes are [What Changed](what-changed.md)'s own, told as one story per
company across its cards instead of one line per change. Two views of one read:

- **Front page:** a lead, the names newly armed and the names that left Armed with the recorded reason, filings and
  company news, the cards that moved, entry windows closing, then every other company in the fine print.
- **Night map:** one row per card that changed and one square per company on it, lost ground to the left and gained
  ground to the right.

A company opens on its chart, its cards and every line of the record with its source. The page prints its lead and
order rules.

## Who counts

- What Changed's cards and changes. A card with no recorded call, or one that would not load, is counted in the foot
  line with its name on hover.
- Every company with a change has one story, in the first tier it qualifies for. Nothing is dropped: a folded list
  offers the rest, and every line is in the company's record. Context and Bench never vote, so they never reach it.
- A company with a flagged or missing price keeps its story. Only a false chart or percentage is replaced, by its
  reason in plain words, in that spot.
- A company with no name or ticker on file keeps its story.

## Data and code

| Piece | Where |
|---|---|
| Compute | `backend/dashboards/front_page/` (pure): stories and counts in `__init__.py`, `figures.py`, `names.py`, `prices.py` |
| Route | `GET /dashboards/front-page?asof=&since=` (`last_night`, `7d` or a date; a date outside the record is 422) |
| Shared readers | `baskets`, `filings`, `nights`, `series`; the changes come from `dashboards/what_changed.py` and its router's readers |
| Cache key | `(clock, origin, since)`; each company's closes are a shared piece; the default view is warmed |
| Frontend | `frontend/src/dashboards/front-page/` (`words.ts` holds every headline) |
| Tests | `backend/tests/dashboards/test_front_page.py`, `test_front_page_route.py`, frontend `__tests__/` |

## As-of behavior

The night is the newest recorded night on or before the as-of. A past as-of reads closes, splits and price flags on
the public clock. Company names are today's. Countdowns count from the countdown origin. Every percentage is for the
night's own session, never today's.

## Rules not visible in code

- The lead is the larger of newly armed and left Armed, on the card with the most such names; under `LEAD_MIN` names
  on one card, one company leads. Why: one card moving together is a bigger story than one name.
- A name that left Armed takes its reason from what the newer card records: a risk signal that holds it off, its
  place on the card, a trigger that stopped. With none recorded the page says the record does not say why; it never
  infers one.
- "Newly armed on a card" and the change in armed companies are labeled apart. Why: a name already armed on another
  card arms here without adding a company.
- A figure on a pill comes from a signal's stored detail. Insider buys keep theirs only in the sentence, so one fully
  anchored parse reads it, and a sentence that does not match shows whole. Why: a guessed figure would read as a fact.
- A breakdown already there on the earlier night that only took a new date is "still below its level", not news.
- A level recorded before a split is adjusted for it, and not drawn when it fits neither price scale.
- The armed run counts recorded sessions, and says "over" when it reaches the start of the record or of the calendar
  read. Then no return since arming is shown.
- Armed orange marks only Armed: filled for armed, hollow for left Armed. Why: left Armed is not a sell.

## Known limits

- It compares two nights, not the path between, as What Changed does.
- An older night whose card would not load reads as not armed in the night bars and in a name's run.
- A fresh breakout is known from the changes alone, so a name that armed on an older trigger has no breakout pill.
- What Changed keeps its selection in the page, so the link to it opens on its default night.
