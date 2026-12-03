import type { components } from "../../api/types.gen";
import { fmtDate } from "../../util/format";

// Pure lane logic for Record Lanes (docs/dashboards/record-lanes.md): which lane an episode rides, each lane's
// order, the phase word with its clock, and the two-clock track. No React, no fetch. Orders are by TIME only,
// never by conviction, grade or setup strength (invariant 4).

export type Episode = components["schemas"]["ScoreboardEpisodeOut"];
export type Thesis = components["schemas"]["ScoreboardThesisOut"];

export type LaneKey = "now" | "cooling" | "final" | "notScored";

/** One episode with the thesis it belongs to, flattened from the response. */
export type LaneRow = { key: string; ep: Episode; thesisName: string; archived: boolean };

export function flatten(theses: readonly Thesis[]): LaneRow[] {
  const out: LaneRow[] = [];
  for (const t of theses) {
    for (const ep of t.episodes) {
      out.push({
        key: `${ep.thesis_id}|${ep.security_id}|${ep.arm_date}`,
        ep,
        thesisName: t.name,
        archived: t.archived,
      });
    }
  }
  return out;
}

/** Live: armed at the record edge (even if matured: rare, still armed past exit-by). */
export const isLive = (e: Episode) => e.status === "open";

/** Holding: the user's position is still running, whatever the episode's status. */
export const isHolding = (e: Episode) => e.operator?.action === "took" && e.operator.running === true;

/** The one lane an episode rides. Now takes Live and Holding rows first; "not scored" decides the fold only for
 *  closed rows. Cooling is closed and not matured; Final is closed and matured. */
export function laneOf(e: Episode): LaneKey {
  if (isLive(e) || isHolding(e)) return "now";
  if (e.censored_start || e.ingest_flagged) return "notScored";
  return e.matured ? "final" : "cooling";
}

const cmp = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);
const tickerOf = (r: LaneRow) => r.ep.ticker ?? r.ep.security_id ?? "";
const byTicker = (a: LaneRow, b: LaneRow) => cmp(tickerOf(a), tickerOf(b)) || cmp(a.key, b.key);

/** Whole calendar days from `from` to `to` (negative when `to` is earlier). Calendar days, not sessions: the
 *  frontend cannot call the backend's countdown origin. */
export function daysBetween(from: string, to: string): number {
  const a = Date.parse(`${from.slice(0, 10)}T00:00:00Z`);
  const b = Date.parse(`${to.slice(0, 10)}T00:00:00Z`);
  return Math.round((b - a) / 86_400_000);
}

/** Now order: live rows with an open entry window first, soonest-closing window first; then live rows whose
 *  window has closed (or has none); then rows only held. Ties by ticker. */
export function nowRank(r: LaneRow, asof: string): [number, string] {
  const e = r.ep;
  if (isLive(e)) {
    if (e.arm_until && e.arm_until >= asof) return [0, e.arm_until];
    return [1, e.arm_until ?? "9999-12-31"];
  }
  return [2, e.exit_by ?? "9999-12-31"];
}

export function sortNow(rows: readonly LaneRow[], asof: string): LaneRow[] {
  return [...rows].sort((a, b) => {
    const [ra, da] = nowRank(a, asof);
    const [rb, db] = nowRank(b, asof);
    return ra - rb || cmp(da, db) || byTicker(a, b);
  });
}

/** Cooling order: the soonest scoring end first. */
export function sortCooling(rows: readonly LaneRow[]): LaneRow[] {
  return [...rows].sort((a, b) => cmp(a.ep.exit_by ?? "9999-12-31", b.ep.exit_by ?? "9999-12-31") || byTicker(a, b));
}

/** Final and Not scored order: most recently finished first. */
export function sortFinished(rows: readonly LaneRow[]): LaneRow[] {
  return [...rows].sort((a, b) => cmp(b.ep.exit_by ?? "", a.ep.exit_by ?? "") || byTicker(a, b));
}

export type ThesisGroup = { thesisId: string; name: string; archived: boolean; rows: LaneRow[] };

/** Final's groups, one per thesis, by name; each group's rows most recently finished first. */
export function groupByThesis(rows: readonly LaneRow[]): ThesisGroup[] {
  const m = new Map<string, ThesisGroup>();
  for (const r of sortFinished(rows)) {
    const g = m.get(r.ep.thesis_id) ?? { thesisId: r.ep.thesis_id, name: r.thesisName, archived: r.archived, rows: [] };
    g.rows.push(r);
    m.set(r.ep.thesis_id, g);
  }
  return [...m.values()].sort((a, b) => cmp(a.name, b.name));
}

export type Lanes = Record<LaneKey, LaneRow[]>;

export function buildLanes(rows: readonly LaneRow[], asof: string): Lanes {
  const buckets: Lanes = { now: [], cooling: [], final: [], notScored: [] };
  for (const r of rows) buckets[laneOf(r.ep)].push(r);
  return {
    now: sortNow(buckets.now, asof),
    cooling: sortCooling(buckets.cooling),
    final: sortFinished(buckets.final),
    notScored: sortFinished(buckets.notScored),
  };
}

const plural = (n: number) => `${n} ${n === 1 ? "day" : "days"}`;

export type Phase = { word: string; clock: string; live: boolean; title: string };

/** The ONE phase word and its clock. Days are calendar days from the as-of. */
export function phaseOf(e: Episode, asof: string): Phase {
  if (isLive(e)) {
    let clock: string;
    if (e.arm_until && e.arm_until >= asof) {
      const d = daysBetween(asof, e.arm_until);
      clock = d === 0 ? "entry window closes today" : `entry window ${plural(d)} left`;
    } else if (e.arm_until) {
      clock = `entry window closed ${fmtDate(e.arm_until)}`;
    } else {
      clock = "no entry window dated";
    }
    if (e.matured) clock += " · still armed past exit-by";
    return { word: "armed", clock, live: true, title: "still armed at the record edge" };
  }
  if (isHolding(e)) {
    const clock = e.exit_by ? (e.matured ? `final ${fmtDate(e.exit_by)}` : `scoring ends ${fmtDate(e.exit_by)}`) : "position running";
    return { word: "holding", clock, live: false, title: "your position is still running" };
  }
  const why = e.dearm_detail ?? e.close_reason;
  if (laneOf(e) === "notScored") {
    return { word: "not scored", clock: e.exit_by ? `final ${fmtDate(e.exit_by)}` : "", live: false, title: why };
  }
  if (e.matured) {
    return { word: "final", clock: e.exit_by ? fmtDate(e.exit_by) : "", live: false, title: why };
  }
  const left = e.exit_by ? daysBetween(asof, e.exit_by) : null;
  const clock = e.exit_by
    ? `scoring ends ${fmtDate(e.exit_by)}${left !== null && left >= 0 ? ` (${plural(left)})` : ""}`
    : "scoring ends: no date";
  return { word: "cooling", clock, live: false, title: why };
}

export type Track = { arm: number; until: number | null; exit: number | null; asof: number };

/** Positions in [0, 1] along arm → arm_until → exit_by with the as-of mark. The span runs from the earliest to the
 *  latest of the dated points; a missing date has no tick (null), never a guess. */
export function trackOf(e: Episode, asof: string): Track {
  const pts = [e.arm_date, e.arm_until, e.exit_by, asof].filter((d): d is string => Boolean(d));
  const lo = pts.reduce((m, d) => (d < m ? d : m), pts[0]);
  const hi = pts.reduce((m, d) => (d > m ? d : m), pts[0]);
  const span = Math.max(1, daysBetween(lo, hi));
  const at = (d: string) => daysBetween(lo, d) / span;
  return {
    arm: at(e.arm_date),
    until: e.arm_until ? at(e.arm_until) : null,
    exit: e.exit_by ? at(e.exit_by) : null,
    asof: at(asof),
  };
}
