// The Ticker Lookup chart's indicator logic, pure (docs/dashboards/ticker-lookup.md). The backend computes every
// value (`GET /dashboards/ticker-lookup/{security_id}/indicators`); this file only maps the read onto the shared
// chart: which specs a set of toggles asks for, the series points (a null value is whitespace, so a line breaks
// and is never joined or filled), the stacked panes and their margins, the legend text and the fine print, and
// where an event chip sits on weekly bars. It never computes, rounds or compares an indicator value: a value is
// printed with the read's own `decimals`, and a line with no value prints the read's own note.

import type { PriceBar } from "../../api/hooks";
import type { ChartLine, PaneLayout } from "../../scoreboard/PriceSparkline";
import { nearestBarDate, visibleRangeForSpan, type ChartSpan } from "../../scoreboard/overlay";
import type {
  IndicatorBar,
  IndicatorCatalogEntry,
  IndicatorLine,
  TickerLookupIndicatorsOut,
} from "./useTickerLookup";

export type Timeframe = "daily" | "weekly";

/** The chart's default look (ruling R5): the close with its 50 and 200 bar simple averages, from the read. */
export const BASE_SPECS: readonly string[] = ["sma(50)", "sma(200)"];

/** The opt-in toggles, by catalog name: overlays on the price, then panes under it. */
export const OVERLAY_TOGGLES = ["ema", "bollinger"] as const;
export const PANE_TOGGLES = ["rsi", "macd", "atr"] as const;
export type ToggleName = (typeof OVERLAY_TOGGLES)[number] | (typeof PANE_TOGGLES)[number];
export const TOGGLES: readonly ToggleName[] = [...OVERLAY_TOGGLES, ...PANE_TOGGLES];

/** One fetch per timeframe: two years of daily bars, two years of weekly ones. */
export const POINTS: Record<Timeframe, number> = { daily: 504, weekly: 104 };

/** The catalog name in a spec key ("rsi(14)" -> "rsi"). */
export function specName(spec: string): string {
  const i = spec.indexOf("(");
  return i < 0 ? spec : spec.slice(0, i);
}

/** The specs one read asks for: the base averages plus each enabled toggle at its catalog default, sorted (the
 *  query key and the request share the one order). A toggle the catalog does not list asks for nothing. */
export function specList(catalog: readonly IndicatorCatalogEntry[] | undefined, on: ReadonlySet<ToggleName>): string[] {
  const out = new Set<string>(BASE_SPECS);
  for (const name of TOGGLES) {
    if (!on.has(name)) continue;
    const entry = catalog?.find((c) => c.name === name);
    if (entry) out.add(entry.default_spec);
  }
  return [...out].sort();
}

/** A control's label from the catalog: its label and default numbers ("RSI(14)", "Bollinger(20,2)"). */
export function toggleLabel(entry: IndicatorCatalogEntry): string {
  return entry.params.length === 0 ? entry.label : `${entry.label}(${entry.params.map((p) => String(p.default)).join(",")})`;
}

// ---- series ----------------------------------------------------------------------------------------------

/** One point per bar: a value where the read has one, whitespace (no value) where it has null. */
export function seriesPoints(bars: readonly IndicatorBar[], values: readonly (number | null)[]): { time: string; value?: number }[] {
  return bars.map((b, i) => {
    const v = values[i];
    return v == null ? { time: b.d } : { time: b.d, value: v };
  });
}

/** The read's bars as the shared chart's bars. A bar without a close is left out of the close line (the shared
 *  chart pins its scale on the closes); its date stays on the time axis through the indicator lines. */
export function chartBars(bars: readonly IndicatorBar[]): PriceBar[] {
  return bars
    .filter((b) => b.close != null)
    .map((b) => ({ d: b.d, open: b.open, high: b.high, low: b.low, close: b.close as number, volume: b.volume }));
}

// Neutral tones only, from the app's tokens (index.css): no green or red, no tone by sign (invariant 5). Lines
// are told apart by weight, dash and gray level.
const TOK = {
  txt: "#e7eaef", // --txt
  txt2: "#9aa3b0", // --txt-2
  txt3: "#5a6470", // --txt-3
  txt4: "#3c4450", // --txt-4
  incub: "#586374", // --incub
  line2: "#2a313c", // --line-2
};
/** The gray the page draws a flagged price figure in (`.tl-group.flagged .tl-fig dd`: --txt-4). */
export const FLAGGED_GRAY = TOK.txt4;
export const GUIDE_GRAY = TOK.txt3;

interface LineLook {
  color: string;
  width?: 1 | 2;
  style?: 0 | 1 | 2 | 3;
  kind?: "line" | "histogram";
}

/** How one line draws. The base averages keep today's look (SMA 50 in --incub, SMA 200 in --txt-4). */
export function lineLook(line: Pick<IndicatorLine, "spec" | "key">): LineLook {
  const name = specName(line.spec);
  if (name === "sma") {
    if (line.spec === BASE_SPECS[0]) return { color: TOK.incub };
    if (line.spec === BASE_SPECS[1]) return { color: TOK.txt4 };
    return { color: TOK.incub, style: 1 };
  }
  if (name === "ema") return { color: TOK.txt, style: 2 };
  if (name === "bollinger") return line.key === "middle" ? { color: TOK.txt3, style: 1 } : line.key === "width" ? { color: TOK.txt2 } : { color: TOK.txt3 };
  if (name === "macd") {
    if (line.key === "signal") return { color: TOK.txt3, style: 2 };
    if (line.key === "histogram") return { color: TOK.txt4, kind: "histogram" };
    return { color: TOK.txt2 };
  }
  return { color: TOK.txt2 };
}

// ---- panes -----------------------------------------------------------------------------------------------

/** One stacked pane: the own-pane lines of one spec. `drawn` share the first line's unit (one scale); a line in
 *  another unit (ATR% beside ATR in price units) is stated in the legend only, never squeezed onto that scale. */
export interface PaneModel {
  id: string;
  spec: string;
  drawn: IndicatorLine[];
  legendOnly: IndicatorLine[];
  guides: number[];
}

const PANE_ORDER = ["rsi", "macd", "atr", "bollinger"];

export function buildPanes(lines: readonly IndicatorLine[]): PaneModel[] {
  const bySpec = new Map<string, IndicatorLine[]>();
  for (const ln of lines) {
    if (ln.pane !== "own") continue;
    const group = bySpec.get(ln.spec) ?? [];
    group.push(ln);
    bySpec.set(ln.spec, group);
  }
  const rank = (spec: string) => {
    const r = PANE_ORDER.indexOf(specName(spec));
    return r < 0 ? PANE_ORDER.length : r;
  };
  return [...bySpec.entries()]
    .sort((a, b) => rank(a[0]) - rank(b[0]) || a[0].localeCompare(b[0]))
    .map(([spec, group]) => ({
      id: `ind-${spec.replace(/[^a-z0-9]+/gi, "-")}`,
      spec,
      drawn: group.filter((l) => l.unit === group[0].unit),
      legendOnly: group.filter((l) => l.unit !== group[0].unit),
      guides: group[0].guides,
    }));
}

/** Pixels per pane, the legend band at its top and the gap at its foot. */
export const PANE_H = 84;
const PANE_LEGEND_H = 16;
const PANE_GAP = 6;

/** The margins for `n` panes stacked under the price, as fractions of the plot height (what lightweight-charts'
 *  `scaleMargins` take). The price area keeps the plot less the panes, with the chart's default margins (20% top,
 *  10% bottom) inside it; the volume keeps its bottom 22% of the price area; each pane gets `paneH` pixels with
 *  room for its legend above its lines. Null for no panes: the chart is then left exactly as it draws today. */
export function paneLayout(plotH: number, n: number, paneH: number = PANE_H): PaneLayout | null {
  if (n <= 0 || plotH <= 0) return null;
  const priceH = Math.max(plotH - n * paneH, 1);
  const panesH = plotH - priceH;
  const f = (px: number) => px / plotH;
  const panes = [];
  const paneTops = [];
  for (let i = 0; i < n; i++) {
    const top = priceH + i * paneH;
    paneTops.push(top);
    panes.push({ top: f(top + PANE_LEGEND_H), bottom: f(plotH - (top + paneH) + PANE_GAP) });
  }
  return {
    price: { top: f(0.2 * priceH), bottom: f(panesH + 0.1 * priceH) },
    volume: { top: f(0.78 * priceH), bottom: f(panesH) },
    panes,
    paneTops,
  };
}

// ---- the chart model -----------------------------------------------------------------------------------

export interface ChartModel {
  bars: PriceBar[];
  lines: ChartLine[];
  overlays: IndicatorLine[];
  panes: PaneModel[];
}

/** The read as the shared chart's series: price-pane lines on the price scale, each pane's drawn lines on its own
 *  overlay scale, the pane's guide levels on its first line. A flagged read draws every indicator line gray. */
export function chartModel(read: TickerLookupIndicatorsOut, flagged: boolean): ChartModel {
  const overlays = read.lines.filter((l) => l.pane === "price");
  const panes = buildPanes(read.lines);
  const toLine = (l: IndicatorLine, scaleId?: string, guides?: number[]): ChartLine => {
    const look = lineLook(l);
    return {
      id: `${l.spec}:${l.key}`,
      scaleId,
      kind: look.kind,
      color: flagged ? (look.kind === "histogram" ? TOK.line2 : FLAGGED_GRAY) : look.color,
      width: look.width,
      style: look.style,
      points: seriesPoints(read.bars, l.values),
      guides,
      guideColor: GUIDE_GRAY,
    };
  };
  const lines: ChartLine[] = [
    // the 200 behind the 50, as the built-in averages draw
    ...[...overlays].sort((a, b) => (b.spec === BASE_SPECS[1] ? 1 : 0) - (a.spec === BASE_SPECS[1] ? 1 : 0)).map((l) => toLine(l)),
    ...panes.flatMap((p) => p.drawn.map((l, i) => toLine(l, p.id, i === 0 ? p.guides : undefined))),
  ];
  return { bars: chartBars(read.bars), lines, overlays, panes };
}

// ---- legend and fine print -------------------------------------------------------------------------------

/** One line's reading: its label and its last drawn value at the read's decimals (with the bar's date when the
 *  last bar itself has none), or, when the line has no value at all, the read's own note. */
export function lineReading(line: IndicatorLine, bars: readonly Pick<IndicatorBar, "d">[]): string {
  for (let i = line.values.length - 1; i >= 0; i--) {
    const v = line.values[i];
    if (v == null) continue;
    const shown = v.toFixed(line.decimals);
    return i === line.values.length - 1 || bars[i] == null ? `${line.label} ${shown}` : `${line.label} ${shown} on ${bars[i].d}`;
  }
  return `${line.label} ${line.notes[0] ?? "n/a"}`;
}

/** A pane's legend: every line's reading, then its guide levels. */
export function paneLegend(pane: PaneModel, bars: readonly Pick<IndicatorBar, "d">[]): string {
  const parts = [...pane.drawn, ...pane.legendOnly].map((l) => lineReading(l, bars));
  if (pane.guides.length > 0) parts.push(`guides ${pane.guides.map((g) => String(g)).join(", ")}`);
  return parts.join(" · ");
}

/** The price overlays' legend (the averages, EMA, the bands). */
export function overlayLegend(overlays: readonly IndicatorLine[], bars: readonly Pick<IndicatorBar, "d">[]): string {
  return overlays.map((l) => lineReading(l, bars)).join(" · ");
}

/** The fine print under the chart: the partial last week, the stale note, every line's notes (deduped, by
 *  label), and the scale note once. */
export function finePrint(read: TickerLookupIndicatorsOut): string[] {
  const out: string[] = [];
  const last = read.bars[read.bars.length - 1];
  if (last?.partial && last.label) out.push(last.label);
  if (read.basis.stale) out.push(read.basis.stale);
  const seen = new Set<string>();
  for (const l of read.lines) {
    for (const n of l.notes) {
      const line = `${l.label}: ${n}`;
      if (seen.has(line)) continue;
      seen.add(line);
      out.push(line);
    }
  }
  out.push(read.basis.scale_note);
  return out;
}

// ---- events on the bars ------------------------------------------------------------------------------------

const DAY_MS = 86_400_000;
const isoPlus = (iso: string, days: number) => new Date(Date.parse(`${iso}T00:00:00Z`) + days * DAY_MS).toISOString().slice(0, 10);
/** The Monday of a date's week (a weekly bar without its `week_start`). */
function mondayOf(iso: string): string {
  const dow = new Date(`${iso}T00:00:00Z`).getUTCDay(); // 0 Sunday .. 6 Saturday
  return isoPlus(iso, -((dow + 6) % 7));
}

/** The bar date an event's chip sits on, or null when no drawn bar holds it (the chip is then off the chart; the
 *  ledger still lists it). Daily: the nearest bar, as the shared chart does, but never before the first drawn
 *  bar. Weekly: the bar whose week holds the date, its Monday (`week_start`) through the Sunday after; never the
 *  nearest bar by distance, so a Friday event stays in its own week. */
export function snapEventDate(
  bars: readonly Pick<IndicatorBar, "d" | "week_start">[],
  iso: string,
  tf: Timeframe,
): string | null {
  if (bars.length === 0) return null;
  if (tf === "daily") return iso < bars[0].d ? null : nearestBarDate(bars as { d: string }[], iso);
  const start = (b: Pick<IndicatorBar, "d" | "week_start">) => b.week_start ?? mondayOf(b.d);
  let lo = 0;
  let hi = bars.length; // the first bar whose week starts after iso
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (start(bars[mid]) <= iso) lo = mid + 1;
    else hi = mid;
  }
  if (lo === 0) return null;
  const b = bars[lo - 1];
  return iso <= isoPlus(start(b), 6) ? b.d : null;
}

// ---- the span buttons --------------------------------------------------------------------------------------

const WEEKS: Record<Exclude<ChartSpan, "ALL">, number> = { "3M": 13, "6M": 26, "1Y": 52 };

/** Weekly bars: the trailing 13, 26 or 52 weeks (`ALL` -> null = fit everything). */
export function weeklyRange(bars: readonly { d: string }[], span: ChartSpan): { from: string; to: string } | null {
  if (bars.length === 0 || span === "ALL") return null;
  const fromIdx = Math.max(0, bars.length - 1 - WEEKS[span]);
  return { from: bars[fromIdx].d, to: bars[bars.length - 1].d };
}

/** The span preset's visible range per timeframe (stable functions, so the chart is not rebuilt). */
export const RANGE_FOR: Record<Timeframe, (bars: PriceBar[], span: ChartSpan) => { from: string; to: string } | null> = {
  daily: visibleRangeForSpan,
  weekly: weeklyRange,
};
