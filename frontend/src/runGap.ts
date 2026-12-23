// The words for a job's newest run that cannot be shown: its record could not be read (`newer_unreadable`), or could
// not be saved (`unsaved_at`). The line beside them is then an earlier run's. Shared by Admin and the dashboards.

export interface RunGap {
  newer_unreadable?: number;
  unsaved_at?: string | null;
}

const stamp = (iso: string) => `${new Date(iso).toISOString().slice(0, 16).replace("T", " ")} UTC`;

/** Null when the run shown is the newest. `shown` false = there is no run to show. */
export function runGapWords(g: RunGap, shown = true): string | null {
  const n = g.newer_unreadable ?? 0;
  const parts: string[] = [];
  if (n > 0) {
    const what =
      n === 1 ? "the newest run's record could not be read" : `the ${n} newest run records could not be read`;
    parts.push(shown ? `${what}; showing ${n === 1 ? "the run before it" : "an earlier run"}` : what);
  }
  if (g.unsaved_at) parts.push(`a run on ${stamp(g.unsaved_at)} could not save its record, so its result is not shown`);
  return parts.length > 0 ? parts.join(" · ") : null;
}

/** The words as a sentence. */
export function runGapLine(g: RunGap, shown = true): string | null {
  const w = runGapWords(g, shown);
  return w ? `${w[0].toUpperCase()}${w.slice(1)}.` : null;
}
