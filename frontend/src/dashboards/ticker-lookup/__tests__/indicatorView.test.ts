import { describe, expect, it } from "vitest";

import {
  BASE_SPECS,
  FLAGGED_GRAY,
  buildPanes,
  captionDates,
  chartBars,
  chartModel,
  finePrint,
  lineReading,
  lineShortName,
  overlayLegend,
  paneLayout,
  paneLegend,
  seriesPoints,
  snapEventDate,
  specList,
  toggleLabel,
  weeklyRange,
  type ToggleName,
} from "../indicatorView";
import { DAILY_BARS, WEEKLY_BARS, catalog, indicatorRead, line, linesFor } from "./indicatorFixtures";
import type { IndicatorLine } from "../useTickerLookup";

// The chart's pure indicator logic: the read is drawn as given (a null is a gap, never joined or filled), the panes
// never overlap, an event sits in the week that holds it, the legend prints the read's numbers and notes, and a
// set of toggles asks for the base averages plus each toggle's catalog default.

const CAT = catalog().indicators;
const on = (...names: ToggleName[]) => new Set<ToggleName>(names);

describe("specList", () => {
  it("asks for exactly the two base averages by default, sorted", () => {
    expect(specList(CAT, on())).toEqual(["sma(200)", "sma(50)"]);
    expect(specList(undefined, on())).toEqual([...BASE_SPECS].sort());
  });

  it("adds each enabled toggle at its catalog default spec, and nothing for a toggle the catalog lacks", () => {
    expect(specList(CAT, on("rsi", "macd"))).toEqual(["macd(12,26,9)", "rsi(14)", "sma(200)", "sma(50)"]);
    expect(specList(CAT, on("ema", "bollinger", "atr"))).toEqual(["atr(14)", "bollinger(20,2)", "ema(20)", "sma(200)", "sma(50)"]);
    expect(specList(CAT.filter((c) => c.name !== "rsi"), on("rsi"))).toEqual(["sma(200)", "sma(50)"]);
  });

  it("labels a toggle from the catalog with its default numbers", () => {
    expect(CAT.map(toggleLabel)).toEqual(["SMA(50)", "EMA(20)", "RSI(14)", "ATR(14)", "MACD(12,26,9)", "Bollinger(20,2)"]);
  });
});

describe("seriesPoints and chartBars", () => {
  it("draws a null as whitespace (no value) so the line breaks, and never fills or joins it", () => {
    const pts = seriesPoints(DAILY_BARS, [null, 1.5, null, 2.25]);
    expect(pts).toEqual([
      { time: "2026-10-01" },
      { time: "2026-10-23", value: 1.5 },
      { time: "2026-10-27" },
      { time: "2026-10-28", value: 2.25 },
    ]);
    // one point per bar, even when the values run short
    expect(seriesPoints(DAILY_BARS, [1])).toHaveLength(DAILY_BARS.length);
    expect(seriesPoints(DAILY_BARS, [1]).filter((p) => p.value != null)).toHaveLength(1);
  });

  it("keeps the bars' numbers as given and leaves a bar without a close off the close line", () => {
    const bars = chartBars([...DAILY_BARS, { d: "2026-10-29", open: null, high: null, low: null, close: null, volume: null }]);
    expect(bars).toHaveLength(DAILY_BARS.length);
    expect(bars[3]).toEqual({ d: "2026-10-28", open: 12.3, high: 12.7, low: 12.2, close: 12.5, volume: 150_000 });
  });
});

describe("panes", () => {
  it("makes one pane per own-pane spec, in a fixed order, and states a line in another unit in the legend only", () => {
    const lines = [...linesFor("atr(14)", 4), ...linesFor("bollinger(20,2)", 4), ...linesFor("rsi(14)", 4), ...linesFor("macd(12,26,9)", 4)];
    const panes = buildPanes(lines);
    expect(panes.map((p) => p.spec)).toEqual(["rsi(14)", "macd(12,26,9)", "atr(14)", "bollinger(20,2)"]);
    const atr = panes[2];
    expect(atr.drawn.map((l) => l.key)).toEqual(["atr"]);
    expect(atr.legendOnly.map((l) => l.key)).toEqual(["atr_pct"]);
    expect(panes[3].drawn.map((l) => l.key)).toEqual(["width"]); // only the width of the bands is a pane
    expect(panes[0].guides).toEqual([30, 70]);
    expect(new Set(panes.map((p) => p.id)).size).toBe(4);
  });

  it("leaves the chart alone with no panes", () => {
    expect(paneLayout(334, 0)).toBeNull();
  });

  for (const n of [1, 2, 3, 4]) {
    it(`stacks ${n} pane(s) under the price without overlap, every band inside the plot`, () => {
      const plotH = 334 + n * 84;
      const lay = paneLayout(plotH, n)!;
      expect(lay.panes).toHaveLength(n);
      expect(lay.paneTops).toHaveLength(n);
      const band = (m: { top: number; bottom: number }) => [m.top, 1 - m.bottom] as const;
      const bands = [band(lay.price), ...lay.panes.map(band)];
      for (const [a, b] of bands) {
        expect(a).toBeGreaterThanOrEqual(0);
        expect(b).toBeLessThanOrEqual(1);
        expect(b).toBeGreaterThan(a);
      }
      for (let i = 1; i < bands.length; i++) expect(bands[i][0]).toBeGreaterThan(bands[i - 1][1]);
      // the volume stays inside the price area
      expect(lay.volume.top).toBeGreaterThan(lay.price.top);
      expect(1 - lay.volume.bottom).toBeLessThan(lay.panes[0].top);
      // a pane's legend sits at its top edge, above its lines
      lay.paneTops.forEach((t, i) => expect(t / plotH).toBeLessThan(lay.panes[i].top));
      // the price area keeps the plot less the panes
      expect(lay.paneTops[0]).toBe(334);
    });
  }
});

describe("chartModel", () => {
  it("draws the price lines on the price scale and each pane's lines on its own scale, with the guides on its first line", () => {
    const m = chartModel(indicatorRead({ specs: ["rsi(14)", "sma(200)", "sma(50)"] }), false);
    expect(m.overlays.map((l) => l.spec)).toEqual(["sma(200)", "sma(50)"]);
    const priceLines = m.lines.filter((l) => l.scaleId == null);
    expect(priceLines.map((l) => l.id)).toEqual(["sma(200):sma", "sma(50):sma"]); // the 200 behind the 50
    const rsi = m.lines.find((l) => l.id === "rsi(14):rsi")!;
    expect(rsi.scaleId).toBe(m.panes[0].id);
    expect(rsi.guides).toEqual([30, 70]);
    expect(m.bars).toHaveLength(DAILY_BARS.length);
  });

  it("draws the MACD histogram as one neutral histogram and every line in gray on a flagged read", () => {
    const plain = chartModel(indicatorRead({ specs: ["macd(12,26,9)"] }), false);
    const hist = plain.lines.find((l) => l.id.endsWith(":histogram"))!;
    expect(hist.kind).toBe("histogram");
    const flagged = chartModel(indicatorRead({ specs: ["macd(12,26,9)", "sma(50)", "rsi(14)"] }), true);
    for (const l of flagged.lines) expect(l.color).toBe(l.kind === "histogram" ? "#2a313c" : FLAGGED_GRAY); // --line-2, --txt-4
  });
});

describe("the legend and the fine print", () => {
  it("prints the last value at the read's decimals, dated when the last bar has none, else the read's note", () => {
    const bars = DAILY_BARS;
    expect(lineReading(line({ spec: "rsi(14)", key: "rsi", label: "RSI(14)", decimals: 1, values: [null, 28, 28.4, 31] }), bars)).toBe("RSI(14) 31.0");
    expect(lineReading(line({ spec: "sma(50)", key: "sma", label: "SMA(50)", values: [10, 11.25, null, null] }), bars)).toBe(
      "SMA(50) 11.2500 on 2026-10-23",
    );
    expect(
      lineReading(line({ spec: "ema(200)", key: "ema", label: "EMA(200)", values: [null, null, null, null], notes: ["n/a: 504/800 bars"] }), bars),
    ).toBe("EMA(200) n/a: 504/800 bars");
  });

  it("states a pane's lines and its guide levels, and the price overlays on one line", () => {
    const read = indicatorRead({ specs: ["atr(14)", "rsi(14)", "sma(50)"] });
    const panes = buildPanes(read.lines);
    expect(paneLegend(panes[0], read.bars)).toBe("RSI(14) 43.0 · guides 30, 70");
    expect(paneLegend(panes[1], read.bars)).toBe("ATR(14) 3.5000 · ATR%(14) 7.00");
    expect(overlayLegend(read.lines.filter((l) => l.pane === "price"), read.bars)).toBe("SMA(50) 13.0000");
  });

  it("prints the partial week, the stale note, each line's notes once and the scale note", () => {
    const read = indicatorRead({ tf: "weekly", specs: ["rsi(14)", "sma(50)"], empty: ["rsi(14)"], stale: "stale: the last bar is old" });
    expect(finePrint(read)).toEqual([
      "week of 2026-10-26, partial: 3 sessions",
      "stale: the last bar is old",
      "RSI(14): n/a: 3/800 bars",
      read.basis.scale_note,
    ]);
    expect(finePrint(indicatorRead())).toEqual([indicatorRead().basis.scale_note]);
  });

  it("names a spec once in a legend and each further line by its own name, the values as the read gives them", () => {
    const read = indicatorRead({ specs: ["bollinger(20,2)", "macd(12,26,9)"] });
    const specs = read.basis.specs;
    const macd = buildPanes(read.lines).find((p) => p.spec === "macd(12,26,9)")!;
    expect(paneLegend(macd, read.bars, specs)).toBe("MACD(12,26,9) 3.1000 · signal 3.0500 · histogram 3.0500");
    expect(overlayLegend(read.lines.filter((l) => l.pane === "price"), read.bars, specs)).toBe(
      "Bollinger(20,2) upper 16.0000 · middle 15.0000 · lower 14.0000",
    );
    // a label that does not start with the spec label keeps its full label
    const atr = indicatorRead({ specs: ["atr(14)"] });
    expect(paneLegend(buildPanes(atr.lines)[0], atr.bars, atr.basis.specs)).toBe("ATR(14) 3.5000 · ATR%(14) 7.00");
    // the "on <date>" and "n/a" forms keep working under a short name
    const bars = DAILY_BARS;
    const late = [
      line({ spec: "macd(12,26,9)", key: "macd", label: "MACD(12,26,9)", values: [1, 2, 3, 4] }),
      line({ spec: "macd(12,26,9)", key: "signal", label: "MACD(12,26,9) signal", values: [1, 1.25, null, null] }),
      line({ spec: "macd(12,26,9)", key: "histogram", label: "MACD(12,26,9) histogram", values: [null, null, null, null], notes: ["n/a: 4/139 bars"] }),
    ];
    expect(overlayLegend(late, bars, [{ spec: "macd(12,26,9)", label: "MACD(12,26,9)" }])).toBe(
      "MACD(12,26,9) 4.0000 · signal 1.2500 on 2026-10-23 · histogram n/a: 4/139 bars",
    );
    expect(lineShortName("Bollinger(20,2) upper", "Bollinger(20,2)")).toBe("upper");
    expect(lineShortName("ATR%(14)", "ATR(14)")).toBe("ATR%(14)");
    expect(lineShortName("SMA(50)", undefined)).toBe("SMA(50)");
  });
});

describe("finePrint, the warm-up notes", () => {
  const READ = (lines: IndicatorLine[]) => ({
    ...indicatorRead({ specs: [] }),
    lines,
    basis: {
      ...indicatorRead({ specs: [] }).basis,
      specs: [
        { spec: "macd(12,26,9)", label: "MACD(12,26,9)", params: {}, window: 139, line_windows: {} },
        { spec: "bollinger(20,2)", label: "Bollinger(20,2)", params: {}, window: 20, line_windows: {} },
        { spec: "rsi(14)", label: "RSI(14)", params: {}, window: 96, line_windows: {} },
      ],
    },
  });
  const SCALE = indicatorRead().basis.scale_note;
  // DAILY_BARS: 2026-10-01, 10-23, 10-27, 10-28

  it("always keeps the note of a line with no value on the last bar", () => {
    const read = READ([
      line({ spec: "rsi(14)", key: "rsi", label: "RSI(14)", values: [40, 41, 42, null], notes: ["n/a: an input is missing on 2026-10-28"] }),
    ]);
    const visible = { from: "2026-10-27", to: "2026-10-28" };
    expect(finePrint(read, visible)).toEqual(["RSI(14): n/a: an input is missing on 2026-10-28", SCALE]);
  });

  it("keeps a drawn line's warm-up note only when its first value is in the visible range", () => {
    const rsi = line({ spec: "rsi(14)", key: "rsi", label: "RSI(14)", values: [null, 41, 42, 43], notes: ["n/a: 1/96 bars at 2026-10-01"] });
    const read = READ([rsi]);
    expect(finePrint(read, { from: "2026-10-27", to: "2026-10-28" })).toEqual([SCALE]); // first value 10-23: left of view
    expect(finePrint(read, { from: "2026-10-23", to: "2026-10-28" })).toEqual(["RSI(14): n/a: 1/96 bars at 2026-10-01", SCALE]);
    expect(finePrint(read, null)).toEqual(["RSI(14): n/a: 1/96 bars at 2026-10-01", SCALE]); // ALL
  });

  it("keeps mid-chart missing-input and undefined notes when a blank falls inside the visible range, while dropping an earlier warm-up note", () => {
    // DAILY_BARS: 2026-10-01 (null warm-up), 10-23 (first value, left of view), 10-27 (null mid-chart gap), 10-28 (now shown)
    const gapNote = "n/a: no high, low on 2026-10-27; every value whose 14-bar window holds it is blank (through 2026-10-27)";
    const undefNote = "n/a on 1 bar(s), the last 2026-10-27: the value is undefined on its window (no change across it, or a close at or below 0)";
    const warmupNote = "n/a: 1/96 bars at 2026-10-01; the first full window ends 2026-10-23";
    const read = READ([
      line({ spec: "rsi(14)", key: "rsi", label: "RSI(14)", values: [null, 41, null, 43], notes: [warmupNote, undefNote] }),
      line({ spec: "bollinger(20,2)", key: "upper", label: "Bollinger(20,2) upper", values: [null, 15, null, 16], notes: [warmupNote, gapNote] }),
    ]);
    // 10-27 is blank in view: warm-up note is dropped, gap and undefined notes are kept
    expect(finePrint(read, { from: "2026-10-27", to: "2026-10-28" })).toEqual([
      `RSI(14): ${undefNote}`,
      `Bollinger(20,2): ${gapNote}`,
      SCALE,
    ]);
    // when the visible range starts at 10-28 (no blank in view), neither note prints
    expect(finePrint(read, { from: "2026-10-28", to: "2026-10-28" })).toEqual([SCALE]);
  });

  it("collapses a spec's lines with one note into one row, listing the line names when not all share it", () => {
    const read = READ([
      line({ spec: "macd(12,26,9)", key: "macd", label: "MACD(12,26,9)", values: [null, 1, 2, 3], notes: ["n/a: 26/139 bars"] }),
      line({ spec: "macd(12,26,9)", key: "signal", label: "MACD(12,26,9) signal", values: [null, null, 2, 3], notes: ["n/a: 117/139 bars"] }),
      line({ spec: "macd(12,26,9)", key: "histogram", label: "MACD(12,26,9) histogram", values: [null, null, 2, 3], notes: ["n/a: 117/139 bars"] }),
      ...["upper", "middle", "lower", "width"].map((k) =>
        line({ spec: "bollinger(20,2)", key: k, label: `Bollinger(20,2) ${k}`, values: [null, 1, 2, 3], notes: ["n/a: 14/20 bars at 2026-10-01"] }),
      ),
    ]);
    expect(finePrint(read, null)).toEqual([
      "MACD(12,26,9): n/a: 26/139 bars",
      "MACD(12,26,9) signal, histogram: n/a: 117/139 bars",
      "Bollinger(20,2): n/a: 14/20 bars at 2026-10-01",
      SCALE,
    ]);
    // the signal and histogram start inside a 10-27 view; the MACD line and the bands start left of it
    expect(finePrint(read, { from: "2026-10-27", to: "2026-10-28" })).toEqual(["MACD(12,26,9) signal, histogram: n/a: 117/139 bars", SCALE]);
  });

  it("keeps the partial-week label and the stale note first, and never drops a note of a line that is n/a now", () => {
    const read = {
      ...indicatorRead({ tf: "weekly", specs: ["rsi(14)", "sma(50)"], empty: ["rsi(14)"], stale: "stale: the last bar is old" }),
    };
    expect(finePrint(read, { from: "2026-10-28", to: "2026-10-28" })).toEqual([
      "week of 2026-10-26, partial: 3 sessions",
      "stale: the last bar is old",
      "RSI(14): n/a: 3/800 bars",
      read.basis.scale_note,
    ]);
  });
});

describe("captionDates", () => {
  it("shows the year on both ends when the range spans two years, and on the as-of when it differs from the end's", () => {
    expect(captionDates("2024-11-22", "2026-11-27", "2026-11-27")).toEqual({ range: "from Nov 22, 2024 to Nov 27, 2026", asof: "Nov 27" });
    expect(captionDates("2026-01-02", "2026-11-27", "2027-01-04")).toEqual({ range: "from Jan 2 to Nov 27", asof: "Jan 4, 2027" });
    expect(captionDates("2026-01-02", "2026-11-27", "2026-11-28")).toEqual({ range: "from Jan 2 to Nov 27", asof: "Nov 28" });
    expect(captionDates(null, null, "2026-11-28")).toEqual({ range: null, asof: "Nov 28" });
  });
});

describe("snapEventDate", () => {
  it("puts a weekly event on the bar whose week holds it, never the nearest bar by distance", () => {
    // a Friday event sits in its own week, though the next bar's date is as near as its own
    expect(snapEventDate(WEEKLY_BARS, "2026-10-16", "weekly")).toBe("2026-10-16");
    // a Monday event belongs to its week even though the previous week's bar (Friday) is three days away
    expect(snapEventDate(WEEKLY_BARS, "2026-10-19", "weekly")).toBe("2026-10-23");
    expect(snapEventDate(WEEKLY_BARS, "2026-10-26", "weekly")).toBe("2026-10-28");
    // a weekend date stays in the week it closes
    expect(snapEventDate(WEEKLY_BARS, "2026-10-25", "weekly")).toBe("2026-10-23");
    // before the first drawn week: on no bar
    expect(snapEventDate(WEEKLY_BARS, "2026-10-09", "weekly")).toBeNull();
  });

  it("works out a missing week_start from the bar's own date", () => {
    const bars = WEEKLY_BARS.map((b) => ({ ...b, week_start: null }));
    expect(snapEventDate(bars, "2026-10-19", "weekly")).toBe("2026-10-23");
    expect(snapEventDate(bars, "2026-10-26", "weekly")).toBe("2026-10-28");
  });

  it("puts a daily event on the nearest bar, never before the first drawn one", () => {
    expect(snapEventDate(DAILY_BARS, "2026-10-26", "daily")).toBe("2026-10-27");
    expect(snapEventDate(DAILY_BARS, "2026-09-30", "daily")).toBeNull();
    expect(snapEventDate([], "2026-10-26", "daily")).toBeNull();
  });
});

describe("weeklyRange", () => {
  it("shows the trailing 13, 26 or 52 weeks, and everything for ALL", () => {
    const bars = Array.from({ length: 60 }, (_, i) => ({ d: `w${String(i).padStart(2, "0")}` }));
    expect(weeklyRange(bars, "3M")).toEqual({ from: "w46", to: "w59" });
    expect(weeklyRange(bars, "1Y")).toEqual({ from: "w07", to: "w59" });
    expect(weeklyRange(bars, "ALL")).toBeNull();
  });
});
