import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { api } from "../../api/client";
import { MONITOR_STALE_MS } from "../../api/queryClient";

// Your Calls' one read (docs/dashboards/your-calls.md): the Scoreboard's own response at the as-of, default
// edition. Its own hook (docs/DASHBOARDS.md rule 8). The key sits under the ["scoreboard", ...] prefix, so the
// nightly pass and a logged decision refresh it with the Scoreboard.
export function useYourCalls(asof: string) {
  return useQuery({
    queryKey: ["scoreboard", "your-calls", asof] as const,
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
