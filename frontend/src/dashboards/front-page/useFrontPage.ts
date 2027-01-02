import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { api } from "../../api/client";
import { MONITOR_STALE_MS } from "../../api/queryClient";
import type { components } from "../../api/types.gen";

// The Front Page's one read (docs/dashboards/front-page.md). Its own hook, not api/hooks.ts, so cutting the
// dashboard deletes this folder cleanly (docs/DASHBOARDS.md rule 8).

type Schemas = components["schemas"];

export type FrontPageOut = Schemas["FrontPageOut"];
export type CardOut = Schemas["FrontPageCardOut"];
export type CompanyOut = Schemas["FrontPageCompanyOut"];
export type OnCardOut = Schemas["FrontPageOnCardOut"];
export type EventOut = Schemas["FrontPageEventOut"];
export type FiguresOut = Schemas["FrontPageFiguresOut"];
export type LeftOut = Schemas["FrontPageLeftOut"];
export type LeftReasonOut = Schemas["FrontPageLeftReasonOut"];
export type SignalOut = Schemas["FrontPageSignalOut"];
export type TellingOut = Schemas["FrontPageTellingOut"];
export type LeadOut = Schemas["FrontPageLeadOut"];
export type ChartOut = Schemas["FrontPageChartOut"];
export type MoveOut = Schemas["FrontPageMoveOut"];
export type GapOut = Schemas["FrontPageGapOut"];
export type NightOut = Schemas["FrontPageNightOut"];
export type Tier = CompanyOut["tier"];
export type LeftCode = LeftOut["code"];

/** The whole page at the as-of, both views. `since` = "last_night" | "7d" | a YYYY-MM-DD date: the night to compare
 *  with, resolved server-side. The previous page stays on screen while the next one loads; a picked date outside
 *  the record comes back as a 422 whose `detail` says why. */
export function useFrontPage(asof: string, since: string) {
  return useQuery({
    queryKey: ["dashboard-front-page", asof, since] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/dashboards/front-page", {
        params: { query: { asof, since } },
      });
      if (error) throw error;
      return data;
    },
    staleTime: MONITOR_STALE_MS,
    placeholderData: keepPreviousData,
  });
}
