import type { ScoreboardEpisodeOut, ScoreboardThesisOut } from "../../api/hooks";
import { fmtReturn, returnLabel } from "../../scoreboard/rows";

// Pure logic of the Results Wall (docs/dashboards/results-wall.md): which episodes are tiles, how the groups and
// tiles are ordered, and the one shared y-scale. No React.
//
// `path` is the Scoreboard's own: the closes of the scored window [arm_date, exit_by] (replay/scoring.py:
// `"path": [b["close"] for b in window]`), index 0 the first close on or after the arm date, which is also what
// `entry_close` is read from. So a tile's percent from entry is `path[i] / entry - 1`.

/** The shared axis never spans more than +/- this fraction from entry; a path beyond it is clipped and marked. */
export const CAP = 0.5;
/** The shared axis never spans less than +/- this fraction, so a calm wall is not stretched into a huge band. */
export const FLOOR = 0.1;
/** Two closes are the least that draws a line (a point is not a path). */
const MIN_BARS = 2;
/** `entry_close` and `path[0]` are the same bar; a relative gap beyond this means they disagree on the entry. */
const BASIS_TOLERANCE = 1e-6;

export type WallSort = "recent" | "move";

export type Basis = "entry_close" | "path_start" | "none";

export type Tile = {
  ep: ScoreboardEpisodeOut;
  thesisId: string;
  /** Closes as a fraction from entry (0.05 = +5%), null where a close is missing; [] when unusable. */
  pct: (number | null)[];
  basis: Basis;
  /** `entry_close` and `path[0]` both present and disagreeing: the tile will not draw a path. */
  basisConflict: boolean;
  /** Not scored: a censored start or an ingest-flagged arm (counted, grayed, never dropped). */
  notScored: boolean;
  /** Why there is no path, in words; null when the tile draws one. */
  noPath: string | null;
};

export type Group = {
  thesisId: string;
  name: string;
  archived: boolean;
  /** Scored tiles first, then the not-scored ones, each in the chosen order. */
  tiles: Tile[];
  nScored: number;
  nNotScored: number;
  lastExit: string | null;
};

const isNum = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

/** A tile of the wall: a closed, matured arm. */
export const isFinished = (e: ScoreboardEpisodeOut): boolean => e.status === "closed" && e.matured;

/** Closes as a fraction from entry. Entry is `entry_close` when present, else `path[0]`. */
export function pathPct(e: ScoreboardEpisodeOut): { pct: (number | null)[]; basis: Basis; conflict: boolean } {
  const path = (e.path ?? []) as (number | null | undefined)[];
  const first = path[0];
  const ec = e.entry_close;
  const conflict = isNum(ec) && ec > 0 && isNum(first) && Math.abs(first / ec - 1) > BASIS_TOLERANCE;
  const entry = isNum(ec) && ec > 0 ? ec : isNum(first) && first > 0 ? first : null;
  const basis: Basis = isNum(ec) && ec > 0 ? "entry_close" : entry != null ? "path_start" : "none";
  if (entry == null || conflict) return { pct: [], basis, conflict };
  return { pct: path.map((c) => (isNum(c) ? c / entry - 1 : null)), basis, conflict };
}

export const realBars = (pct: readonly (number | null)[]): number => pct.filter(isNum).length;

function toTile(ep: ScoreboardEpisodeOut, thesisId: string): Tile {
  const { pct, basis, conflict } = pathPct(ep);
  let noPath: string | null = null;
  if (conflict) noPath = "entry close and first path bar disagree; not drawn";
  else if (ep.insufficient_prices) noPath = returnLabel(ep);
  else if (realBars(pct) < MIN_BARS) noPath = "one bar in the scored window; no path yet";
  return {
    ep,
    thesisId,
    pct,
    basis,
    basisConflict: conflict,
    notScored: ep.censored_start || ep.ingest_flagged,
    noPath,
  };
}

const cmpStr = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

/** Exit date newest first (a missing one last), then ticker, then arm date. */
const byRecent = (a: Tile, b: Tile) =>
  cmpStr(b.ep.exit_date ?? "", a.ep.exit_date ?? "") ||
  cmpStr(a.ep.ticker ?? "", b.ep.ticker ?? "") ||
  cmpStr(a.ep.arm_date, b.ep.arm_date);

const absMove = (t: Tile) => (isNum(t.ep.forward_return) ? Math.abs(t.ep.forward_return) : -1);
/** Largest absolute realized return first; the exit-date order breaks ties. */
const byMove = (a: Tile, b: Tile) => absMove(b) - absMove(a) || byRecent(a, b);

/** The wall's groups: one per thesis with a finished arm, newest most-recent-exit first (ties by name); the tiles
 *  inside by the chosen sort, the not-scored ones after the scored ones. Never ordered by grade, conviction or
 *  setup strength (invariant 4). */
export function buildGroups(theses: readonly ScoreboardThesisOut[], sort: WallSort): Group[] {
  const cmp = sort === "move" ? byMove : byRecent;
  const groups: Group[] = [];
  for (const t of theses) {
    const tiles = t.episodes.filter(isFinished).map((e) => toTile(e, t.thesis_id));
    if (tiles.length === 0) continue;
    const scored = tiles.filter((x) => !x.notScored).sort(cmp);
    const unscored = tiles.filter((x) => x.notScored).sort(cmp);
    const exits = tiles.map((x) => x.ep.exit_date).filter((d): d is string => !!d);
    groups.push({
      thesisId: t.thesis_id,
      name: t.name,
      archived: t.archived,
      tiles: [...scored, ...unscored],
      nScored: scored.length,
      nNotScored: unscored.length,
      lastExit: exits.length ? exits.reduce((m, d) => (d > m ? d : m)) : null,
    });
  }
  return groups.sort((a, b) => cmpStr(b.lastExit ?? "", a.lastExit ?? "") || cmpStr(a.name, b.name));
}

/** The shared half-range of the y-axis: the largest move of any drawn, scored path, held between FLOOR and CAP. */
export function axisHalf(groups: readonly Group[]): number {
  let m = 0;
  for (const g of groups)
    for (const t of g.tiles)
      if (!t.notScored && t.noPath == null) for (const v of t.pct) if (isNum(v)) m = Math.max(m, Math.abs(v));
  return Math.min(CAP, Math.max(FLOOR, m));
}

export type Clip = "up" | "down" | "both" | null;

/** Which way a tile's path leaves the shared axis, if it does. */
export function clipOf(t: Tile, half: number): Clip {
  let up = false;
  let down = false;
  for (const v of t.pct)
    if (isNum(v)) {
      if (v > half) up = true;
      if (v < -half) down = true;
    }
  return up && down ? "both" : up ? "up" : down ? "down" : null;
}

export const TILE_W = 132;
export const TILE_H = 44;
const PAD = 2;

/** The polyline of a tile's path on the shared axis: x spans the tile's own bars, y is fraction/half clamped to the
 *  axis. Missing closes break the line rather than bridge it. `zeroY` is the entry line. */
export function tilePath(pct: readonly (number | null)[], half: number): { d: string; zeroY: number; endY: number | null } {
  const n = pct.length;
  const mid = TILE_H / 2;
  const yAt = (v: number) => {
    const c = Math.max(-half, Math.min(half, v));
    return Math.round((mid - (c / half) * (mid - PAD)) * 10) / 10;
  };
  const xAt = (i: number) => Math.round((n > 1 ? (i / (n - 1)) * TILE_W : TILE_W / 2) * 10) / 10;
  let d = "";
  let pen = false;
  let endY: number | null = null;
  pct.forEach((v, i) => {
    if (!isNum(v)) {
      pen = false;
      return;
    }
    const y = yAt(v);
    d += `${pen ? "L" : "M"}${xAt(i)} ${y}`;
    pen = true;
    endY = y;
  });
  return { d, zeroY: mid, endY };
}

export type NotHere = { live: number; cooling: number; noFinished: number };

/** What is not on the wall, counted: live arms (still open), cooling arms (closed, not yet matured), and cards
 *  with no finished arm at all. */
export function notHere(theses: readonly ScoreboardThesisOut[]): NotHere {
  let live = 0;
  let cooling = 0;
  let noFinished = 0;
  for (const t of theses) {
    if (!t.episodes.some(isFinished)) noFinished += 1;
    for (const e of t.episodes) {
      if (e.status === "open") live += 1;
      else if (e.status === "closed" && !e.matured) cooling += 1;
    }
  }
  return { live, cooling, noFinished };
}

/** The tile's realized return as text and a sign class; "no return" words when nothing was scored. */
export function tileReturn(t: Tile): { text: string; cls: string } {
  if (t.ep.insufficient_prices || !isNum(t.ep.forward_return)) return { text: t.noPath ?? "no return", cls: "" };
  if (t.noPath != null && realBars(t.pct) < MIN_BARS && t.ep.exit_date === t.ep.arm_date)
    return { text: "no forward bar", cls: "" };
  return fmtReturn(t.ep.forward_return);
}
