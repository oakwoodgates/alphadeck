// The ONE list of Admin tabs (docs/ADMIN.md, "Layout"), in display order. The /admin/:tab route (App.tsx) and the
// page's tablist (Admin.tsx) both read it, like the Settings registry: an unknown or absent slug lands on the first
// tab with the URL made canonical. What each tab holds is Admin.tsx's; this module only names them.

export const ADMIN_TABS = [
  { slug: "overview", label: "Overview" },
  { slug: "insiders", label: "Insiders" },
  { slug: "prices-splits", label: "Prices & splits" },
  { slug: "facts-flags", label: "Facts & flags" },
  { slug: "cash-burn", label: "Cash & burn" },
  { slug: "stale-companies", label: "Stale companies" },
  { slug: "onboarding", label: "Onboarding" },
  { slug: "runs-backups", label: "Runs & backups" },
  // read-only and never owed: its label carries at most a quiet count of what is open (Admin.tsx)
  { slug: "issues", label: "Issues" },
  { slug: "model-routing", label: "Model routing" },
  { slug: "users", label: "Users" },
] as const;

export type AdminTab = (typeof ADMIN_TABS)[number]["slug"];

export const ADMIN_DEFAULT_TAB: AdminTab = "overview";

/** True when `raw` names a registry tab (absent and unknown are identical: the route sends both to the default). */
export function isAdminTab(raw: string | null | undefined): raw is AdminTab {
  return !!raw && ADMIN_TABS.some((t) => t.slug === raw);
}

/** The label of a tab, for links that name where they lead ("open Prices & splits"). */
export const adminTabLabel = (slug: AdminTab): string => ADMIN_TABS.find((t) => t.slug === slug)?.label ?? slug;

/** Where an old /admin/facts-flags link to cash and burn work now lives: the Cash & burn tab, when its query carries
 *  the Cash and burn card's view (`cb.*`) or a company panel opened from that card (`from=cb`); a panel opened from another card (any other `from`) stays. The whole query rides
 *  along, so the same view opens there. Null for every other link: it stays on its tab. */
export function movedAdminTab(tab: string | undefined, search: URLSearchParams): AdminTab | null {
  if (tab !== "facts-flags") return null;
  const from = search.get("from");
  if (from === "cb") return "cash-burn";
  // a panel opened from another card stays here: old URLs kept a stale `cb.*` after one sort on the old shared page
  if (from) return null;
  return [...search.keys()].some((k) => k.startsWith("cb.")) ? "cash-burn" : null;
}
