// The URL scheme, in one pure router-free module — the single place paths and params are spelled.
//
//   /                    Home: the home dashboard (HOME_DASHBOARD in dashboards/registry.ts; today the
//                        Board), rendered in place, never a redirect, so `/` bookmarks and ?asof= links work
//   /scoreboard          the Scoreboard (the API's own /scoreboard lives behind /api — see api/client.ts)
//   /workbench           redirects to /dashboards/cockpit?tab=build (keeping ?asof=)
//   /playbooks           Umbrella Playbooks index
//   /playbooks/:id       one Umbrella Playbook roll-up view
//   /admin/:tab          the Operator Admin, one tab per admin/tabs.ts entry (/admin/overview, /admin/insiders,
//                        /admin/prices-splits, /admin/facts-flags, /admin/cash-burn, /admin/onboarding,
//                        /admin/runs-backups); /admin and an unknown tab go to /admin/overview; an old
//                        /admin/facts-flags link carrying cb.* or from=cb goes to /admin/cash-burn, query kept
//   /admin/facts/:securityId  the steward's company page: its share count and cash/burn, evidence, actions;
//                        ?back=<path> is the Admin view it was opened from (an /admin/ path only, safeAdminBack)
//   /radar               the SPAC Radar (the blank-check transition tape)
//   /dashboards          the Dashboards index (cross-card views, the Board first; docs/DASHBOARDS.md)
//   /dashboards/:slug    one dashboard (its dashboards/<slug>/entry.ts, collected by dashboards/registry.ts);
//                        /dashboards/board is the Board
//   /thesis/new          dedicated full-page Blueprint Wizard for creating a new card or Playbook
//   /thesis/:thesisId    the Cockpit (singular, deliberately outside the API's /theses namespace)
//   /thesis/:thesisId/upgrade  dedicated full-page Blueprint Wizard to upgrade an existing card
//   /settings/:tab       the signed-in user's Settings page, one tab per settings/registry.ts entry
//                        (/settings/profile, /settings/notifications); /settings and an unknown tab go to
//                        /settings/profile; the old /account redirects there too. Reached from the user menu
//   ?asof=YYYY-MM-DD     any view; absent or malformed = today
//   ?name=<key>          Cockpit only; the CompanyDrawer open on that member (ticker or security_id)
//   ?rail=0              Cockpit only; the call rail collapsed (absent = open, the default)
//   ?tab=build           Cockpit / /dashboards/cockpit; Build Studio mode (absent = Monitor, the default)
//   ?thesis=<id>         Cockpit dashboard (/dashboards/cockpit); the selected thesis id
//   ?edition=N           Scoreboard only; the edition shown (0 = the original record; absent = the server's
//                        default: the newest published edition)
//   ?company=<id>&from=<card>  /admin/facts-flags and /admin/cash-burn; the company editor open in the side panel,
//                        and the card it was opened from (sc, uf, af, cb, pen, fc; absent = opened from the search)
//   ?<card>.sort .order .flag .page .size  the same two tabs; one card's view (card = sc Share count, uf User
//                        flags, af Audit findings, cb Cash and burn (/admin/cash-burn), pen the Discovered pen,
//                        fc Fact coverage), plus pen.open=1,
//                        fc.open=1, fc.value and fc.state. Parsed in admin/queueView.ts: a default is written by
//                        deleting the param, and a malformed value reads as the default
//   ?sk.kind .q .form .since .until .new .sort .dir .page .size  /admin/issues; the Skipped filings card's open
//                        kind and its list's view. Parsed in admin/skipView.ts, by the same rules
//
// App.tsx owns the router wiring; everything here is plain string-building so a router swap (or a
// test) never touches the scheme itself.

export const ASOF = "asof";
export const NAME = "name";
export const RAIL = "rail";
export const TAB = "tab";
export const THESIS = "thesis";
export const PLAYBOOK = "playbook";
export const COMPANY = "company";
export const FROM = "from";
export const BACK = "back";

export type ThesisTab = "build" | "monitor";

/** The Cockpit workspace tab from ?tab=. Only the exact string "build" enters Build Studio;
 *  absent and every other value read as "monitor" (the default). */
export function thesisTabFrom(raw: string | null): ThesisTab {
  return raw === "build" ? "build" : "monitor";
}

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

/** The ?asof= value if well-formed, else null — absent and malformed are treated identically, so
 *  junk in the URL never reaches the API (the caller falls back to today) and drops off on the
 *  next navigation. Impossible calendar dates (e.g. 2026-02-31) are caught by round-tripping the
 *  components through Date.UTC — the constructor rolls them over, the comparison catches it
 *  (Date.parse can't be trusted here: V8 leniently rolls the day too). */
export function validAsof(raw: string | null): string | null {
  if (!raw || !ISO_DATE.test(raw)) return null;
  const [y, m, d] = raw.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  const real = dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d;
  return real ? raw : null;
}

/** The call rail's open state from ?rail=. Only the exact string "0" collapses it: absent, junk
 *  and every other value read as OPEN, so a malformed URL can never hide the call — the same
 *  "absent and malformed are identical" rule ?asof= follows, biased toward showing more. The open
 *  state is written by DELETING the param, so a default-shaped URL stays clean. */
export function railOpenFrom(raw: string | null): boolean {
  return raw !== "0";
}

/** The Scoreboard's edition (?edition=N, editions S4): a non-negative whole number, else null = the server's
 *  default edition (the param is not sent at all). Absent and malformed are identical, like ?asof=, so junk
 *  never reaches the API. 0 is the original record, a real value (never "absent"). */
export const EDITION = "edition";

export function editionFrom(raw: string | null): number | null {
  if (raw == null || !/^\d{1,4}$/.test(raw)) return null;
  return Number(raw);
}

function withParams(path: string, params: Record<string, string | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v) sp.set(k, v);
  const qs = sp.toString();
  return qs ? `${path}?${qs}` : path;
}

// Home: whichever dashboard HOME_DASHBOARD names (dashboards/registry.ts), so the path never names one.
export const homePath = (asof: string | null) => withParams("/", { [ASOF]: asof });

export const scoreboardPath = (asof: string | null) => withParams("/scoreboard", { [ASOF]: asof });

export const workbenchPath = (asof: string | null) => withParams("/workbench", { [ASOF]: asof });

// The Settings page (settings/registry.ts names the tabs): a "now" surface with no as-of dial, but the param rides
// along so leaving Settings keeps the operator's as-of elsewhere.
export const settingsPath = (tab: string, asof: string | null) =>
  withParams(`/settings/${encodeURIComponent(tab)}`, { [ASOF]: asof });

/** The selected backtest run (?run=<run_id>) — a run is a shareable link. */
export const RUN = "run";

// The Backtest — a research surface with no as-of dial of its own (a RUN carries its own window and
// pin), but the param rides along so tabbing away and back keeps the operator's as-of elsewhere.
export const backtestPath = (asof: string | null) => withParams("/backtest", { [ASOF]: asof });

// The Admin page itself has no as-of dial (it is a "now" ops surface), but the param rides along so
// tabbing away and back to a scrubbed view keeps the operator's as-of.
export const adminPath = (asof: string | null) => withParams("/admin", { [ASOF]: asof });

// One Admin tab (admin/tabs.ts names them): its own address, so a tab can be linked and Back walks tabs.
export const adminTabPath = (tab: string, asof: string | null) =>
  withParams(`/admin/${encodeURIComponent(tab)}`, { [ASOF]: asof });

// The steward's company page (a company's two platform values and the six actions): its own address, so a company
// can be bookmarked and Back works. Steward-only like Admin; the param rides along like Admin's. `back` is the Admin
// view the page was opened from (its path and search), so "Back to Admin" returns to that exact view.
export const companyFactsPath = (securityId: string, asof: string | null, back?: string | null) =>
  withParams(`/admin/facts/${encodeURIComponent(securityId)}`, { [ASOF]: asof, [BACK]: back ?? null });

/** A ?back= value if it is an Admin path ("/admin/..."), else null: never another origin ("//host", a scheme, a
 *  backslash a browser may read as a slash) and never a path outside Admin, so a crafted link cannot send the
 *  steward elsewhere. */
export function safeAdminBack(raw: string | null): string | null {
  if (!raw || !raw.startsWith("/admin/") || raw.includes("\\")) return null;
  return raw;
}

// The SPAC Radar — a "now" watch surface like Admin (no as-of dial; the param rides along).
export const radarPath = (asof: string | null) => withParams("/radar", { [ASOF]: asof });

// The Dashboards (docs/DASHBOARDS.md) — experimental cross-card views. The index has no as-of dial; a
// dashboard shows the dial only when its registry entry is as-of aware. The param rides along either way.
export const dashboardsPath = (asof: string | null) => withParams("/dashboards", { [ASOF]: asof });

export const dashboardPath = (slug: string, asof: string | null) =>
  withParams(`/dashboards/${encodeURIComponent(slug)}`, { [ASOF]: asof });

export const newThesisPath = (asof?: string | null): string =>
  withParams("/thesis/new", { [ASOF]: asof ?? null });

export const upgradeThesisPath = (id: string, asof?: string | null): string =>
  withParams(`/thesis/${encodeURIComponent(id)}/upgrade`, { [ASOF]: asof ?? null });

export const buildPath = (asof: string | null, opts?: { newCard?: boolean }) =>
  opts?.newCard
    ? newThesisPath(asof)
    : withParams("/dashboards/cockpit", {
        [ASOF]: asof,
        [TAB]: "build",
      });

export const playbooksPath = (asof?: string | null): string =>
  withParams("/playbooks", { [ASOF]: asof ?? null });

export const playbookPath = (id: string, asof?: string | null): string =>
  withParams(`/playbooks/${encodeURIComponent(id)}`, { [ASOF]: asof ?? null });

export const thesisPath = (
  id: string,
  opts: { asof?: string | null; name?: string | null; tab?: ThesisTab | null } = {},
): string =>
  withParams(`/thesis/${encodeURIComponent(id)}`, {
    [ASOF]: opts.asof ?? null,
    [NAME]: opts.name ?? null,
    [TAB]: opts.tab === "build" ? "build" : null,
  });
