# Record Timeline

`record-timeline` · follows the as-of dial · rules: [DASHBOARDS](../DASHBOARDS.md)

## What it shows

Every arm episode of the [Scoreboard](../SCOREBOARD.md) record as a bar on one calendar axis, so what is still in play is whatever crosses the as-of line. Unit: one episode, grouped under its thesis.

A thick segment runs while armed (arm date to de-arm, or to the as-of while open). A thin segment runs on to `exit_by`, the scored window. A small tick marks the entry window's end (`arm_until`). The part of the window past the as-of is dashed and lighter: `exit_by` is set at arm time, so it is a known horizon, not history. Hover gives dates, the return (running or realized) and the close reason; a click opens the Scoreboard's episode drawer.

## Who counts

Every episode the Scoreboard serves at the as-of, archived cards included (marked "archived"). Context and Bench do not enter. A not-scored episode (start unknown, or flagged ingest) stays, marked; an open left edge means the start is unknown or before the range. Nothing is aggregated.

## Data and code

| Piece | Where |
|---|---|
| Compute | none; reads `GET /scoreboard` (default edition, archived included) |
| Route | none of its own |
| Shared readers | `frontend/src/scoreboard/` (labels, drawer) |
| Cache key | client `["scoreboard", "record-timeline", asof]`, refreshed with the Scoreboard's |
| Frontend | `frontend/src/dashboards/record-timeline/` |
| Tests | frontend tests in `__tests__/` |

## As-of behavior

Follows the dial. Nothing after the as-of is drawn as an event: an open bar stops at the as-of, and only the dashed horizon reaches past it. It opens scrolled to the as-of line.

## Rules not visible in code

- Phase: live is `status` open (even when matured); cooling is closed and not matured; final is matured and closed; holding (a running "took") adds a ring. One accent, for live bars only (invariant 7).
- Groups sort by timing, never grade or conviction (invariant 4): any live episode first, then the newest arm date, then name. Rows sort newest arm first.
- A group with nothing live, cooling or held starts folded; counts stay on its heading (WB#2). The user's folds and Fold all win.
- The range defaults to a fixed six months; a chip shows only when it changes the page, and the hidden count is stated.

## Known limits

- The drawer's buttons are re-wired here, not shared with the Scoreboard.
- Fixed pixels per day, so "All" scrolls far.
