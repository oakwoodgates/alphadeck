import { lazy } from "react";

import type { DashboardEntry } from "../registry";

// This dashboard's one registry entry (docs/DASHBOARDS.md rule 8): registry.ts collects every
// <slug>/entry.ts on its own, so adding or cutting a dashboard edits no shared list.
export const entry: DashboardEntry = {
  slug: "record-week",
  order: 350,
  label: "This Week on the Record",
  description: "What armed, de-armed, finished and was decided on the record lately, and which entry windows close and scoring windows end next.",
  group: "scoreboard",
  status: "scoreboard-lab",
  asofAware: true,
  readsRecord: true,
  openCompanyInCockpit: true,
  component: lazy(() => import("./RecordWeek")),
};
