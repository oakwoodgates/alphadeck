// The mid-rank percentile the Hot Board's heat and the Theme Leaderboard's score share (docs/dashboards/hot-board.md,
// docs/dashboards/theme-leaderboard.md).

/** Each present value's percentile among the present values, a higher value = a higher percentile, the mid-rank
 *  over n - 1: (below + (equal - 1) / 2) / (n - 1), `equal` counting the value itself. The best of n is 1, the
 *  worst 0, a tie shares the average of the ranks it spans, a lone value is 0.5 (nothing to compare it with). A
 *  blank stays blank. */
export function percentiles(values: ReadonlyArray<number | null>): Array<number | null> {
  const present = values.filter((v): v is number => v !== null);
  const n = present.length;
  return values.map((v) => {
    if (v === null) return null;
    if (n === 1) return 0.5;
    let below = 0;
    let equal = 0;
    for (const w of present) {
      if (w < v) below += 1;
      else if (w === v) equal += 1;
    }
    return (below + (equal - 1) / 2) / (n - 1);
  });
}
