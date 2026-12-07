import { lazy } from "react";

import type { DashboardEntry } from "../registry";

// This dashboard's one registry entry (docs/DASHBOARDS.md rule 8): registry.ts collects every
// <slug>/entry.ts on its own, so adding or cutting a dashboard edits no shared list.
export const entry: DashboardEntry = {
  slug: "record-lanes",
  order: 310,
  label: "Record Lanes",
  description: "The Scoreboard's episodes regrouped by lifecycle phase: armed now on top, cooling next, finished and not-scored rows folded and counted.",
  group: "scoreboard",
  status: "scoreboard-lab",
  asofAware: true,
  readsRecord: true,
  openCompanyInCockpit: true,
  component: lazy(() => import("./RecordLanes")),
};
