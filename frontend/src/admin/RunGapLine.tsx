import { runGapLine, type RunGap } from "../runGap";

/** The loud line under a job's run when that run is not the newest; nothing when it is. */
export function RunGapLine({ gap, shown, testId }: { gap: RunGap; shown?: boolean; testId: string }) {
  const line = runGapLine(gap, shown);
  return line ? (
    <div className="adm-line adm-loud" data-testid={testId}>
      {line}
    </div>
  ) : null;
}
