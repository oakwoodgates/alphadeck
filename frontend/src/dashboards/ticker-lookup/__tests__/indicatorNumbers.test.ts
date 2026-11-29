import { describe, expect, it } from "vitest";

import {
  buildSpec,
  chipLabels,
  numberRows,
  parseParam,
  rowChanged,
  rowLabels,
  sameAverageNote,
  specList,
  specNumbers,
  stateText,
  unreadRows,
  type ToggleName,
} from "../indicatorView";
import { catalog, indicatorRead } from "./indicatorFixtures";

// The adjustable numbers' pure logic: an input is parsed against its catalog parameter (whole numbers when the
// parameter says so, inside its min and max), a spec is built from numbers the way the catalog writes its own
// default, the spec list follows the numbers (two equal averages are one spec), and a state line is the read's
// words plus "since" and a date.

const CAT = catalog().indicators;
const on = (...names: ToggleName[]) => new Set<ToggleName>(names);
const param = (name: string, i = 0) => CAT.find((c) => c.name === name)!.params[i];

describe("parseParam", () => {
  it("takes a whole number inside the range for an integer parameter", () => {
    expect(parseParam(param("rsi"), "21")).toEqual({ ok: true, value: 21 });
    expect(parseParam(param("rsi"), " 2 ")).toEqual({ ok: true, value: 2 });
    expect(parseParam(param("rsi"), "50")).toEqual({ ok: true, value: 50 });
  });

  it("refuses a decimal for an integer parameter, and takes one for a decimal parameter", () => {
    expect(parseParam(param("rsi"), "21.5")).toEqual({ ok: false });
    expect(parseParam(param("bollinger", 1), "2.5")).toEqual({ ok: true, value: 2.5 });
    expect(parseParam(param("bollinger", 1), ".75")).toEqual({ ok: true, value: 0.75 });
  });

  it("refuses a value below the min or above the max", () => {
    expect(parseParam(param("rsi"), "1")).toEqual({ ok: false });
    expect(parseParam(param("rsi"), "51")).toEqual({ ok: false });
    expect(parseParam(param("bollinger", 1), "0.4")).toEqual({ ok: false });
    expect(parseParam(param("bollinger", 1), "4.1")).toEqual({ ok: false });
  });

  it("refuses an empty value and text", () => {
    for (const t of ["", "   ", "abc", "1e2", "12px", "--3", "NaN", "Infinity"]) {
      expect(parseParam(param("rsi"), t)).toEqual({ ok: false });
    }
  });
});

describe("buildSpec", () => {
  const rsi = CAT.find((c) => c.name === "rsi")!;
  const boll = CAT.find((c) => c.name === "bollinger")!;
  const macd = CAT.find((c) => c.name === "macd")!;

  it("writes the numbers in the catalog's parameter order", () => {
    expect(buildSpec(rsi, [21])).toBe("rsi(21)");
    expect(buildSpec(boll, [20, 2.5])).toBe("bollinger(20,2.5)");
    expect(buildSpec(macd, [8, 21, 5])).toBe("macd(8,21,5)");
  });

  it("gives the catalog's own default spec at the default numbers", () => {
    for (const c of CAT) expect(buildSpec(c, c.params.map((p) => p.default))).toBe(c.default_spec);
    expect(buildSpec(boll, [20, 2])).toBe("bollinger(20,2)");
  });

  it("reads the numbers back out of a spec", () => {
    expect(specNumbers("macd(12,26,9)")).toEqual([12, 26, 9]);
    expect(specNumbers("bollinger(20,2.5)")).toEqual([20, 2.5]);
  });
});

describe("numberRows", () => {
  it("has the two averages, then a row for each enabled indicator only", () => {
    expect(numberRows(CAT, on()).map((r) => r.key)).toEqual(["sma#0", "sma#1"]);
    expect(numberRows(CAT, on("macd", "ema")).map((r) => r.key)).toEqual(["sma#0", "sma#1", "ema", "macd"]);
    expect(numberRows(CAT, on()).map((r) => r.defaults)).toEqual([[50], [200]]);
  });

  it("flags a row whose numbers differ from its defaults", () => {
    const [a, b] = numberRows(CAT, on());
    expect(rowChanged(a, {})).toBe(false);
    expect(rowChanged(a, { "sma#0": [50] })).toBe(false);
    expect(rowChanged(a, { "sma#0": [30] })).toBe(true);
    expect(rowChanged(b, { "sma#0": [30] })).toBe(false);
  });
});

describe("specList with custom numbers", () => {
  it("asks for the custom spec in place of the default one", () => {
    expect(specList(CAT, on("rsi", "bollinger"), { rsi: [21], bollinger: [20, 2.5] })).toEqual([
      "bollinger(20,2.5)",
      "rsi(21)",
      "sma(200)",
      "sma(50)",
    ]);
    expect(specList(CAT, on(), { "sma#0": [30], "sma#1": [100] })).toEqual(["sma(100)", "sma(30)"]);
  });

  it("keeps a number for an indicator that is off without asking for it", () => {
    expect(specList(CAT, on(), { rsi: [21] })).toEqual(["sma(200)", "sma(50)"]);
  });

  it("asks for one spec when both averages are set to the same period, and says so", () => {
    expect(specList(CAT, on(), { "sma#0": [100], "sma#1": [100] })).toEqual(["sma(100)"]);
    expect(specList(CAT, on(), { "sma#0": [200] })).toEqual(["sma(200)"]);
    expect(sameAverageNote(CAT, { "sma#0": [100], "sma#1": [100] })).toMatch(/same numbers/);
    expect(sameAverageNote(CAT, {})).toBeNull();
  });

  it("refuses to ask for more specs than the read takes", () => {
    expect(() => specList(CAT, on("ema", "bollinger", "rsi", "macd", "atr"), {}, 8)).not.toThrow();
    expect(() => specList(CAT, on("ema", "bollinger", "rsi", "macd", "atr"), {}, 6)).toThrow(/at most 6/);
  });
});

describe("unreadRows", () => {
  it("names the rows whose spec the last good read does not hold", () => {
    const rows = numberRows(CAT, on("macd"));
    const read = indicatorRead({ specs: ["macd(12,26,9)", "sma(200)", "sma(50)"] });
    expect(unreadRows(rows, {}, read)).toEqual([]);
    expect(unreadRows(rows, { macd: [30, 26, 9] }, read)).toEqual(["macd"]);
    expect(unreadRows(rows, {}, undefined)).toEqual(["sma#0", "sma#1", "macd"]);
  });
});

describe("chipLabels", () => {
  it("takes an enabled indicator's label from the read, else the catalog default", () => {
    const read = indicatorRead({ specs: ["rsi(21)", "sma(200)", "sma(50)"] });
    const labels = chipLabels(CAT, on("rsi"), read);
    expect(labels.rsi).toBe("RSI(21)");
    expect(labels.macd).toBe("MACD(12,26,9)");
    expect(chipLabels(CAT, on(), read).rsi).toBe("RSI(14)");
  });
});

describe("rowLabels", () => {
  const rows = numberRows(CAT, on("rsi", "macd"));
  it("labels each row as the read on screen computed its spec, the chip's label", () => {
    const read = indicatorRead({ specs: ["macd(12,26,9)", "rsi(21)", "sma(200)", "sma(30)"] });
    expect(rowLabels(rows, { "sma#0": [30], rsi: [21] }, read)).toEqual({
      "sma#0": "SMA(30)",
      "sma#1": "SMA(200)",
      rsi: "RSI(21)",
      macd: "MACD(12,26,9)",
    });
  });

  it("keeps the label of the spec the read still draws for a refused row", () => {
    const held = indicatorRead({ specs: ["macd(12,26,9)", "rsi(14)", "sma(200)", "sma(30)"] });
    const nums = { "sma#0": [40], macd: [30, 26, 9] };
    expect(rowLabels(rows, nums, held, ["sma#0", "macd"])).toEqual({
      "sma#0": "SMA(30)",
      "sma#1": "SMA(200)",
      rsi: "RSI(14)",
      macd: "MACD(12,26,9)",
    });
  });

  it("falls back to the defaults for a refused row, and to its numbers otherwise, with no read", () => {
    const labels = rowLabels(rows, { rsi: [21], macd: [30, 26, 9] }, undefined, ["macd"]);
    expect(labels.rsi).toBe("RSI(21)");
    expect(labels.macd).toBe("MACD(12,26,9)");
    expect(labels["sma#0"]).toBe("SMA(50)");
  });
});

describe("stateText", () => {
  it("prints the label and the date it began", () => {
    expect(stateText({ label: "RSI(14) below 30", since: "2026-10-20", since_open_ended: false })).toBe(
      "RSI(14) below 30 since 2026-10-20",
    );
  });

  it("says on or before when the run reaches back past the data", () => {
    expect(stateText({ label: "RSI(14) below 30", since: "2026-10-01", since_open_ended: true })).toBe(
      "RSI(14) below 30 since on or before 2026-10-01",
    );
  });
});
