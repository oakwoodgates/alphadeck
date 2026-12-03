import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { api } from "../../api/client";
import { MONITOR_STALE_MS } from "../../api/queryClient";
import type { components } from "../../api/types.gen";

// The Results Wall's one read: the Scoreboard's own response (GET /scoreboard) at the as-of, the server's default
// edition (none named). Its own hook, not api/hooks.ts, so cutting the dashboard deletes this folder cleanly
// (docs/DASHBOARDS.md rule 8). The key starts with "scoreboard", so the nightly pass's and a logged decision's
// invalidation of ["scoreboard"] refreshes it.

export type ScoreboardOut = components["schemas"]["ScoreboardResponse"];

export function useResultsWall(asof: string) {
  return useQuery({
    queryKey: ["scoreboard", "results-wall", asof] as const,
    enabled: Boolean(asof),
    staleTime: MONITOR_STALE_MS,
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const { data, error } = await api.GET("/scoreboard", {
        params: { query: { asof, include_archived: true } },
      });
      if (error) throw error;
      return data;
    },
  });
}
