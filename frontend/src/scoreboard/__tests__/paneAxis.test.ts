import { describe, expect, it } from "vitest";

import { LABEL_HALF, axisText, paneAxisDecimals, paneAxisMarks, priceAxisLabel } from "../paneAxis";

// The right-axis words beside the stacked panes: the price axis prints nothing at or below the first pane's top
// (never an extrapolated price beside a pane), keeps its own two-decimal text above it, and each pane labels its
// guide levels or, without guides, its top and bottom values, only where the chart's mapping places them.

// a linear mapping like a pane's: value 100 at y 300, value 0 at y 380
const toY = (v: number) => 380 - (v / 100) * 80;
const toValue = (y: number) => ((380 - y) / 80) * 100;

describe("priceAxisLabel", () => {
  it("prints the price as the default price format writes it inside the price area", () => {
    expect(priceAxisLabel(212.5, 40, 300)).toBe("212.50");
    expect(priceAxisLabel(-0.05, 40, 300)).toBe("−0.05");
    expect(axisText(25, 2)).toBe("25.00");
    expect(axisText(-150, 2)).toBe("−150.00");
  });

  it("prints nothing for a tick in a pane band, or close enough to its top to draw into it", () => {
    expect(priceAxisLabel(25, 320, 300)).toBe("");
    expect(priceAxisLabel(-25, 500, 300)).toBe("");
    expect(priceAxisLabel(30, 300 - LABEL_HALF + 1, 300)).toBe("");
    expect(priceAxisLabel(30, 300 - LABEL_HALF, 300)).toBe("30.00");
  });

  it("prints as today when the tick's height or the pane's top is unknown", () => {
    expect(priceAxisLabel(25, null, 300)).toBe("25.00");
    expect(priceAxisLabel(25, 500, null)).toBe("25.00");
  });
});

describe("paneAxisMarks", () => {
  it("labels each guide level at its height, written as the level is", () => {
    expect(paneAxisMarks({ guides: [30, 70], top: 300, bottom: 380, toY, toValue, decimals: 1 })).toEqual([
      { y: 324, text: "70" },
      { y: 356, text: "30" },
    ]);
  });

  it("drops a guide level the chart cannot place or that falls outside the band", () => {
    expect(paneAxisMarks({ guides: [30, 70], top: 300, bottom: 380, toY: () => null, toValue, decimals: 1 })).toEqual([]);
    expect(paneAxisMarks({ guides: [30, 150], top: 300, bottom: 380, toY, toValue, decimals: 1 })).toEqual([{ y: 356, text: "30" }]);
  });

  it("labels the top and bottom values of a pane without guides, at the decimals given", () => {
    expect(paneAxisMarks({ guides: [], top: 300, bottom: 380, toY, toValue, decimals: 2 })).toEqual([
      { y: 300, text: "100.00" },
      { y: 380, text: "0.00" },
    ]);
    const neg = (y: number) => -16.3572 + (380 - y) / 100;
    expect(paneAxisMarks({ guides: [], top: 300, bottom: 380, toY, toValue: neg, decimals: 2 })).toEqual([
      { y: 300, text: "−15.56" },
      { y: 380, text: "−16.36" },
    ]);
  });

  it("prints one label when the two would read the same or overlap, and none the chart cannot place", () => {
    expect(paneAxisMarks({ guides: [], top: 300, bottom: 380, toY, toValue: () => 5, decimals: 2 })).toEqual([{ y: 300, text: "5.00" }]);
    expect(paneAxisMarks({ guides: [], top: 300, bottom: 308, toY, toValue, decimals: 2 })).toHaveLength(1);
    expect(paneAxisMarks({ guides: [], top: 300, bottom: 380, toY, toValue: () => null, decimals: 2 })).toEqual([]);
    expect(paneAxisMarks({ guides: [], top: 380, bottom: 300, toY, toValue, decimals: 2 })).toEqual([]);
  });

  it("uses the read's decimals up to the price axis's two", () => {
    expect(paneAxisDecimals(4)).toBe(2);
    expect(paneAxisDecimals(1)).toBe(1);
    expect(paneAxisDecimals(0)).toBe(0);
  });
});
