import { closeReasonLine, fmtReturn, returnLabel } from "../../scoreboard/rows";
import { noForwardBar } from "../../scoreboard/scorecard";
import { dayCount, daysFrom, fmtDate } from "../../util/format";
import type { OperatorSpanOut, ScoreboardEpisodeOut, ScoreboardResponse } from "./useRecordWeek";

// Pure view logic for This Week on the Record: which record events fall in the window, as rows. Windows are
// CALENDAR days (the frontend has no session calendar). Rows are ordered by date only, never by grade, conviction
// or setup strength (invariant 4). Nothing after the as-of appears except the arm-time dates `arm_until` and
// `exit_by` (invariant 1).

export const WINDOWS = [7, 14, 30] as const;
export type WindowDays = (typeof WINDOWS)[number];

export type SectionKey = "armed" | "dearmed" | "finished" | "decisions" | "closing" | "ends";

export const BACK_SECTIONS: readonly SectionKey[] = ["armed", "dearmed", "finished", "decisions"];
export const AHEAD_SECTIONS: readonly SectionKey[] = ["closing", "ends"];

export const SECTION_TITLE: Record<SectionKey, string> = {
  armed: "Armed",
  dearmed: "De-armed",
  finished: "Finished",
  decisions: "Your decisions",
  closing: "Entry windows closing",
  ends: "Scoring ends",
};

/** The one quiet line an empty section reads. */
export function emptyLine(key: SectionKey, days: number): string {
  const d = `${days} days`;
  switch (key) {
    case "armed":
      return `Nothing new armed in the last ${d}.`;
    case "dearmed":
      return `Nothing de-armed in the last ${d}.`;
    case "finished":
      return `No episode finished scoring in the last ${d}.`;
    case "decisions":
      return `No decision logged in the last ${d}.`;
    case "closing":
      return `No live entry window closes in the next ${d}.`;
    case "ends":
      return `No scoring window ends in the next ${d}.`;
  }
}

export type Phase = "armed" | "holding" | "cooling" | "final";

/** The phase word, one precedence shared by the dashboards: Live ("armed") wins, then Holding, Cooling, Final.
 *  `held` is the separate "you hold it" mark, set only beside "armed" (the word "holding" already says it). */
export function phaseOf(e: ScoreboardEpisodeOut): { phase: Phase | null; held: boolean } {
  const held = e.operator?.action === "took" && e.operator.running === true;
  if (e.status === "open") return { phase: "armed", held };
  if (held) return { phase: "holding", held: false };
  if (e.status === "closed" && !e.matured) return { phase: "cooling", held: false };
  if (e.status === "closed" && e.matured) return { phase: "final", held: false };
  return { phase: null, held: false };
}

export type RowReturn = { text: string; cls: string; label: string };

export type WeekRow = {
  key: string;
  section: SectionKey;
  date: string;
  /** Whole days from the as-of: negative looking back, 0 or more looking ahead. */
  days: number;
  ticker: string;
  thesisId: string;
  thesisName: string;
  what: string;
  ret: RowReturn | null;
  phase: Phase | null;
  held: boolean;
  notScored: boolean;
  /** An off-record span has no episode (and no scorecard). */
  offRecord: boolean;
  ep: ScoreboardEpisodeOut | null;
  securityId: string | null;
};

/** Calendar-day shift of an ISO date. */
export function addDays(iso: string, n: number): string {
  const t = Date.parse(`${iso}T00:00:00Z`) + n * 86_400_000;
  return new Date(t).toISOString().slice(0, 10);
}

/** True when `d` is in (asof - days, asof]. */
export function inBack(d: string | null | undefined, asof: string, days: number): d is string {
  return !!d && d > addDays(asof, -days) && d <= asof;
}

/** True when `d` is in [asof, asof + days]: the as-of itself counts, so a window closing today is not dropped. */
export function inAhead(d: string | null | undefined, asof: string, days: number): d is string {
  return !!d && d >= asof && d <= addDays(asof, days);
}

const epReturn = (e: ScoreboardEpisodeOut): RowReturn => {
  const r = fmtReturn(noForwardBar(e) ? null : e.forward_return);
  return { text: r.text, cls: r.cls, label: returnLabel(e) };
};

function epRow(
  section: SectionKey,
  date: string,
  what: string,
  ret: RowReturn | null,
  e: ScoreboardEpisodeOut,
  thesisName: string,
  asof: string,
): WeekRow {
  const { phase, held } = phaseOf(e);
  return {
    key: `${section}|${e.thesis_id}|${e.security_id}|${e.arm_date}`,
    section,
    date,
    days: daysFrom(asof, date) ?? 0,
    ticker: e.ticker ?? "—",
    thesisId: e.thesis_id,
    thesisName,
    what,
    ret,
    phase,
    held,
    notScored: e.censored_start || e.ingest_flagged,
    offRecord: false,
    ep: e,
    securityId: e.security_id,
  };
}

function spanRow(
  date: string,
  what: string,
  s: OperatorSpanOut,
  thesisId: string,
  thesisName: string,
  asof: string,
  closing: boolean,
): WeekRow {
  const r = fmtReturn(s.operator_return);
  const running = s.running && !closing;
  return {
    key: `decisions|span|${thesisId}|${s.take_id}|${closing ? "close" : "take"}`,
    section: "decisions",
    date,
    days: daysFrom(asof, date) ?? 0,
    ticker: s.ticker ?? "—",
    thesisId,
    thesisName,
    what,
    ret: { text: r.text, cls: r.cls, label: `your return · ${running ? "running" : "realized"}` },
    phase: s.running ? "holding" : null,
    held: false,
    notScored: false,
    offRecord: true,
    ep: null,
    securityId: s.security_id ?? null,
  };
}

const byDateThen = (back: boolean) => (a: WeekRow, b: WeekRow) =>
  (a.date === b.date ? 0 : (a.date < b.date ? -1 : 1) * (back ? -1 : 1)) ||
  a.ticker.localeCompare(b.ticker) ||
  a.thesisName.localeCompare(b.thesisName) ||
  a.key.localeCompare(b.key);

/** Every section, always present (an empty one is still a section), rows by date only. */
export function buildWeek(data: ScoreboardResponse, asof: string, days: number): Record<SectionKey, WeekRow[]> {
  const out: Record<SectionKey, WeekRow[]> = { armed: [], dearmed: [], finished: [], decisions: [], closing: [], ends: [] };
  for (const t of data.theses) {
    for (const e of t.episodes) {
      if (inBack(e.arm_date, asof, days)) {
        const what = e.arm_until ? `armed; entry window to ${fmtDate(e.arm_until)}` : "armed";
        out.armed.push(epRow("armed", e.arm_date, what, epReturn(e), e, t.name, asof));
      }
      if (inBack(e.dearm_date, asof, days)) {
        out.dearmed.push(
          epRow("dearmed", e.dearm_date, closeReasonLine(e.close_reason, e.dearm_detail), epReturn(e), e, t.name, asof),
        );
      }
      if (e.matured && e.status === "closed" && inBack(e.exit_by, asof, days)) {
        out.finished.push(epRow("finished", e.exit_by, "scoring window ended", epReturn(e), e, t.name, asof));
      }
      const op = e.operator;
      if (op && inBack(op.decision_date, asof, days)) {
        if (op.action === "took") {
          const r = fmtReturn(op.operator_return);
          const ret = { text: r.text, cls: r.cls, label: `your return · ${op.running ? "running" : "realized"}` };
          out.decisions.push(epRow("decisions", op.decision_date, "you took it", ret, e, t.name, asof));
        } else {
          const r = fmtReturn(noForwardBar(e) ? null : e.forward_return);
          const ret = { text: r.text, cls: r.cls, label: `record · ${returnLabel(e)}` };
          out.decisions.push(epRow("decisions", op.decision_date, "you passed", ret, e, t.name, asof));
        }
      }
      if (e.status === "open" && inAhead(e.arm_until, asof, days)) {
        const n = daysFrom(asof, e.arm_until) ?? 0;
        const what = `entry window closes ${n === 0 ? "today" : `in ${dayCount(n)}`}`;
        out.closing.push(epRow("closing", e.arm_until, what, epReturn(e), e, t.name, asof));
      }
      if (e.status === "closed" && !e.matured && inAhead(e.exit_by, asof, days)) {
        const n = daysFrom(asof, e.exit_by) ?? 0;
        const what = `scoring ends ${n === 0 ? "today" : `in ${dayCount(n)}`}`;
        out.ends.push(epRow("ends", e.exit_by, what, epReturn(e), e, t.name, asof));
      }
    }
    for (const s of t.operator_spans) {
      if (inBack(s.take_date, asof, days)) {
        out.decisions.push(spanRow(s.take_date, "you took it (off record)", s, t.thesis_id, t.name, asof, false));
      }
      if (inBack(s.close_date, asof, days)) {
        out.decisions.push(spanRow(s.close_date, "you closed it (off record)", s, t.thesis_id, t.name, asof, true));
      }
    }
  }
  for (const k of BACK_SECTIONS) out[k].sort(byDateThen(true));
  for (const k of AHEAD_SECTIONS) out[k].sort(byDateThen(false));
  return out;
}

/** The quiet line under the title: the window, and the calendar-day rule. */
export function workLine(asof: string, days: number): string {
  return `${days} days back to ${fmtDate(asof)} and ${days} days ahead. Calendar days, not market sessions. Entry windows and scoring ends are dates set when the arm was recorded.`;
}
