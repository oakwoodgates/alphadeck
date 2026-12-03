import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { api } from "../../api/client";
import { MONITOR_STALE_MS } from "../../api/queryClient";
import type { components } from "../../api/types.gen";

// Record Lanes' one read (docs/dashboards/record-lanes.md): the Scoreboard's own GET /scoreboard at the as-of, the
// default edition, archived cards included. Its own hook, not api/hooks.ts (docs/DASHBOARDS.md rule 8). The key
// sits under the ["scoreboard"] prefix, so the nightly pass and a logged decision refresh it with the Scoreboard.

export type ScoreboardResponse = components["schemas"]["ScoreboardResponse"];

export function useRecordLanes(asof: string) {
  return useQuery({
    queryKey: ["scoreboard", "record-lanes", asof] as const,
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
