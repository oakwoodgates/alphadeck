import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { api } from "../../api/client";
import { apiErrorText } from "../../api/errorText";
import { MONITOR_STALE_MS } from "../../api/queryClient";
import type { components } from "../../api/types.gen";

// The Ticker Lookup's reads (docs/dashboards/ticker-lookup.md). Its own hooks, not api/hooks.ts, so cutting the
// dashboard deletes this folder cleanly (docs/DASHBOARDS.md rule 8). The suggestions as you type are NOT here: they
// come from the Workbench's existing company search (`useResolveSecurities` in api/hooks.ts), already served.

export type TickerLookupOut = components["schemas"]["TickerLookupOut"];
export type TickerLookupPriceWindowOut = components["schemas"]["TickerLookupPriceWindowOut"];
export type TickerLookupResolveOut = components["schemas"]["TickerLookupResolveOut"];
export type LookupIdentity = components["schemas"]["TickerLookupIdentityOut"];
export type LookupCap = components["schemas"]["TickerLookupCapOut"];
export type LookupCards = components["schemas"]["TickerLookupCardsOut"];
export type LookupCard = components["schemas"]["TickerLookupCardOut"];
export type LookupLink = components["schemas"]["TickerLookupLinkOut"];
export type LookupPlace = components["schemas"]["TickerLookupPlaceOut"];
export type LookupTriggers = components["schemas"]["TickerLookupTriggersOut"];
export type LookupTrigger = components["schemas"]["TickerLookupTriggerOut"];
export type LookupSource = components["schemas"]["TickerLookupSourceOut"];
export type LookupTape = components["schemas"]["TickerLookupTapeOut"];
export type LookupFigure = components["schemas"]["TickerLookupFigureOut"];
export type LookupSparkline = components["schemas"]["TickerLookupSparklineOut"];
export type LookupFilings = components["schemas"]["TickerLookupFilingsOut"];
export type LookupFilingDay = components["schemas"]["TickerLookupFilingDayOut"];
export type LookupFiling = components["schemas"]["TickerLookupFilingOut"];
export type LookupCardCatalyst = components["schemas"]["TickerLookupCardCatalystOut"];
export type LookupDecision = components["schemas"]["TickerLookupDecisionOut"];
export type TickerLookupIndicatorCatalogOut = components["schemas"]["TickerLookupIndicatorCatalogOut"];
export type TickerLookupIndicatorsOut = components["schemas"]["TickerLookupIndicatorsOut"];
export type IndicatorCatalogEntry = components["schemas"]["IndicatorCatalogEntryOut"];
export type IndicatorParam = components["schemas"]["IndicatorParamOut"];
export type IndicatorState = components["schemas"]["IndicatorStateOut"];
export type IndicatorLine = components["schemas"]["IndicatorLineOut"];
export type IndicatorBar = components["schemas"]["IndicatorBarOut"];

/** One typed ticker resolved to its company: the exact ticker (the server upper-cases it), else, when asked for, a
 *  former ticker. `null` = no such company (the server's 404). Any other failure throws. */
export async function fetchResolve(t: string, former = false): Promise<TickerLookupResolveOut | null> {
  const { data, error, response } = await api.GET("/dashboards/ticker-lookup/resolve", {
    params: { query: { t, former } },
  });
  if (response?.status === 404) return null;
  if (error) throw error;
  return data ?? null;
}

export const resolveKey = (t: string, former = false) =>
  ["dashboard-ticker-lookup-resolve", t.toUpperCase(), former] as const;

/** The company behind `?t=`: disabled until there is a ticker. The result is the company, or `null` when the
 *  master has no such ticker. */
export function useResolveTicker(t: string | null) {
  return useQuery({
    queryKey: resolveKey(t ?? ""),
    queryFn: () => fetchResolve(t as string),
    enabled: t != null && t !== "",
    staleTime: MONITOR_STALE_MS,
  });
}

/** One company's whole page at the as-of. Disabled until a company is resolved. The server holds the page in the
 *  shared dashboard cache per company and clock, and the filings window toggle is client side, so only the company
 *  and the as-of are in the key. The previous page stays on screen while the next one loads. */
export function useTickerLookup(asof: string, securityId: string | null) {
  return useQuery({
    queryKey: ["dashboard-ticker-lookup", asof, securityId] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/dashboards/ticker-lookup/{security_id}", {
        params: { path: { security_id: securityId as string }, query: { asof } },
      });
      if (error) throw error;
      return data;
    },
    enabled: securityId != null,
    staleTime: MONITOR_STALE_MS,
    placeholderData: keepPreviousData,
  });
}

/** The indicator catalog (labels, default specs, lines, guide levels). Static on the server, so read once. */
export function useIndicatorCatalog() {
  return useQuery<TickerLookupIndicatorCatalogOut>({
    queryKey: ["dashboard-ticker-lookup-indicator-catalog"] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/dashboards/ticker-lookup/indicators");
      if (error || !data) throw error ?? new Error("Could not load the indicator catalog");
      return data;
    },
    staleTime: Infinity,
  });
}

/** The chart's bars and indicator lines for one company at the as-of: one read per timeframe and spec set, all
 *  `points` bars at once (the span buttons only move the visible range). The key holds the company, the as-of,
 *  the timeframe and the sorted specs. The previous read stays on screen while the next one loads. */
export function useTickerLookupIndicators(
  asof: string,
  securityId: string | null,
  tf: "daily" | "weekly",
  specs: readonly string[],
  points: number,
) {
  const sorted = [...specs].sort();
  return useQuery<TickerLookupIndicatorsOut>({
    queryKey: ["dashboard-ticker-lookup-indicators", asof, securityId, tf, sorted, points] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/dashboards/ticker-lookup/{security_id}/indicators", {
        params: { path: { security_id: securityId as string }, query: { asof, tf, points, spec: sorted } },
      });
      if (error || !data) throw error ?? new Error("Could not load the indicators");
      return data;
    },
    enabled: securityId != null && sorted.length > 0,
    staleTime: MONITOR_STALE_MS,
    placeholderData: keepPreviousData,
    // A spec the route refuses (a 422 whose `detail` is a sentence) will not change on a retry: show it at once.
    retry: (count, e) => apiErrorText(e) == null && count < 3,
  });
}

/** As-of-capped daily price bars (with 50d/200d SMAs) and dated event overlays (insider buys/sells,
 *  8-K filings, 13D/G stakes) for one company, independent of whether it sits on any thesis card. On the page
 *  it supplies the chart's events; the chart's bars and lines come from the indicator read. */
export function useTickerLookupPriceWindow(asof: string, securityId: string | null) {
  return useQuery<TickerLookupPriceWindowOut>({
    queryKey: ["dashboard-ticker-lookup-price-window", asof, securityId] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/dashboards/ticker-lookup/{security_id}/price-window", {
        params: { path: { security_id: securityId as string }, query: { asof } },
      });
      if (error || !data) throw error ?? new Error("Could not load price window");
      return data;
    },
    enabled: securityId != null,
    staleTime: MONITOR_STALE_MS,
    placeholderData: keepPreviousData,
  });
}
