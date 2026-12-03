# Results Wall

`results-wall` · follows the as-of dial · rules: [DASHBOARDS](../DASHBOARDS.md)

## What it shows

How the finished arms went, at a glance: one small tile per finished episode (status `closed` and `matured`), grouped
under its card. Each tile has the ticker, the path of closes from arm to exit, the realized return, and the arm and
exit dates. It re-presents the [SCOREBOARD](../SCOREBOARD.md) record without its ledger columns.

## Who counts

- Tiles: every closed, matured episode of every card, archived cards included. Live arms and cooling arms (closed,
  not yet matured) are not tiles; a quiet line counts them and links to Record Lanes.
- A `censored_start` or `ingest_flagged` episode stays, grayed and marked "not scored" at the end of its group, and is
  counted in the group head and the work line (WB#2).
- A tile with no usable bars says so in words (`insufficient_prices`, or a single bar).
- No aggregates: no hit rate, average or median. Outcome statistics by market-cap tier belong to the
  [Track Record](track-record.md) (rule 6).

## Data and code

| Piece | Where |
|---|---|
| Compute | none |
| Route | reads `GET /scoreboard` (the default edition, `include_archived`) |
| Shared readers | none; imports `scoreboard/rows`, `EpisodeScorecard`, `Drawer`, `CompanyDrawer` |
| Cache key | none; the client key `["scoreboard", "results-wall", asof]` rides the Scoreboard's invalidation |
| Frontend | `frontend/src/dashboards/results-wall/` |
| Tests | frontend `__tests__/` only |

## As-of behavior

The Scoreboard's: bars and episodes are read on the public clock at the as-of, so nothing after it is on the wall.

## Rules not visible in code

- One shared y-scale, percent from entry, so a 3% wiggle never looks like a 40% move. Its half-range is the largest
  move of any scored tile, held between `FLOOR` and `CAP` (`wall.ts`); a path past it is clipped at the tile edge,
  marked, and counted. The printed return is always the true one. The x-axis is each tile's own span.
- Entry is `entry_close`, else `path[0]` (the scored window's first close, the same bar). If the two disagree the
  tile draws no path and says so; it never picks one.
- Groups by most recent exit, newest first; tiles by exit date, newest first. The sort chip "largest move first" is
  by absolute realized return (rule 3). Nothing orders by grade, conviction or setup strength.
- The sign tone marks only the return; no accent (invariant 7).

## Known limits

- Tiles from a card's own span are not comparable on time, only on percent.
- A not-scored tile never moves the scale.
