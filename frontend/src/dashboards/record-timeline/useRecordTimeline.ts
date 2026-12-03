import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { api } from "../../api/client";
import { MONITOR_STALE_MS } from "../../api/queryClient";
import type { components } from "../../api/types.gen";

// The Record Timeline's one read (docs/dashboards/record-timeline.md): the Scoreboard's own response at the as-of,
// the server's default edition (no edition is ever sent), archived cards included (the record is not erased). Its
// own hook, not api/hooks.ts, so cutting the dashboard deletes this folder cleanly (docs/DASHBOARDS.md rule 8).
// The key sits under the ["scoreboard"] prefix, so the nightly pass and a logged decision refresh it.

export type TimelineResponse = components["schemas"]["ScoreboardResponse"];
export type TimelineThesis = components["schemas"]["ScoreboardThesisOut"];
export type TimelineEpisode = components["schemas"]["ScoreboardEpisodeOut"];

export function useRecordTimeline(asof: string) {
  return useQuery({
    queryKey: ["scoreboard", "record-timeline", asof] as const,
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
