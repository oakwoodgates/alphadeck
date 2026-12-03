# Record Lanes

`record-lanes` · follows the as-of dial · rules: [DASHBOARDS](../DASHBOARDS.md)

## What it shows

The Scoreboard's episode ledger ([SCOREBOARD](../SCOREBOARD.md)) regrouped by lifecycle phase instead of by thesis,
so what is hot sits on top and what is over sits quiet. One row per episode: ticker, thesis, one phase word with its
clock, a small track (arm, `arm_until`, `exit_by`, the as-of), the return labeled running or realized, and the user's
decision. Tape look ([DASHBOARDS](../DASHBOARDS.md) Looks); one accent, for live arms only.

## Who counts

Every episode the Scoreboard returns at the as-of, archived cards included (marked), in exactly one lane:

- **Now:** armed at the record edge, plus any row whose user position is still running. Soonest-closing entry window
  first (a timing order).
- **Cooling:** closed, not matured. Soonest scoring end first.
- **Final:** closed and matured. Folded, grouped by thesis.
- **Not scored:** closed with `censored_start` or `ingest_flagged`. Folded. It is a mark, not a phase, and decides the
  lane only for closed rows.

Folds show their count. Only the rare exceptions keep a badge (censored, ingest-flagged, tape ends).

## Data and code

| Piece | Where |
|---|---|
| Compute | none; reads `GET /scoreboard` |
| Route | none of its own |
| Shared readers | none; imports the Scoreboard's helpers and drawer |
| Cache key | `["scoreboard", "record-lanes", asof]`, refreshed with the Scoreboard |
| Frontend | `frontend/src/dashboards/record-lanes/` |
| Tests | `record-lanes/__tests__/` |

## As-of behavior

The Scoreboard's own: the default edition at the as-of, on the public clock (invariant 1). Every countdown is
calendar days from the as-of.

## Rules not visible in code

- Live and Holding win over every mark. Why: an armed name stays visible even if its history is censored.
- Orders are by date only, never by conviction, grade or setup strength (invariant 4).
- No hit rates or averages. Why: the Track Record owns outcome statistics ([DASHBOARDS](../DASHBOARDS.md) rule 6).

## Known limits

- "N days left" counts calendar days: the frontend cannot call the backend's session countdown, so a window can
  read more days than sessions.
- The default edition only; there is no edition switcher.
