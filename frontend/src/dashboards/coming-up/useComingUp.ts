import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { api } from "../../api/client";
import { MONITOR_STALE_MS } from "../../api/queryClient";
import type { components } from "../../api/types.gen";

// The Coming Up dashboard's one read (docs/dashboards/coming-up.md). Its own hook, not api/hooks.ts, so cutting the
// dashboard deletes this folder cleanly (docs/DASHBOARDS.md rule 8).

type Schemas = components["schemas"];

export type ComingUpOut = Schemas["ComingUpOut"];
export type CardOut = Schemas["ComingUpCardOut"];
export type EntryOut = Schemas["ComingUpEntryOut"];
export type OnCardOut = Schemas["ComingUpOnCardOut"];
export type Place = EntryOut["place"];
export type KindGroup = EntryOut["kind_group"];

const CHECK_MS = 30_000;
// a browser clock a little ahead of the API gets yesterday back, so it asks again after this long
const ASK_AGAIN_MS = 5 * 60_000;

/** Today in New York, the day the API calls today. */
const marketDay = () => new Date().toLocaleDateString("en-CA", { timeZone: "America/New_York" });

/** Every catalyst of every live card, placed, with the cards they are on. A "now" view: no as-of. The three views and
 *  every filter work over this one payload. What is past and how far away a day is hang on the payload's `today`, so a
 *  page left open reads again once New York's day has moved on, and when a sleeping computer wakes. */
export function useComingUp() {
  const q = useQuery({
    queryKey: ["dashboard-coming-up"] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/dashboards/coming-up");
      if (error) throw error;
      return data;
    },
    staleTime: MONITOR_STALE_MS,
  });
  const { refetch } = q;
  const today = q.data?.today;
  const askedAt = useRef(-Infinity);
  useEffect(() => {
    if (today === undefined) return;
    const check = () => {
      if (marketDay() <= today || Date.now() - askedAt.current < ASK_AGAIN_MS) return;
      askedAt.current = Date.now();
      void refetch();
    };
    check();
    const timer = setInterval(check, CHECK_MS);
    document.addEventListener("visibilitychange", check);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", check);
    };
  }, [today, refetch]);
  return q;
}
