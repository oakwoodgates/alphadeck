// The ONE list of Admin tabs (docs/ADMIN.md, "Layout"), in display order. The /admin/:tab route (App.tsx) and the
// page's tablist (Admin.tsx) both read it, like the Settings registry: an unknown or absent slug lands on the first
// tab with the URL made canonical. What each tab holds is Admin.tsx's; this module only names them.

export const ADMIN_TABS = [
  { slug: "overview", label: "Overview" },
  { slug: "insiders", label: "Insiders" },
  { slug: "prices-splits", label: "Prices & splits" },
  { slug: "facts-flags", label: "Facts & flags" },
  { slug: "stale-companies", label: "Stale companies" },
  { slug: "onboarding", label: "Onboarding" },
  { slug: "runs-backups", label: "Runs & backups" },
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
