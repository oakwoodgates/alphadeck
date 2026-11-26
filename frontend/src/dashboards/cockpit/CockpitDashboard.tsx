import { useNavigate, useSearchParams } from "react-router";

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
  playbookPath,
  railOpenFrom,
  thesisTabFrom,
  validAsof,
  type ThesisTab,
} from "../../nav";
import type { DashboardProps } from "../registry";

// The Cockpit as a core dashboard (docs/DASHBOARDS.md, docs/dashboards/cockpit.md, docs/BOARD.md):
// a thin wrapper matching BoardDashboard.tsx so Cockpit itself stays router-free in frontend/src/cockpit/
// with its own tests. DashboardShell draws AppHeader (nav + as-of dial); this wrapper owns the URL-backed
// view dials (?thesis=, ?name=, ?rail=0, ?tab=build, ?new=1) and feeds the active thesis list to the top switcher.

export default function CockpitDashboard({ asof }: DashboardProps) {
  const navigate = useNavigate();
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

  const onNewThesis = () =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.set(TAB, "build");
        next.set("new", "1");
        return next;
      },
      { replace: true },
    );

  const onCloseWizard = () =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete("new");
        return next;
      },
      { replace: true },
    );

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
    onCloseWizard();
  };

  if (thesesQ.isLoading) return <div className="dash-note">Loading theses…</div>;
  if (!activeThesisId) {
    return (
      <BlueprintWizard
        mode="create"
        onCreated={handleCreated}
        onClose={() => navigate(homePath(asofParam))}
      />
    );
  }

  return (
    <>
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
        onSwitchThesis={(id, nextTab) => onSwitchThesis(id, { nextTab })}
        onSelectThesis={(id, nameKey) => onSwitchThesis(id, { nameKey })}
      />
      {creating && (
        <BlueprintWizard
          mode="create"
          onCreated={handleCreated}
          onClose={onCloseWizard}
        />
      )}
    </>
  );
}
