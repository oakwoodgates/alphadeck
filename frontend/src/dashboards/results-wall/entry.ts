import { lazy } from "react";

import type { DashboardEntry } from "../registry";

// This dashboard's one registry entry (docs/DASHBOARDS.md rule 8).
export const entry: DashboardEntry = {
  slug: "results-wall",
  order: 340,
  label: "Results Wall",
  description: "Every finished arm as one small tile on a shared scale: the path from entry to exit, the realized return, the dates. Counts only.",
  group: "scoreboard",
  status: "scoreboard-lab",
  asofAware: true,
  readsRecord: true,
  openCompanyInCockpit: true,
  component: lazy(() => import("./ResultsWall")),
};
