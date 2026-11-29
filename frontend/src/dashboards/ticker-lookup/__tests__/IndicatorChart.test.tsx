import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ChartPanel } from "../LookupSections";
import { FLAGGED_GRAY } from "../indicatorView";
import { SID, payload } from "./fixtures";
import { catalog, indicatorRead } from "./indicatorFixtures";

// The Ticker Lookup chart's indicator wiring: the default look asks for exactly the two base averages on daily
// bars; each chip is its own inverse (a spec and a pane on, then both off); Weekly changes the read's timeframe; a
// flagged read draws its lines gray and names the flag; a line with no value prints its note; and nothing the
// chart says uses a verdict or instruction word. The shared chart is stubbed to show the props it is handed.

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
  PriceSparkline: (p: {
    bars: unknown[];
    lines?: { id: string; color: string; scaleId?: string }[];
    panes?: { scaleId: string; legend: ReactNode }[];
    extraHeight?: number;
    hideBuiltinSma?: boolean;
  }) => (
    <div
      data-testid="spark"
      data-bars={String(p.bars.length)}
      data-lines={JSON.stringify((p.lines ?? []).map((l) => ({ id: l.id, color: l.color, scale: l.scaleId ?? null })))}
      data-panes={String(p.panes?.length ?? 0)}
      data-extra={String(p.extraHeight ?? 0)}
      data-hide-sma={String(Boolean(p.hideBuiltinSma))}
    >
      {(p.panes ?? []).map((x) => (
        <div key={x.scaleId}>{x.legend}</div>
      ))}
    </div>
  ),
}));

const ok = (data: unknown) => ({ data, isLoading: false, isFetching: false, error: null });

type Over = { flag?: string | null; empty?: string[]; window?: [string, string]; asof?: string };
function setup(over: Over = {}, securityId: string = SID) {
  h.catalog.mockReturnValue(ok(catalog()));
  h.indicators.mockImplementation((_asof: string, id: string | null, tf: "daily" | "weekly", specs: string[]) => {
    if (!id) return ok(undefined);
    const r = indicatorRead({ specs, tf, flag: over.flag ?? null, empty: over.empty });
    const basis = over.window ? { ...r.basis, window_start: over.window[0], window_end: over.window[1] } : r.basis;
    return ok({ ...r, security_id: id, asof: over.asof ?? r.asof, basis });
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
  return { ...view, rerenderFor: (id: string) => view.rerender(<ChartPanel {...props} securityId={id} />) };
}

const lastCall = () => h.indicators.mock.calls[h.indicators.mock.calls.length - 1];
const spark = () => screen.getByTestId("spark");
const lines = () => JSON.parse(spark().getAttribute("data-lines") ?? "[]") as { id: string; color: string; scale: string | null }[];
const chip = (name: RegExp) => within(screen.getByTestId("tl-ind-controls")).getByRole("button", { name });

beforeEach(() => {
  h.catalog.mockReset();
  h.indicators.mockReset();
});

describe("the indicator chart", () => {
  it("asks for exactly SMA 50 and 200 on daily bars by default and draws them in place of the built-in averages", () => {
    setup();
    expect(lastCall()).toEqual(["2026-10-28", SID, "daily", ["sma(200)", "sma(50)"], 504]);
    expect(spark()).toHaveAttribute("data-bars", "4");
    expect(spark()).toHaveAttribute("data-hide-sma", "true");
    expect(spark()).toHaveAttribute("data-panes", "0");
    expect(spark()).toHaveAttribute("data-extra", "0");
    expect(lines().map((l) => l.id)).toEqual(["sma(200):sma", "sma(50):sma"]);
    // every indicator chip starts off; Daily is the one pressed timeframe
    const controls = screen.getByTestId("tl-ind-controls");
    const pressed = within(controls).getAllByRole("button").filter((b) => b.getAttribute("aria-pressed") === "true");
    expect(pressed.map((b) => b.textContent)).toEqual(["Daily"]);
    expect(within(controls).getAllByRole("button").map((b) => b.textContent)).toEqual([
      "Daily",
      "Weekly",
      "EMA(20)",
      "Bollinger(20,2)",
      "RSI(14)",
      "MACD(12,26,9)",
      "ATR(14)",
    ]);
    expect(screen.getByTestId("tl-ind-legend")).toHaveTextContent("SMA(200) 13.0000 · SMA(50) 13.0000");
  });

  it("toggles RSI on, adding its spec and a pane, and off again, removing both", async () => {
    setup();
    await userEvent.click(chip(/^RSI\(14\)$/));
    expect(lastCall()[3]).toEqual(["rsi(14)", "sma(200)", "sma(50)"]);
    expect(chip(/^RSI\(14\)$/)).toHaveAttribute("aria-pressed", "true");
    expect(spark()).toHaveAttribute("data-panes", "1");
    expect(Number(spark().getAttribute("data-extra"))).toBeGreaterThan(0);
    expect(screen.getByTestId("tl-pane-legend")).toHaveTextContent("RSI(14) 43.0 · guides 30, 70");
    expect(lines().find((l) => l.id === "rsi(14):rsi")?.scale).not.toBeNull();

    await userEvent.click(chip(/^RSI\(14\)$/));
    expect(lastCall()[3]).toEqual(["sma(200)", "sma(50)"]);
    expect(spark()).toHaveAttribute("data-panes", "0");
    expect(screen.queryByTestId("tl-pane-legend")).toBeNull();
  });

  it("draws Bollinger's bands on the price and its width as a pane", async () => {
    setup();
    await userEvent.click(chip(/^Bollinger\(20,2\)$/));
    expect(lastCall()[3]).toContain("bollinger(20,2)");
    expect(lines().filter((l) => l.id.startsWith("bollinger") && l.scale == null).map((l) => l.id)).toEqual([
      "bollinger(20,2):upper",
      "bollinger(20,2):middle",
      "bollinger(20,2):lower",
    ]);
    expect(spark()).toHaveAttribute("data-panes", "1");
    expect(screen.getByTestId("tl-pane-legend")).toHaveTextContent("Bollinger(20,2) width 11.00");
  });

  it("switches the read to weekly bars and names the partial last week", async () => {
    setup();
    await userEvent.click(within(screen.getByRole("group", { name: "Timeframe" })).getByRole("button", { name: "Weekly" }));
    expect(lastCall()[2]).toBe("weekly");
    expect(lastCall()[4]).toBe(104);
    expect(screen.getAllByTestId("tl-ind-note").map((n) => n.textContent)).toContain("week of 2026-10-26, partial: 3 sessions");
    await userEvent.click(within(screen.getByRole("group", { name: "Timeframe" })).getByRole("button", { name: "Daily" }));
    expect(lastCall()[2]).toBe("daily");
  });

  it("draws a flagged read's lines gray and states the flag in the caption", () => {
    setup({ flag: "split under review" });
    for (const l of lines()) expect(l.color).toBe(FLAGGED_GRAY);
    expect(screen.getByTestId("tl-ind-print")).toHaveTextContent("price data flag: split under review");
  });

  it("prints a line's note when it has no value in the drawn range", () => {
    setup({ empty: ["sma(200)"] });
    expect(screen.getByTestId("tl-ind-legend")).toHaveTextContent("SMA(200) n/a: 4/800 bars");
    expect(screen.getAllByTestId("tl-ind-note").map((n) => n.textContent)).toContain("SMA(200): n/a: 4/800 bars");
  });

  it("keeps both of two toggles made in one tick", () => {
    setup();
    act(() => {
      fireEvent.click(chip(/^RSI\(14\)$/));
      fireEvent.click(chip(/^MACD\(12,26,9\)$/));
    });
    expect(lastCall()[3]).toEqual(["macd(12,26,9)", "rsi(14)", "sma(200)", "sma(50)"]);
    expect(spark()).toHaveAttribute("data-panes", "2");
    act(() => {
      fireEvent.click(within(screen.getByRole("group", { name: "Timeframe" })).getByRole("button", { name: "Weekly" }));
      fireEvent.click(chip(/^ATR\(14\)$/));
    });
    expect(lastCall()[2]).toBe("weekly");
    expect(lastCall()[3]).toContain("atr(14)");
    expect(lastCall()[3]).toContain("rsi(14)");
  });

  it("names a spec once in a legend, each further line by its own name, at the read's decimals", async () => {
    setup();
    await userEvent.click(chip(/^MACD\(12,26,9\)$/));
    await userEvent.click(chip(/^Bollinger\(20,2\)$/));
    const legends = screen.getAllByTestId("tl-pane-legend").map((n) => n.textContent);
    expect(legends).toContain("MACD(12,26,9) 3.1000 · signal 3.0500 · histogram 3.0500");
    expect(screen.getByTestId("tl-ind-legend")).toHaveTextContent(
      "Bollinger(20,2) upper 16.0000 · middle 15.0000 · lower 14.0000 · SMA(200) 13.0000 · SMA(50) 13.0000",
    );
  });

  it("shows the years in the caption when the range spans two years, and none when it does not", () => {
    setup();
    expect(screen.getByTestId("tl-ind-caption")).toHaveTextContent("daily bars from Oct 1 to Oct 28 · as-of Oct 28");
    cleanup();
    setup({ window: ["2024-11-22", "2026-11-27"], asof: "2027-01-04" });
    expect(screen.getByTestId("tl-ind-caption")).toHaveTextContent(
      "daily bars from Nov 22, 2024 to Nov 27, 2026 · as-of Jan 4, 2027",
    );
  });

  it("goes back to the default look for a new company", async () => {
    const v = setup();
    await userEvent.click(chip(/^MACD\(12,26,9\)$/));
    expect(lastCall()[3]).toContain("macd(12,26,9)");
    v.rerenderFor("sid-other");
    expect(lastCall()).toEqual(["2026-10-28", "sid-other", "daily", ["sma(200)", "sma(50)"], 504]);
  });

  it("uses no verdict or instruction word in anything it renders or in its own source", async () => {
    setup();
    for (const name of [/^EMA/, /^Bollinger/, /^RSI/, /^MACD/, /^ATR/]) await userEvent.click(chip(name));
    await userEvent.click(within(screen.getByRole("group", { name: "Timeframe" })).getByRole("button", { name: "Weekly" }));
    const BANNED = /\b(buy|sell|exit|overbought|oversold|bullish|bearish|stop|target)\b/i;
    const titles = Array.from(document.querySelectorAll("[title]")).map((e) => e.getAttribute("title") ?? "");
    expect(document.body.textContent ?? "").not.toMatch(BANNED);
    for (const t of titles) expect(t).not.toMatch(BANNED);
    for (const f of ["indicatorView.ts", "IndicatorControls.tsx", "IndicatorNumbers.tsx", "../../scoreboard/paneAxis.ts"]) {
      expect(readFileSync(join(__dirname, "..", f), "utf8")).not.toMatch(BANNED);
    }
  });
});
