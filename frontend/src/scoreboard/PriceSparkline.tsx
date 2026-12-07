import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  ColorType,
  createChart,
  type AutoscaleInfo,
  type IChartApi,
  type ISeriesApi,
  type LineStyle,
  type LineWidth,
  type Time,
} from "lightweight-charts";

import type { PriceBar, ScoreboardEpisodeOut } from "../api/hooks";
import {
  type ChartSpan,
  defaultVisibleRange,
  episodeMarkers,
  eventSetAside,
  familyCls,
  type FlagBand,
  legendEntries,
  nearestBarDate,
  type OverlayEvent,
  overlayTooltip,
  type PriceMarkerKind,
  stackChips,
  visibleRangeForSpan,
  volumeData,
  withoutIngestLines,
} from "./overlay";
import { paneAxisMarks, priceAxisLabel, type PaneAxisMark } from "./paneAxis";

// The drawer's episode chart (Slice 3, evolved in Slice A/R1, and — Slice B — lifted onto shared props). It
// draws the CLOSE line with faint SMA 50/200 context behind it, plus a CUSTOM numbered-chip overlay for the
// RECORDED event families (insider buy / arm trigger / lifecycle / operator — A2). Slice A2 also adds the
// un-numbered OUTCOME markers (entry/exit/peak — derived points, not recorded events → setMarkers on the
// close series, never chips) and an expanded-mode-only volume histogram on its own overlay price scale
// ("vol" — the #229 close pin never sees it). The DEFAULT visible range is the
// recent episode; the user pans/zooms to reach earlier dots (zoom de-crowds a dense cluster). Each chip is
// hoverable (a tooltip with the disclosure lag + market-price context, and a guide-line to its point on the
// price), a legend names the present families, and collision-stacking never drops a chip (a hidden one shows
// as "+N"). #229 lessons preserved: the close series pins the y-axis autoscale (SMA lines + chips never
// re-inflate it), the chart draws on ≥2 bars (a just-armed episode still shows its pre-arm path — only
// genuinely-thin/absent data falls back to the quiet line), and the chart disposes on unmount.
// lightweight-charts' built-in setMarkers is static + hover-less, so the chips are a positioned DOM layer.
//
// Slice B: the price WINDOW fetch and the ONE `buildOverlayEvents` numbering now live in the parent
// (EpisodeScorecard), which passes `bars` + `events` down so the chart and the ledger share the exact same
// numbered array (row #N ↔ chip #N, built once). This component owns only the imperative chart, the chip
// positioning, and the lightweight cross-highlight — the `active` chip ring driven by `activeN`. ANTI-STORM
// INVARIANT: `activeN` is NOT a chart-effect dependency — an active change re-runs only the cheap chip-class
// render (a map over ~N buttons), NEVER the canvas rebuild.

// Canvas can't read CSS vars → the LINE colors are hard-coded (the chip DOM reads vars, so it stays
// theme-aware). SMA lines sit BEHIND the close, fainter the longer the window.
const CLOSE = "#9aa3b0"; // --txt-2 (the #229 line, full weight)
const SMA50 = "#586374"; // --incub (faint)
const SMA200 = "#3c4450"; // --txt-4 (fainter)
const AXIS = "#5a6470"; // --txt-3
const GRID = "#1e232c"; // --line
// A2: the un-numbered OUTCOME markers (entry/exit/peak) — muted AXIS-grade grays (#7: derived outcome
// points annotate the path, they never compete with the recorded-event chips), live-eye tunable.
const MARKER_COLOR: Record<PriceMarkerKind, string> = {
  entry: "#5a6470",
  exit: "#5a6470",
  peak: "#586374",
};
// A2: the expanded-mode volume histogram — very faint (between GRID and --txt-4), tape texture only.
const VOLUME = "#232a35";

// Layout constants for the chip overlay (positioning is live-verified by eye; the math is pure/tested).
const INLINE_H = 132;
const EXPAND_H = 360;
const EXPAND_WIDTH_THRESHOLD = 720; // drawer default ≈ 600px → chart ≈ 560px; expanded ≈ 100vw
const CHIP_W = 20; // min horizontal separation before two chips stack
const CHIP_H = 15; // chip height (for the guide-line origin)
const CHIP_HALF = 11; // half chip width (for the edge clamp)
const CHIP_STEP = 18; // vertical stack pitch
const TOP_PAD = 6; // the chip band starts here, below the top edge
const BAND_MIN_W = 6; // S3: the narrowest a data-flag band draws (one bar zoomed out is ~1-3px)
const TIME_AXIS_GUESS = 26; // the time axis height before lightweight-charts has measured it (panes only)

interface Chip {
  event: OverlayEvent;
  x: number;
  y: number;
}
interface OverflowBadge {
  x: number;
  ns: number[];
}
interface Hover {
  event: OverlayEvent;
  x: number;
  y: number;
  priceY: number | null; // the y of the close on the event's date — the guide-line's foot
}
interface BandRect {
  left: number;
  width: number;
  level: string;
  reason: string;
}

const NO_BANDS: FlagBand[] = [];

// ---- Optional extra series and stacked panes (the Ticker Lookup's indicator chart) -------------------------
// lightweight-charts 4.2 has no native panes, so a "pane" is an overlay price scale squeezed by `scaleMargins`
// into a band under the price area (the volume histogram's idiom above): every pane shares the one time axis and
// pans and zooms with the price. Its caller supplies a legend node, drawn at the pane's top. The one right axis
// would print the price scale's ticks beside the panes too (extrapolated prices), so with panes on the price
// formatter blanks every tick below the price area and each pane prints its own quiet labels in HTML (paneAxis.ts).
// A caller that passes none of these props gets the chart exactly as before.

/** One extra series. `points` are drawn as given: a point without a value is whitespace, so the line breaks. */
export interface ChartLine {
  id: string;
  /** The price scale it draws on; omitted = the price (right) scale, excluded from its autoscale. */
  scaleId?: string;
  kind?: "line" | "histogram";
  color: string;
  width?: 1 | 2;
  /** lightweight-charts LineStyle: 0 solid, 1 dotted, 2 dashed, 3 large dashed. */
  style?: 0 | 1 | 2 | 3;
  points: { time: string; value?: number }[];
  /** Literal levels drawn as horizontal reference lines on this series (pane lines only). */
  guides?: number[];
  guideColor?: string;
}

/** One stacked pane: the overlay scale its lines draw on and the legend drawn at its top. */
export interface ChartPane {
  scaleId: string;
  legend: ReactNode;
  /** Decimals for the pane's own top and bottom axis labels (a pane with guide levels labels those instead). */
  axisDecimals?: number;
}

export interface ScaleMargins {
  top: number;
  bottom: number;
}

/** Where everything sits for a given price-area height: margins as fractions of the whole chart height. */
export interface PaneLayout {
  price: ScaleMargins;
  volume: ScaleMargins;
  panes: ScaleMargins[];
  /** Each pane's top edge in pixels from the chart's top, for its legend. */
  paneTops: number[];
}

export function PriceSparkline({
  ep = null,
  span,
  bars,
  events,
  bands = NO_BANDS,
  activeN,
  onActivate,
  loading = false,
  error = false,
  hideIngest = false,
  lines,
  panes,
  paneLayout,
  extraHeight = 0,
  hideBuiltinSma = false,
  snapEvent,
  rangeForSpan,
}: {
  /** Optional extra series (overlays on the price, or lines on a pane's scale). */
  lines?: ChartLine[];
  /** Optional stacked panes under the price area, in order; needs `paneLayout` and `extraHeight`. */
  panes?: ChartPane[];
  /** The margins for the price area, the volume and each pane, given the plot's height in pixels (the chart's
   *  height, panes included, less its time axis). */
  paneLayout?: (plotHeight: number) => PaneLayout | null;
  /** Pixels added under the price area for the panes. */
  extraHeight?: number;
  /** Skip the bars' own sma50/sma200 lines (a caller drawing its averages through `lines`). */
  hideBuiltinSma?: boolean;
  /** The bar date an event's chip sits on (null = not on this chart); default: the nearest bar. */
  snapEvent?: (isoDate: string) => string | null;
  /** The visible range for a span preset; default: trailing trading days (`visibleRangeForSpan`). */
  rangeForSpan?: (bars: PriceBar[], span: ChartSpan) => { from: string; to: string } | null;
  /** Editions S4: a re-run edition's drawer — the tooltip drops the "ingested Nd later" lines. */
  hideIngest?: boolean;
  /** Optional episode (Scoreboard scorecard); omitted for general company overlays (no arm/exit/peak markers). */
  ep?: ScoreboardEpisodeOut | null;
  /** Optional trailing window preset ("3M" | "6M" | "1Y" | "ALL"); changes the visible range without rebuilding the canvas. */
  span?: ChartSpan;
  /** The whole loaded price window [floor, end], fetched by the parent. */
  bars: PriceBar[];
  /** The unified numbered events, built ONCE in the parent so this chart and the ledger share the array. */
  events: OverlayEvent[];
  /** S3: the data flags' affected bars as runs (`flagBands`) — a faint shaded band each, the reason on
   *  hover. Referentially stable per fetch (the parent memoizes it). */
  bands?: FlagBand[];
  /** The currently cross-highlighted event number (from a ledger-row hover), or null. */
  activeN: number | null;
  /** Report a chip hover up so the paired ledger row highlights (and clear on leave). */
  onActivate: (n: number | null) => void;
  loading?: boolean;
  error?: boolean;
}) {
  const hasPath = bars.length >= 2;

  const boxRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Line"> | null>(null); // for priceToCoordinate on hover (guide-line)
  const plotWRef = useRef(320); // the plot width, for clamping chips + the tooltip inside the chart
  const prevSpanRef = useRef<ChartSpan | undefined>(span);
  const [chips, setChips] = useState<Chip[]>([]);
  const [overflow, setOverflow] = useState<OverflowBadge[]>([]);
  const [bandRects, setBandRects] = useState<BandRect[]>([]);
  const [hover, setHover] = useState<Hover | null>(null);
  const [paneTops, setPaneTops] = useState<number[]>([]);
  const [paneAxis, setPaneAxis] = useState<{ left: number; marks: (PaneAxisMark & { key: string })[] } | null>(null);
  // Legend reflects every family PRESENT in the loaded universe (not just the placed chips): a family
  // entirely off the visible range or in the "+N" overflow must still name itself (honest loudness #7).
  const legend = legendEntries(events);

  useEffect(() => {
    const el = boxRef.current;
    const data = bars;
    if (!el || data.length < 2) return; // nothing to draw — the quiet line renders instead (below)
    setHover(null);
    const width0 = el.clientWidth || 320;
    const baseFor = (w: number) => (w > EXPAND_WIDTH_THRESHOLD ? EXPAND_H : INLINE_H);
    const height0 = baseFor(width0) + extraHeight;
    const spanRange = rangeForSpan ?? visibleRangeForSpan;
    // Panes only: the first pane's top (pixels from the chart's top) and the close series, read by the price
    // formatter at paint time, so a tick's height is always the chart's own current mapping (pan, zoom, a resize).
    let firstPaneTop: number | null = null;
    let closeSeries: ISeriesApi<"Line"> | null = null;
    const paneFormatter = paneLayout
      ? {
          localization: {
            priceFormatter: (p: number) =>
              priceAxisLabel(p, closeSeries ? closeSeries.priceToCoordinate(p) : null, firstPaneTop),
          },
        }
      : {};

    const chart = createChart(el, {
      ...paneFormatter,
      width: width0,
      height: height0,
      layout: {
        background: { type: ColorType.Solid, color: "transparent" },
        textColor: AXIS,
        fontSize: 10,
        fontFamily: "JetBrains Mono, ui-monospace, monospace",
      },
      grid: { vertLines: { visible: false }, horzLines: { color: GRID, style: 1 } },
      rightPriceScale: { borderVisible: false },
      leftPriceScale: { visible: false },
      // R4: relax the fixed edges so the user can pan past the default episode view to the earlier dots.
      timeScale: { borderVisible: false, fixLeftEdge: false, fixRightEdge: false },
      crosshair: { horzLine: { visible: false }, vertLine: { visible: false } },
      handleScroll: true, // R4: pan/zoom reveals the loaded universe left of the default view
      handleScale: true,
    });

    // A2: the volume histogram — EXPANDED MODE ONLY (the inline 132px chart has no room for a second
    // register; "expanded" here IS the measured width crossing EXPAND_WIDTH_THRESHOLD, the same seam
    // that switches the chart height — no prop from the Drawer). Created first so it draws BENEATH the
    // SMA + close lines, on its OWN overlay price scale ("vol"): the right price scale — where the #229
    // close pin lives — never sees it, so the autoscale pin is structurally undisturbed. The scale
    // margins confine the bars to the bottom ~22%. Null-volume bars are skipped upstream (volumeData).
    const vol = chart.addHistogramSeries({
      color: VOLUME,
      priceScaleId: "vol",
      priceFormat: { type: "volume" },
      priceLineVisible: false,
      lastValueVisible: false,
      visible: width0 > EXPAND_WIDTH_THRESHOLD,
    });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.78, bottom: 0 } });
    vol.setData(volumeData(data).map((p) => ({ time: p.time as Time, value: p.value })));

    // Optional panes: squeeze the price (and the volume inside it) into the top band and give each pane's
    // overlay scale its own band below. Only when the caller passes a layout; otherwise nothing is touched.
    // The margins are fractions of the plot (the chart's height less its time axis), so the layout is asked for
    // the plot height in pixels; it re-runs only when that height changes (a resize, or the axis first measured).
    let laidFor = -1;
    let laid: PaneLayout | null = null;
    /** Applies the layout for the current plot height; true when it changed anything. */
    const applyLayout = (): boolean => {
      if (!paneLayout) return false;
      const total = baseFor(el.clientWidth || 320) + extraHeight;
      const plotH = total - (chart.timeScale().height() || TIME_AXIS_GUESS);
      if (plotH === laidFor) return false;
      laidFor = plotH;
      const lay = paneLayout(plotH);
      laid = lay;
      if (!lay) return false;
      firstPaneTop = lay.paneTops[0] ?? null;
      chart.priceScale("right").applyOptions({ scaleMargins: lay.price });
      chart.priceScale("vol").applyOptions({ scaleMargins: lay.volume });
      (panes ?? []).forEach((p, i) => {
        if (lay.panes[i]) chart.priceScale(p.scaleId).applyOptions({ scaleMargins: lay.panes[i] });
      });
      setPaneTops(lay.paneTops);
      return true;
    };

    // Optional extra series, drawn beneath the close. A price-scale line is excluded from the autoscale (the
    // #229 pin stays the close's); a pane line autoscales on its own scale, its guide levels included.
    // Each pane's first series is kept: its mapping places the pane's own axis labels.
    const paneSeries = new Map<string, { s: ISeriesApi<"Line"> | ISeriesApi<"Histogram">; guides: number[] }>();
    for (const ln of lines ?? []) {
      const onPrice = ln.scaleId == null;
      const guides = ln.guides ?? [];
      const autoscaleInfoProvider = onPrice
        ? () => null
        : (orig: () => AutoscaleInfo | null) => {
            const r = orig();
            if (!r || !r.priceRange || guides.length === 0) return r;
            return {
              ...r,
              priceRange: {
                minValue: Math.min(r.priceRange.minValue, ...guides),
                maxValue: Math.max(r.priceRange.maxValue, ...guides),
              },
            };
          };
      const common = {
        color: ln.color,
        priceScaleId: ln.scaleId ?? "right",
        priceLineVisible: false,
        lastValueVisible: false,
        autoscaleInfoProvider,
      };
      const pts = ln.points.map((p) =>
        p.value == null ? { time: p.time as Time } : { time: p.time as Time, value: p.value },
      );
      const s =
        ln.kind === "histogram"
          ? chart.addHistogramSeries(common)
          : chart.addLineSeries({
              ...common,
              lineWidth: (ln.width ?? 1) as LineWidth,
              lineStyle: (ln.style ?? 0) as LineStyle,
              crosshairMarkerVisible: false,
            });
      s.setData(pts);
      if (ln.scaleId != null && !paneSeries.has(ln.scaleId)) paneSeries.set(ln.scaleId, { s, guides });
      for (const g of guides) {
        s.createPriceLine({
          price: g,
          color: ln.guideColor ?? AXIS,
          lineWidth: 1,
          lineStyle: 2 as LineStyle,
          axisLabelVisible: false,
          title: "",
        });
      }
    }
    applyLayout();

    // SMA context, drawn BEHIND the close. Each SMA series is EXCLUDED from the autoscale
    // (`autoscaleInfoProvider: () => null`) so it can't re-inflate the y-axis — the #229 pin below stays
    // authoritative. Null SMA points (the honest left-edge gap) are filtered out: the line simply begins
    // where enough history exists, never back-padded.
    const addSma = (color: string, pick: (b: (typeof data)[number]) => number | null | undefined) => {
      const s = chart.addLineSeries({
        color,
        lineWidth: 1,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: false,
        autoscaleInfoProvider: () => null,
      });
      s.setData(
        data
          .filter((b) => pick(b) != null)
          .map((b) => ({ time: b.d as Time, value: pick(b) as number })),
      );
    };
    if (!hideBuiltinSma) {
      addSma(SMA200, (b) => b.sma200);
      addSma(SMA50, (b) => b.sma50);
    }

    // Pin the price scale to the actual close range over the WHOLE loaded universe (the #229 fix): the SMA
    // and chip space never fold into the autoscale, and the pin holds through pan/zoom (a fixed y over all
    // loaded closes → panning to earlier bars keeps the line in view).
    const closes = data.map((b) => b.close);
    const lo = Math.min(...closes);
    const hi = Math.max(...closes);
    const pad = (hi - lo) * 0.15 || 1; // a flat series still gets a sane band, never a zero range
    const series: ISeriesApi<"Line"> = chart.addLineSeries({
      color: CLOSE,
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
      autoscaleInfoProvider: () => ({ priceRange: { minValue: lo - pad, maxValue: hi + pad } }),
    });
    series.setData(data.map((b) => ({ time: b.d as Time, value: b.close })));
    closeSeries = series;
    seriesRef.current = series;
    chartRef.current = chart;

    // A2: the un-numbered OUTCOME markers (entry/exit/peak) ride the pinned close series when an episode is present.
    if (ep) {
      series.setMarkers(
        episodeMarkers(ep, data).map((m) => ({
          time: m.time as Time,
          position: m.position,
          shape: m.shape,
          text: m.text,
          color: MARKER_COLOR[m.kind],
          size: 1,
        })),
      );
    }

    // R2: DEFAULT the visible range to the recent episode / span (not fitContent-to-all) — earlier dots stay
    // loaded, left of view, reached by panning.
    prevSpanRef.current = span;
    const vis = span
      ? spanRange(data, span)
      : defaultVisibleRange(data, ep ? ep.arm_date : data[data.length - 1].d);
    if (vis) chart.timeScale().setVisibleRange({ from: vis.from as Time, to: vis.to as Time });
    else chart.timeScale().fitContent();

    // The nearest bar to a date (either side) → a real x on the business-day scale; timeToCoordinate
    // returns null when that bar is OUTSIDE the visible range (R5: a chip fully off-view is hidden).
    // The nearest-bar pick is the pure, tested `nearestBarDate` (binary search — Slice B triples the
    // event count, and this runs per event on every pan/zoom reposition).
    const coordFor = (isoDate: string): number | null => {
      // data.length >= 2 here, so the default never returns null; a caller's snap may (the chip is then hidden)
      const best = snapEvent ? snapEvent(isoDate) : nearestBarDate(data, isoDate);
      if (best == null) return null;
      const x = chart.timeScale().timeToCoordinate(best as Time);
      return x == null ? null : x;
    };

    // Panes only: each pane's own axis labels, read from its first series' mapping one frame after a change, when
    // the chart has recalculated its scales for the new visible range or size (a visible-range event fires before
    // that recalculation). A layout that changes on that frame (the time axis first measured) asks for one more.
    let axisFrame = 0;
    const updatePaneAxis = () => {
      axisFrame = 0;
      if (!paneLayout) return;
      if (applyLayout()) scheduleAxis();
      const lay = laid;
      if (!lay || laidFor <= 0) {
        setPaneAxis(null);
        return;
      }
      const plotH = laidFor;
      const marks = (panes ?? []).flatMap((p, i) => {
        const m = lay.panes[i];
        const first = paneSeries.get(p.scaleId);
        if (!m || !first) return [];
        return paneAxisMarks({
          guides: first.guides,
          top: m.top * plotH,
          bottom: plotH - m.bottom * plotH - 1,
          toY: (v) => first.s.priceToCoordinate(v),
          toValue: (y) => first.s.coordinateToPrice(y),
          decimals: p.axisDecimals ?? 2,
        }).map((mk, j) => ({ ...mk, key: `${p.scaleId}-${j}` }));
      });
      setPaneAxis({ left: chart.timeScale().width(), marks });
    };
    const scheduleAxis = () => {
      if (!paneLayout || axisFrame !== 0) return;
      if (typeof requestAnimationFrame === "function") axisFrame = requestAnimationFrame(updatePaneAxis);
      else updatePaneAxis();
    };

    const reposition = () => {
      applyLayout(); // a no-op without a pane layout
      scheduleAxis(); // a no-op without a pane layout
      const w = el.clientWidth || 320;
      const plotW = chart.timeScale().width?.() || w;
      plotWRef.current = plotW;
      const height = w > EXPAND_WIDTH_THRESHOLD ? EXPAND_H : INLINE_H;
      const positioned = events
        .map((e) => ({ e, x: coordFor(e.date) }))
        .filter((p): p is { e: OverlayEvent; x: number } => p.x != null && p.x >= 0 && p.x <= plotW); // R5: off-view chips are hidden
      const maxLevels = Math.max(2, Math.floor((height * 0.55) / CHIP_STEP));
      const { placed, overflow: spill } = stackChips(
        positioned.map((p) => ({ n: p.e.n, x: Math.round(p.x), family: p.e.family })),
        { chipW: CHIP_W, maxLevels },
      );
      const byN = new Map(positioned.map((p) => [p.e.n, p.e]));
      // R5: clamp x so the whole chip stays on-screen at the edges (as the tooltip does).
      const clampX = (x: number) => Math.min(Math.max(x, CHIP_HALF), plotW - CHIP_HALF);
      setChips(
        placed.map((pl) => ({ event: byN.get(pl.n)!, x: clampX(pl.x), y: TOP_PAD + pl.level * CHIP_STEP })),
      );
      // cluster spilled chips into visible "+N" badges (never a silent drop — #9)
      const clustered: OverflowBadge[] = [];
      for (const it of [...spill].sort((a, b) => a.x - b.x)) {
        const cx = clampX(it.x);
        const lastB = clustered[clustered.length - 1];
        if (lastB && cx - lastB.x < CHIP_W * 1.5) lastB.ns.push(it.n);
        else clustered.push({ x: cx, ns: [it.n] });
      }
      setOverflow(clustered);
      // S3: the shaded bands — each run's first..last bar, padded half a bar each side; a run partly off
      // view is cut at the edge, one wholly off view is not drawn
      const rects: BandRect[] = [];
      const vis = bands.length > 0 ? chart.timeScale().getVisibleRange() : null;
      const half = bands.length > 0 ? (chart.timeScale().options().barSpacing ?? 6) / 2 : 0;
      for (const b of bands) {
        const x1 = chart.timeScale().timeToCoordinate(b.from as Time);
        const x2 = chart.timeScale().timeToCoordinate(b.to as Time);
        let left: number | null = x1 == null ? null : x1 - half;
        let right: number | null = x2 == null ? null : x2 + half;
        if (left == null && right == null) {
          const spans = vis != null && b.from < String(vis.from) && b.to > String(vis.to);
          if (!spans) continue;
          left = 0;
          right = plotW;
        }
        left = Math.max(0, left ?? 0);
        right = Math.min(plotW, right ?? plotW);
        // a one-bar band is a bar's width — at least BAND_MIN_W, so a zoomed-out single day stays findable
        if (right > left)
          rects.push({
            left,
            width: Math.min(Math.max(right - left, BAND_MIN_W), plotW - left),
            level: b.level,
            reason: b.reason,
          });
      }
      setBandRects(rects);
    };
    reposition();
    // R4: the chip layer tracks pan/zoom — reposition on every visible-range change.
    chart.timeScale().subscribeVisibleTimeRangeChange(reposition);

    // Responsive to the drawer's default (600px) vs expanded (100vw) width — CANVAS SIZE only (the data
    // window is fixed). jsdom lacks ResizeObserver — guard so the component (and its tests) never depend on
    // it. Crossing the threshold grows the chart height; the visible range (and any user pan) is preserved.
    const ro =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(() => {
            const w = el.clientWidth || 320;
            chart.applyOptions({ width: w, height: baseFor(w) + extraHeight });
            // A2: the volume flips with the SAME width seam — a visibility toggle only, never an
            // effect re-run (the anti-storm invariant: the canvas is not rebuilt on expand/collapse).
            vol.applyOptions({ visible: w > EXPAND_WIDTH_THRESHOLD });
            reposition();
          })
        : null;
    ro?.observe(el);

    return () => {
      if (axisFrame !== 0 && typeof cancelAnimationFrame === "function") cancelAnimationFrame(axisFrame);
      axisFrame = 0;
      ro?.disconnect();
      chart.timeScale().unsubscribeVisibleTimeRangeChange(reposition);
      chart.remove(); // dispose — lightweight-charts leaks its canvas otherwise
      chartRef.current = null;
      seriesRef.current = null;
      setChips([]);
      setOverflow([]);
      setBandRects([]);
      setPaneTops([]);
      setPaneAxis(null);
    };
    // `bars` + `events` + `bands` are referentially stable per fetch (parent memoizes them off
    // react-query's stable q.data). ep is stable per drawer-open. `activeN` and `span` are DELIBERATELY
    // absent — `activeN` drives only the chip-class render, and `span` updates the timeScale in place below.
    // The optional indicator props are undefined for every other caller and memoized by the one that passes them.
  },[bars, events, bands, ep, lines, panes, paneLayout, extraHeight, hideBuiltinSma, snapEvent, rangeForSpan]);

  // Apply range-preset clicks (`Episode` / `3M` / `6M` / `1Y` / `ALL`) smoothly without rebuilding the canvas.
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart || bars.length < 2) return;
    if (span === prevSpanRef.current) return;
    prevSpanRef.current = span;
    const vis = span
      ? (rangeForSpan ?? visibleRangeForSpan)(bars, span)
      : defaultVisibleRange(bars, ep ? ep.arm_date : bars[bars.length - 1].d);
    if (vis) chart.timeScale().setVisibleRange({ from: vis.from as Time, to: vis.to as Time });
    else chart.timeScale().fitContent();
  }, [span, bars, ep, rangeForSpan]);

  if (error) return <div className="sc-spark sc-spark-empty">price path unavailable</div>;
  if (!hasPath)
    return (
      <div className="sc-spark sc-spark-empty">
        {loading ? "reading the price path…" : "no price path yet"}
      </div>
    );

  const tip = hover
    ? hideIngest
      ? withoutIngestLines(overlayTooltip(hover.event))
      : overlayTooltip(hover.event)
    : null;
  const tipX = hover ? Math.min(Math.max(hover.x, 76), plotWRef.current - 76) : 0;
  const onEnter = (c: Chip) => {
    setHover({
      event: c.event,
      x: c.x,
      y: c.y,
      // the guide-line foot: the close on the event's date, mapped to a y on the price line
      priceY:
        c.event.closeThatDay != null
          ? (seriesRef.current?.priceToCoordinate(c.event.closeThatDay) ?? null)
          : null,
    });
    onActivate(c.event.n); // cross-highlight: light up the paired ledger row
  };
  const onLeave = () => {
    setHover(null);
    onActivate(null);
  };
  return (
    <div className="sc-spark">
      <div className="sc-spark-plot">
        <div ref={boxRef} className="sc-spark-chart" aria-label="episode price path" />
        <div className="ov-layer">
          {/* S3: a faint band over each data flag's affected bars (behind the chips), the reason on hover */}
          {bandRects.map((b, i) => (
            <div
              key={`band-${i}`}
              className={`ov-band ${b.level}`}
              style={{ left: b.left, width: b.width }}
              title={b.reason}
              data-testid="ov-band"
            />
          ))}
          {/* R3: a thin guide-line from the hovered chip to its point on the price line */}
          {hover && hover.priceY != null && (
            <div
              className="ov-guide"
              style={{
                left: hover.x,
                top: Math.min(hover.y + CHIP_H, hover.priceY),
                height: Math.abs(hover.priceY - (hover.y + CHIP_H)),
              }}
            />
          )}
          {chips.map((c) => (
            <button
              key={c.event.n}
              type="button"
              // A set-aside chip (screened buy/sell, passive 13G) renders GRAYED, never hidden (WB
              // #2) — `eventSetAside` is the one helper the chip and its ledger row both read.
              className={`ov-chip ${familyCls(c.event.family)}${
                eventSetAside(c.event) ? " ov-setaside" : ""
              }${c.event.n === activeN ? " active" : ""}`}
              style={{ left: c.x, top: c.y }}
              onMouseEnter={() => onEnter(c)}
              onMouseLeave={onLeave}
              onFocus={() => onEnter(c)}
              onBlur={onLeave}
              aria-label={`event ${c.event.n}: ${overlayTooltip(c.event).title}`}
            >
              {c.event.n}
            </button>
          ))}
          {overflow.map((o, i) => (
            <span
              key={`more-${i}`}
              className="ov-more"
              style={{ left: o.x, top: TOP_PAD }}
              title={`${o.ns.length} more: #${o.ns.join(", #")}`}
            >
              +{o.ns.length}
            </span>
          ))}
        </div>
        {/* optional panes: each one's legend at its top edge, and its own quiet axis labels beside it (the price
            axis prints nothing there) */}
        {(panes ?? []).map((p, i) =>
          paneTops[i] == null ? null : (
            <div
              key={p.scaleId}
              style={{ position: "absolute", left: 0, right: 0, top: paneTops[i], pointerEvents: "none", zIndex: 3 }}
              data-testid="spark-pane-legend"
            >
              {p.legend}
            </div>
          ),
        )}
        {paneAxis?.marks.map((m) => (
          <span
            key={m.key}
            style={{
              position: "absolute",
              left: paneAxis.left,
              top: m.y,
              transform: "translateY(-50%)",
              paddingLeft: 5,
              fontFamily: "JetBrains Mono, ui-monospace, monospace",
              fontSize: 10,
              lineHeight: 1,
              color: AXIS,
              whiteSpace: "nowrap",
              pointerEvents: "none",
              zIndex: 3,
            }}
            data-testid="spark-pane-axis"
          >
            {m.text}
          </span>
        ))}
        {tip && (
          <div className="ov-tip" style={{ left: tipX, top: hover!.y + 20 }} role="tooltip">
            <div className="ov-tip-title">
              <span className="ov-tip-n">#{hover!.event.n}</span> {tip.title}
            </div>
            {tip.lines.map((l, i) => (
              <div key={i} className="ov-tip-line">
                {l}
              </div>
            ))}
          </div>
        )}
      </div>
      {legend.length > 0 && (
        <div className="ov-legend">
          {legend.map((l) => (
            <span key={l.family} className="ov-legend-item">
              <span className={`ov-dot ${l.cls}`} />
              {l.label}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
