import { readFileSync } from "node:fs";
import { join } from "node:path";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ChartPanel } from "../LookupSections";
import { SID, payload } from "./fixtures";
import { catalog, indicatorRead } from "./indicatorFixtures";
import type { IndicatorState } from "../useTickerLookup";

// The chart's Numbers disclosure and its literal state lines: one row per drawn indicator, a number applied on
// Enter or blur only when the catalog allows it (else the catalog's range text and no request), the route's own
// sentence on a refusal with the last good read kept, a reset that shows only when numbers differ, numbers kept
// across an off and on, and state lines printed as the read words them. The shared chart is stubbed.

const h = vi.hoisted(() => ({ catalog: vi.fn(), indicators: vi.fn() }));
vi.mock("lightweight-charts", () => ({
  createChart: vi.fn(),
  ColorType: { Solid: "solid" },
  LineStyle: { Solid: 0, Dotted: 1, Dashed: 2 },
}));
vi.mock("../useTickerLookup", () => ({
  useIndicatorCatalog: h.catalog,
  useTickerLookupIndicators: h.indicators,
}));
vi.mock("../../../scoreboard/PriceSparkline", () => ({
  PriceSparkline: (p: { lines?: { id: string }[]; error?: boolean }) => (
    <div data-testid="spark" data-error={String(Boolean(p.error))} data-lines={(p.lines ?? []).map((l) => l.id).join("|")} />
  ),
}));

const ok = (data: unknown) => ({ data, isLoading: false, isFetching: false, error: null });
const REFUSAL = "macd: the fast number must be below the slow number.";
const STATES: IndicatorState[] = [
  { spec: "rsi(14)", line: "rsi", label: "RSI(14) below 30", since: "2026-10-20", since_open_ended: false },
  { spec: "sma(50)", line: "sma", label: "Close above SMA(50)", since: "2026-10-01", since_open_ended: true },
];

function setup(states: IndicatorState[] = [], securityId: string = SID) {
  h.catalog.mockReturnValue(ok(catalog()));
  h.indicators.mockImplementation((asof: string, id: string | null, tf: "daily" | "weekly", specs: string[]) => {
    if (specs.includes("macd(30,26,9)")) return { data: undefined, isLoading: false, isFetching: false, error: { detail: REFUSAL } };
    return ok(id ? { ...indicatorRead({ specs, tf, states }), security_id: id, asof } : undefined);
  });
  const props = {
    d: payload(),
    asof: "2026-10-28",
    priceWindowError: false,
    events: [],
    span: "1Y" as const,
    onSpan: vi.fn(),
    activeN: null,
    onActivate: vi.fn(),
  };
  const view = render(<ChartPanel {...props} securityId={securityId} />);
  return {
    ...view,
    rerenderFor: (id: string) => view.rerender(<ChartPanel {...props} securityId={id} />),
    rerenderAsof: (nextAsof: string) => view.rerender(<ChartPanel {...props} asof={nextAsof} securityId={securityId} />),
  };
}

const lastSpecs = () => h.indicators.mock.calls[h.indicators.mock.calls.length - 1][3] as string[];
const chip = (name: RegExp) => within(screen.getByTestId("tl-ind-controls")).getByRole("button", { name });
const openNumbers = () => userEvent.click(screen.getByText("Numbers"));
const row = (key: string) => screen.getByTestId(`tl-num-row-${key}`);
const input = (key: string, label = /number$/, i = 0) => within(row(key)).getAllByRole("textbox", { name: label })[i];
async function enter(key: string, text: string, i = 0) {
  const el = input(key, /number$/, i);
  await userEvent.clear(el);
  await userEvent.type(el, `${text}{Enter}`);
}

beforeEach(() => {
  h.catalog.mockReset();
  h.indicators.mockReset();
});

describe("the Numbers disclosure", () => {
  it("is closed by default, then lists a row per drawn indicator and none for one that is off", async () => {
    setup();
    expect(screen.queryByTestId("tl-num-row-sma#0")).toBeNull();
    await openNumbers();
    expect(screen.getByTestId("tl-num-row-sma#0")).toHaveTextContent("SMA(50)");
    expect(screen.getByTestId("tl-num-row-sma#1")).toHaveTextContent("SMA(200)");
    expect(screen.queryByTestId("tl-num-row-rsi")).toBeNull();
    await userEvent.click(chip(/^RSI\(14\)$/));
    expect(row("rsi")).toHaveTextContent("RSI(14)");
    expect(input("rsi")).toHaveValue("14");
    expect(input("rsi")).toHaveAttribute("title", "2 to 50");
    await userEvent.click(chip(/^RSI\(14\)$/));
    expect(screen.queryByTestId("tl-num-row-rsi")).toBeNull();
  });

  it("applies a valid number on Enter and on blur, and the chip and the specs follow the read", async () => {
    setup();
    await userEvent.click(chip(/^RSI\(14\)$/));
    await openNumbers();
    await enter("rsi", "21");
    expect(lastSpecs()).toEqual(["rsi(21)", "sma(200)", "sma(50)"]);
    expect(chip(/^RSI\(21\)$/)).toHaveAttribute("aria-pressed", "true");

    await userEvent.click(chip(/^MACD\(12,26,9\)$/));
    const el = input("macd", /fast number/);
    await userEvent.clear(el);
    await userEvent.type(el, "8");
    expect(lastSpecs()).not.toContain("macd(8,26,9)"); // never per keystroke
    await userEvent.tab();
    expect(lastSpecs()).toContain("macd(8,26,9)");
  });

  it("applies a decimal to a decimal parameter", async () => {
    setup();
    await userEvent.click(chip(/^Bollinger\(20,2\)$/));
    await openNumbers();
    await enter("bollinger", "2.5", 1);
    expect(lastSpecs()).toContain("bollinger(20,2.5)");
  });

  it("sends nothing for a number outside the range and prints the catalog's range", async () => {
    setup();
    await userEvent.click(chip(/^RSI\(14\)$/));
    await openNumbers();
    const before = h.indicators.mock.calls.length;
    await enter("rsi", "99");
    expect(within(row("rsi")).getByTestId("tl-num-range")).toHaveTextContent("2 to 50");
    expect(lastSpecs()).toContain("rsi(14)");
    expect(h.indicators.mock.calls.slice(before).every((c) => (c[3] as string[]).includes("rsi(14)"))).toBe(true);
    await enter("rsi", "abc");
    expect(within(row("rsi")).getByTestId("tl-num-range")).toBeInTheDocument();
    expect(lastSpecs()).toContain("rsi(14)");
    await enter("rsi", "20");
    expect(lastSpecs()).toContain("rsi(20)");
    expect(within(row("rsi")).queryByTestId("tl-num-range")).toBeNull();
  });

  it("prints the route's own sentence on a refusal and keeps the last good read", async () => {
    setup();
    await userEvent.click(chip(/^MACD\(12,26,9\)$/));
    await openNumbers();
    await enter("macd", "30");
    expect(lastSpecs()).toContain("macd(30,26,9)");
    expect(within(row("macd")).getByTestId("tl-num-refusal")).toHaveTextContent(REFUSAL);
    expect(within(row("sma#0")).queryByTestId("tl-num-refusal")).toBeNull();
    // the chart keeps the read it had, and shows no error
    expect(screen.getByTestId("spark")).toHaveAttribute("data-error", "false");
    expect(screen.getByTestId("spark").getAttribute("data-lines")).toContain("macd(12,26,9):macd");
    // a fix clears it
    await enter("macd", "8");
    expect(screen.queryByTestId("tl-num-refusal")).toBeNull();
    expect(screen.getByTestId("spark").getAttribute("data-lines")).toContain("macd(8,26,9):macd");
  });

  it("labels a row at its applied numbers, the label its chip shows, and keeps it while a number is refused", async () => {
    setup();
    await userEvent.click(chip(/^RSI\(14\)$/));
    await userEvent.click(chip(/^MACD\(12,26,9\)$/));
    await openNumbers();
    const name = (key: string) => within(row(key)).getByTestId("tl-num-name");
    expect(name("rsi")).toHaveTextContent(/^RSI\(14\)$/);
    await enter("rsi", "21");
    expect(chip(/^RSI\(21\)$/)).toBeInTheDocument();
    expect(name("rsi")).toHaveTextContent(/^RSI\(21\)$/);
    await enter("sma#0", "30");
    expect(name("sma#0")).toHaveTextContent(/^SMA\(30\)$/);
    expect(name("sma#1")).toHaveTextContent(/^SMA\(200\)$/);
    // a refused number: the sentence shows and the label stays at the numbers the chart still draws
    await enter("macd", "30");
    expect(within(row("macd")).getByTestId("tl-num-refusal")).toHaveTextContent(REFUSAL);
    expect(name("macd")).toHaveTextContent(/^MACD\(12,26,9\)$/);
    expect(chip(/^MACD\(12,26,9\)$/)).toBeInTheDocument();
    await enter("macd", "8");
    expect(name("macd")).toHaveTextContent(/^MACD\(8,26,9\)$/);
  });

  it("shows the refusal with the disclosure closed", async () => {
    setup();
    await userEvent.click(chip(/^MACD\(12,26,9\)$/));
    await openNumbers();
    await enter("macd", "30");
    await openNumbers();
    expect(screen.queryByTestId("tl-num-row-macd")).toBeNull();
    expect(screen.getByTestId("tl-num-refusal")).toHaveTextContent(REFUSAL);
  });

  it("shows Reset to defaults only on a row that differs, and it restores the default spec", async () => {
    setup();
    await userEvent.click(chip(/^RSI\(14\)$/));
    await openNumbers();
    expect(screen.queryByRole("button", { name: "Reset to defaults" })).toBeNull();
    await enter("rsi", "21");
    expect(within(row("rsi")).getByRole("button", { name: "Reset to defaults" })).toBeInTheDocument();
    expect(within(row("sma#0")).queryByRole("button", { name: "Reset to defaults" })).toBeNull();
    await userEvent.click(within(row("rsi")).getByRole("button", { name: "Reset to defaults" }));
    expect(lastSpecs()).toEqual(["rsi(14)", "sma(200)", "sma(50)"]);
    expect(input("rsi")).toHaveValue("14");
    expect(screen.queryByRole("button", { name: "Reset to defaults" })).toBeNull();
  });

  it("changes a default average's period, and resets it", async () => {
    setup();
    await openNumbers();
    await enter("sma#0", "30");
    expect(lastSpecs()).toEqual(["sma(200)", "sma(30)"]);
    await userEvent.click(within(row("sma#0")).getByRole("button", { name: "Reset to defaults" }));
    expect(lastSpecs()).toEqual(["sma(200)", "sma(50)"]);
  });

  it("asks for one average when both are set to the same period, and says so", async () => {
    setup();
    await openNumbers();
    await enter("sma#0", "100");
    await enter("sma#1", "100");
    expect(lastSpecs()).toEqual(["sma(100)"]);
    expect(screen.getByText(/set to the same numbers, so one line is drawn/)).toBeInTheDocument();
    expect(screen.getByTestId("spark").getAttribute("data-lines")).toBe("sma(100):sma");
  });

  it("keeps an indicator's numbers across an off and on, and drops them for a new company", async () => {
    const v = setup();
    await userEvent.click(chip(/^RSI\(14\)$/));
    await openNumbers();
    await enter("rsi", "21");
    await userEvent.click(chip(/^RSI\(21\)$/));
    expect(lastSpecs()).toEqual(["sma(200)", "sma(50)"]);
    await userEvent.click(chip(/^RSI\(14\)$/)); // off: the catalog's default label
    expect(lastSpecs()).toEqual(["rsi(21)", "sma(200)", "sma(50)"]);
    v.rerenderFor("sid-other");
    expect(h.indicators.mock.calls[h.indicators.mock.calls.length - 1][1]).toBe("sid-other");
    expect(lastSpecs()).toEqual(["sma(200)", "sma(50)"]);
  });

  it("drops a refused indicator's override when toggled off so turning it back on does not re-trigger the 422", async () => {
    setup();
    await userEvent.click(chip(/^MACD\(12,26,9\)$/));
    await openNumbers();
    await enter("macd", "30");
    expect(within(row("macd")).getByTestId("tl-num-refusal")).toHaveTextContent(REFUSAL);
    // toggle MACD off, then back on: it returns to its default numbers cleanly
    await userEvent.click(chip(/^MACD\(12,26,9\)$/));
    expect(lastSpecs()).toEqual(["sma(200)", "sma(50)"]);
    expect(screen.queryByTestId("tl-num-refusal")).toBeNull();
    await userEvent.click(chip(/^MACD\(12,26,9\)$/));
    expect(lastSpecs()).toEqual(["macd(12,26,9)", "sma(200)", "sma(50)"]);
    expect(screen.queryByTestId("tl-num-refusal")).toBeNull();
    expect(screen.getByTestId("spark")).toHaveAttribute("data-error", "false");
  });

  it("recovers cleanly when switching timeframe while a refusal is active, keeping valid custom numbers", async () => {
    setup();
    await userEvent.click(chip(/^RSI\(14\)$/));
    await userEvent.click(chip(/^MACD\(12,26,9\)$/));
    await openNumbers();
    await enter("rsi", "21");
    await enter("macd", "30");
    expect(within(row("macd")).getByTestId("tl-num-refusal")).toHaveTextContent(REFUSAL);
    // switch Daily -> Weekly: only the refused MACD override is dropped; RSI(21) stays
    await userEvent.click(within(screen.getByRole("group", { name: "Timeframe" })).getByRole("button", { name: "Weekly" }));
    expect(lastSpecs()).toEqual(["macd(12,26,9)", "rsi(21)", "sma(200)", "sma(50)"]);
    expect(screen.queryByTestId("tl-num-refusal")).toBeNull();
    expect(screen.getByTestId("spark")).toHaveAttribute("data-error", "false");
  });

  it("does not hold a prior as-of's read across a refusal when the as-of changes", async () => {
    const v = setup();
    await userEvent.click(chip(/^MACD\(12,26,9\)$/));
    await openNumbers();
    await enter("macd", "30");
    expect(screen.getByTestId("tl-ind-caption")).toHaveTextContent("as-of Oct 28");
    expect(screen.getByTestId("spark")).toHaveAttribute("data-error", "false");
    // changing as-of while refused must not keep showing the 2026-10-28 read
    v.rerenderAsof("2026-09-01");
    expect(screen.queryByTestId("tl-ind-caption")).toBeNull();
    expect(screen.getByTestId("spark")).toHaveAttribute("data-lines", "");
    expect(screen.getByTestId("spark")).toHaveAttribute("data-error", "true");
    expect(screen.getAllByTestId("tl-num-refusal")[0]).toHaveTextContent(REFUSAL);
  });
});

describe("the state lines", () => {
  it("prints each state as the read words it, in the read's order", () => {
    setup(STATES);
    expect(screen.getAllByTestId("tl-ind-state").map((n) => n.textContent)).toEqual([
      "RSI(14) below 30 since 2026-10-20",
      "Close above SMA(50) since on or before 2026-10-01",
    ]);
  });

  it("prints no state line when the read holds none", () => {
    setup([]);
    expect(screen.queryByTestId("tl-ind-state")).toBeNull();
  });

  it("uses no verdict or instruction word in the Numbers text or its source", async () => {
    setup(STATES);
    for (const name of [/^EMA/, /^Bollinger/, /^RSI/, /^MACD/, /^ATR/]) await userEvent.click(chip(name));
    await openNumbers();
    await enter("macd", "30");
    const BANNED = /\b(buy|sell|exit|overbought|oversold|bullish|bearish|stop|target)\b/i;
    expect(document.body.textContent ?? "").not.toMatch(BANNED);
    for (const e of Array.from(document.querySelectorAll("[title], [aria-label]"))) {
      expect(`${e.getAttribute("title") ?? ""} ${e.getAttribute("aria-label") ?? ""}`).not.toMatch(BANNED);
    }
    expect(readFileSync(join(__dirname, "..", "IndicatorNumbers.tsx"), "utf8")).not.toMatch(BANNED);
  });
});
