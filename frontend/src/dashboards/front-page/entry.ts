import { lazy } from "react";

import type { DashboardEntry } from "../registry";

// This dashboard's one registry entry (docs/DASHBOARDS.md rule 8): registry.ts collects every
// <slug>/entry.ts on its own, so adding or cutting a dashboard edits no shared list. `order` is its menu
// place (the Board 0, then steps of 10). The menu entry carries no count (invariant #7).
export const entry: DashboardEntry = {
  slug: "front-page",
  order: 45,
  label: "Front Page",
  description:
    "The night as stories: who armed, who left Armed and why, the filings, the cards that moved and the routine changes in small print, with a night map as the second view.",
  group: "daily",
  status: "experimental",
  asofAware: true,
  readsRecord: true,
  // the page prints its own masthead and scrolls inside itself
  layout: "fill",
  component: lazy(() => import("./FrontPage")),
};
