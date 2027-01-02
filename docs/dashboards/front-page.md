# Front Page

`front-page` · follows the as-of dial, with its own `since` selector · rules: [DASHBOARDS](../DASHBOARDS.md)

## What it shows

What happened last night, and why. The changes are [What Changed](what-changed.md)'s own, told as one story per
company across its cards instead of one line per change. Two views of one read:

- **Front page:** a lead, the names newly armed and the names that left Armed with the recorded reason, filings and
  company news, the cards that moved, entry windows closing, then every other company in the fine print.
- **Night map:** one row per card that changed and one square per company on it, lost ground to the left and gained
  ground to the right.

A company opens on its chart, its cards and every line of the record with its source in words. A signal several cards
hold is printed once and names them; many filings fold behind their number. The page prints its lead and
order rules.

## Who counts

- What Changed's cards and changes. A card with no recorded call, or one that would not load, is counted in the foot
  line with its name on hover.
- Every company with a change has one story, in the first tier it qualifies for. One that armed on a card and left
  another is in both lists, each told from its own side, so a list is as long as its count. Nothing is dropped: a
  folded list offers the rest, and every line is in the company's record. Context and Bench never vote, so they never reach it.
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
night's own session, never today's. Only a live view names the session it is for, with its date: the newest recorded
night can be older than the last session. While another night loads, the old one fades and both are named.

## Rules not visible in code

- The lead is the larger of newly armed and left Armed, on the card with the most such names; under `LEAD_MIN` names
  on one card, one company leads. Why: one card moving together is a bigger story than one name.
- A name that left Armed takes its reason from the row of the night it left, and that row is judged against the
  roster it was recorded from: a risk signal that holds it off, its place on the card, a trigger that stopped. Why: a
  name benched over the weekend did not leave because of it. Coming off the roster since, or an entry window that had
  ended, is said beside the reason without blame. With none recorded the page says the record does not say why; it
  never infers one.
- A card stored before it kept withheld names records no cause, only the risks that stood on a name. Each is named by
  its kind and figure ("2.2% under its base") beside the leaving, never as its cause, and a lead groups its leavers by
  them. Why: one plain sentence for every row says nothing. A severe risk that withholds a name is named the same way,
  but as the cause, because there the record gives it.
- A headline names one risk, the record's first, whose level the chart draws. The line under it gives two more at most
  and counts the rest, a row with no headline gives one and counts the rest, and the company's record lists all. Why:
  a headline that lists every risk is a paragraph.
- Two cards left for different reasons, or after different runs, are two lines.
- A name that armed with no signal of the night shows what it is armed on, as an earlier signal with its date, and a
  risk the earlier card had on it that has lifted. With neither, the page says the record does not say.
- "Newly armed on a card" and the change in armed companies are labeled apart. Why: a name already armed on another
  card arms here without adding a company.
- A figure on a pill comes from a signal's stored detail. Insider buys keep theirs only in the sentence, so one fully
  anchored parse reads it, and a sentence that does not match shows whole. Why: a guessed figure would read as a fact.
- A fall already there on the earlier night that only took a new date is "still below its level", not news. The same
  fall is the same base (its breakout date) or the same cross of an average; a fall through a newer base is news.
- The headline and the chart take their level from one signal, on the chart's price scale. A level recorded before a
  split is adjusted for it; one that fits neither scale is not drawn, and the headline then names no price.
- A card that is new, or has no call that could be read, has no entry window checked, and the page says so.
- The armed run counts recorded sessions, and says "over" when it reaches the start of the record or of the calendar
  read. Then no return since arming is shown.
- Armed orange marks only Armed: filled for armed, hollow for left Armed. Why: left Armed is not a sell.

## Known limits

- It compares two nights, not the path between, as What Changed does.
- An older night whose card would not load reads as not armed in the night bars and in a name's run.
- A fresh breakout is known from the changes alone, so a name that armed on an older trigger has no breakout pill.
- What Changed keeps its selection in the page, so the link to it opens on its default night.
