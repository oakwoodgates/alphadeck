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
  IndicatorParam,
  IndicatorState,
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

/** The numbers a spec string holds ("macd(12,26,9)" -> [12, 26, 9]). */
export function specNumbers(spec: string): number[] {
  const i = spec.indexOf("(");
  const j = spec.lastIndexOf(")");
  if (i < 0 || j < i) return [];
  return spec
    .slice(i + 1, j)
    .split(",")
    .filter((t) => t.trim() !== "")
    .map((t) => Number(t));
}

/** A number as a spec holds it, the way the catalog's `default_spec` writes it (2 -> "2", 2.5 -> "2.5"). */
export const fmtNum = (n: number): string => String(n);

/** The spec string for a catalog entry at these numbers, in the catalog's parameter order. At the entry's own
 *  defaults it is the catalog's `default_spec`, verbatim. */
export function buildSpec(entry: IndicatorCatalogEntry, values: readonly number[]): string {
  if (entry.params.length === 0) return entry.default_spec;
  if (values.length === entry.params.length && values.every((v, i) => v === entry.params[i].default)) return entry.default_spec;
  return `${entry.name}(${values.map(fmtNum).join(",")})`;
}

/** What one number input says about its text: the number to apply, or that it is not allowed (the caller then
 *  prints the catalog's own `range` text). Whole numbers only when the parameter is `integer`. */
export type ParamParse = { ok: true; value: number } | { ok: false };
export function parseParam(param: Pick<IndicatorParam, "min" | "max" | "integer">, text: string): ParamParse {
  const t = text.trim();
  if (t === "" || !/^[+-]?(\d+\.?\d*|\.\d+)$/.test(t)) return { ok: false };
  const value = Number(t);
  if (!Number.isFinite(value) || (param.integer && !Number.isInteger(value))) return { ok: false };
  if (value < param.min || value > param.max) return { ok: false };
  return { ok: true, value };
}

/** Custom numbers by row key (see `numberRows`); a row with no entry is at its defaults. */
export type NumberOverrides = Readonly<Record<string, readonly number[]>>;

/** One row of the Numbers disclosure: a drawn indicator and the numbers it starts at. The two base averages are
 *  rows `sma#0` and `sma#1`; an opt-in indicator's row key is its catalog name. */
export interface NumberRow {
  key: string;
  entry: IndicatorCatalogEntry;
  defaults: readonly number[];
}

const BASE_KEY = (i: number) => `sma#${i}`;

/** The rows for what is drawn: the base averages, then each enabled toggle, in the control row's order. A name
 *  the catalog does not list has no row. */
export function numberRows(catalog: readonly IndicatorCatalogEntry[] | undefined, on: ReadonlySet<ToggleName>): NumberRow[] {
  const rows: NumberRow[] = [];
  const sma = catalog?.find((c) => c.name === "sma");
  if (sma && sma.params.length > 0) BASE_SPECS.forEach((b, i) => rows.push({ key: BASE_KEY(i), entry: sma, defaults: specNumbers(b) }));
  for (const name of TOGGLES) {
    if (!on.has(name)) continue;
    const entry = catalog?.find((c) => c.name === name);
    if (entry && entry.params.length > 0) rows.push({ key: name, entry, defaults: entry.params.map((p) => p.default) });
  }
  return rows;
}

/** The numbers a row currently holds. */
export const rowNumbers = (row: NumberRow, nums: NumberOverrides): readonly number[] => nums[row.key] ?? row.defaults;

/** Whether a row's numbers differ from its defaults (what decides if "Reset to defaults" shows). */
export function rowChanged(row: NumberRow, nums: NumberOverrides): boolean {
  const cur = rowNumbers(row, nums);
  return cur.length !== row.defaults.length || cur.some((v, i) => v !== row.defaults[i]);
}

/** The most specs one read takes, until the catalog says (`specs_max`). */
export const SPECS_MAX = 8;

/** The specs one read asks for: the two base averages (at their numbers) plus each enabled toggle (at its
 *  numbers), sorted (the query key and the request share the one order). Two rows that come to one spec are
 *  asked for once: the read computes it once. A toggle the catalog does not list asks for nothing. More than
 *  `max` specs is a defect here, never a request. */
export function specList(
  catalog: readonly IndicatorCatalogEntry[] | undefined,
  on: ReadonlySet<ToggleName>,
  nums: NumberOverrides = {},
  max: number = SPECS_MAX,
): string[] {
  const out = new Set<string>();
  const sma = catalog?.find((c) => c.name === "sma");
  BASE_SPECS.forEach((b, i) => {
    const custom = nums[BASE_KEY(i)];
    out.add(sma && custom && custom.length === sma.params.length ? buildSpec(sma, custom) : b);
  });
  for (const name of TOGGLES) {
    if (!on.has(name)) continue;
    const entry = catalog?.find((c) => c.name === name);
    if (!entry) continue;
    const custom = nums[name];
    out.add(custom && custom.length === entry.params.length ? buildSpec(entry, custom) : entry.default_spec);
  }
  if (out.size > max) throw new Error(`a read takes at most ${max} specs, asked for ${out.size}`);
  return [...out].sort();
}

/** A quiet line when the two base averages come to one spec (drawn once), else null. */
export function sameAverageNote(catalog: readonly IndicatorCatalogEntry[] | undefined, nums: NumberOverrides): string | null {
  if (!catalog?.some((c) => c.name === "sma")) return null;
  return specList(catalog, new Set(), nums).length < BASE_SPECS.length
    ? "The two averages are set to the same numbers, so one line is drawn."
    : null;
}

/** A control's label from the catalog: its label and default numbers ("RSI(14)", "Bollinger(20,2)"). */
export function toggleLabel(entry: IndicatorCatalogEntry): string {
  return entry.params.length === 0 ? entry.label : `${entry.label}(${entry.params.map((p) => String(p.default)).join(",")})`;
}

/** The chip labels: an enabled indicator's label as the read computed it (so a custom number shows), else the
 *  catalog's label at its defaults. */
export function chipLabels(
  catalog: readonly IndicatorCatalogEntry[],
  on: ReadonlySet<ToggleName>,
  read: Pick<TickerLookupIndicatorsOut, "basis"> | undefined,
): Record<string, string> {
  const out: Record<string, string> = {};
  for (const c of catalog) {
    const drawn = on.has(c.name as ToggleName) ? read?.basis.specs.find((s) => specName(s.spec) === c.name) : undefined;
    out[c.name] = drawn?.label ?? toggleLabel(c);
  }
  return out;
}

/** One literal state line, as the read words it: its label, then "since <date>" (the run began on that date), or
 *  "since on or before <date>" when the run reaches back past the data. Nothing else is added. */
export function stateText(s: Pick<IndicatorState, "label" | "since" | "since_open_ended">): string {
  return `${s.label} since ${s.since_open_ended ? "on or before " : ""}${s.since}`;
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

/** One line's reading: its name (its label unless the caller shortens it) and its last drawn value at the read's
 *  decimals (with the bar's date when the last bar itself has none), or, when the line has no value at all, the
 *  read's own note. */
export function lineReading(line: IndicatorLine, bars: readonly Pick<IndicatorBar, "d">[], name: string = line.label): string {
  for (let i = line.values.length - 1; i >= 0; i--) {
    const v = line.values[i];
    if (v == null) continue;
    const shown = v.toFixed(line.decimals);
    return i === line.values.length - 1 || bars[i] == null ? `${name} ${shown}` : `${name} ${shown} on ${bars[i].d}`;
  }
  return `${name} ${line.notes[0] ?? "n/a"}`;
}

/** The specs a read computed, with their labels (the read's `basis.specs`). */
export type SpecLabels = readonly Pick<TickerLookupIndicatorsOut["basis"]["specs"][number], "spec" | "label">[];

/** A line's own name inside its spec: its label less the spec label in front ("MACD(12,26,9) signal" -> "signal"),
 *  or the full label when it does not start with it ("ATR%(14)" beside "ATR(14)"). */
export function lineShortName(label: string, specLabel: string | undefined): string {
  return specLabel && label.startsWith(`${specLabel} `) ? label.slice(specLabel.length + 1) : label;
}

/** Readings that name each spec once: a spec's first line by its full label, each further line by its own name. */
function readings(lines: readonly IndicatorLine[], bars: readonly Pick<IndicatorBar, "d">[], specs: SpecLabels): string[] {
  const labelOf = new Map(specs.map((s) => [s.spec, s.label]));
  const named = new Set<string>();
  return lines.map((l) => {
    const first = !named.has(l.spec);
    named.add(l.spec);
    return lineReading(l, bars, first ? l.label : lineShortName(l.label, labelOf.get(l.spec)));
  });
}

/** A pane's legend: every line's reading (the spec named once), then its guide levels. */
export function paneLegend(pane: PaneModel, bars: readonly Pick<IndicatorBar, "d">[], specs: SpecLabels = []): string {
  const parts = readings([...pane.drawn, ...pane.legendOnly], bars, specs);
  if (pane.guides.length > 0) parts.push(`guides ${pane.guides.map((g) => String(g)).join(", ")}`);
  return parts.join(" · ");
}

/** The price overlays' legend (the averages, EMA, the bands), each spec named once. */
export function overlayLegend(overlays: readonly IndicatorLine[], bars: readonly Pick<IndicatorBar, "d">[], specs: SpecLabels = []): string {
  return readings(overlays, bars, specs).join(" · ");
}

const WARMUP_NOTE = /^n\/a: \d+\/\d+ bars\b/;

/** The fine print under the chart: the partial last week, the stale note, the lines' notes, and the scale note once.
 *  A line with no value on the last bar always keeps its notes (they say why nothing is drawn now). A line with a
 *  value now keeps its warm-up note only when its first drawn value falls in `visible` (the span's range; null =
 *  everything is in view), so a warm-up far left of the view is not announced; if any bar inside `visible` is blank
 *  (a missing input or undefined window), its non-warm-up notes still show. Lines of one spec with the same note
 *  print one row, named by the spec label, with the line names listed when not every line of the spec shares it. */
export function finePrint(read: TickerLookupIndicatorsOut, visible: { from: string; to: string } | null = null): string[] {
  const out: string[] = [];
  const last = read.bars[read.bars.length - 1];
  if (last?.partial && last.label) out.push(last.label);
  if (read.basis.stale) out.push(read.basis.stale);
  const specLabel = new Map(read.basis.specs.map((s) => [s.spec, s.label]));
  const perSpec = new Map<string, number>();
  for (const l of read.lines) perSpec.set(l.spec, (perSpec.get(l.spec) ?? 0) + 1);
  // (spec, note) -> the lines that print it, in the read's order
  const groups = new Map<string, { spec: string; note: string; lines: IndicatorLine[] }>();
  for (const l of read.lines) {
    if (l.notes.length === 0) continue;
    const nowShown = l.values.length > 0 && l.values[l.values.length - 1] != null;
    let dropWarmup = false;
    if (nowShown && visible != null) {
      const firstIdx = l.values.findIndex((v) => v != null);
      const firstDay = read.bars[firstIdx]?.d;
      const firstInView = firstDay != null && firstDay >= visible.from && firstDay <= visible.to;
      if (!firstInView) {
        const hasBlankInView = read.bars.some((b, i) => b.d >= visible.from && b.d <= visible.to && l.values[i] == null);
        if (!hasBlankInView) continue;
        dropWarmup = true;
      }
    }
    for (const n of l.notes) {
      if (dropWarmup && WARMUP_NOTE.test(n)) continue;
      const k = `${l.spec}\u0000${n}`;
      const g = groups.get(k) ?? { spec: l.spec, note: n, lines: [] };
      g.lines.push(l);
      groups.set(k, g);
    }
  }
  const seen = new Set<string>();
  for (const g of groups.values()) {
    const label = specLabel.get(g.spec) ?? g.lines[0].label;
    const all = g.lines.length === (perSpec.get(g.spec) ?? 0);
    const who = all
      ? label
      : g.lines.length === 1
          ? g.lines[0].label
          : `${label} ${g.lines.map((l) => lineShortName(l.label, label)).join(", ")}`;
    const row = `${who}: ${g.note}`;
    if (seen.has(row)) continue;
    seen.add(row);
    out.push(row);
  }
  out.push(read.basis.scale_note);
  return out;
}

// ---- the caption ---------------------------------------------------------------------------------------------

/** A caption date, "Nov 22" or, with its year, "Nov 22, 2024" (UTC, as the page's other dates). */
function captionDay(iso: string, withYear: boolean): string {
  const t = Date.parse(`${iso}T00:00:00Z`);
  if (Number.isNaN(t)) return iso;
  return new Date(t).toLocaleDateString("en-US", { month: "short", day: "numeric", ...(withYear ? { year: "numeric" } : {}), timeZone: "UTC" });
}

/** The chart caption's dates: the drawn range ("from Nov 22, 2024 to Nov 27, 2026", the years shown on both ends
 *  when they differ) and the as-of (its year shown when it differs from the range end's). */
export function captionDates(start: string | null | undefined, end: string | null | undefined, asof: string): { range: string | null; asof: string } {
  if (!start || !end) return { range: null, asof: captionDay(asof, false) };
  const years = start.slice(0, 4) !== end.slice(0, 4);
  return {
    range: `from ${captionDay(start, years)} to ${captionDay(end, years)}`,
    asof: captionDay(asof, asof.slice(0, 4) !== end.slice(0, 4)),
  };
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

// ---- refused numbers ---------------------------------------------------------------------------------------

/** The spec one row asks for at its current numbers. */
export const rowSpec = (row: NumberRow, nums: NumberOverrides): string => buildSpec(row.entry, rowNumbers(row, nums));

/** A catalog label at these numbers, as `toggleLabel` writes it at the defaults ("RSI(21)"). */
const numbersLabel = (entry: IndicatorCatalogEntry, values: readonly number[]): string =>
  entry.params.length === 0 ? entry.label : `${entry.label}(${values.map(fmtNum).join(",")})`;

/** Each Numbers row's label: the label the read on screen computed for the row's spec, the one its chip shows. A
 *  row whose numbers that read does not hold (refused, or still loading) keeps the read's label for the spec it
 *  last drew; with no read to hold it, the defaults when the row was refused, else its numbers. */
export function rowLabels(
  rows: readonly NumberRow[],
  nums: NumberOverrides,
  read: Pick<TickerLookupIndicatorsOut, "basis"> | undefined,
  refused: readonly string[] = [],
): Record<string, string> {
  const specs = read?.basis.specs ?? [];
  const out: Record<string, string> = {};
  const claimed = new Set<string>();
  for (const r of rows) {
    const hit = specs.find((s) => s.spec === rowSpec(r, nums));
    if (hit) {
      out[r.key] = hit.label;
      claimed.add(hit.spec);
    }
  }
  for (const r of rows) {
    if (out[r.key] != null) continue;
    // the spec of this indicator the read drew that no other row holds: the numbers this row last applied
    const prior = specs.find((s) => specName(s.spec) === r.entry.name && !claimed.has(s.spec));
    if (prior) {
      out[r.key] = prior.label;
      claimed.add(prior.spec);
      continue;
    }
    out[r.key] = numbersLabel(r.entry, refused.includes(r.key) ? r.defaults : rowNumbers(r, nums));
  }
  return out;
}

/** The rows whose spec the last good read does not hold: where a refusal of the next read shows (the numbers
 *  that changed since). Every row when there is no good read to compare with. */
export function unreadRows(
  rows: readonly NumberRow[],
  nums: NumberOverrides,
  read: Pick<TickerLookupIndicatorsOut, "lines"> | undefined,
): string[] {
  const held = new Set((read?.lines ?? []).map((l) => l.spec));
  return rows.filter((r) => !held.has(rowSpec(r, nums))).map((r) => r.key);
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
