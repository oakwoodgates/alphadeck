# Your Calls

`your-calls` · follows the as-of dial · rules: [DASHBOARDS](../DASHBOARDS.md)

## What it shows

The user's side of the record: what they decided on each arm, beside what the record did. Four sections: Needs an
answer, Holding, Passed, Closed out (the last two fold, each with its count). A row shows the ticker, the thesis,
the arm date, the record's return over its window, the user's own return, the stance at the take and the reason.
Tape look ([DASHBOARDS](../DASHBOARDS.md) Looks); one accent: the Needs an answer heading.

## Who counts

- Every Scoreboard episode with a decision, plus every armed episode with none, and every off-record operator span.
- A closed arm with no decision logged is not a row; a quiet line counts it. A voided decision is not a row; the
  quiet line counts it. A thesis's `decision_anomaly` shows as a quiet note.
- Archived cards ride, as on the Scoreboard. Context and Bench are as the Scoreboard serves them.

## Data and code

| Piece | Where |
|---|---|
| Compute | none: reads `GET /scoreboard` (default edition) |
| Route | none of its own |
| Shared readers | `frontend/src/scoreboard/` predicates, `EpisodeScorecard` and `Drawer` (imported, unchanged) |
| Cache key | `["scoreboard", "your-calls", asof]`, refreshed with the Scoreboard |
| Frontend | `frontend/src/dashboards/your-calls/` |
| Tests | `your-calls/__tests__/` |

## As-of behavior

Whatever the Scoreboard serves at the as-of: decisions after it are ignored there, and the page adds no read of its own.

## Rules not visible in code

- The sections use the Scoreboard's meanings: Needs an answer is armed with no decision; Holding is a running take
  (an episode's or an off-record span's). Why: the page must agree with the Scoreboard's chips.
- Needs an answer runs soonest `arm_until` first, then the later arm. Every other section runs latest decision first.
  Never by conviction or grade (invariant 4).
- Record and user returns sit side by side, with no difference, hit rate or average (SCOREBOARD, the operator
  track). Why: a pooled figure here would claim what the tiered report does not.
- An episode take reads "while armed" before `dearm_date` and "after de-arm" from it. A span reads "platform said"
  its verdict or state at the take, with the override mark.
- The phase word (live, holding, cooling, final) is plain text; a running take names the row Holding.

## Known limits

- Decisions are logged only in the Cockpit; the page has no controls.
- A span has no record return: it answers no arm.
