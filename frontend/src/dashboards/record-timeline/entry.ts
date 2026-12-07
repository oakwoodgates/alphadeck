import { lazy } from "react";

import type { DashboardEntry } from "../registry";

// This dashboard's one registry entry (docs/DASHBOARDS.md rule 8).
export const entry: DashboardEntry = {
  slug: "record-timeline",
  order: 320,
  label: "Record Timeline",
  description: "Every arm episode as a bar on one calendar: what is still in play crosses the as-of line.",
  group: "scoreboard",
  status: "scoreboard-lab",
  asofAware: true,
  readsRecord: true,
  openCompanyInCockpit: true,
  component: lazy(() => import("./RecordTimeline")),
};
