import { useMemo, useState } from "react";
import { Link, useInRouterContext } from "react-router";

import { usePlaybooks, type PlaybookListItemOut } from "../api/buildHooks";
import { playbookPath } from "../nav";
import { playbookCardIds, playbooksByThesis } from "./playbookUtils";
import "./playbook-filter.css";

// Shared display-only Umbrella Playbook filter for dashboards (WB#1 reversible, WB#3 hidden when 0 Playbooks).

export interface PlaybookFilterState {
  playbooks: readonly PlaybookListItemOut[];
  selectedId: string | null;
  setSelectedId: (id: string | null) => void;
  activePlaybook: PlaybookListItemOut | null;
  cardIds: ReadonlySet<string> | null;
  byThesis: Map<string, PlaybookListItemOut[]>;
}

/** Shared hook for client-side Playbook filtering on dashboards. Fails open to empty outside QueryClientProvider. */
export function usePlaybookFilter(asof?: string | null): PlaybookFilterState {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const q = usePlaybooks({ includeArchived: false, asof: asof ?? null });
  const playbooks = useMemo(() => q.data ?? [], [q.data]);
  const activePlaybook = useMemo(
    () => (selectedId ? (playbooks.find((p) => p.id === selectedId) ?? null) : null),
    [playbooks, selectedId],
  );
  const cardIds = useMemo(
    () => playbookCardIds(playbooks, activePlaybook?.id ?? null),
    [playbooks, activePlaybook],
  );
  const byThesis = useMemo(() => playbooksByThesis(playbooks), [playbooks]);
  return {
    playbooks,
    selectedId: activePlaybook?.id ?? null,
    setSelectedId,
    activePlaybook,
    cardIds,
    byThesis,
  };
}

export function PlaybookFilter({
  playbooks,
  value,
  onChange,
  asof,
  label = "Playbook",
}: {
  playbooks: readonly PlaybookListItemOut[];
  value: string | null;
  onChange: (id: string | null) => void;
  asof?: string | null;
  label?: string;
}) {
  const inRouter = useInRouterContext();
  // WB#3: render only when the workspace has at least one active Playbook
  if (playbooks.length === 0) return null;
  const active = value ? (playbooks.find((p) => p.id === value) ?? null) : null;
  return (
    <span className="pb-flt" data-testid="pb-filter">
      <span className="pb-flt-lbl">{label}</span>
      <select
        className={`pb-flt-select${active ? " on" : ""}`}
        aria-label="Filter by Playbook"
        value={active?.id ?? ""}
        onChange={(e) => onChange(e.target.value || null)}
      >
        <option value="">All playbooks</option>
        {playbooks.map((pb) => (
          <option key={pb.id} value={pb.id}>
            {pb.name} ({pb.cards?.length ?? 0})
          </option>
        ))}
      </select>
      {active && (
        <button
          type="button"
          className="pb-flt-clear"
          title="Clear Playbook filter"
          onClick={() => onChange(null)}
        >
          ×
        </button>
      )}
      {active && inRouter && (
        <Link className="pb-flt-link" to={playbookPath(active.id, asof ?? null)} title={`Open ${active.name}`}>
          Open →
        </Link>
      )}
    </span>
  );
}
