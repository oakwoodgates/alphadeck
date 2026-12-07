import { Navigate, useLocation, useNavigate, useSearchParams } from "react-router";

import { useTheses } from "../../api/hooks";
import { BlueprintWizard } from "../../build/BlueprintWizard";
import { Cockpit } from "../../cockpit/Cockpit";
import {
  ASOF,
  NAME,
  RAIL,
  TAB,
  THESIS,
  homePath,
  newThesisPath,
  playbookPath,
  railOpenFrom,
  thesisTabFrom,
  upgradeThesisPath,
  validAsof,
  type ThesisTab,
} from "../../nav";
import type { DashboardProps } from "../registry";

// The Cockpit as a core dashboard (docs/DASHBOARDS.md, docs/dashboards/cockpit.md, docs/BOARD.md):
// a thin wrapper matching BoardDashboard.tsx so Cockpit itself stays router-free in frontend/src/cockpit/
// with its own tests. DashboardShell draws AppHeader (nav + as-of dial); this wrapper owns the URL-backed
// view dials (?thesis=, ?name=, ?rail=0, ?tab=build) and feeds the active thesis list to the top switcher.

export default function CockpitDashboard({ asof }: DashboardProps) {
  const navigate = useNavigate();
  const location = useLocation();
  const here = location.pathname + location.search;
  const thesesQ = useTheses();
  const theses = thesesQ.data ?? [];
  const [searchParams, setSearchParams] = useSearchParams();

  const rawThesis = searchParams.get(THESIS);
  // Honor ?thesis= if it names a thesis (including a deep-linked archived card); otherwise default to
  // the first active thesis in workspace list order (never ranks theses, invariant #4).
  const activeThesisId = rawThesis || theses[0]?.id || "";

  const asofParam = validAsof(searchParams.get(ASOF));
  const selectedName = searchParams.get(NAME);
  const railOpen = railOpenFrom(searchParams.get(RAIL));
  const tab = thesisTabFrom(searchParams.get(TAB));
  const creating = searchParams.get("new") === "1";

  const setAsof = (v: string) =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.set(ASOF, v);
        return next;
      },
      { replace: true },
    );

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

  const onSwitchThesis = (id: string, opts?: { nameKey?: string | null; nextTab?: ThesisTab }) =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.set(THESIS, id);
        if (opts?.nameKey) next.set(NAME, opts.nameKey);
        else next.delete(NAME);
        if (opts?.nextTab === "build") next.set(TAB, "build");
        else if (opts?.nextTab === "monitor") next.delete(TAB);
        next.delete("new");
        return next;
      },
      { replace: true },
    );

  const onNewThesis = () => navigate(newThesisPath(asofParam), { state: { from: here } });

  const onOpenPlaybook = (playbookId: string) => navigate(playbookPath(playbookId, asofParam));

  const handleCreated = (result: { primaryThesisId: string; playbookId?: string | null }) => {
    if (result.playbookId) {
      navigate(playbookPath(result.playbookId, asofParam));
      return;
    }
    if (result.primaryThesisId) {
      onSwitchThesis(result.primaryThesisId, { nextTab: "build" });
      return;
    }
    navigate(homePath(asofParam));
  };

  if (creating) return <Navigate to={newThesisPath(asofParam)} replace />;
  if (thesesQ.isLoading) return <div className="dash-note">Loading theses…</div>;
  if ((thesesQ.isError || Boolean(thesesQ.error)) && !rawThesis) {
    return <div className="dash-note">Could not load theses.</div>;
  }
  if (!activeThesisId) {
    return (
      <BlueprintWizard
        layout="page"
        mode="create"
        onCreated={handleCreated}
        onClose={() => navigate(homePath(asofParam))}
      />
    );
  }

  return (
    <Cockpit
      embedded
      thesisId={activeThesisId}
      theses={theses}
      asof={asof}
      onAsofChange={setAsof}
      selectedName={selectedName}
      onSelectName={onSelectName}
      railOpen={railOpen}
      onRailChange={onRailChange}
      tab={tab}
      onTabChange={onTabChange}
      onOpenPlaybook={onOpenPlaybook}
      onNewThesis={onNewThesis}
      onUpgradeBlueprint={() =>
        navigate(upgradeThesisPath(activeThesisId, asofParam), { state: { from: here } })
      }
      onSwitchThesis={(id, nextTab) => onSwitchThesis(id, { nextTab })}
      onSelectThesis={(id, nameKey) => onSwitchThesis(id, { nameKey })}
    />
  );
}
