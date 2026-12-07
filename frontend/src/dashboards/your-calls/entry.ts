import { lazy } from "react";

import type { DashboardEntry } from "../registry";

// This dashboard's one registry entry (docs/DASHBOARDS.md rule 8).
export const entry: DashboardEntry = {
  slug: "your-calls",
  order: 330,
  label: "Your Calls",
  description: "What you decided on each arm next to what the record did: needs an answer, holding, passed, closed out.",
  group: "scoreboard",
  status: "scoreboard-lab",
  asofAware: true,
  readsRecord: true,
  openCompanyInCockpit: true,
  component: lazy(() => import("./YourCalls")),
};
