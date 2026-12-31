import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import {
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
  useParams,
  useSearchParams,
} from "react-router";

import { Admin } from "./admin/Admin";
import { CompanyFacts } from "./admin/CompanyFacts";
import { ADMIN_DEFAULT_TAB, isAdminTab, movedAdminTab } from "./admin/tabs";
import { AppHeader } from "./AppHeader";
import { onUnauthorized } from "./api/authEvents";
import { useBuildStudio } from "./api/buildHooks";
import { useClock, useMe, useTheses } from "./api/hooks";
import { LoginPage } from "./auth/LoginPage";
import { MeProvider, StewardsOnly, useIsSteward } from "./auth/me";
import { loginPath } from "./auth/next";
import { Backtest } from "./backtest/Backtest";
import { BlueprintWizard } from "./build/BlueprintWizard";
import { PlaybooksPage } from "./build/PlaybooksPage";
import { browserClock, clockFromServer, ClockProvider, useAppClock } from "./clock";
import { Cockpit } from "./cockpit/Cockpit";
import { DashboardShell } from "./dashboards/DashboardShell";
import { DashboardsIndex } from "./dashboards/DashboardsIndex";
import { DASHBOARDS, HOME_DASHBOARD } from "./dashboards/registry";
import {
  ASOF,
  BACK,
  EDITION,
  NAME,
  RAIL,
  RUN,
  TAB,
  adminTabPath,
  buildPath,
  dashboardsPath,
  editionFrom,
  homePath,
  newThesisPath,
  playbookPath,
  playbooksPath,
  railOpenFrom,
  settingsPath,
  thesisPath,
  thesisTabFrom,
  upgradeThesisPath,
  validAsof,
  type ThesisTab,
} from "./nav";
import { ConsentPage } from "./oauth/ConsentPage";
import { Radar } from "./radar/Radar";
import { Scoreboard } from "./scoreboard/Scoreboard";
import { isSettingsTab, SETTINGS_DEFAULT_TAB } from "./settings/registry";
import { SettingsPage } from "./settings/SettingsPage";
import { ETFS, isSilentLink } from "./workbench/useChainDraft";

// App is the routing shell: each route wrapper below translates the URL (path + params) into the
// pages' existing callback-prop contracts, so the pages themselves stay router-free. The history
// model: PAGE moves push (Back walks views), view dials like the as-of scrub REPLACE (no spam).

/** The shared as-of dial, URL-backed (?asof=YYYY-MM-DD). Absent or malformed = the CURRENT NIGHT (F1): the
 *  night the nightly pass last recorded, from the server's clock (GET /clock) — never the browser's date, so the
 *  morning view is the call that night recorded and alerted on. The seeded HIMS demo armed on 2026-06-01; scrub
 *  back to see the canonical loop checkpoint. `asofParam` is the raw nullable value so navigations don't pin the
 *  default into URLs. */
function useAsof() {
  const [searchParams, setSearchParams] = useSearchParams();
  const { currentNight } = useAppClock();
  const asofParam = validAsof(searchParams.get(ASOF));
  const asof = asofParam ?? currentNight;
  const setAsof = (v: string) =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.set(ASOF, v);
        return next;
      },
      { replace: true },
    );
  return { asof, asofParam, setAsof };
}

/** The current URL, pushed as location.state.from so the Cockpit's Back returns to the
 *  originating view (Home, a dashboard, the Scoreboard, …) — the old tab-state fall-back behavior.
 *  A fresh-tab deep link carries no state and falls back to Home (`/`). */
function useHere(): string {
  const location = useLocation();
  return location.pathname + location.search;
}

function ScoreboardRoute() {
  const navigate = useNavigate();
  const here = useHere();
  const { asof, asofParam, setAsof } = useAsof();
  // The edition rides ?edition= (editions S4) so an edition is a shareable link — the ?run= precedent. A view
  // dial, so it REPLACES. Absent = the server's default (the newest published edition — so the top nav's
  // plain /scoreboard lands on it); picking one always names it, so a shared link keeps showing that edition
  // even after a newer one becomes the default.
  const [searchParams, setSearchParams] = useSearchParams();
  const onEditionChange = (n: number) =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.set(EDITION, String(n));
        return next;
      },
      { replace: true },
    );
  return (
    <Scoreboard
      header={<AppHeader current="scoreboard" asof={asof} onAsofChange={setAsof} />}
      asof={asof}
      edition={editionFrom(searchParams.get(EDITION))}
      onEditionChange={onEditionChange}
      onSelect={(id, nameKey) =>
        navigate(thesisPath(id, { asof: asofParam, name: nameKey ?? null }), {
          state: { from: here },
        })
      }
    />
  );
}

function BacktestRoute() {
  const navigate = useNavigate();
  const here = useHere();
  const { asof, asofParam, setAsof } = useAsof();
  const steward = useIsSteward();
  // The selected run rides ?run= so a run is a shareable link. A view dial like the as-of scrub and
  // the Cockpit's name selection, so it REPLACES — browsing runs never spams history.
  const [searchParams, setSearchParams] = useSearchParams();
  const onSelectRun = (id: string) =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.set(RUN, id);
        return next;
      },
      { replace: true },
    );
  // steward-only (docs/AUTH.md): the API answers 403; a plain user who types the address sees one line
  if (!steward) return <StewardsOnly header={<AppHeader current="backtest" />} />;
  return (
    <Backtest
      header={<AppHeader current="backtest" asof={asof} onAsofChange={setAsof} />}
      runId={searchParams.get(RUN)}
      onSelectRun={onSelectRun}
      onSelect={(id, nameKey) =>
        navigate(thesisPath(id, { asof: asofParam, name: nameKey ?? null }), {
          state: { from: here },
        })
      }
    />
  );
}

function WorkbenchRoute() {
  const { asofParam } = useAsof();
  return <Navigate to={buildPath(asofParam)} replace />;
}

function PlaybooksRoute() {
  const navigate = useNavigate();
  const here = useHere();
  const { playbookId } = useParams();
  const { asof, asofParam, setAsof } = useAsof();
  return (
    <div className="dash-shell">
      <AppHeader current="playbooks" asof={asof} onAsofChange={setAsof} />
      <PlaybooksPage
        playbookId={playbookId ?? null}
        asof={asof}
        onOpenPlaybook={(id) =>
          navigate(id ? playbookPath(id, asofParam) : playbooksPath(asofParam))
        }
        onSelectThesis={(id, nextTab) =>
          navigate(thesisPath(id, { asof: asofParam, tab: nextTab ?? null }), {
            state: { from: here },
          })
        }
      />
    </div>
  );
}

/** /admin/:tab — the steward's Admin page, one tab per admin/tabs.ts entry (docs/ADMIN.md, "Layout"). Built like
 *  /settings/:tab: absent or unknown lands on the first tab with the URL made canonical; choosing a tab PUSHES (Back
 *  walks tabs); ?asof= rides along. A "now" ops surface — no as-of dial. Steward-only (docs/AUTH.md): the API answers
 *  403; a plain user who types the address sees one line. /admin/facts/:securityId is its own route and wins (it has
 *  one more segment). */
function AdminRoute() {
  const navigate = useNavigate();
  const { tab } = useParams();
  const { asofParam } = useAsof();
  const steward = useIsSteward();
  const [searchParams] = useSearchParams();
  if (!steward) return <StewardsOnly header={<AppHeader current="admin" />} />;
  if (!isAdminTab(tab)) return <Navigate to={adminTabPath(ADMIN_DEFAULT_TAB, asofParam)} replace />;
  // an old Facts & flags link to the Cash and burn card opens the Cash & burn tab, with the same view
  const moved = movedAdminTab(tab, searchParams);
  if (moved) return <Navigate to={`/admin/${moved}?${searchParams.toString()}`} replace />;
  return (
    <Admin
      header={<AppHeader current="admin" />}
      tab={tab}
      onSelectTab={(slug) => navigate(adminTabPath(slug, asofParam))}
    />
  );
}

/** /admin/facts/:securityId — the steward's company page (V2 W4b): a company's share count and cash/burn and the six
 *  actions. A "now" ops surface like Admin (no as-of dial; ?asof= rides along; ?back= is the Admin view it was opened
 *  from, which "Back to Admin" returns to when it is an Admin path). Steward-only: the API answers 403 to a
 *  plain user, who sees one line and fires no request (the page never mounts). */
function CompanyFactsRoute() {
  const { securityId } = useParams();
  const [searchParams] = useSearchParams();
  const steward = useIsSteward();
  if (!steward) return <StewardsOnly header={<AppHeader current="admin" />} />;
  return (
    <CompanyFacts
      key={securityId}
      securityId={securityId ?? ""}
      asof={validAsof(searchParams.get(ASOF))}
      back={searchParams.get(BACK)}
      header={<AppHeader current="admin" />}
    />
  );
}

/** /settings/:tab — the signed-in user's Settings page (docs/AUTH.md §Settings page). The tab is validated against
 *  settings/registry.ts: absent or unknown lands on the default tab with the URL made canonical (the validAsof
 *  idiom: absent and malformed are identical). Choosing a tab PUSHES (a tab is a sub-page, so Back walks tabs);
 *  ?asof= rides along. */
function SettingsRoute() {
  const navigate = useNavigate();
  const { tab } = useParams();
  const { asofParam } = useAsof();
  if (!isSettingsTab(tab)) return <Navigate to={settingsPath(SETTINGS_DEFAULT_TAB, asofParam)} replace />;
  return (
    <SettingsPage
      header={<AppHeader current="settings" />}
      tab={tab}
      onSelectTab={(slug) => navigate(settingsPath(slug, asofParam))}
    />
  );
}

/** /oauth/consent/:id — an app's sign-in request (docs/CONNECTORS.md), inside the signed-in shell like every page.
 *  A signed-out visitor reaches it back through /login?next= (auth/next.ts). */
function ConsentRoute() {
  const { consentId } = useParams();
  if (!consentId) return <Navigate to="/" replace />;
  return <ConsentPage consentId={consentId} header={<AppHeader current="consent" />} />;
}

function RadarRoute() {
  // Like Admin: a "now" watch surface — no as-of dial; AppHeader carries ?asof= on its nav links.
  return <Radar header={<AppHeader current="radar" />} />;
}

function DashboardsIndexRoute() {
  // A list of pages, not a view of data: no as-of dial; the index carries ?asof= onto every link.
  const { asofParam } = useAsof();
  return <DashboardsIndex asofParam={asofParam} />;
}

/** One dashboard in its shell. `home` = the route at `/`: it renders HOME_DASHBOARD in place (no redirect, so
 *  a `/` bookmark and its ?asof= keep working) with the Home tab lit. At /dashboards/:slug it renders that
 *  slug's entry with the Dashboards menu lit, the home dashboard included. */
function DashboardRoute({ home = false }: { home?: boolean }) {
  const navigate = useNavigate();
  const here = useHere();
  const params = useParams();
  const [searchParams] = useSearchParams();
  const slug = home ? HOME_DASHBOARD : params.slug;
  const { asof, asofParam, setAsof } = useAsof();
  // The registry (dashboards/registry.ts) is the only list: a slug it does not name (a cut dashboard, a
  // typo) lands on the index, keeping the operator's as-of.
  const entry = DASHBOARDS.find((d) => d.slug === slug);
  if (!entry) return <Navigate to={dashboardsPath(asofParam)} replace />;
  const isCockpitBuild = slug === "cockpit" && thesisTabFrom(searchParams.get(TAB)) === "build";
  return (
    <DashboardShell
      entry={entry}
      navKey={home ? "home" : isCockpitBuild ? "build" : "dashboards"}
      asof={asof}
      onAsofChange={setAsof}
      onSelectThesis={(id, nameKey) =>
        navigate(thesisPath(id, { asof: asofParam, name: nameKey ?? null }), {
          state: { from: here },
        })
      }
    />
  );
}

function NewThesisRoute() {
  const navigate = useNavigate();
  const location = useLocation();
  const { asof, asofParam, setAsof } = useAsof();
  const from = (location.state as { from?: string } | null)?.from;

  const handleCreated = (result: { primaryThesisId: string; playbookId?: string | null }) => {
    if (result.playbookId) {
      navigate(playbookPath(result.playbookId, asofParam));
      return;
    }
    if (result.primaryThesisId) {
      navigate(thesisPath(result.primaryThesisId, { asof: asofParam, tab: "build" }));
      return;
    }
    navigate(homePath(asofParam));
  };

  return (
    <div className="dash-shell">
      <AppHeader current="build" asof={asof} onAsofChange={setAsof} />
      <BlueprintWizard
        layout="page"
        mode="create"
        onCreated={handleCreated}
        onClose={() => navigate(from ?? homePath(asofParam))}
      />
    </div>
  );
}

function UpgradeThesisRoute() {
  const navigate = useNavigate();
  const location = useLocation();
  const { thesisId } = useParams();
  const { asof, asofParam, setAsof } = useAsof();
  const from = (location.state as { from?: string } | null)?.from;
  const studioQ = useBuildStudio(thesisId ?? "", asof);

  if (!thesisId) return <Navigate to={homePath(asofParam)} replace />;

  const backTarget = from ?? thesisPath(thesisId, { asof: asofParam, tab: "build" });

  if (studioQ.isLoading && !studioQ.data) {
    return (
      <div className="dash-shell">
        <AppHeader current="build" asof={asof} onAsofChange={setAsof} />
        <div className="center-note">Loading thesis blueprint…</div>
      </div>
    );
  }

  const studio = studioQ.data;
  const thesis = studio?.thesis;
  if (studioQ.isError || !studio || !thesis) {
    return (
      <div className="dash-shell">
        <AppHeader current="build" asof={asof} onAsofChange={setAsof} />
        <div className="center-note err">
          Couldn&apos;t load thesis for blueprint upgrade.{" "}
          <button type="button" className="bs-btn ghost sm" onClick={() => navigate(backTarget)}>
            ← Back
          </button>
        </div>
      </div>
    );
  }

  const candidates = studio.candidates ?? [];
  const basketCandidates = candidates.filter(
    (c) => c.state === "voting" || c.state === "silent",
  );
  const votingTickers = Array.from(
    new Set(
      basketCandidates.length > 0
        ? basketCandidates
            .filter((c) => c.state === "voting" && c.ticker)
            .map((c) => c.ticker as string)
        : (thesis.basket ?? [])
            .filter((m) => m.ticker && !isSilentLink(m.segment))
            .map((m) => m.ticker),
    ),
  ).slice(0, 20);

  const etfTickers = Array.from(
    new Set(
      basketCandidates.length > 0
        ? basketCandidates
            .filter(
              (c) =>
                c.ticker &&
                (c.instrument_kind === "etf" || (c.segments ?? []).includes(ETFS)),
            )
            .map((c) => c.ticker as string)
        : (thesis.basket ?? [])
            .filter((m) => m.ticker && m.segment === ETFS)
            .map((m) => m.ticker),
    ),
  ).slice(0, 20);

  const seedTerms = (studio.terms ?? []).slice(0, 50).map((t) => t.term);

  const handleCreated = (result: { primaryThesisId: string; playbookId?: string | null }) => {
    if (result.playbookId) {
      navigate(playbookPath(result.playbookId, asofParam));
      return;
    }
    navigate(thesisPath(result.primaryThesisId || thesisId, { asof: asofParam, tab: "build" }));
  };

  return (
    <div className="dash-shell">
      <AppHeader current="build" asof={asof} onAsofChange={setAsof} />
      <BlueprintWizard
        key={thesisId}
        layout="page"
        mode="upgrade"
        existingThesisId={thesisId}
        initialName={thesis.name}
        initialNarrative={thesis.narrative}
        initialAnchorTickers={votingTickers}
        initialAnchorEtfs={etfTickers}
        initialSeedTerms={seedTerms}
        onCreated={handleCreated}
        onClose={() => navigate(backTarget)}
      />
    </div>
  );
}

function CockpitRoute() {
  const navigate = useNavigate();
  const location = useLocation();
  const here = useHere();
  const { thesisId } = useParams();
  const { asof, asofParam, setAsof } = useAsof();
  const thesesQ = useTheses();
  const theses = thesesQ.data ?? [];
  // The CompanyDrawer's selection rides ?name= so a scoreboard row / shared link lands with the
  // panel open. Opening/closing/switching a name REPLACES (a selection, not a navigation — Back
  // still walks pages, and browsing names never spams history).
  const [searchParams, setSearchParams] = useSearchParams();
  const selectedName = searchParams.get(NAME);
  const tab = thesisTabFrom(searchParams.get(TAB));
  const creating = searchParams.get("new") === "1";
  const onSelectName = (key: string | null) =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (key) next.set(NAME, key);
        else next.delete(NAME);
        return next;
      },
      { replace: true },
    );
  // The call rail's collapse rides ?rail=0 so it survives a reload and a shared link (app state
  // never goes to browser storage). A view dial like the as-of scrub and the name selection, so it
  // REPLACES; open is the default and writes by DELETING the param, keeping ordinary URLs clean.
  const railOpen = railOpenFrom(searchParams.get(RAIL));
  const onRailChange = (open: boolean) =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (open) next.delete(RAIL);
        else next.set(RAIL, "0");
        return next;
      },
      { replace: true },
    );
  const onTabChange = (nextTab: ThesisTab) =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (nextTab === "build") {
          next.set(TAB, "build");
        } else {
          next.delete(TAB);
          next.delete("new");
        }
        return next;
      },
      { replace: true },
    );
  if (creating) return <Navigate to={newThesisPath(asofParam)} replace />;
  if (!thesisId) return <Navigate to="/" replace />;
  const from = (location.state as { from?: string } | null)?.from;
  const switchTo = (id: string, opts?: { nameKey?: string | null; nextTab?: ThesisTab }) => {
    const effectiveTab = opts?.nextTab ?? tab;
    const base = thesisPath(id, {
      asof: asofParam,
      name: opts?.nameKey ?? null,
      tab: effectiveTab,
    });
    const url = railOpen ? base : `${base}${base.includes("?") ? "&" : "?"}${RAIL}=0`;
    navigate(url, { state: { from } });
  };
  const onOpenPlaybook = (playbookId: string) => navigate(playbookPath(playbookId, asofParam));
  const onNewThesis = () => navigate(newThesisPath(asofParam), { state: { from: here } });
  const onUpgradeBlueprint = () =>
    navigate(upgradeThesisPath(thesisId, asofParam), { state: { from: here } });
  return (
    <Cockpit
      header={
        <AppHeader
          current={tab === "build" ? "build" : "dashboards"}
          asof={asof}
          onAsofChange={setAsof}
        />
      }
      embedded
      thesisId={thesisId}
      theses={theses}
      asof={asof}
      onAsofChange={setAsof}
      onBack={() => navigate(from ?? homePath(asofParam))}
      selectedName={selectedName}
      onSelectName={onSelectName}
      railOpen={railOpen}
      onRailChange={onRailChange}
      tab={tab}
      onTabChange={onTabChange}
      onOpenPlaybook={onOpenPlaybook}
      onNewThesis={onNewThesis}
      onUpgradeBlueprint={onUpgradeBlueprint}
      onSwitchThesis={(id, nextTab) => switchTo(id, { nextTab })}
      onSelectThesis={(id, nameKey) => switchTo(id, { nameKey })}
    />
  );
}

/** The login door (docs/AUTH.md): /login renders the sign-in page; every other path waits for GET /auth/me and
 *  renders the app only for a signed-in user (else /login). Any 401 from any read (the middleware in
 *  api/client.ts) clears the whole query cache and lands on /login. The HttpOnly cookie is the only client state. */
export function App() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const pathname = useLocation().pathname;
  const onLogin = pathname === "/login";
  // not fired on /login: a 401 there would clear the cache and refire it in a loop
  const me = useMe(!onLogin);
  // the path a 401 sends back through /login?next= (only a consent page is ever carried: auth/next.ts)
  const here = useRef(pathname);
  useEffect(() => {
    here.current = pathname;
  }, [pathname]);
  useEffect(
    () =>
      onUnauthorized(() => {
        if (here.current === "/login") return;
        void qc.cancelQueries();
        qc.clear();
        navigate(loginPath(here.current), { replace: true });
      }),
    [qc, navigate],
  );
  if (onLogin) return <LoginPage />;
  if (me.isPending) return <div className="center-note">Loading…</div>;
  if (!me.data) return <Navigate to={loginPath(pathname)} replace />;
  return (
    <MeProvider value={me.data}>
      <SignedInApp />
    </MeProvider>
  );
}

function SignedInApp() {
  const { isLoading, error, data: theses } = useTheses();
  // F1 — the server's clock decides the default as-of. Held until it settles (a reply or a failure), so no page
  // renders, and fires its reads, on a wrong date first; a failure falls back to the browser's date and the header
  // says so quietly.
  const clock = useClock();

  // The guards use no router hooks, so loading/error render identically on every URL.
  if (isLoading || clock.isPending) return <div className="center-note">Loading…</div>;
  // Only a FAILED read is fatal. A loaded empty list is a brand-new workspace (auth: every user has a private
  // workspace that starts with zero cards) — the app renders, and the Board says so quietly.
  if (error || !theses) {
    return (
      <div className="center-note err">
        API not reachable — start the backend on :8000. (A fresh local database also needs{" "}
        <code>&nbsp;python -m pipeline.seed</code>.)
      </div>
    );
  }

  return (
    <ClockProvider value={clock.data ? clockFromServer(clock.data) : browserClock(true)}>
      <AppRoutes />
    </ClockProvider>
  );
}

function AppRoutes() {
  return (
    <Routes>
      <Route path="/" element={<DashboardRoute home />} />
      <Route path="/workbench" element={<WorkbenchRoute />} />
      <Route path="/playbooks" element={<PlaybooksRoute />} />
      <Route path="/playbooks/:playbookId" element={<PlaybooksRoute />} />
      <Route path="/scoreboard" element={<ScoreboardRoute />} />
      <Route path="/backtest" element={<BacktestRoute />} />
      <Route path="/admin/:tab?" element={<AdminRoute />} />
      <Route path="/admin/facts/:securityId" element={<CompanyFactsRoute />} />
      <Route path="/settings/:tab?" element={<SettingsRoute />} />
      {/* the old change-password page: its links keep working */}
      <Route path="/account" element={<Navigate to="/settings/profile" replace />} />
      <Route path="/radar" element={<RadarRoute />} />
      <Route path="/oauth/consent/:consentId" element={<ConsentRoute />} />
      <Route path="/dashboards" element={<DashboardsIndexRoute />} />
      <Route path="/dashboards/:slug" element={<DashboardRoute />} />
      <Route path="/thesis/new" element={<NewThesisRoute />} />
      <Route path="/thesis/:thesisId/upgrade" element={<UpgradeThesisRoute />} />
      <Route path="/thesis/:thesisId" element={<CockpitRoute />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
