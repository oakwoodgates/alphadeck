import { closeReasonLine, fmtReturn, returnLabel } from "../../scoreboard/rows";
import { noForwardBar } from "../../scoreboard/scorecard";
import { fmtDay } from "../../components/valueWords";
import type { TimelineEpisode, TimelineThesis } from "./useRecordTimeline";

// Pure display logic for the Record Timeline (no React). It orders and lays out what the Scoreboard response
// already says; it computes no outcome statistic (docs/DASHBOARDS.md rule 6) and ranks nothing by grade,
// conviction or setup strength (invariant 4): groups by timing state, rows by arm date.

export const PX_PER_DAY = 4;
export const NAME_W = 168; // px; the pinned name column
const DAY_MS = 86_400_000;

export type RangeKey = "3" | "6" | "12" | "all";
export const DEFAULT_RANGE: RangeKey = "6";
const MONTHS: Record<Exclude<RangeKey, "all">, number> = { "3": 3, "6": 6, "12": 12 };

/** Whole days since the epoch for a YYYY-MM-DD date (UTC; no clock, no time zone drift). */
export function dayNum(iso: string): number {
  return Math.floor(Date.parse(`${iso}T00:00:00Z`) / DAY_MS);
}

// ---- the phase rule ----

export type Phase = "live" | "cooling" | "final";

/** Live = armed at the record edge (even when matured); cooling = closed, not matured; final = matured and closed. */
export function phaseOf(e: TimelineEpisode): Phase {
  if (e.status === "open") return "live";
  return e.matured ? "final" : "cooling";
}
/** Holding = the user logged "took" and the position is still running, whatever the episode's status. */
export function isHolding(e: TimelineEpisode): boolean {
  return e.operator?.action === "took" && e.operator.running === true;
}
/** Not scored is a mark, not a phase: the start is unknown, or the arm rested on flagged ingest. */
export function notScored(e: TimelineEpisode): boolean {
  return e.censored_start || e.ingest_flagged;
}

// ---- range ----

/** The as-of minus N calendar months, as a day number. */
export function rangeStartDay(asof: string, range: RangeKey): number | null {
  if (range === "all") return null;
  const d = new Date(`${asof}T00:00:00Z`);
  d.setUTCMonth(d.getUTCMonth() - MONTHS[range]);
  return Math.floor(d.getTime() / DAY_MS);
}

/** The last day an episode has anything on the axis: its de-arm, its scored window's end, or its arm. */
export function spanEndDay(e: TimelineEpisode, asofDay: number): number {
  const ends = [dayNum(e.arm_date)];
  if (e.dearm_date) ends.push(dayNum(e.dearm_date));
  if (e.exit_by) ends.push(dayNum(e.exit_by));
  if (e.status === "open") ends.push(asofDay);
  return Math.max(...ends);
}

/** An episode is in a range when any part of it reaches the range start. */
export function inRange(e: TimelineEpisode, asof: string, range: RangeKey): boolean {
  const start = rangeStartDay(asof, range);
  return start === null || spanEndDay(e, dayNum(asof)) >= start;
}

const NEXT_WIDER: Record<Exclude<RangeKey, "all">, RangeKey> = { "3": "6", "6": "12", "12": "all" };

/** The chips worth drawing: a narrower range appears only when it shows fewer episodes than the next wider one
 *  (a control renders only when it changes what the page shows), and "All" appears only beside another chip. */
export function rangeChips(all: readonly TimelineEpisode[], asof: string): RangeKey[] {
  const count = (r: RangeKey) => all.filter((e) => inRange(e, asof, r)).length;
  const chips = (["3", "6", "12"] as const).filter((r) => count(r) < count(NEXT_WIDER[r]));
  return chips.length ? [...chips, "all"] : [];
}

/** The chip to press for a chosen range. A range dropped from the chips because a wider one shows the same
 *  episodes is pressed as the narrowest chip that shows that same set, so one chip is always on. */
export function effectiveRange(chosen: RangeKey, chips: readonly RangeKey[], all: readonly TimelineEpisode[], asof: string): RangeKey {
  if (!chips.length || chips.includes(chosen)) return chosen;
  const count = (r: RangeKey) => all.filter((e) => inRange(e, asof, r)).length;
  return chips.find((c) => count(c) === count(chosen)) ?? chosen;
}

export const rangeLabel = (r: RangeKey) => (r === "all" ? "All" : `${r} mo`);

// ---- groups and rows ----

export type Group = {
  thesis: TimelineThesis;
  rows: TimelineEpisode[];
  live: number;
  cooling: number;
  final: number;
  holding: number;
  latestArm: string;
};

/** Rows newest arm first; ticker then security id break ties so the order is stable. */
export function sortRows(rows: readonly TimelineEpisode[]): TimelineEpisode[] {
  return [...rows].sort(
    (a, b) =>
      b.arm_date.localeCompare(a.arm_date) ||
      (a.ticker ?? "").localeCompare(b.ticker ?? "") ||
      a.security_id.localeCompare(b.security_id),
  );
}

/** The thesis groups of the episodes in range. Order is a timing-state order: a group with a live episode first,
 *  then the group's latest arm date (newest first), then name. It never reads grade, conviction or setup
 *  strength (invariant 4). A thesis with no episode in range is not a group (the page counts what is hidden). */
export function buildGroups(theses: readonly TimelineThesis[], asof: string, range: RangeKey): Group[] {
  const groups: Group[] = [];
  for (const t of theses) {
    const rows = sortRows(t.episodes.filter((e) => inRange(e, asof, range)));
    if (!rows.length) continue;
    groups.push({
      thesis: t,
      rows,
      live: rows.filter((e) => phaseOf(e) === "live").length,
      cooling: rows.filter((e) => phaseOf(e) === "cooling").length,
      final: rows.filter((e) => phaseOf(e) === "final").length,
      holding: rows.filter(isHolding).length,
      latestArm: rows[0].arm_date,
    });
  }
  return groups.sort(
    (a, b) =>
      Number(b.live > 0) - Number(a.live > 0) ||
      b.latestArm.localeCompare(a.latestArm) ||
      a.thesis.name.localeCompare(b.thesis.name),
  );
}

/** A group with nothing live, cooling or held is over, so it starts folded (its counts stay on the heading). */
export function startsFolded(g: Group): boolean {
  return g.live === 0 && g.cooling === 0 && g.holding === 0;
}

export function groupCounts(g: Group): string {
  const parts = [`${g.rows.length} ${g.rows.length === 1 ? "episode" : "episodes"}`];
  if (g.live) parts.push(`${g.live} live`);
  if (g.cooling) parts.push(`${g.cooling} cooling`);
  if (g.final) parts.push(`${g.final} final`);
  return parts.join(" · ");
}

// ---- axis and geometry ----

export type Axis = { startDay: number; endDay: number; asofDay: number; width: number };

/** The shared axis: from the range start (or the earliest arm for All) to the later of the as-of and the furthest
 *  exit-by on screen, plus a margin. */
export function buildAxis(rows: readonly TimelineEpisode[], asof: string, range: RangeKey): Axis {
  const asofDay = dayNum(asof);
  const rs = rangeStartDay(asof, range);
  const earliest = rows.length ? Math.min(...rows.map((e) => dayNum(e.arm_date))) : asofDay;
  const startDay = rs ?? earliest;
  const lastExit = rows.reduce((m, e) => (e.exit_by ? Math.max(m, dayNum(e.exit_by)) : m), asofDay);
  const endDay = Math.max(asofDay, lastExit) + 5;
  return { startDay, endDay, asofDay, width: (endDay - startDay) * PX_PER_DAY };
}
export const xOf = (axis: Axis, day: number) => (day - axis.startDay) * PX_PER_DAY;

export type Seg = { kind: "armed" | "window" | "horizon"; from: number; to: number };
export type Geometry = {
  segs: Seg[];
  /** day of the entry-window end, when the response has one */
  armUntil: number | null;
  /** the bar's left end is open: the true start is unknown (censored) or lies before the range */
  openLeft: boolean;
  openReason: "censored" | "range" | null;
};

/** One episode's bar as day segments. The armed segment ends at the de-arm, or at the as-of while open, and never
 *  later than the as-of. The scoring window runs on to exit-by: its part up to the as-of is drawn as window, the
 *  part beyond the as-of as horizon (exit-by is set at arm time, so it is a known date, not history). */
export function geometry(e: TimelineEpisode, axis: Axis): Geometry {
  const armDay = dayNum(e.arm_date);
  const clipped = armDay < axis.startDay;
  const from = Math.max(armDay, axis.startDay);
  const dearm = e.status === "open" || !e.dearm_date ? axis.asofDay : dayNum(e.dearm_date);
  const armedEnd = Math.min(dearm, axis.asofDay);
  const segs: Seg[] = [];
  if (armedEnd >= axis.startDay) {
    segs.push({ kind: "armed", from, to: Math.max(armedEnd, from) });
  }
  const exit = e.exit_by ? dayNum(e.exit_by) : null;
  if (exit !== null && exit > armedEnd) {
    const windowFrom = Math.max(armedEnd, axis.startDay);
    if (exit <= axis.asofDay) {
      if (exit > windowFrom || (segs.length === 0 && exit >= windowFrom)) {
        segs.push({ kind: "window", from: windowFrom, to: exit });
      }
    } else {
      if (windowFrom < axis.asofDay) segs.push({ kind: "window", from: windowFrom, to: axis.asofDay });
      segs.push({ kind: "horizon", from: Math.max(windowFrom, axis.asofDay), to: exit });
    }
  }
  const rawArmUntil = e.arm_until ? dayNum(e.arm_until) : null;
  return {
    segs,
    armUntil: rawArmUntil !== null && rawArmUntil >= axis.startDay ? rawArmUntil : null,
    openLeft: e.censored_start || clipped,
    openReason: e.censored_start ? "censored" : clipped ? "range" : null,
  };
}

export type Tick = { day: number; label: string };
/** A tick on the first of each month on the axis; January and the first tick carry the year. */
export function monthTicks(axis: Axis): Tick[] {
  const out: Tick[] = [];
  const s = new Date(axis.startDay * DAY_MS);
  let y = s.getUTCFullYear();
  let m = s.getUTCMonth() + (s.getUTCDate() > 1 ? 1 : 0);
  for (;;) {
    const day = Math.floor(Date.UTC(y, m, 1) / DAY_MS);
    if (day >= axis.endDay) break;
    const d = new Date(day * DAY_MS);
    const month = d.toLocaleDateString("en-US", { month: "short", timeZone: "UTC" });
    out.push({ day, label: d.getUTCMonth() === 0 || !out.length ? `${month} ${d.getUTCFullYear()}` : month });
    m += 1;
    if (m > 11) {
      m = 0;
      y += 1;
    }
  }
  return out;
}

// ---- words ----

/** The hover text: dates, return (running or realized), the close reason in plain English, and any mark. */
export function episodeTitle(e: TimelineEpisode): string {
  const lines = [`${e.ticker ?? "—"}${e.company_name ? ` · ${e.company_name}` : ""}`];
  lines.push(`armed ${fmtDay(e.arm_date)} → ${e.dearm_date ? fmtDay(e.dearm_date) : "still armed"}`);
  if (e.exit_by) lines.push(`scored window to ${fmtDay(e.exit_by)}`);
  if (e.arm_until) lines.push(`entry window to ${fmtDay(e.arm_until)}`);
  const r = fmtReturn(noForwardBar(e) ? null : e.forward_return);
  lines.push(`${returnLabel(e)}: ${r.text}`);
  lines.push(e.status === "open" ? "still armed at the record edge" : closeReasonLine(e.close_reason, e.dearm_detail));
  lines.push(`phase: ${phaseOf(e)}${isHolding(e) ? " · you took it, position running" : ""}`);
  if (e.censored_start) lines.push("start unknown: the record began mid-arm (not scored)");
  if (e.ingest_flagged) lines.push(`${e.ingest_note ?? "the arm rested on partial or late-ingested data"} (not scored)`);
  return lines.join("\n");
}
