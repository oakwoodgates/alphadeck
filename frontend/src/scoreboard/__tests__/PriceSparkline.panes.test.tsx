import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { InsiderBuyOut, PriceBar } from "../../api/hooks";
import { buildMemberOverlayEvents } from "../overlay";

// The shared chart's OPTIONAL indicator props (the Ticker Lookup's chart): extra lines drawn as given (a point
// without a value is whitespace, so the line breaks), pane lines on their own overlay scale with gray guide
// lines, the pane margins applied to the price, the volume and each pane, the height grown by `extraHeight`, the
// built-in averages skipped on request, and a caller's event snap. Callers passing none of them are covered,
// unchanged, by PriceSparkline.test.tsx. lightweight-charts is mocked (canvas does not run in jsdom).

const lw = vi.hoisted(() => {
  const made: { kind: string; opts: Record<string, unknown>; setData: ReturnType<typeof vi.fn>; createPriceLine: ReturnType<typeof vi.fn> }[] = [];
  const mk = (kind: string) => (opts: Record<string, unknown>) => {
    // a pane series maps 0..100 onto y 185..135 (inside LAYOUT's pane band); the close maps price p to y 300 - p
    const pane = opts.priceScaleId === "ind-rsi";
    const s = {
      kind,
      opts,
      setData: vi.fn(),
      setMarkers: vi.fn(),
      createPriceLine: vi.fn(),
      priceToCoordinate: vi.fn((v: number) => (pane ? 185 - v / 2 : 300 - v)),
      coordinateToPrice: vi.fn((y: number) => (pane ? (185 - y) * 2 : 300 - y)),
      applyOptions: vi.fn(),
    };
    made.push(s);
    return s;
  };
  const scales = new Map<string, { applyOptions: ReturnType<typeof vi.fn> }>();
  const timeScale = {
    setVisibleRange: vi.fn(),
    fitContent: vi.fn(),
    timeToCoordinate: vi.fn((t: string) => parseInt(String(t).slice(-2), 10) * 30),
    subscribeVisibleTimeRangeChange: vi.fn(),
    unsubscribeVisibleTimeRangeChange: vi.fn(),
    height: vi.fn(() => 26),
    width: vi.fn(() => 400),
    getVisibleRange: vi.fn(() => null),
    options: vi.fn(() => ({ barSpacing: 6 })),
  };
  const chart = {
    addLineSeries: vi.fn(mk("line")),
    addHistogramSeries: vi.fn(mk("histogram")),
    priceScale: vi.fn((id: string) => {
      if (!scales.has(id)) scales.set(id, { applyOptions: vi.fn() });
      return scales.get(id)!;
    }),
    timeScale: vi.fn(() => timeScale),
    applyOptions: vi.fn(),
    remove: vi.fn(),
  };
  return { made, scales, timeScale, chart, createChart: vi.fn(() => chart) };
});
vi.mock("lightweight-charts", () => ({ createChart: lw.createChart, ColorType: { Solid: "solid" } }));

import { PriceSparkline, type ChartLine, type PaneLayout } from "../PriceSparkline";

const BARS = [
  { d: "2026-06-01", close: 100, volume: 10 },
  { d: "2026-06-02", close: 101, volume: 10 },
  { d: "2026-06-03", close: 102, volume: 10 },
] as unknown as PriceBar[];

const LAYOUT: PaneLayout = {
  price: { top: 0.1, bottom: 0.4 },
  volume: { top: 0.5, bottom: 0.35 },
  panes: [{ top: 0.7, bottom: 0.02 }],
  paneTops: [200],
};

const RSI: ChartLine = {
  id: "rsi",
  scaleId: "ind-rsi",
  color: "#9aa3b0",
  points: [{ time: "2026-06-01" }, { time: "2026-06-02", value: 40 }, { time: "2026-06-03", value: 45 }],
  guides: [30, 70],
  guideColor: "#5a6470",
};
const SMA: ChartLine = {
  id: "sma",
  color: "#586374",
  points: [{ time: "2026-06-01", value: 99 }, { time: "2026-06-02" }, { time: "2026-06-03", value: 101 }],
};

beforeEach(() => {
  lw.made.length = 0;
  lw.scales.clear();
  lw.createChart.mockClear();
  lw.chart.addLineSeries.mockClear();
  lw.timeScale.height.mockClear();
  lw.timeScale.timeToCoordinate.mockClear();
});

describe("PriceSparkline with indicator props", () => {
  it("draws each line's points as given, a missing value as whitespace, and skips the built-in averages", () => {
    const layout = vi.fn(() => LAYOUT);
    render(
      <PriceSparkline
        bars={BARS}
        events={[]}
        activeN={null}
        onActivate={vi.fn()}
        lines={[SMA, RSI]}
        panes={[{ scaleId: "ind-rsi", legend: <span>RSI(14) 45.0</span> }]}
        paneLayout={layout}
        extraHeight={84}
        hideBuiltinSma
      />,
    );
    // the volume, then the two lines, then the close: no built-in SMA series
    expect(lw.made.map((s) => s.kind)).toEqual(["histogram", "line", "line", "line"]);
    const [, sma, rsi] = lw.made;
    expect(sma.setData).toHaveBeenCalledWith([
      { time: "2026-06-01", value: 99 },
      { time: "2026-06-02" },
      { time: "2026-06-03", value: 101 },
    ]);
    expect(sma.opts.priceScaleId).toBe("right");
    expect((sma.opts.autoscaleInfoProvider as () => unknown)()).toBeNull(); // never re-inflates the close pin
    expect(rsi.opts.priceScaleId).toBe("ind-rsi");
    expect(rsi.createPriceLine).toHaveBeenCalledTimes(2);
    expect(rsi.createPriceLine).toHaveBeenCalledWith(expect.objectContaining({ price: 30, color: "#5a6470", axisLabelVisible: false }));
    // the pane's autoscale keeps its guide levels in view
    const auto = rsi.opts.autoscaleInfoProvider as (o: () => unknown) => { priceRange: { minValue: number; maxValue: number } };
    expect(auto(() => ({ priceRange: { minValue: 40, maxValue: 45 } })).priceRange).toEqual({ minValue: 30, maxValue: 70 });
    // the chart grows by the panes' height; the layout is asked for the plot (less the time axis)
    const opts = (lw.createChart.mock.calls[0] as unknown as [unknown, { height: number }])[1];
    expect(opts.height).toBe(132 + 84);
    expect(layout).toHaveBeenCalledWith(132 + 84 - 26);
    expect(lw.scales.get("right")!.applyOptions).toHaveBeenCalledWith({ scaleMargins: LAYOUT.price });
    expect(lw.scales.get("vol")!.applyOptions).toHaveBeenLastCalledWith({ scaleMargins: LAYOUT.volume });
    expect(lw.scales.get("ind-rsi")!.applyOptions).toHaveBeenCalledWith({ scaleMargins: LAYOUT.panes[0] });
    expect(screen.getByTestId("spark-pane-legend")).toHaveTextContent("RSI(14) 45.0");
    expect(screen.getByTestId("spark-pane-legend")).toHaveStyle({ top: "200px" });
  });

  it("prints no price label beside a pane and gives the pane its own labels at its guide levels", async () => {
    render(
      <PriceSparkline
        bars={BARS}
        events={[]}
        activeN={null}
        onActivate={vi.fn()}
        lines={[RSI]}
        panes={[{ scaleId: "ind-rsi", legend: <span>RSI(14) 45.0</span> }]}
        paneLayout={() => LAYOUT}
        extraHeight={84}
      />,
    );
    const opts = (lw.createChart.mock.calls[0] as unknown as [unknown, { localization?: { priceFormatter?: (p: number) => string } }])[1];
    const fmt = opts.localization!.priceFormatter!;
    // the close maps price p to y 300 - p; the first pane's top is y 200
    expect(fmt(150)).toBe("150.00"); // y 150: the price area
    expect(fmt(110)).toBe("110.00"); // y 190: still above the pane, with room for the label
    expect(fmt(96)).toBe(""); // y 204: inside the pane band
    expect(fmt(25)).toBe(""); // y 275: beside the pane, an extrapolated price
    expect(fmt(-25)).toBe(""); // and never a negative price
    // the pane's own labels: 70 and 30 at their heights, in the axis strip right of the plot
    await waitFor(() => expect(screen.getAllByTestId("spark-pane-axis").map((n) => n.textContent)).toEqual(["70", "30"]));
    const [l70, l30] = screen.getAllByTestId("spark-pane-axis");
    expect(l70).toHaveStyle({ top: "150px", left: "400px" });
    expect(l30).toHaveStyle({ top: "170px" });
  });

  it("labels a pane without guides at its top and bottom values", async () => {
    render(
      <PriceSparkline
        bars={BARS}
        events={[]}
        activeN={null}
        onActivate={vi.fn()}
        lines={[{ ...RSI, guides: [] }]}
        panes={[{ scaleId: "ind-rsi", legend: <span>ATR</span>, axisDecimals: 1 }]}
        paneLayout={() => LAYOUT}
        extraHeight={84}
      />,
    );
    // band 133 .. 185.2 (plot 190: 0.7 from the top, 0.02 from the bottom, less one pixel)
    await waitFor(() => expect(screen.getAllByTestId("spark-pane-axis").map((n) => n.textContent)).toEqual(["104.0", "−0.4"]));
  });

  it("leaves the price formatter alone without panes", () => {
    render(<PriceSparkline bars={BARS} events={[]} activeN={null} onActivate={vi.fn()} lines={[SMA]} />);
    const opts = (lw.createChart.mock.calls[0] as unknown as [unknown, Record<string, unknown>])[1];
    expect(opts.localization).toBeUndefined();
    expect(screen.queryByTestId("spark-pane-axis")).toBeNull();
  });

  it("draws a histogram line as a histogram series on its pane", () => {
    render(
      <PriceSparkline
        bars={BARS}
        events={[]}
        activeN={null}
        onActivate={vi.fn()}
        lines={[{ id: "h", scaleId: "ind-macd", kind: "histogram", color: "#3c4450", points: [{ time: "2026-06-02", value: 0.1 }] }]}
      />,
    );
    expect(lw.made.map((s) => s.kind)).toEqual(["histogram", "histogram", "line", "line", "line"]);
    expect(lw.made[1].opts.priceScaleId).toBe("ind-macd");
  });

  it("touches no price scale but the volume's without a pane layout", () => {
    render(<PriceSparkline bars={BARS} events={[]} activeN={null} onActivate={vi.fn()} lines={[SMA]} />);
    expect([...lw.scales.keys()]).toEqual(["vol"]);
    expect(lw.timeScale.height).not.toHaveBeenCalled();
    expect(screen.queryByTestId("spark-pane-legend")).toBeNull();
  });

  it("places an event chip where the caller's snap says, and hides it when the snap says none", () => {
    const snap = vi.fn((iso: string) => (iso === "2026-06-02" ? "2026-06-03" : null));
    const buy = (d: string): InsiderBuyOut =>
      ({ d, insider_name: "A Holder", insider_role: "CEO", shares: 10, usd: 100, aff_10b5_1: false, disclosed: d, ingested: d, character: "open_market" }) as InsiderBuyOut;
    const events = buildMemberOverlayEvents({ bars: BARS, insiderBuys: [buy("2026-06-01"), buy("2026-06-02")] });
    render(<PriceSparkline bars={BARS} events={events} activeN={null} onActivate={vi.fn()} snapEvent={snap} />);
    expect(snap).toHaveBeenCalledWith("2026-06-02");
    expect(snap).toHaveBeenCalledWith("2026-06-01");
    expect(lw.timeScale.timeToCoordinate).toHaveBeenCalledWith("2026-06-03");
    expect(lw.timeScale.timeToCoordinate).not.toHaveBeenCalledWith("2026-06-01");
    expect(screen.getAllByRole("button", { name: /^event / }).map((b) => b.textContent)).toEqual(["2"]);
  });
});
