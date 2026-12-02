import { useQueueDecisions, type QueueDecisionsRowOut } from "../api/hooks";
import { errText } from "../workbench/format";

// Steward decisions per week, the quiet card under Owed on the Admin Overview (docs/ADMIN.md): for each queue, the
// decisions the steward made and the ones undone in each of the last twelve weeks, counted by the server from the
// queues' append-only decision rows. A READ only. QUIET throughout (invariant 7, WB#3): a count of past work is
// never owed, so nothing here is loud. A queue whose rows cannot give an honest count shows the server's one-line
// reason in place of numbers; no number is ever made up for it.

/** "Nov 30" for a week's Monday (the date is a calendar day, read without a time zone). */
export function weekLabel(weekStart: string): string {
  const [y, m, d] = weekStart.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
}

/** One week's cell: "4", "4 · 1 undone", or a quiet dot for a week with neither. */
export function weekWords(made: number, undone: number): string {
  if (made === 0 && undone === 0) return "·";
  return undone > 0 ? `${made} · ${undone} undone` : String(made);
}

function Row({ q, weeks }: { q: QueueDecisionsRowOut; weeks: string[] }) {
  if (!q.countable) {
    return (
      <tr data-testid={`adm-decisions-${q.key}`}>
        <th scope="row" className="adm-decisions-label">
          {q.label}
        </th>
        <td colSpan={weeks.length} className="adm-sub">
          {q.reason}
        </td>
      </tr>
    );
  }
  const by = new Map((q.weeks ?? []).map((w) => [w.week_start, w]));
  return (
    <tr data-testid={`adm-decisions-${q.key}`}>
      <th scope="row" className="adm-decisions-label">
        {q.label}
      </th>
      {weeks.map((w) => {
        const c = by.get(w);
        return <td key={w}>{weekWords(c?.made ?? 0, c?.undone ?? 0)}</td>;
      })}
    </tr>
  );
}

export function QueueDecisions() {
  const q = useQueueDecisions();
  if (q.isError) {
    return (
      <section className="adm-card" data-testid="adm-decisions">
        <div className="adm-h">Steward decisions per week</div>
        <div className="adm-err">{errText(q.error)}</div>
      </section>
    );
  }
  const d = q.data;
  if (!d) return null;
  return (
    <section className="adm-card" data-testid="adm-decisions">
      <div className="adm-h">Steward decisions per week</div>
      <div className="adm-sub">
        Decisions you made in each queue over the last {d.weeks.length} weeks, by the week&apos;s Monday (weeks run
        Monday to Sunday, {d.time_zone}; the last is in progress). An undo counts in the week it was made. The
        system&apos;s own resolutions are not counted.
      </div>
      <div className="adm-tblscroll">
        <table className="sf-table adm-users-table" data-testid="adm-decisions-table">
          <thead>
            <tr>
              <th scope="col">Queue</th>
              {d.weeks.map((w) => (
                <th scope="col" key={w}>
                  {weekLabel(w)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {d.queues.map((row) => (
              <Row key={row.key} q={row} weeks={d.weeks} />
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
