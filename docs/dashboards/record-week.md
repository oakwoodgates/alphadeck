# This Week on the Record

`record-week` · follows the as-of dial · rules: [DASHBOARDS](../DASHBOARDS.md)

## What it shows

What changed on the record lately and what comes due next, one row per item, over a window of 7, 14 or 30 calendar
days. Looking back from the as-of: Armed, De-armed, Finished (matured and closed,
with the realized return) and Your decisions (an episode's decision date; an off-record span's take and close
dates). Looking ahead from the as-of: Entry windows closing (live arms with `arm_until` ahead) and Scoring ends
(cooling arms with `exit_by` ahead). Both are dates set when the arm was recorded, so no lookahead.
Counts only: no hit rate or average (the Track Record owns those).

## Who counts

- Every episode and off-record span on the default edition, archived cards included.
- A row's muted phase word follows one rule: armed (open) wins over holding, then cooling, then final. A live arm
  you also hold adds a separate "you hold it" mark.
- A not-scored episode (censored start or flagged ingest) stays, marked "not scored". An empty section keeps its
  header and one quiet line.
- A took decision shows your return (running or realized); a pass shows the record's return, labeled "record".
  They never sit side by side.

## Data and code

| Piece | Where |
|---|---|
| Compute | none: reads `GET /scoreboard` |
| Route | `GET /scoreboard` (the Scoreboard's own) |
| Shared readers | none; imports `closeReasonLine`, `returnLabel`, `fmtReturn`, `EpisodeScorecard`, `Drawer` |
| Cache key | frontend query key `["scoreboard", "record-week", asof]` (refreshed by the nightly and logged-decision invalidations) |
| Frontend | `frontend/src/dashboards/record-week/` |
| Tests | frontend `__tests__/` only |

## As-of behavior

Looking back reads events dated in (as-of minus window, as-of]. Looking ahead reads [as-of, as-of plus window], and
only the arm-time dates `arm_until` and `exit_by`. Nothing dated after the as-of appears on a looking-back section.

## Rules not visible in code

- Windows are calendar days: the frontend has no market-session calendar, and counting sessions would need the
  backend. The page says so.
- Rows order by date only, never by grade, conviction or setup strength (invariant 4).
- The one accent marks an entry window closing for a live arm (invariant 7, WB#3).
- The as-of day is in the looking-ahead window, so a window closing today stays.

## Known limits

- Calendar days, not sessions: a 7-day window over a weekend holds fewer trading days.
- An episode with both an arm and a de-arm in the window shows in both.
- An off-record span has no scorecard; its row opens the Cockpit.
