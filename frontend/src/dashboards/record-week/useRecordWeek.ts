import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { api } from "../../api/client";
import { MONITOR_STALE_MS } from "../../api/queryClient";
import type { components } from "../../api/types.gen";

// This Week on the Record's one read (docs/dashboards/record-week.md): the Scoreboard's own GET /scoreboard at the
// as-of, default edition. Its own hook, not api/hooks.ts (docs/DASHBOARDS.md rule 8). The key starts with
// "scoreboard", so the nightly's and a logged decision's invalidations refresh it. The window length is client side.

export type ScoreboardResponse = components["schemas"]["ScoreboardResponse"];
export type ScoreboardThesisOut = components["schemas"]["ScoreboardThesisOut"];
export type ScoreboardEpisodeOut = components["schemas"]["ScoreboardEpisodeOut"];
export type OperatorSpanOut = components["schemas"]["OperatorSpanOut"];

export function useRecordWeek(asof: string) {
  return useQuery({
    queryKey: ["scoreboard", "record-week", asof] as const,
    enabled: Boolean(asof),
    staleTime: MONITOR_STALE_MS,
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const { data, error } = await api.GET("/scoreboard", { params: { query: { asof } } });
      if (error) throw error;
      return data;
    },
  });
}
