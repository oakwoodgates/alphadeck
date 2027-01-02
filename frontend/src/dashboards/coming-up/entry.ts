import { lazy } from "react";

import type { DashboardEntry } from "../registry";

// This dashboard's one registry entry (docs/DASHBOARDS.md rule 8). `order` puts it right after the Catalyst
// Calendar, which reads the same catalysts.
export const entry: DashboardEntry = {
  slug: "coming-up",
  order: 65,
  label: "Coming Up",
  description:
    "What is ahead on your cards: the date the most cards share, the next weeks, the events you timed only in words, each card's runway of events against its signal, and a month wall.",
  group: "filings",
  status: "experimental",
  asofAware: false,
  readsRecord: true,
  // the page prints its own masthead and scrolls inside itself
  layout: "fill",
  component: lazy(() => import("./ComingUp")),
};
