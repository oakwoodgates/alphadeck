import type {
  IndicatorBar,
  IndicatorCatalogEntry,
  IndicatorLine,
  IndicatorState,
  TickerLookupIndicatorCatalogOut,
  TickerLookupIndicatorsOut,
} from "../useTickerLookup";
import { SID } from "./fixtures";

// Hand-built indicator payloads shaped like the backend's catalog and read (backend/indicators/catalog.py and
// serve.py). The values are arbitrary drawing inputs: the frontend never computes one, so no value here has to be
// a correct indicator reading, only a number or a null in the right slot.

const param = (key: string, def: number, min: number, max: number, integer = true) => ({
  key,
  label: key,
  default: def,
  min,
  max,
  integer,
  range: `${min} to ${max}`,
});

const entry = (over: Partial<IndicatorCatalogEntry> & Pick<IndicatorCatalogEntry, "name" | "label">): IndicatorCatalogEntry => ({
  description: `${over.label} of the close.`,
  params: [param("period", 14, 2, 50)],
  inputs: ["close"],
  lines: [],
  pane: "own",
  guides: [],
  default_spec: `${over.name}(14)`,
  default_window: 96,
  ...over,
});

export const catalog = (): TickerLookupIndicatorCatalogOut => ({
  indicators: [
    entry({ name: "sma", label: "SMA", params: [param("period", 50, 2, 400)], pane: "price", default_spec: "sma(50)", default_window: 50 }),
    entry({ name: "ema", label: "EMA", params: [param("period", 20, 2, 200)], pane: "price", default_spec: "ema(20)", default_window: 112 }),
    entry({ name: "rsi", label: "RSI", guides: [30, 70] }),
    entry({ name: "atr", label: "ATR", inputs: ["high", "low", "close"] }),
    entry({
      name: "macd",
      label: "MACD",
      params: [param("fast", 12, 2, 50), param("slow", 26, 3, 100), param("signal", 9, 2, 50)],
      default_spec: "macd(12,26,9)",
      default_window: 139,
    }),
    entry({
      name: "bollinger",
      label: "Bollinger",
      params: [param("period", 20, 2, 200), param("mult", 2, 0.5, 4, false)],
      pane: "price",
      default_spec: "bollinger(20,2)",
      default_window: 20,
    }),
  ],
  timeframes: ["daily", "weekly"],
  points_default: 252,
  points_max: 600,
  specs_max: 8,
  scale_note: "Price-unit lines are on this as-of's split scale.",
});

export const DAILY_BARS: IndicatorBar[] = [
  { d: "2026-10-01", open: 10, high: 10.5, low: 9.8, close: 10.2, volume: 100_000 },
  { d: "2026-10-23", open: 11.5, high: 12.1, low: 11.4, close: 12.0, volume: 180_000 },
  { d: "2026-10-27", open: 12.1, high: 12.6, low: 12.0, close: 12.4, volume: 210_000 },
  { d: "2026-10-28", open: 12.3, high: 12.7, low: 12.2, close: 12.5, volume: 150_000 },
];

export const WEEKLY_BARS: IndicatorBar[] = [
  { d: "2026-10-16", open: 10, high: 11, low: 9.5, close: 10.8, volume: 500_000, week_start: "2026-10-12", sessions: 5, partial: false, label: "week of 2026-10-12" },
  { d: "2026-10-23", open: 10.8, high: 12.1, low: 10.6, close: 12.0, volume: 600_000, week_start: "2026-10-19", sessions: 5, partial: false, label: "week of 2026-10-19" },
  { d: "2026-10-28", open: 12.1, high: 12.7, low: 12.0, close: 12.5, volume: 360_000, week_start: "2026-10-26", sessions: 3, partial: true, label: "week of 2026-10-26, partial: 3 sessions" },
];

export const line = (over: Partial<IndicatorLine> & Pick<IndicatorLine, "spec" | "key" | "label">): IndicatorLine => ({
  pane: "price",
  unit: "price",
  decimals: 4,
  window: 50,
  values: [],
  guides: [],
  notes: [],
  ...over,
});

/** A spec's label ("rsi(14)" -> "RSI(14)", "bollinger(20,2)" -> "Bollinger(20,2)"). */
export const specLabel = (spec: string): string => spec.toUpperCase().replace("BOLLINGER", "Bollinger");

/** The lines a spec yields, with every value set (or every value null when `empty`). */
export function linesFor(spec: string, n: number, empty = false): IndicatorLine[] {
  const v = (x: number) => Array.from({ length: n }, (_, i) => (empty ? null : x + i));
  const name = spec.slice(0, spec.indexOf("("));
  const label = specLabel(spec);
  const notes = empty ? [`n/a: ${n}/800 bars`] : [];
  switch (name) {
    case "rsi":
      return [line({ spec, key: "rsi", label, pane: "own", unit: null, decimals: 1, values: v(40), guides: [30, 70], notes })];
    case "atr":
      return [
        line({ spec, key: "atr", label, pane: "own", values: v(0.5), notes }),
        line({ spec, key: "atr_pct", label: "ATR%(14)", pane: "own", unit: null, decimals: 2, values: v(4), notes }),
      ];
    case "macd":
      return [
        line({ spec, key: "macd", label, pane: "own", values: v(0.1), notes }),
        line({ spec, key: "signal", label: `${label} signal`, pane: "own", values: v(0.05), notes }),
        line({ spec, key: "histogram", label: `${label} histogram`, pane: "own", values: v(0.05), notes }),
      ];
    case "bollinger":
      return [
        line({ spec, key: "upper", label: `${label} upper`, values: v(13), notes }),
        line({ spec, key: "middle", label: `${label} middle`, values: v(12), notes }),
        line({ spec, key: "lower", label: `${label} lower`, values: v(11), notes }),
        line({ spec, key: "width", label: `${label} width`, pane: "own", unit: null, decimals: 2, values: v(8), notes }),
      ];
    default:
      return [line({ spec, key: name, label, values: v(10), notes })];
  }
}

export function indicatorRead(
  opts: {
    specs?: string[];
    tf?: "daily" | "weekly";
    flag?: string | null;
    stale?: string | null;
    empty?: string[];
    states?: IndicatorState[];
  } = {},
): TickerLookupIndicatorsOut {
  const tf = opts.tf ?? "daily";
  const bars = tf === "weekly" ? WEEKLY_BARS : DAILY_BARS;
  const specs = opts.specs ?? ["sma(200)", "sma(50)"];
  return {
    security_id: SID,
    asof: "2026-10-28",
    clock: "record",
    timeframe: tf,
    bars,
    lines: specs.flatMap((s) => linesFor(s, bars.length, (opts.empty ?? []).includes(s))),
    events: [],
    states: opts.states ?? [],
    basis: {
      timeframe: tf,
      asof: "2026-10-28",
      // the spec's own label, as the backend's `spec.label` writes it ("Bollinger(20,2)", never a line's label)
      specs: specs.map((spec) => ({ spec, label: specLabel(spec), params: {}, window: 1, line_windows: {} })),
      bars_used: bars.length,
      daily_bars_used: bars.length,
      read_from: "2026-09-28",
      data_start: bars[0].d,
      window_start: bars[0].d,
      window_end: bars[bars.length - 1].d,
      stale: opts.stale ?? null,
      scale_note: "Price-unit lines are on this as-of's split scale.",
    },
    flag: opts.flag ?? null,
  };
}
