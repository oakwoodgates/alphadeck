import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

// The chart's two indicator reads: the catalog, and one read per company, as-of, timeframe and spec set (the
// specs sorted, so the same set in another order is the same request), waiting for a company.
const h = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("../../../api/client", () => ({ api: { GET: h.get } }));

import { useIndicatorCatalog, useTickerLookupIndicators } from "../useTickerLookup";

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

beforeEach(() => h.get.mockReset());

describe("useIndicatorCatalog", () => {
  it("GETs the catalog", async () => {
    h.get.mockResolvedValue({ data: { indicators: [] }, error: undefined });
    const { result } = renderHook(() => useIndicatorCatalog(), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(h.get).toHaveBeenLastCalledWith("/dashboards/ticker-lookup/indicators");
  });
});

describe("useTickerLookupIndicators", () => {
  it("waits for a company, then GETs its indicators at the as-of with the sorted specs, timeframe and points", async () => {
    h.get.mockResolvedValue({ data: { security_id: "s1", bars: [], lines: [] }, error: undefined });
    const { result, rerender } = renderHook(
      ({ id, tf }: { id: string | null; tf: "daily" | "weekly" }) =>
        useTickerLookupIndicators("2026-10-28", id, tf, ["sma(50)", "rsi(14)", "sma(200)"], tf === "daily" ? 504 : 104),
      { wrapper, initialProps: { id: null as string | null, tf: "daily" as "daily" | "weekly" } },
    );
    expect(h.get).not.toHaveBeenCalled();

    rerender({ id: "s1", tf: "daily" });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(h.get).toHaveBeenLastCalledWith("/dashboards/ticker-lookup/{security_id}/indicators", {
      params: {
        path: { security_id: "s1" },
        query: { asof: "2026-10-28", tf: "daily", points: 504, spec: ["rsi(14)", "sma(200)", "sma(50)"] },
      },
    });

    rerender({ id: "s1", tf: "weekly" });
    await waitFor(() => expect(h.get).toHaveBeenCalledTimes(2));
    expect(h.get.mock.calls[1][1].params.query).toMatchObject({ tf: "weekly", points: 104 });
  });
});
