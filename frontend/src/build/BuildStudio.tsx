import { useCallback, useEffect, useMemo, useState } from "react";

import {
  useAddManualCandidate,
  useBuildRuns,
  useBuildStudio,
  useBulkTransitionCandidates,
  useDiscoveryJob,
  useLoadBuildRun,
  useMarkCandidatesSeen,
  useMutateLinks,
  useProbeTerms,
  useReplaceTerms,
  useRunGardenerCheck,
  useSpinOutLink,
  useStartDiscovery,
  useTransitionCandidate,
  type BuildSavedRunOut,
  type CandidateOut,
  type CandidateTransitionRequest,
  type GardenerCheckOut,
  type PromoteOnboardingRef,
  type LoadRunMode,
  type LoadSavedRunOut,
  type TermProbeOut,
  type TermWriteIn,
} from "../api/buildHooks";
import { useResolveSecurities, type ContextRole } from "../api/hooks";
import { LIMITS } from "../api/limits";
import { CatalystEditor, KillCriteriaEditor } from "../cockpit/SpineListEditors";
import { ErrorToast } from "../components/ErrorToast";
import { CapText } from "../workbench/CapText";
import { businessTypeLabel, capGap, errText, overhangText } from "../workbench/format";
import { BENCH, CONTEXT, DISCOVERED, ETFS, isSilentLink } from "../workbench/useChainDraft";
import { BlueprintWizard } from "./BlueprintWizard";
import { CandidateInspectorRail, type CandidateUndoMeta } from "./CandidateInspectorRail";
import { ExposureMatrix } from "./ExposureMatrix";
import { PuritySprintModal } from "./PuritySprintModal";
import "./build.css";

export interface BuildStudioProps {
  thesisId: string;
  asof: string;
  onSelectThesis?: (id: string, tab?: "build" | "monitor") => void;
  onOpenPlaybook?: (playbookId: string) => void;
  onNewThesis?: () => void;
  onUpgradeBlueprint?: () => void;
}

type StudioTab = "inbox" | "chain" | "exposure" | "terms";

interface UndoEntry extends CandidateUndoMeta {
  candidateId: string;
}

function makeUndoMeta(c: CandidateOut): CandidateUndoMeta {
  return {
    prevState: c.state,
    prevSegments: c.segments ?? [],
    prevSignedOff: Boolean(c.signed_off),
    prevConviction: c.conviction ?? null,
    prevContextRole: (c.context_role ?? null) as ContextRole | null,
    prevFitSummary: c.fit_summary ?? "",
  };
}

function isEditableTarget(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false;
  const tag = el.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  return el.isContentEditable;
}

function FocusDots({ value }: { value: number | null | undefined }) {
  if (!value) return <span className="bs-tier-sub">—</span>;
  return (
    <span className="bs-dots" title={`Focus weight ${value}/5 (display only)`}>
      {[1, 2, 3, 4, 5].map((i) => (
        <span key={i} className={`bs-dot${i <= value ? " on" : ""}`} />
      ))}
    </span>
  );
}

function formatProgress(progress: Record<string, unknown> | undefined): string {
  if (!progress) return "";
  const parts: string[] = [];
  for (const [k, v] of Object.entries(progress)) {
    if (v == null || typeof v === "object") continue;
    parts.push(`${k.replace(/_/g, " ")}: ${String(v)}`);
  }
  return parts.slice(0, 5).join(" · ");
}

/** The rows a saved-run load left out, by reason, in plain words; empty when every row loaded or was kept. */
function leftOutText(leftOut: LoadSavedRunOut["left_out"]): string {
  const { unresolved = 0, not_listed = 0, repeated = 0, damaged = 0 } = leftOut;
  const parts = [
    unresolved > 0 && `${unresolved} never matched to a company`,
    not_listed > 0 && `${not_listed} not in the company list`,
    repeated > 0 && `${repeated} repeating a company already in the run`,
    damaged > 0 && `${damaged} that could not be read`,
  ].filter(Boolean);
  const total = unresolved + not_listed + repeated + damaged;
  return total > 0 ? `${total} left out: ${parts.join(", ")}` : "";
}

/** A write added companies whose prices and filings are not loading now: how many, and why. */
function loadWaitText(r: { onboarding?: PromoteOnboardingRef | null } | undefined): string | null {
  const o = r?.onboarding;
  return o ? `${o.new_members} new ${o.new_members === 1 ? "name" : "names"}: ${o.reason}` : null;
}

function formatRunLabel(r: BuildSavedRunOut): string {
  if (r.format === "unreadable") return `${r.run_id} · could not be read`;
  let ts = r.run_id;
  if (r.written_at) {
    const d = new Date(r.written_at);
    if (!Number.isNaN(d.getTime())) {
      const yyyy = d.getUTCFullYear();
      const mm = String(d.getUTCMonth() + 1).padStart(2, "0");
      const dd = String(d.getUTCDate()).padStart(2, "0");
      const hh = String(d.getUTCHours()).padStart(2, "0");
      const min = String(d.getUTCMinutes()).padStart(2, "0");
      ts = `${yyyy}-${mm}-${dd} ${hh}:${min} UTC`;
    } else {
      ts = r.written_at;
    }
  }
  const parts = [ts, `${r.candidate_count} names`, `${r.term_count} terms`, r.format];
  if (r.scope_segment) parts.push(r.scope_segment);
  return parts.join(" · ");
}

export function BuildStudio({
  thesisId,
  asof,
  onSelectThesis,
  onOpenPlaybook,
  onNewThesis,
  onUpgradeBlueprint,
}: BuildStudioProps) {
  const studioQ = useBuildStudio(thesisId, asof);
  const studio = studioQ.data?.thesis?.id === thesisId ? studioQ.data : undefined;
  const runsQ = useBuildRuns(thesisId);
  const savedRuns = runsQ.data ?? [];

  const [tab, setTab] = useState<StudioTab>("inbox");
  const [selectedCandidateId, setSelectedCandidateId] = useState<string | null>(null);
  const [undoStack, setUndoStack] = useState<UndoEntry[]>([]);

  // Inbox disclosure state (8-tier Decision Matrix): Alerts, 1A, 1B, 2A open by default; 2B, 3A, 3B, 3C, Excluded, Retired, Unresolved collapsed
  const [alertsOpen, setAlertsOpen] = useState(true);
  const [tier1aOpen, setTier1aOpen] = useState(true);
  const [tier1bOpen, setTier1bOpen] = useState(true);
  const [tier2aOpen, setTier2aOpen] = useState(true);
  const [tier2aUngroundedOpen, setTier2aUngroundedOpen] = useState(false);
  // 1A/1B's "Not LLM-screened" sub-drawers start OPEN: these are strong-evidence names, so splitting them out of
  // the bulk actions must not also tuck them away (WB#2); only 2A's overflow drawer starts collapsed.
  const [tier1aUngroundedOpen, setTier1aUngroundedOpen] = useState(true);
  const [tier1bUngroundedOpen, setTier1bUngroundedOpen] = useState(true);
  const [tier2bOpen, setTier2bOpen] = useState(false);
  const [tier3aOpen, setTier3aOpen] = useState(false);
  const [tier3bOpen, setTier3bOpen] = useState(false);
  const [tier3cOpen, setTier3cOpen] = useState(false);
  const [excludedOpen, setExcludedOpen] = useState(false);
  const [retiredOpen, setRetiredOpen] = useState(false);
  const [unresolvedOpen, setUnresolvedOpen] = useState(false);

  // Saved past runs picker & load confirmation modal
  const [selectedRunId, setSelectedRunId] = useState<string>("");
  const [loadConfirmOpen, setLoadConfirmOpen] = useState(false);
  const [loadRunNote, setLoadRunNote] = useState<LoadSavedRunOut | null>(null);

  // Chain & Basket filters + multi-select + link manager + spin-out
  const [segmentFilter, setSegmentFilter] = useState<string | null>(null);
  const [checkedIds, setCheckedIds] = useState<Set<string>>(() => new Set());
  const [bulkMoveLink, setBulkMoveLink] = useState("");
  const [exposureIncludeSilent, setExposureIncludeSilent] = useState(false);
  const [newLinkLabel, setNewLinkLabel] = useState("");
  const [newLinkDesc, setNewLinkDesc] = useState("");
  const [renamingLink, setRenamingLink] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [spinOutTarget, setSpinOutTarget] = useState<string | null>(null);
  const [spinOutName, setSpinOutName] = useState("");
  const [spinOutPlaybookName, setSpinOutPlaybookName] = useState("");

  // Manual security add drawer
  const [addSecOpen, setAddSecOpen] = useState(false);
  const [secQuery, setSecQuery] = useState("");
  const [secSegment, setSecSegment] = useState("");
  const secMatchesQ = useResolveSecurities(addSecOpen ? secQuery : "");

  // Modals & action feedback
  const [puritySprintOpen, setPuritySprintOpen] = useState(false);
  const [upgradeOpen, setUpgradeOpen] = useState(false);
  const [trackedJobId, setTrackedJobId] = useState<string | null>(null);
  const [gardenerNote, setGardenerNote] = useState<GardenerCheckOut | null>(null);
  const [loadWaitNote, setLoadWaitNote] = useState<string | null>(null);

  // Terms editor state
  const [termDrafts, setTermDrafts] = useState<TermWriteIn[]>([]);
  const [termsDirty, setTermsDirty] = useState(false);
  const [bulkTermsRaw, setBulkTermsRaw] = useState("");
  const [bulkTermScope, setBulkTermScope] = useState<string>("");
  const [bulkTermTier, setBulkTermTier] = useState<"signal" | "broad">("signal");
  const [probeMap, setProbeMap] = useState<Record<string, TermProbeOut>>({});

  // Mutations
  const startDiscovery = useStartDiscovery(thesisId);
  const loadRun = useLoadBuildRun(thesisId);
  const transitionMut = useTransitionCandidate(thesisId);
  const bulkTransition = useBulkTransitionCandidates(thesisId);
  const markSeen = useMarkCandidatesSeen(thesisId);
  const addManual = useAddManualCandidate(thesisId);
  const mutateLinks = useMutateLinks(thesisId);
  const spinOut = useSpinOutLink(thesisId);
  const gardenerCheck = useRunGardenerCheck(thesisId);
  const replaceTerms = useReplaceTerms(thesisId);
  const probeTerms = useProbeTerms(thesisId);

  // Active discovery job polling (2s while queued/running)
  const effectiveJobId = trackedJobId ?? studio?.active_job?.job_id ?? null;
  const jobQ = useDiscoveryJob(thesisId, effectiveJobId);
  const activeJob = jobQ.data ?? studio?.active_job ?? null;
  const discovering =
    startDiscovery.isPending ||
    activeJob?.status === "running" ||
    activeJob?.status === "queued";
  // a saved file that could not be read is listed, never chosen: there is nothing to load
  const readableRuns = savedRuns.filter((r) => r.format !== "unreadable");
  const chosenRunId = readableRuns.some((r) => r.run_id === selectedRunId)
    ? selectedRunId
    : (readableRuns[0]?.run_id ?? "");

  // Sync term drafts from server when studio loads or thesis changes (unless user has unsaved edits)
  useEffect(() => {
    setSelectedCandidateId(null);
    setUndoStack([]);
    setCheckedIds(new Set());
    setSegmentFilter(null);
    setTrackedJobId(null);
    setGardenerNote(null);
    setLoadWaitNote(null);
    setLoadRunNote(null);
    setLoadConfirmOpen(false);
    setSelectedRunId("");
    setTier2aUngroundedOpen(false);
    setTermsDirty(false);
    setProbeMap({});
  }, [thesisId]);

  // The newest write that added companies without starting their data load, from whichever control made it.
  const transitionWait = loadWaitText(transitionMut.data);
  const bulkWait = loadWaitText(bulkTransition.data);
  const addWait = loadWaitText(addManual.data);
  useEffect(() => {
    if (transitionWait) setLoadWaitNote(transitionWait);
  }, [transitionWait]);
  useEffect(() => {
    if (bulkWait) setLoadWaitNote(bulkWait);
  }, [bulkWait]);
  useEffect(() => {
    if (addWait) setLoadWaitNote(addWait);
  }, [addWait]);

  useEffect(() => {
    if (!studio || termsDirty) return;
    setTermDrafts(
      (studio.terms ?? []).map((t) => ({
        term: t.term,
        tier: t.tier,
        scope_segment: t.scope_segment ?? null,
        source: t.source || "operator",
      })),
    );
  }, [studio, termsDirty]);

  const candidates = studio?.candidates ?? [];
  const thesis = studio?.thesis;
  const segments = thesis?.segments ?? [];
  const realLinks = useMemo(
    () => segments.filter((s) => !isSilentLink(s.label) && s.label !== DISCOVERED),
    [segments],
  );
  const realLinkLabels = useMemo(() => new Set(realLinks.map((l) => l.label)), [realLinks]);
  const effectiveBulkMoveLink = realLinkLabels.has(bulkMoveLink) ? bulkMoveLink : "";
  const effectiveBulkTermScope = realLinkLabels.has(bulkTermScope) ? bulkTermScope : "";

  // Partition Inbox candidates cleanly using the 8-tier Decision Matrix (docs/BUILD_STUDIO.md).
  const resolveSubTier = useCallback((c: CandidateOut): "1a" | "1b" | "2a" | "2b" | "3a" | "3b" | "3c" => {
    if (c.sub_tier) return c.sub_tier;
    if (c.instrument_kind === "etf") return "3a";
    if (c.listing_status === "inactive" || !c.ticker) return "3b";
    if (c.off_thesis) return c.triage_tier <= 2 ? "2b" : "3c";
    if (c.triage_tier === 1) {
      return c.market_cap_usd != null && c.market_cap_usd >= 25_000_000_000 ? "1b" : "1a";
    }
    if (c.triage_tier === 2) return "2a";
    return "3c";
  }, []);

  const inboxCandidates = useMemo(
    () => candidates.filter((c) => c.state === "inbox"),
    [candidates],
  );
  const inbox1a = useMemo(
    () => inboxCandidates.filter((c) => resolveSubTier(c) === "1a"),
    [inboxCandidates, resolveSubTier],
  );
  const inbox1b = useMemo(
    () => inboxCandidates.filter((c) => resolveSubTier(c) === "1b"),
    [inboxCandidates, resolveSubTier],
  );
  // Operator ruling (#9): a name no model screened (a failed grounding batch, past the grounding cap, or an older
  // row with no screen) is never taken by a bulk action. 1A and 1B split exactly as 2A does: grounded rows carry
  // the bulk actions; unscreened rows sit in a "Not LLM-screened" sub-drawer, each still actionable on its own.
  // No tier, sub-tier or count changes: the header counts every row.
  const tier1aGrounded = useMemo(() => inbox1a.filter((c) => c.grounded !== false), [inbox1a]);
  const tier1aUngrounded = useMemo(() => inbox1a.filter((c) => c.grounded === false), [inbox1a]);
  const tier1bGrounded = useMemo(() => inbox1b.filter((c) => c.grounded !== false), [inbox1b]);
  const tier1bUngrounded = useMemo(() => inbox1b.filter((c) => c.grounded === false), [inbox1b]);
  const inbox2a = useMemo(
    () => inboxCandidates.filter((c) => resolveSubTier(c) === "2a"),
    [inboxCandidates, resolveSubTier],
  );
  const tier2aGrounded = useMemo(
    () => inbox2a.filter((c) => c.grounded !== false),
    [inbox2a],
  );
  const tier2aUngrounded = useMemo(
    () => inbox2a.filter((c) => c.grounded === false),
    [inbox2a],
  );
  const inbox2b = useMemo(
    () => inboxCandidates.filter((c) => resolveSubTier(c) === "2b"),
    [inboxCandidates, resolveSubTier],
  );
  const inbox3a = useMemo(
    () => inboxCandidates.filter((c) => resolveSubTier(c) === "3a"),
    [inboxCandidates, resolveSubTier],
  );
  const inbox3b = useMemo(
    () => inboxCandidates.filter((c) => resolveSubTier(c) === "3b"),
    [inboxCandidates, resolveSubTier],
  );
  const inbox3c = useMemo(
    () => inboxCandidates.filter((c) => resolveSubTier(c) === "3c"),
    [inboxCandidates, resolveSubTier],
  );
  const excludedList = useMemo(
    () => candidates.filter((c) => c.state === "excluded"),
    [candidates],
  );
  const retiredList = useMemo(
    () => candidates.filter((c) => c.state === "retired"),
    [candidates],
  );
  const unresolvedList = useMemo(
    () => candidates.filter((c) => c.state === "unresolved"),
    [candidates],
  );
  const basketList = useMemo(
    () => candidates.filter((c) => c.state === "voting" || c.state === "silent"),
    [candidates],
  );
  const activeAlertsList = useMemo(
    () => basketList.filter((c) => c.lifecycle_alert != null || c.mention_drop != null),
    [basketList],
  );

  const filteredBasket = useMemo(() => {
    if (!segmentFilter) return basketList;
    return basketList.filter((c) => {
      const segs = c.segments ?? [];
      if (segmentFilter === DISCOVERED) {
        return c.state === "voting" && (segs.length === 0 || segs.includes(DISCOVERED));
      }
      return segs.includes(segmentFilter);
    });
  }, [basketList, segmentFilter]);

  const visibleCheckedIds = useMemo(
    () => filteredBasket.filter((c) => checkedIds.has(c.id)).map((c) => c.id),
    [filteredBasket, checkedIds],
  );

  const exposureList = useMemo(
    () =>
      candidates.filter((c) =>
        exposureIncludeSilent ? c.state === "voting" || c.state === "silent" : c.state === "voting",
      ),
    [candidates, exposureIncludeSilent],
  );

  const unconfirmedPurityCount = useMemo(
    () =>
      candidates.filter(
        (c) =>
          c.state === "voting" &&
          c.instrument_kind !== "etf" &&
          c.security_id != null &&
          c.confirmed_purity_pct == null,
      ).length,
    [candidates],
  );

  // Ordered visible list for j/k keyboard navigation
  const visibleNavList = useMemo(() => {
    if (tab === "inbox") {
      return [
        ...(alertsOpen ? activeAlertsList : []),
        ...(tier1aOpen ? tier1aGrounded : []),
        ...(tier1aOpen && tier1aUngroundedOpen ? tier1aUngrounded : []),
        ...(tier1bOpen ? tier1bGrounded : []),
        ...(tier1bOpen && tier1bUngroundedOpen ? tier1bUngrounded : []),
        ...(tier2aOpen ? tier2aGrounded : []),
        ...(tier2aOpen && tier2aUngroundedOpen ? tier2aUngrounded : []),
        ...(tier2bOpen ? inbox2b : []),
        ...(tier3aOpen ? inbox3a : []),
        ...(tier3bOpen ? inbox3b : []),
        ...(tier3cOpen ? inbox3c : []),
        ...(excludedOpen ? excludedList : []),
        ...(retiredOpen ? retiredList : []),
      ];
    }
    if (tab === "chain") return filteredBasket;
    if (tab === "exposure") return exposureList;
    return [];
  }, [
    tab,
    alertsOpen,
    activeAlertsList,
    tier1aOpen,
    tier1aUngroundedOpen,
    tier1bOpen,
    tier1bUngroundedOpen,
    tier2aOpen,
    tier2aUngroundedOpen,
    tier2bOpen,
    tier3aOpen,
    tier3bOpen,
    tier3cOpen,
    excludedOpen,
    retiredOpen,
    tier1aGrounded,
    tier1aUngrounded,
    tier1bGrounded,
    tier1bUngrounded,
    tier2aGrounded,
    tier2aUngrounded,
    inbox2b,
    inbox3a,
    inbox3b,
    inbox3c,
    excludedList,
    retiredList,
    filteredBasket,
    exposureList,
  ]);

  const selectedCandidate = useMemo(
    () =>
      candidates.find((c) => c.id === selectedCandidateId) ??
      (tab === "inbox" ? inbox1a[0] ?? inbox1b[0] ?? tier2aGrounded[0] ?? tier2aUngrounded[0] : null) ??
      visibleNavList[0] ??
      null,
    [candidates, selectedCandidateId, tab, inbox1a, inbox1b, tier2aGrounded, tier2aUngrounded, visibleNavList],
  );

  // Atomic transition wrapper maintaining in-memory undo stack (WB#1)
  const handleTransition = useCallback(
    (
      candidateId: string,
      body: CandidateTransitionRequest,
      undoMeta?: CandidateUndoMeta,
    ) => {
      if (undoMeta) {
        setUndoStack((prev) => [...prev.slice(-24), { candidateId, ...undoMeta }]);
      }
      transitionMut.mutate({ candidateId, body });
    },
    [transitionMut],
  );

  const handleUndo = useCallback(() => {
    if (undoStack.length === 0) return;
    const last = undoStack[undoStack.length - 1];
    setUndoStack((prev) => prev.slice(0, -1));
    transitionMut.mutate({
      candidateId: last.candidateId,
      body: {
        target_state: last.prevState,
        segments: last.prevSegments,
        signed_off: last.prevSignedOff,
        conviction: last.prevConviction,
        context_role: last.prevContextRole,
        thesis_fit: last.prevFitSummary,
      },
    });
  }, [undoStack, transitionMut]);

  // Keyboard Triage (j/k, a, c, b, x, s, z)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (puritySprintOpen || upgradeOpen || loadConfirmOpen) return;
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (isEditableTarget(e.target)) return;

      const key = e.key.toLowerCase();
      if (key === "z") {
        if (undoStack.length > 0) {
          e.preventDefault();
          handleUndo();
        }
        return;
      }

      if (key === "j" || key === "k") {
        if (visibleNavList.length === 0) return;
        e.preventDefault();
        const curId = selectedCandidate?.id ?? null;
        const idx = curId ? visibleNavList.findIndex((c) => c.id === curId) : -1;
        const nextIdx =
          key === "j"
            ? Math.min(visibleNavList.length - 1, idx + 1)
            : Math.max(0, idx <= 0 ? 0 : idx - 1);
        setSelectedCandidateId(visibleNavList[nextIdx].id);
        return;
      }

      if (tab === "terms") return;
      if (!selectedCandidate) return;
      const undoMeta = makeUndoMeta(selectedCandidate);
      const isEtf = selectedCandidate.instrument_kind === "etf";

      if (key === "a" && selectedCandidate.security_id) {
        e.preventDefault();
        const targetSegs = isEtf
          ? [ETFS]
          : (selectedCandidate.proposed_segments ?? []).filter((s) => !isSilentLink(s));
        handleTransition(
          selectedCandidate.id,
          {
            target_state: isEtf ? "silent" : "voting",
            segments:
              targetSegs.length > 0
                ? targetSegs
                : realLinks.length > 0 && !isEtf
                  ? [realLinks[0].label]
                  : [],
          },
          undoMeta,
        );
      } else if (key === "c" && selectedCandidate.security_id && !isEtf) {
        e.preventDefault();
        handleTransition(
          selectedCandidate.id,
          { target_state: "silent", segments: [CONTEXT] },
          undoMeta,
        );
      } else if (key === "b" && selectedCandidate.security_id && !isEtf) {
        e.preventDefault();
        handleTransition(
          selectedCandidate.id,
          { target_state: "silent", segments: [BENCH] },
          undoMeta,
        );
      } else if (key === "x" && selectedCandidate.security_id) {
        e.preventDefault();
        handleTransition(
          selectedCandidate.id,
          { target_state: "excluded" },
          undoMeta,
        );
      } else if (key === "s" && selectedCandidate.security_id) {
        e.preventDefault();
        handleTransition(
          selectedCandidate.id,
          {
            target_state: selectedCandidate.state,
            segments: selectedCandidate.segments ?? [],
            signed_off: !selectedCandidate.signed_off,
          },
          undoMeta,
        );
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    tab,
    puritySprintOpen,
    upgradeOpen,
    loadConfirmOpen,
    undoStack.length,
    handleUndo,
    visibleNavList,
    selectedCandidate,
    handleTransition,
    realLinks,
  ]);

  const triggerDiscover = async (scopeSegment: string | null = null) => {
    try {
      const job = await startDiscovery.mutateAsync({
        scope_segment: scopeSegment,
        include_tail_sweep: true,
        force_fresh_sweep: false,
      });
      if (job?.job_id) setTrackedJobId(job.job_id);
    } catch {
      // Error surfaced via startDiscovery.error in ErrorToast.
    }
  };

  const executeLoadRun = async (runId: string, mode: LoadRunMode) => {
    try {
      const res = await loadRun.mutateAsync({ runId, mode });
      setLoadRunNote(res);
      setLoadConfirmOpen(false);
    } catch {
      setLoadConfirmOpen(false);
      // Error surfaced via loadRun.error in ErrorToast.
    }
  };

  const handleClickLoadRun = () => {
    if (!chosenRunId) return;
    if (inboxCandidates.length === 0) {
      void executeLoadRun(chosenRunId, "replace_inbox");
    } else {
      setLoadConfirmOpen(true);
    }
  };

  const handleRunGardener = async () => {
    try {
      const res = await gardenerCheck.mutateAsync();
      setGardenerNote(res);
    } catch {
      // Error surfaced via gardenerCheck.error in ErrorToast.
    }
  };

  const handleBulkAddTerms = () => {
    const raw = bulkTermsRaw
      .split(/[,\n]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (raw.length === 0) return;
    const scope = effectiveBulkTermScope || null;
    setTermDrafts((prev) => {
      const existing = new Set(
        prev.map((t) => `${(t.scope_segment ?? "").toLowerCase()}::${t.term.toLowerCase()}`),
      );
      const next = [...prev];
      for (const term of raw) {
        const key = `${(scope ?? "").toLowerCase()}::${term.toLowerCase()}`;
        if (existing.has(key)) continue;
        existing.add(key);
        next.push({
          term,
          tier: bulkTermTier,
          scope_segment: scope,
          source: "operator",
        });
      }
      return next;
    });
    setBulkTermsRaw("");
    setTermsDirty(true);
  };

  const handleProbeTerms = async () => {
    const uniqueTerms = Array.from(new Set(termDrafts.map((t) => t.term))).slice(0, 30);
    if (uniqueTerms.length === 0) return;
    try {
      const res = await probeTerms.mutateAsync({ terms: uniqueTerms, persist: true });
      const nextMap: Record<string, TermProbeOut> = { ...probeMap };
      for (const item of res.results ?? []) {
        nextMap[item.term.toLowerCase()] = item.probe;
      }
      setProbeMap(nextMap);
    } catch {
      // Error surfaced via probeTerms.error.
    }
  };

  const handleSaveTerms = async () => {
    try {
      await replaceTerms.mutateAsync({ terms: termDrafts });
      setTermsDirty(false);
    } catch {
      // Error surfaced via replaceTerms.error.
    }
  };

  const toggleChecked = (id: string) => {
    setCheckedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const countInLink = (label: string) =>
    basketList.filter((c) => {
      const segs = c.segments ?? [];
      if (label === DISCOVERED) {
        return c.state === "voting" && (segs.length === 0 || segs.includes(DISCOVERED));
      }
      return segs.includes(label);
    }).length;

  const renderInboxRow = (c: CandidateOut, opts?: { restoreOnly?: boolean }) => {
    const sel = selectedCandidate?.id === c.id;
    const isEtf = c.instrument_kind === "etf";
    const undoMeta = makeUndoMeta(c);
    return (
      <div
        key={c.id}
        className={`bs-cand-row${sel ? " sel" : ""}${opts?.restoreOnly ? " dim" : ""}`}
        data-testid={`cand-row-${c.ticker ?? c.id}`}
        onClick={() => setSelectedCandidateId(c.id)}
      >
        <div>
          <div className="bs-tk">{c.ticker || "—"}</div>
          {!c.seen_by_user && c.state === "inbox" && (
            <span className="bs-chip badge-new">new</span>
          )}
        </div>

        <div style={{ minWidth: 0 }}>
          <div className="bs-co">{c.company_name || "Unknown company"}</div>
          <div className="bs-fit-line">
            {c.fit_summary || c.quote || `${c.filing_hit_count} filing hits`}
          </div>
        </div>

        <div className="bs-chips">
          {(c.proposed_segments ?? []).slice(0, 2).map((seg) => (
            <span key={seg} className="bs-chip link">
              {seg}
            </span>
          ))}
          {(c.badges ?? []).map((b) => (
            <span key={b} className="bs-chip badge-new">
              {b}
            </span>
          ))}
          {c.gardener_badge && <span className="bs-chip badge-new">{c.gardener_badge}</span>}
          {c.state === "inbox" &&
            (c.matched_signal_terms ?? []).length === 0 &&
            (c.matched_broad_terms ?? []).length > 0 && (
              <span className="bs-chip" title="Matched BROAD terms only">
                Broad-only
              </span>
            )}
          {c.state === "inbox" &&
            (c.matched_signal_terms ?? []).length >= 1 &&
            c.operating_hits === 1 && (
              <span className="bs-chip" title="Single operating-filing SIGNAL match">
                1 Signal hit
              </span>
            )}
          {c.state === "inbox" &&
            (c.discovery_sources ?? []).length === 1 &&
            (c.discovery_sources ?? [])[0] === "etf_holdings" && (
              <span className="bs-chip" title="Held in anchor ETF (0 SEC term hits)">
                ETF-only
              </span>
            )}
          {c.listing_status === "inactive" && <span className="bs-chip warn">Inactive</span>}
          {c.confirmed_purity_pct != null ? (
            <span className="bs-chip purity-ok">{c.confirmed_purity_pct}%</span>
          ) : c.est_purity_pct != null ? (
            <span className="bs-chip purity-est">~est {c.est_purity_pct}%</span>
          ) : null}
          {c.off_thesis && <span className="bs-chip warn">off-thesis</span>}
        </div>

        <div className="bs-row-acts" onClick={(e) => e.stopPropagation()}>
          {opts?.restoreOnly ? (
            <button
              type="button"
              className="bs-btn pos sm"
              disabled={transitionMut.isPending}
              onClick={() =>
                handleTransition(c.id, { target_state: "inbox" }, undoMeta)
              }
            >
              Restore
            </button>
          ) : isEtf ? (
            <button
              type="button"
              className="bs-btn primary sm"
              disabled={transitionMut.isPending}
              onClick={() =>
                handleTransition(
                  c.id,
                  { target_state: "silent", segments: [ETFS] },
                  undoMeta,
                )
              }
            >
              → ETFs
            </button>
          ) : (
            <>
              <button
                type="button"
                className="bs-btn pos sm"
                disabled={transitionMut.isPending || !c.security_id}
                onClick={() => {
                  const segs = (c.proposed_segments ?? []).filter((s) => !isSilentLink(s));
                  handleTransition(
                    c.id,
                    {
                      target_state: "voting",
                      segments:
                        segs.length > 0 ? segs : realLinks.length > 0 ? [realLinks[0].label] : [],
                    },
                    undoMeta,
                  );
                }}
              >
                Accept
              </button>
              <button
                type="button"
                className="bs-btn ghost sm"
                disabled={transitionMut.isPending || !c.security_id}
                onClick={() =>
                  handleTransition(c.id, { target_state: "excluded" }, undoMeta)
                }
              >
                Exclude
              </button>
            </>
          )}
        </div>
      </div>
    );
  };

  // The "Not LLM-screened" sub-drawer of tier 1A or 1B: the rows no model screened, kept visible and actionable
  // one by one, outside every bulk action of the tier (#9, WB#2). No bulk action of its own.
  const renderUnscreened = (
    rows: CandidateOut[],
    open: boolean,
    setOpen: (fn: (v: boolean) => boolean) => void,
    testId: string,
  ) =>
    rows.length === 0 ? null : (
      <div className="bs-subdrawer" data-testid={testId}>
        <div className="bs-subdrawer-head">
          <button type="button" className="bs-tier-toggle" onClick={() => setOpen((v) => !v)}>
            {open ? "▾" : "▸"} Not LLM-screened ({rows.length})
          </button>
          <span className="bs-tier-sub">
            No model screened these (a failed batch, past the grounding cap, or an older run) — review
            each; Accept all skips them
          </span>
        </div>
        {open && <div className="bs-cand-list">{rows.map((c) => renderInboxRow(c))}</div>}
      </div>
    );

  if (
    !studio &&
    !studioQ.isError &&
    (studioQ.isLoading || studioQ.isFetching || studioQ.isPlaceholderData)
  ) {
    return (
      <div className="bs-wrap">
        <div className="bs-tier-sub">Loading Build Studio…</div>
      </div>
    );
  }

  if (studioQ.isError || !studio || !thesis) {
    return (
      <div className="bs-wrap">
        <ErrorToast>
          Couldn&apos;t load Build Studio — {errText(studioQ.error)}.
        </ErrorToast>
      </div>
    );
  }

  const readiness = studio.readiness;
  const counts = studio.counts;
  const termByMeta = new Map(
    (studio.terms ?? []).map((t) => [t.term.toLowerCase(), t]),
  );

  return (
    <div className="bs-wrap" data-testid="build-studio">
      {/* Card Readiness & Action Bar */}
      <div className="bs-readiness-bar" data-testid="readiness-bar">
        <div className="bs-stat-group">
          <span className="bs-stat">
            <b>{readiness.voting_count}</b> voting
          </span>
          <span className="bs-stat-sep">·</span>
          <span className="bs-stat quiet">
            <b>{readiness.silent_count}</b> silent
          </span>
          <span className="bs-stat-sep">·</span>
          <span className="bs-stat quiet">
            <b>{readiness.etf_count}</b> ETFs
          </span>
          <span className="bs-stat-sep">·</span>
          <span className="bs-stat">
            <b>{readiness.priced_count}</b>/{readiness.voting_count} priced
          </span>
          <span className="bs-stat-sep">·</span>
          <span className="bs-stat">
            <b>{readiness.values_count}</b> shares &amp; runway
          </span>
          <span className="bs-stat-sep">·</span>
          <span className="bs-stat">
            <b>{readiness.purity_confirmed_count}</b> purity confirmed
            {readiness.purity_estimated_count > 0
              ? ` (+${readiness.purity_estimated_count} ~est)`
              : ""}
          </span>
          <span className="bs-stat-sep">·</span>
          <span className="bs-stat quiet">
            <b>{readiness.catalysts_count}</b> catalysts
          </span>
          <span className="bs-stat-sep">·</span>
          <span className="bs-stat quiet">
            <b>{readiness.kill_criteria_count}</b> kill criteria
          </span>
          {readiness.onboarding_pending_count > 0 && (
            <>
              <span className="bs-stat-sep">·</span>
              <span className="bs-stat warn">
                <b>{readiness.onboarding_pending_count}</b> onboarding
              </span>
            </>
          )}
        </div>

        <div className="bs-actions">
          <button
            type="button"
            className="bs-btn primary"
            title="Run 5-net discovery (SEC filings, local Item 1 corpus, ETF holdings, IPO/SPAC radar, tail sweep) into Inbox"
            disabled={
              startDiscovery.isPending ||
              activeJob?.status === "running" ||
              activeJob?.status === "queued"
            }
            onClick={() => triggerDiscover(null)}
          >
            {activeJob?.status === "running" || activeJob?.status === "queued"
              ? "Discovering…"
              : "✦ Discover"}
          </button>
          <button
            type="button"
            className="bs-btn"
            title="Run deterministic Thesis Gardener on this card: check basket members for bankruptcy/delisting/M&A alerts and scan new filings & radar for entrants"
            disabled={gardenerCheck.isPending}
            onClick={handleRunGardener}
          >
            {gardenerCheck.isPending ? "Checking…" : "Check Gardener"}
          </button>
          <button
            type="button"
            className={`bs-btn ${unconfirmedPurityCount > 0 ? "warn" : ""}`}
            title="Rapid-fire modal to confirm or enter revenue purity for voting members missing confirmed purity"
            onClick={() => setPuritySprintOpen(true)}
          >
            Purity Sprint ({unconfirmedPurityCount})
          </button>
          <button
            type="button"
            className="bs-btn"
            title="Search Security Master to manually add a stock or ETF directly to this card"
            onClick={() => setAddSecOpen((v) => !v)}
          >
            + Add security
          </button>
          <button
            type="button"
            className="bs-btn"
            title="Re-blueprint this existing card to add missing value-chain links, SEC filing terms, ETFs, and draft spine without losing your basket"
            onClick={() => {
              if (onUpgradeBlueprint) onUpgradeBlueprint();
              else setUpgradeOpen(true);
            }}
          >
            Upgrade Blueprint
          </button>
          {onNewThesis && (
            <button
              type="button"
              className="bs-btn ghost"
              title="Open the Thesis Blueprint Wizard from scratch to create a new card or Umbrella Playbook"
              onClick={onNewThesis}
            >
              + New card
            </button>
          )}
        </div>

        {(studio.playbooks ?? []).length > 0 && (
          <div className="bs-pb-pills" style={{ width: "100%" }}>
            <span className="bs-tier-sub">Playbooks:</span>
            {(studio.playbooks ?? []).map((pb) => (
              <button
                key={pb.id}
                type="button"
                className="bs-pb-pill"
                onClick={() => onOpenPlaybook?.(pb.id)}
              >
                {pb.name}
                {pb.role_note ? ` · ${pb.role_note}` : ""} ({pb.card_count} cards) ↗
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Inline Manual Security Add Bar */}
      {addSecOpen && (
        <div className="bs-bp-card" data-testid="add-security-drawer">
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
            <input
              className="bs-input"
              style={{ flex: "1 1 240px" }}
              aria-label="Search security master"
              maxLength={LIMITS.search}
              placeholder="Search ticker or company name in security master…"
              value={secQuery}
              onChange={(e) => setSecQuery(e.target.value)}
            />
            <select
              className="bs-select"
              aria-label="Target value-chain link"
              value={secSegment}
              onChange={(e) => setSecSegment(e.target.value)}
            >
              <option value="">Default link / ETFs auto-route</option>
              {realLinks.map((l) => (
                <option key={l.label} value={l.label}>
                  {l.label}
                </option>
              ))}
              <option value={CONTEXT}>Context (silent)</option>
              <option value={BENCH}>Bench (silent)</option>
            </select>
            <button
              type="button"
              className="bs-btn ghost sm"
              onClick={() => {
                setAddSecOpen(false);
                setSecQuery("");
              }}
            >
              Close
            </button>
          </div>
          {(secMatchesQ.data ?? []).length > 0 && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
              {(secMatchesQ.data ?? []).map((m) => (
                <button
                  key={m.security_id}
                  type="button"
                  className="bs-btn sm"
                  disabled={addManual.isPending}
                  onClick={async () => {
                    const isEtf = m.instrument_kind === "etf";
                    const silent = isEtf || secSegment === CONTEXT || secSegment === BENCH;
                    try {
                      await addManual.mutateAsync({
                        security_id: m.security_id,
                        target_state: silent ? "silent" : "voting",
                        segments: isEtf
                          ? [ETFS]
                          : secSegment
                            ? [secSegment]
                            : realLinks.length > 0
                              ? [realLinks[0].label]
                              : [],
                        signed_off: true,
                      });
                      setSecQuery("");
                    } catch {
                      // Error surfaced via addManual.error.
                    }
                  }}
                >
                  <b className="bs-tk">{m.ticker}</b> {m.name}
                  {m.instrument_kind === "etf" ? " (ETF)" : ""}
                </button>
              ))}
            </div>
          )}
          {addManual.isError && (
            <div className="note err">Couldn&apos;t add security — {errText(addManual.error)}.</div>
          )}
        </div>
      )}

      {/* Active Discovery Progress Strip */}
      {activeJob && (activeJob.status === "queued" || activeJob.status === "running" || activeJob.status === "failed") && (
        <div
          className={`bs-job-strip${activeJob.status === "failed" ? " failed" : ""}`}
          data-testid="discovery-job-strip"
        >
          {activeJob.status !== "failed" && <span className="bs-job-dot" />}
          <span className="bs-job-stage">
            {activeJob.status === "failed" ? "Discovery failed" : `Discover · ${activeJob.stage}`}
          </span>
          <span className="bs-job-detail">
            {activeJob.error || formatProgress(activeJob.progress_json) || "Running multi-net discovery…"}
          </span>
        </div>
      )}

      {/* Last Completed Discovery Honesty Report Strip (Invariant #9 + WB#3 Honest Loudness) */}
      {!discovering && (() => {
        const doneJob =
          (activeJob?.status === "done" ? activeJob : null) ?? studio?.latest_job ?? null;
        const r = doneJob?.result_json as Record<string, unknown> | null | undefined;
        if (!doneJob || !r) return null;
        const pagesOk = typeof r.efts_pages_ok === "number" ? r.efts_pages_ok : null;
        const pagesAttempted = typeof r.efts_pages_attempted === "number" ? r.efts_pages_attempted : null;
        const groundedCount = typeof r.grounded_count === "number" ? r.grounded_count : null;
        // how many the run sent to the model: fewer screened than sent means a batch failed (#9)
        const groundingAttempted =
          typeof r.grounding_attempted === "number" ? r.grounding_attempted : null;
        const groundingShort =
          groundedCount !== null && groundingAttempted !== null && groundedCount < groundingAttempted;
        const tailStatus = typeof r.tail_sweep_status === "string" ? r.tail_sweep_status : null;
        const cappedTerms = Array.isArray(r.capped_terms) ? (r.capped_terms as string[]) : [];
        const emptyTerms = Array.isArray(r.empty_terms) ? (r.empty_terms as string[]) : [];
        const failedTerms = Array.isArray(r.efts_failed_terms) ? (r.efts_failed_terms as string[]) : [];
        // tail-sweep bullet lines the parser could not read: each is still an Unresolved name (#9)
        const tailUnparsed = typeof r.tail_unparsed_count === "number" ? r.tail_unparsed_count : 0;
        const tailUnparsedLines = Array.isArray(r.tail_unparsed_lines)
          ? (r.tail_unparsed_lines as string[])
          : [];
        const num = (v: unknown) => (typeof v === "number" ? v : 0);
        // names a net found with no company-master row: dropped, never guessed (#11), counted (#9).
        // Expected on most runs, so they ride the quiet summary and never make the strip loud (WB#3).
        const unbound: [string, number][] = [
          ["filing search", num(r.efts_unbound_count)],
          ["SPAC radar", num(r.spac_unbound_count)],
          ["fund radar", num(r.fund_unbound_count)],
        ];
        const unboundTotal = unbound.reduce((s, [, n]) => s + n, 0);
        const failedNets = Array.isArray(r.failed_nets) ? (r.failed_nets as string[]) : [];
        const etfUnread = Array.isArray(r.etf_unread) ? (r.etf_unread as string[]) : [];
        const corpusNoId = num(r.corpus_no_id_count);
        const etfNameless = num(r.etf_nameless_count);
        // Tier 1 and 2 names whose SEC company details the run asked for and could not read, or never asked for
        // (past its limit): each keeps its place, on what was already stored (#9)
        const lines = (v: unknown) => (Array.isArray(v) ? (v as string[]) : []);
        const enrichAttempted = num(r.enrich_attempted);
        const enrichUnread = lines(r.enrich_unread);
        const enrichSkipped = lines(r.enrich_skipped);
        const etfLookupFailed = lines(r.etf_lookup_failed);
        // tail-sweep lines outside the list format: each is a row, so the count is quiet (WB#3)
        const tailUnbulleted = num(r.tail_unbulleted_count);
        const tailUnbulletedLines = lines(r.tail_unbulleted_lines);
        // older saved runs only: there, such a line was in no row of the run (#9)
        const tailLeftOut = num(r.tail_left_out_count);
        const tailLeftOutLines = lines(r.tail_left_out_lines);
        const textUnread = num(r.business_text_unread);
        // names that qualified for the model and fell past its limit: kept, in Not LLM-screened (#9)
        const groundingSkipped = num(r.grounding_skipped_count);
        // matching fund launches with no symbol yet: expected, so quiet (WB#3)
        const fundNoSymbol = num(r.fund_no_symbol_count);
        const runNotSaved = r.run_not_saved === true;
        const hasGap =
          enrichUnread.length > 0 ||
          enrichSkipped.length > 0 ||
          etfLookupFailed.length > 0 ||
          tailLeftOut > 0 ||
          textUnread > 0 ||
          groundingSkipped > 0 ||
          runNotSaved ||
          failedNets.length > 0 ||
          etfUnread.length > 0 ||
          corpusNoId > 0 ||
          etfNameless > 0 ||
          cappedTerms.length > 0 ||
          emptyTerms.length > 0 ||
          failedTerms.length > 0 ||
          tailStatus === "failed" ||
          tailStatus === "truncated" ||
          tailStatus === "busy" ||
          tailUnparsed > 0 ||
          groundingShort ||
          (pagesOk !== null && pagesAttempted !== null && pagesOk < pagesAttempted);
        const summaryParts: string[] = [];
        if (pagesOk !== null && pagesAttempted !== null) {
          summaryParts.push(`${pagesOk}/${pagesAttempted} EFTS pages`);
        }
        if (groundedCount !== null) {
          summaryParts.push(
            groundingAttempted !== null
              ? `${groundedCount} of ${groundingAttempted} LLM-screened`
              : `${groundedCount} LLM-screened`,
          );
        }
        if (enrichAttempted > 0) {
          summaryParts.push(`company details read for ${num(r.enrich_fetched)} of ${enrichAttempted} names`);
        }
        if (tailStatus) {
          summaryParts.push(`tail-sweep ${tailStatus}`);
        }
        if (unboundTotal > 0) {
          summaryParts.push(
            `${unboundTotal} not in the company master, left out (${unbound
              .filter(([, n]) => n > 0)
              .map(([src, n]) => `${src} ${n}`)
              .join(", ")})`,
          );
        }
        if (fundNoSymbol > 0) {
          summaryParts.push(
            `${fundNoSymbol} matching fund launch${fundNoSymbol === 1 ? "" : "es"} with no symbol yet, left out`,
          );
        }
        if (tailUnbulleted > 0) {
          summaryParts.push(
            `${tailUnbulleted} tail-sweep line${tailUnbulleted === 1 ? "" : "s"} outside the list format, each kept as a row`,
          );
        }
        if (!hasGap && summaryParts.length === 0) return null;
        return (
          <div
            className={`bs-job-strip${hasGap ? " warn" : " quiet"}`}
            data-testid="discovery-honesty-strip"
          >
            <span className="bs-job-stage">
              {hasGap ? "⚠ Discovery gaps" : "Last discovery"}
            </span>
            <span className="bs-job-detail" title={tailUnbulletedLines.join("\n") || undefined}>
              {summaryParts.join(" · ")}
              {cappedTerms.length > 0 && (
                <> · <strong>Capped ({cappedTerms.length}):</strong> {cappedTerms.join(", ")}</>
              )}
              {emptyTerms.length > 0 && (
                <> · <strong>0-hit ({emptyTerms.length}):</strong> {emptyTerms.join(", ")}</>
              )}
              {failedTerms.length > 0 && (
                <> · <strong>Failed ({failedTerms.length}):</strong> {failedTerms.join(", ")}</>
              )}
              {tailStatus === "failed" && (
                <> · <strong>Tail-sweep failed</strong></>
              )}
              {tailStatus === "truncated" && (
                <>
                  {" · "}
                  <strong>Tail-sweep cut off at the token limit; some names may be missing</strong>
                </>
              )}
              {tailStatus === "busy" && (
                <>
                  {" · "}
                  <strong>Tail-sweep not run: another discovery for this card was sweeping; run again</strong>
                </>
              )}
              {groundingShort && (
                <>
                  {" · "}
                  <strong>
                    {(groundingAttempted ?? 0) - (groundedCount ?? 0)} names not screened (a model batch
                    failed; they sit under Not LLM-screened)
                  </strong>
                </>
              )}
              {groundingSkipped > 0 && (
                <>
                  {" · "}
                  <strong>
                    {groundingSkipped} name{groundingSkipped === 1 ? "" : "s"} past the screening limit, not
                    screened
                  </strong>{" "}
                  (kept under Not LLM-screened)
                </>
              )}
              {tailUnparsed > 0 && (
                <>
                  {" · "}
                  <strong title={tailUnparsedLines.join("\n")}>
                    {tailUnparsed} tail-sweep line{tailUnparsed === 1 ? "" : "s"} not read
                  </strong>{" "}
                  (kept under Unresolved)
                </>
              )}
              {tailLeftOut > 0 && (
                <>
                  {" · "}
                  <strong>
                    {tailLeftOut} tail-sweep line{tailLeftOut === 1 ? "" : "s"} naming a company outside the
                    list, left out
                  </strong>{" "}
                  ({tailLeftOutLines.join("; ")}
                  {tailLeftOut > tailLeftOutLines.length &&
                    `; and ${tailLeftOut - tailLeftOutLines.length} more`}
                  )
                </>
              )}
              {textUnread > 0 && (
                <>
                  {" · "}
                  <strong>
                    Stored business text could not be read for {textUnread} name{textUnread === 1 ? "" : "s"}
                  </strong>{" "}
                  (screened without it)
                </>
              )}
              {runNotSaved && (
                <>
                  {" · "}
                  <strong>This run was not saved, so it will not be under past runs</strong>
                </>
              )}
              {failedNets.length > 0 && (
                <>
                  {" · "}
                  <strong>
                    Search failed: {failedNets.join(", ")}; names it would have found may be missing
                  </strong>
                </>
              )}
              {etfUnread.length > 0 && (
                <>
                  {" · "}
                  <strong title={etfUnread.join("\n")}>
                    {etfUnread.length} attached ETF{etfUnread.length === 1 ? "" : "s"} not read, or read
                    from what may be an older filing
                  </strong>{" "}
                  ({etfUnread.join("; ")})
                </>
              )}
              {etfLookupFailed.length > 0 && (
                <>
                  {" · "}
                  <strong>Fund holdings with no ticker looked up</strong> ({etfLookupFailed.join("; ")}; kept
                  under Unresolved)
                </>
              )}
              {enrichUnread.length > 0 && (
                <>
                  {" · "}
                  <strong title={enrichUnread.join("\n")}>
                    {enrichUnread.length} name{enrichUnread.length === 1 ? "" : "s"} whose company details
                    could not be read
                  </strong>{" "}
                  (kept, tiered on what was stored)
                </>
              )}
              {enrichSkipped.length > 0 && (
                <>
                  {" · "}
                  <strong title={enrichSkipped.join("\n")}>
                    {enrichSkipped.length} name{enrichSkipped.length === 1 ? "" : "s"} whose company details
                    were not looked up
                  </strong>{" "}
                  (kept, tiered on what was stored)
                </>
              )}
              {corpusNoId > 0 && (
                <>
                  {" · "}
                  <strong>
                    {corpusNoId} business-text hit{corpusNoId === 1 ? "" : "s"} with no company id, left out
                  </strong>
                </>
              )}
              {etfNameless > 0 && (
                <>
                  {" · "}
                  <strong>
                    {etfNameless} fund holding{etfNameless === 1 ? "" : "s"} with no name, left out
                  </strong>
                </>
              )}
            </span>
          </div>
        );
      })()}

      {/* Gardener quiet feedback */}
      {gardenerNote && (
        <div
          className={`bs-job-strip${gardenerNote.finished ? "" : " warn"}`}
          data-testid="gardener-result"
        >
          <span className="bs-job-stage">
            {gardenerNote.finished ? "Gardener check" : "Gardener check did not finish"}
          </span>
          <span className="bs-job-detail">
            {gardenerNote.summary ||
              `${gardenerNote.entrants_written} entrants · ${gardenerNote.radar_matches_written} radar · ${gardenerNote.lifecycle_alerts_written} lifecycle alerts · ${gardenerNote.mention_drops_written} mention drops`}
          </span>
          <button
            type="button"
            className="bs-btn ghost sm"
            style={{ marginLeft: "auto" }}
            onClick={() => setGardenerNote(null)}
          >
            Dismiss
          </button>
          {gardenerNote.not_checked.length > 0 && (
            <ul className="bs-job-detail" style={{ flexBasis: "100%", margin: 0, paddingLeft: 18 }}>
              {gardenerNote.not_checked.map((s) => (
                <li key={s}>{s}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* New companies whose data load did not start */}
      {loadWaitNote && (
        <div className="bs-job-strip quiet" data-testid="load-wait">
          <span className="bs-job-stage">Data not loading yet</span>
          <span className="bs-job-detail">{loadWaitNote}</span>
          <button
            type="button"
            className="bs-btn ghost sm"
            style={{ marginLeft: "auto" }}
            onClick={() => setLoadWaitNote(null)}
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Loaded past run quiet confirmation */}
      {loadRunNote && (
        <div className="bs-job-strip" data-testid="load-run-result">
          <span className="bs-job-stage">Past run loaded</span>
          <span className="bs-job-detail">
            Loaded {loadRunNote.loaded_count} of {loadRunNote.row_count} names from past run (
            {loadRunNote.format} ·{" "}
            {loadRunNote.mode === "merge" ? "merged" : "replaced inbox"}
            {loadRunNote.skipped_decided_count > 0
              ? ` · ${loadRunNote.skipped_decided_count} decided kept`
              : ""}
            ){leftOutText(loadRunNote.left_out) && ` · ${leftOutText(loadRunNote.left_out)}`}
          </span>
          <button
            type="button"
            className="bs-btn ghost sm"
            style={{ marginLeft: "auto" }}
            onClick={() => setLoadRunNote(null)}
          >
            Dismiss
          </button>
        </div>
      )}

      {(startDiscovery.isError ||
        loadRun.isError ||
        transitionMut.isError ||
        bulkTransition.isError ||
        gardenerCheck.isError ||
        mutateLinks.isError ||
        spinOut.isError) && (
        <ErrorToast>
          Action error —{" "}
          {errText(
            startDiscovery.error ??
              loadRun.error ??
              transitionMut.error ??
              bulkTransition.error ??
              gardenerCheck.error ??
              mutateLinks.error ??
              spinOut.error,
          )}
          .
        </ErrorToast>
      )}

      {/* 4 Sub-Tabs */}
      <div className="bs-tabs" role="tablist" aria-label="Build Studio views">
        <button
          type="button"
          role="tab"
          aria-selected={tab === "inbox"}
          className={`bs-tab${tab === "inbox" ? " on" : ""}`}
          onClick={() => setTab("inbox")}
        >
          Inbox
          <span className={`bs-tab-ct${counts.inbox_unseen > 0 ? " unseen" : ""}`}>
            {counts.inbox}
          </span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "chain"}
          className={`bs-tab${tab === "chain" ? " on" : ""}`}
          onClick={() => setTab("chain")}
        >
          Chain &amp; Basket
          <span className="bs-tab-ct">{counts.voting + counts.silent}</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "exposure"}
          className={`bs-tab${tab === "exposure" ? " on" : ""}`}
          onClick={() => setTab("exposure")}
        >
          Exposure
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "terms"}
          className={`bs-tab${tab === "terms" ? " on" : ""}`}
          onClick={() => setTab("terms")}
        >
          Terms &amp; Spine
          <span className="bs-tab-ct">{(studio.terms ?? []).length}</span>
        </button>
      </div>

      {/* Main 2-Column Body: Studio Left + Persistent Inspector Rail Right */}
      <div className="bs-grid">
        <div className="bs-main">
          {/* === TAB 1: INBOX (3-TIER EVIDENCE FUNNEL) === */}
          {tab === "inbox" && (
            <>
              {(counts.inbox_unseen > 0 || (!runsQ.isLoading && !runsQ.isError && savedRuns.length > 0)) && (
                <div className="bs-inbox-toolbar">
                  {!runsQ.isLoading && !runsQ.isError && savedRuns.length > 0 ? (
                    <div className="bs-runs-picker" data-testid="past-runs-picker">
                      <span className="bs-tier-sub">Load a past run:</span>
                      <select
                        className="bs-select"
                        aria-label="Saved discovery runs"
                        value={chosenRunId}
                        disabled={discovering || loadRun.isPending}
                        onChange={(e) => setSelectedRunId(e.target.value)}
                      >
                        {savedRuns.map((r) => (
                          <option key={r.run_id} value={r.run_id} disabled={r.format === "unreadable"}>
                            {formatRunLabel(r)}
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        className="bs-btn ghost sm"
                        disabled={!chosenRunId || discovering || loadRun.isPending}
                        onClick={handleClickLoadRun}
                      >
                        {loadRun.isPending ? "Loading…" : "↺ Load run"}
                      </button>
                    </div>
                  ) : (
                    <div />
                  )}
                  {counts.inbox_unseen > 0 && (
                    <button
                      type="button"
                      className="bs-btn ghost sm"
                      disabled={markSeen.isPending}
                      onClick={() => markSeen.mutate({})}
                    >
                      Mark {counts.inbox_unseen} unseen as read
                    </button>
                  )}
                </div>
              )}

              {/* Active Basket Alerts — lifecycle / mention-drop items surfaced directly in Inbox */}
              {activeAlertsList.length > 0 && (
                <section className="bs-tier" data-testid="inbox-basket-alerts">
                  <div className="bs-tier-head">
                    <button
                      type="button"
                      className="bs-tier-toggle"
                      onClick={() => setAlertsOpen((v) => !v)}
                    >
                      {alertsOpen ? "▾" : "▸"} Active Basket Alerts ({activeAlertsList.length})
                    </button>
                    <span className="bs-tier-sub">
                      Existing basket members with recent bankruptcy, delisting, M&amp;A, or 10-K mention-drop signals
                    </span>
                  </div>
                  {alertsOpen && (
                    <div className="bs-cand-list">
                      {activeAlertsList.map((c) => {
                        const sel = selectedCandidate?.id === c.id;
                        const alert = c.lifecycle_alert;
                        return (
                          <div
                            key={c.id}
                            className={`bs-cand-row${sel ? " sel" : ""}`}
                            data-testid={`alert-row-${c.ticker ?? c.id}`}
                            onClick={() => setSelectedCandidateId(c.id)}
                          >
                            <div>
                              <div className="bs-tk">{c.ticker || "—"}</div>
                              <span className="bs-chip">
                                {c.state === "voting" ? "Voting" : "Silent"}
                              </span>
                            </div>

                            <div style={{ minWidth: 0 }}>
                              <div className="bs-co">{c.company_name || "Unknown company"}</div>
                              <div className="bs-fit-line">
                                {alert
                                  ? [alert.form, alert.filed, alert.detail]
                                      .filter(Boolean)
                                      .join(" · ")
                                  : "Mention dropped in latest annual filing — review thesis fit."}
                              </div>
                            </div>

                            <div className="bs-chips">
                              {alert && (
                                <span className="bs-chip danger" title={alert.detail ?? alert.event_kind}>
                                  ⚠ {alert.event_kind.replace(/_/g, " ")}
                                </span>
                              )}
                              {c.mention_drop && (
                                <span className="bs-chip warn">○ Mention dropped</span>
                              )}
                              {(c.segments ?? []).slice(0, 2).map((seg) => (
                                <span key={seg} className="bs-chip link">
                                  {seg}
                                </span>
                              ))}
                            </div>

                            <div className="bs-row-acts" onClick={(e) => e.stopPropagation()}>
                              {alert && c.security_id && (
                                <button
                                  type="button"
                                  className="bs-btn danger sm"
                                  disabled={transitionMut.isPending}
                                  onClick={() =>
                                    handleTransition(
                                      c.id,
                                      {
                                        target_state: "retired",
                                        reason: alert.event_kind,
                                        retired_source_ref: alert.source_ref ?? null,
                                      },
                                      makeUndoMeta(c),
                                    )
                                  }
                                >
                                  Retire
                                </button>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </section>
              )}

              {/* Tier 1A — Core Pure-Plays */}
              <section className="bs-tier" data-testid="inbox-tier-1a">
                <div className="bs-tier-head">
                  <button
                    type="button"
                    className="bs-tier-toggle"
                    onClick={() => setTier1aOpen((v) => !v)}
                  >
                    {tier1aOpen ? "▾" : "▸"} Tier 1A — Core Pure-Plays ({inbox1a.length})
                  </button>
                  <span className="bs-tier-sub">
                    Item 1 / Segment, ≥2 SIGNAL op hits, or 2+ nets · LLM agrees · &lt;$25B
                  </span>
                  <div className="bs-tier-actions">
                    {tier1aGrounded.length > 0 && (
                      <button
                        type="button"
                        className="bs-btn pos sm"
                        disabled={bulkTransition.isPending}
                        onClick={() =>
                          bulkTransition.mutate({
                            candidate_ids: tier1aGrounded.map((c) => c.id),
                            target_state: "voting",
                            route_etfs_to_etfs_rail: true,
                          })
                        }
                      >
                        ✓ Accept all Tier 1A ({tier1aGrounded.length})
                      </button>
                    )}
                  </div>
                </div>
                {tier1aOpen && (
                  <>
                    <div className="bs-cand-list">
                      {inbox1a.length === 0 ? (
                        <div className="bs-rail-empty">No Tier 1A pure-play candidates in Inbox.</div>
                      ) : tier1aGrounded.length === 0 ? (
                        <div className="bs-rail-empty">
                          No LLM-screened Tier 1A candidates — see Not LLM-screened below.
                        </div>
                      ) : (
                        tier1aGrounded.map((c) => renderInboxRow(c))
                      )}
                    </div>
                    {renderUnscreened(
                      tier1aUngrounded,
                      tier1aUngroundedOpen,
                      setTier1aUngroundedOpen,
                      "inbox-tier-1a-ungrounded",
                    )}
                  </>
                )}
              </section>

              {/* Tier 1B — Large-Cap / Context Proxies (>=$25B) */}
              {inbox1b.length > 0 && (
                <section className="bs-tier" data-testid="inbox-tier-1b">
                  <div className="bs-tier-head">
                    <button
                      type="button"
                      className="bs-tier-toggle"
                      onClick={() => setTier1bOpen((v) => !v)}
                    >
                      {tier1bOpen ? "▾" : "▸"} Tier 1B — Large-Cap / Context Proxies ({inbox1b.length})
                    </button>
                    <span className="bs-tier-sub">
                      Strong filing/ETF match · LLM agrees · ≥$25B market cap
                    </span>
                    <div className="bs-tier-actions">
                      {tier1bGrounded.length > 0 && (
                        <>
                          <button
                            type="button"
                            className="bs-btn pos sm"
                            disabled={bulkTransition.isPending}
                            onClick={() =>
                              bulkTransition.mutate({
                                candidate_ids: tier1bGrounded.map((c) => c.id),
                                target_state: "voting",
                                route_etfs_to_etfs_rail: true,
                              })
                            }
                          >
                            ✓ Accept all ({tier1bGrounded.length})
                          </button>
                          <button
                            type="button"
                            className="bs-btn sm"
                            disabled={bulkTransition.isPending}
                            onClick={() =>
                              bulkTransition.mutate({
                                candidate_ids: tier1bGrounded.map((c) => c.id),
                                target_state: "silent",
                                segments: [CONTEXT],
                                route_etfs_to_etfs_rail: true,
                              })
                            }
                          >
                            → Context all ({tier1bGrounded.length})
                          </button>
                        </>
                      )}
                    </div>
                  </div>
                  {tier1bOpen && (
                    <>
                      <div className="bs-cand-list">
                        {tier1bGrounded.length === 0 ? (
                          <div className="bs-rail-empty">
                            No LLM-screened Tier 1B candidates — see Not LLM-screened below.
                          </div>
                        ) : (
                          tier1bGrounded.map((c) => renderInboxRow(c))
                        )}
                      </div>
                      {renderUnscreened(
                        tier1bUngrounded,
                        tier1bUngroundedOpen,
                        setTier1bUngroundedOpen,
                        "inbox-tier-1b-ungrounded",
                      )}
                    </>
                  )}
                </section>
              )}

              {/* Tier 2A — Verify: Broad & Early-Signal Winners */}
              <section className="bs-tier" data-testid="inbox-tier-2a">
                <div className="bs-tier-head">
                  <button
                    type="button"
                    className="bs-tier-toggle"
                    onClick={() => setTier2aOpen((v) => !v)}
                  >
                    {tier2aOpen ? "▾" : "▸"} Tier 2A — Verify: Broad &amp; Early-Signal Winners (
                    {tier2aGrounded.length}
                    {tier2aUngrounded.length > 0 ? ` · +${tier2aUngrounded.length} unscreened` : ""})
                  </button>
                  <span className="bs-tier-sub">
                    Broad-only, 1 Signal hit, ETF-only, IPO, SPAC DA, or tail-sweep · LLM agrees
                  </span>
                  <div className="bs-tier-actions">
                    {tier2aGrounded.length > 0 && (
                      <>
                        <button
                          type="button"
                          className="bs-btn pos sm"
                          disabled={bulkTransition.isPending}
                          onClick={() =>
                            bulkTransition.mutate({
                              candidate_ids: tier2aGrounded.map((c) => c.id),
                              target_state: "voting",
                              route_etfs_to_etfs_rail: true,
                            })
                          }
                        >
                          ✓ Accept all ({tier2aGrounded.length})
                        </button>
                        <button
                          type="button"
                          className="bs-btn sm"
                          disabled={bulkTransition.isPending}
                          onClick={() =>
                            bulkTransition.mutate({
                              candidate_ids: tier2aGrounded.map((c) => c.id),
                              target_state: "silent",
                              segments: [CONTEXT],
                              route_etfs_to_etfs_rail: true,
                            })
                          }
                        >
                          → Context all
                        </button>
                        <button
                          type="button"
                          className="bs-btn ghost sm"
                          disabled={bulkTransition.isPending}
                          onClick={() =>
                            bulkTransition.mutate({
                              candidate_ids: tier2aGrounded.map((c) => c.id),
                              target_state: "excluded",
                              reason: "tier2a_excluded",
                              route_etfs_to_etfs_rail: false,
                            })
                          }
                        >
                          Exclude all
                        </button>
                      </>
                    )}
                  </div>
                </div>
                {tier2aOpen && (
                  <>
                    <div className="bs-cand-list">
                      {tier2aGrounded.length === 0 && tier2aUngrounded.length === 0 ? (
                        <div className="bs-rail-empty">No Tier 2A candidates to verify.</div>
                      ) : tier2aGrounded.length === 0 ? (
                        <div className="bs-rail-empty">
                          No LLM-screened Tier 2A candidates — see overflow below.
                        </div>
                      ) : (
                        tier2aGrounded.map((c) => renderInboxRow(c))
                      )}
                    </div>
                    {tier2aUngrounded.length > 0 && (
                      <div className="bs-subdrawer" data-testid="inbox-tier-2a-ungrounded">
                        <div className="bs-subdrawer-head">
                          <button
                            type="button"
                            className="bs-tier-toggle"
                            onClick={() => setTier2aUngroundedOpen((v) => !v)}
                          >
                            {tier2aUngroundedOpen ? "▾" : "▸"} Not LLM-screened (
                            {tier2aUngrounded.length})
                          </button>
                          <span className="bs-tier-sub">
                            Overflow past grounding cap — not yet vetted by Claude
                          </span>
                          <div className="bs-tier-actions">
                            <button
                              type="button"
                              className="bs-btn ghost sm"
                              disabled={bulkTransition.isPending}
                              onClick={() =>
                                bulkTransition.mutate({
                                  candidate_ids: tier2aUngrounded.map((c) => c.id),
                                  target_state: "excluded",
                                  reason: "tier2a_unscreened",
                                  route_etfs_to_etfs_rail: false,
                                })
                              }
                            >
                              Exclude all unscreened
                            </button>
                          </div>
                        </div>
                        {tier2aUngroundedOpen && (
                          <div className="bs-cand-list">
                            {tier2aUngrounded.map((c) => renderInboxRow(c))}
                          </div>
                        )}
                      </div>
                    )}
                  </>
                )}
              </section>

              {/* Tier 2B — Conflict: Signal Hit, LLM Disagrees */}
              {inbox2b.length > 0 && (
                <section className="bs-tier" data-testid="inbox-tier-2b">
                  <div className="bs-tier-head">
                    <button
                      type="button"
                      className="bs-tier-toggle"
                      onClick={() => setTier2bOpen((v) => !v)}
                    >
                      {tier2bOpen ? "▾" : "▸"} Tier 2B — Conflict: Signal Hit, LLM Disagrees ({inbox2b.length})
                    </button>
                    <span className="bs-tier-sub">
                      Strong filing/ETF match flagged off-thesis · quick stealth-pivot audit
                    </span>
                    <div className="bs-tier-actions">
                      <button
                        type="button"
                        className="bs-btn sm"
                        disabled={bulkTransition.isPending}
                        onClick={() =>
                          bulkTransition.mutate({
                            candidate_ids: inbox2b.map((c) => c.id),
                            target_state: "silent",
                            segments: [CONTEXT],
                            route_etfs_to_etfs_rail: true,
                          })
                        }
                      >
                        → Context all
                      </button>
                      <button
                        type="button"
                        className="bs-btn ghost sm"
                        disabled={bulkTransition.isPending}
                        onClick={() =>
                          bulkTransition.mutate({
                            candidate_ids: inbox2b.map((c) => c.id),
                            target_state: "excluded",
                            reason: "off_thesis_conflict",
                            route_etfs_to_etfs_rail: false,
                          })
                        }
                      >
                        Exclude all ({inbox2b.length})
                      </button>
                    </div>
                  </div>
                  {tier2bOpen && (
                    <div className="bs-cand-list">
                      {inbox2b.map((c) => renderInboxRow(c))}
                    </div>
                  )}
                </section>
              )}

              {/* Tier 3A — ETFs & Funds */}
              {inbox3a.length > 0 && (
                <section className="bs-tier" data-testid="inbox-tier-3a">
                  <div className="bs-tier-head">
                    <button
                      type="button"
                      className="bs-tier-toggle"
                      onClick={() => setTier3aOpen((v) => !v)}
                    >
                      {tier3aOpen ? "▾" : "▸"} Tier 3A — ETFs &amp; Funds ({inbox3a.length})
                    </button>
                    <span className="bs-tier-sub">Thematic funds routed to silent ETFs rail</span>
                    <div className="bs-tier-actions">
                      <button
                        type="button"
                        className="bs-btn sm"
                        disabled={bulkTransition.isPending}
                        onClick={() =>
                          bulkTransition.mutate({
                            candidate_ids: inbox3a.map((c) => c.id),
                            target_state: "silent",
                            segments: [ETFS],
                            route_etfs_to_etfs_rail: true,
                          })
                        }
                      >
                        → Move all to ETFs ({inbox3a.length})
                      </button>
                      <button
                        type="button"
                        className="bs-btn ghost sm"
                        disabled={bulkTransition.isPending}
                        onClick={() =>
                          bulkTransition.mutate({
                            candidate_ids: inbox3a.map((c) => c.id),
                            target_state: "excluded",
                            reason: "etf_excluded",
                            route_etfs_to_etfs_rail: false,
                          })
                        }
                      >
                        Exclude all
                      </button>
                    </div>
                  </div>
                  {tier3aOpen && (
                    <div className="bs-cand-list">
                      {inbox3a.map((c) => renderInboxRow(c))}
                    </div>
                  )}
                </section>
              )}

              {/* Tier 3B — Shells, Stale & Uninvestable */}
              {inbox3b.length > 0 && (
                <section className="bs-tier" data-testid="inbox-tier-3b">
                  <div className="bs-tier-head">
                    <button
                      type="button"
                      className="bs-tier-toggle"
                      onClick={() => setTier3bOpen((v) => !v)}
                    >
                      {tier3bOpen ? "▾" : "▸"} Tier 3B — Shells, Stale &amp; Uninvestable ({inbox3b.length})
                    </button>
                    <span className="bs-tier-sub">
                      SPAC shells (no DA), inactive/delisted, no-ticker, or &gt;24m stale mentions
                    </span>
                    <div className="bs-tier-actions">
                      <button
                        type="button"
                        className="bs-btn ghost sm"
                        disabled={bulkTransition.isPending}
                        onClick={() =>
                          bulkTransition.mutate({
                            candidate_ids: inbox3b.map((c) => c.id),
                            target_state: "excluded",
                            reason: "shell_stale_inactive",
                            route_etfs_to_etfs_rail: false,
                          })
                        }
                      >
                        Exclude all ({inbox3b.length})
                      </button>
                    </div>
                  </div>
                  {tier3bOpen && (
                    <div className="bs-cand-list">
                      {inbox3b.map((c) => renderInboxRow(c))}
                    </div>
                  )}
                </section>
              )}

              {/* Tier 3C — Noise & Collisions (collapsed by default) */}
              <section className="bs-tier" data-testid="inbox-tier-3c">
                <div className="bs-tier-head">
                  <button
                    type="button"
                    className="bs-tier-toggle"
                    onClick={() => setTier3cOpen((v) => !v)}
                  >
                    {tier3cOpen ? "▾" : "▸"} Tier 3C — Noise &amp; Collisions ({inbox3c.length})
                  </button>
                  <span className="bs-tier-sub">
                    Broad-only off-thesis, 424B2/boilerplate, and acronym/trust collisions — nothing dropped
                  </span>
                  <div className="bs-tier-actions">
                    {inbox3c.length > 0 && (
                      <button
                        type="button"
                        className="bs-btn ghost sm"
                        disabled={bulkTransition.isPending}
                        onClick={() =>
                          bulkTransition.mutate({
                            candidate_ids: inbox3c.map((c) => c.id),
                            target_state: "excluded",
                            reason: "tier3_noise",
                            route_etfs_to_etfs_rail: false,
                          })
                        }
                      >
                        Exclude all ({inbox3c.length})
                      </button>
                    )}
                  </div>
                </div>
                {tier3cOpen && (
                  <div className="bs-cand-list">
                    {inbox3c.length === 0 ? (
                      <div className="bs-rail-empty">No Tier 3C noise candidates.</div>
                    ) : (
                      inbox3c.map((c) => renderInboxRow(c))
                    )}
                  </div>
                )}
              </section>

              {/* Collapsed Excluded (N), Retired (N), Unresolved (N) Drawers (WB#2) */}
              <section className="bs-tier" data-testid="drawer-excluded">
                <div className="bs-tier-head">
                  <button
                    type="button"
                    className="bs-tier-toggle"
                    onClick={() => setExcludedOpen((v) => !v)}
                  >
                    {excludedOpen ? "▾" : "▸"} Excluded ({excludedList.length})
                  </button>
                  <span className="bs-tier-sub">Visible, reversible in one click</span>
                </div>
                {excludedOpen && (
                  <div className="bs-cand-list">
                    {excludedList.length === 0 ? (
                      <div className="bs-rail-empty">No excluded candidates.</div>
                    ) : (
                      excludedList.map((c) => renderInboxRow(c, { restoreOnly: true }))
                    )}
                  </div>
                )}
              </section>

              <section className="bs-tier" data-testid="drawer-retired">
                <div className="bs-tier-head">
                  <button
                    type="button"
                    className="bs-tier-toggle"
                    onClick={() => setRetiredOpen((v) => !v)}
                  >
                    {retiredOpen ? "▾" : "▸"} Retired ({retiredList.length})
                  </button>
                  <span className="bs-tier-sub">
                    Delisted / acquired / bankrupt — historical snapshots preserved
                  </span>
                </div>
                {retiredOpen && (
                  <div className="bs-cand-list">
                    {retiredList.length === 0 ? (
                      <div className="bs-rail-empty">No retired members.</div>
                    ) : (
                      retiredList.map((c) => renderInboxRow(c, { restoreOnly: true }))
                    )}
                  </div>
                )}
              </section>

              {unresolvedList.length > 0 && (
                <section className="bs-tier" data-testid="drawer-unresolved">
                  <div className="bs-tier-head">
                    <button
                      type="button"
                      className="bs-tier-toggle"
                      onClick={() => setUnresolvedOpen((v) => !v)}
                    >
                      {unresolvedOpen ? "▾" : "▸"} Unresolved ({unresolvedList.length})
                    </button>
                    <span className="bs-tier-sub">Not yet in security master (never guessed)</span>
                  </div>
                  {unresolvedOpen && (
                    <div className="bs-cand-list">
                      {unresolvedList.map((c) => renderInboxRow(c))}
                    </div>
                  )}
                </section>
              )}

              {/* Keyboard shortcut legend */}
              <div className="bs-keybar" data-testid="keyboard-legend">
                <span>
                  <kbd>j</kbd>/<kbd>k</kbd> next/prev
                </span>
                <span>
                  <kbd>a</kbd> accept voting
                </span>
                <span>
                  <kbd>c</kbd> context
                </span>
                <span>
                  <kbd>b</kbd> bench
                </span>
                <span>
                  <kbd>x</kbd> exclude
                </span>
                <span>
                  <kbd>s</kbd> sign off
                </span>
                <span>
                  <kbd>z</kbd> undo
                </span>
                {undoStack.length > 0 && (
                  <button
                    type="button"
                    className="bs-btn sm"
                    style={{ marginLeft: "auto" }}
                    onClick={handleUndo}
                  >
                    ↶ Undo last ({undoStack.length})
                  </button>
                )}
              </div>
            </>
          )}

          {/* === TAB 2: CHAIN & BASKET === */}
          {tab === "chain" && (
            <>
              {/* Visual Value-Chain Flow Strip */}
              <div className="bs-chain-strip" data-testid="value-chain-strip">
                {realLinks.map((seg, idx) => {
                  const ct = countInLink(seg.label);
                  const thin = ct < 2;
                  const on = segmentFilter === seg.label;
                  return (
                    <div
                      key={seg.label}
                      className={`bs-link-card${on ? " on" : ""}${thin ? " thin" : ""}`}
                    >
                      <div className="bs-link-top">
                        {renamingLink === seg.label ? (
                          <div style={{ display: "flex", gap: 4, flex: 1 }}>
                            <input
                              className="bs-input"
                              style={{ padding: "2px 6px", fontSize: 11, flex: 1 }}
                              aria-label={`Rename link ${seg.label}`}
                              maxLength={LIMITS.line}
                              value={renameDraft}
                              onChange={(e) => setRenameDraft(e.target.value)}
                            />
                            <button
                              type="button"
                              className="bs-btn sm"
                              onClick={async () => {
                                const nextLabel = renameDraft.trim();
                                if (!nextLabel) {
                                  setRenamingLink(null);
                                  return;
                                }
                                try {
                                  await mutateLinks.mutateAsync({
                                    action: "rename",
                                    label: seg.label,
                                    new_label: nextLabel,
                                  });
                                  if (segmentFilter === seg.label) {
                                    setSegmentFilter(nextLabel);
                                  }
                                  setRenamingLink(null);
                                } catch {
                                  // Error surfaced via mutateLinks.error; keep draft open.
                                }
                              }}
                            >
                              Save
                            </button>
                          </div>
                        ) : (
                          <button
                            type="button"
                            className="bs-link-lbl"
                            onClick={() => setSegmentFilter(on ? null : seg.label)}
                          >
                            {seg.label}
                          </button>
                        )}
                        <div style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                          {thin && (
                            <span
                              className="bs-chip warn"
                              title="Fewer than 2 companies in this value-chain link — run Discover for link to fill coverage"
                            >
                              Thin link (&lt;2)
                            </span>
                          )}
                          <span className="bs-link-ct">{ct}</span>
                        </div>
                      </div>
                      {seg.descriptor && <div className="bs-link-desc">{seg.descriptor}</div>}

                      <div className="bs-link-tools">
                        <button
                          type="button"
                          className={`bs-btn sm ${thin ? "warn" : "ghost"}`}
                          disabled={discovering}
                          onClick={() => triggerDiscover(seg.label)}
                        >
                          Discover for link
                        </button>
                        <button
                          type="button"
                          className="bs-btn ghost sm"
                          onClick={() => {
                            setSpinOutTarget(seg.label);
                            setSpinOutName(`${thesis.name}: ${seg.label}`);
                            setSpinOutPlaybookName(
                              studio.playbooks?.[0]?.name ?? `${thesis.name} Playbook`,
                            );
                          }}
                        >
                          Spin out →
                        </button>
                        <button
                          type="button"
                          className="bs-btn ghost sm"
                          title="Rename link"
                          onClick={() => {
                            setRenamingLink(seg.label);
                            setRenameDraft(seg.label);
                          }}
                        >
                          ✎
                        </button>
                        {idx > 0 && (
                          <button
                            type="button"
                            className="bs-btn ghost sm"
                            aria-label={`Move ${seg.label} left`}
                            onClick={() => {
                              const labels = realLinks.map((l) => l.label);
                              [labels[idx - 1], labels[idx]] = [labels[idx], labels[idx - 1]];
                              mutateLinks.mutate({ action: "reorder", order: labels });
                            }}
                          >
                            ←
                          </button>
                        )}
                        {idx < realLinks.length - 1 && (
                          <button
                            type="button"
                            className="bs-btn ghost sm"
                            aria-label={`Move ${seg.label} right`}
                            onClick={() => {
                              const labels = realLinks.map((l) => l.label);
                              [labels[idx], labels[idx + 1]] = [labels[idx + 1], labels[idx]];
                              mutateLinks.mutate({ action: "reorder", order: labels });
                            }}
                          >
                            →
                          </button>
                        )}
                        <button
                          type="button"
                          className="bs-btn ghost sm"
                          aria-label={`Remove ${seg.label}`}
                          onClick={() => {
                            if (segmentFilter === seg.label) setSegmentFilter(null);
                            mutateLinks.mutate({ action: "remove", label: seg.label });
                          }}
                        >
                          ✕
                        </button>
                      </div>
                    </div>
                  );
                })}

                {/* Discovered unsorted floor */}
                {countInLink(DISCOVERED) > 0 && (
                  <div className={`bs-link-card${segmentFilter === DISCOVERED ? " on" : ""}`}>
                    <div className="bs-link-top">
                      <button
                        type="button"
                        className="bs-link-lbl"
                        onClick={() =>
                          setSegmentFilter(segmentFilter === DISCOVERED ? null : DISCOVERED)
                        }
                      >
                        {DISCOVERED}
                      </button>
                      <span className="bs-link-ct">{countInLink(DISCOVERED)}</span>
                    </div>
                    <div className="bs-link-desc">Unsorted voting floor</div>
                  </div>
                )}

                {/* Fixed Silent Links: Context, ETFs, Bench */}
                {[CONTEXT, ETFS, BENCH].map((sl) => (
                  <div
                    key={sl}
                    className={`bs-link-card silent${segmentFilter === sl ? " on" : ""}`}
                  >
                    <div className="bs-link-top">
                      <button
                        type="button"
                        className="bs-link-lbl"
                        onClick={() => setSegmentFilter(segmentFilter === sl ? null : sl)}
                      >
                        {sl}
                      </button>
                      <span className="bs-link-ct">{countInLink(sl)}</span>
                    </div>
                    <div className="bs-link-desc">Silent (never counts toward call)</div>
                  </div>
                ))}
              </div>

              {/* Inline Add Link Bar */}
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
                <input
                  className="bs-input"
                  style={{ width: 190 }}
                  aria-label="New link label"
                  maxLength={LIMITS.line}
                  placeholder="+ add value-chain link"
                  value={newLinkLabel}
                  onChange={(e) => setNewLinkLabel(e.target.value)}
                />
                <input
                  className="bs-input"
                  style={{ flex: "1 1 200px" }}
                  aria-label="New link descriptor"
                  maxLength={LIMITS.prose}
                  placeholder="Optional descriptor"
                  value={newLinkDesc}
                  onChange={(e) => setNewLinkDesc(e.target.value)}
                />
                <button
                  type="button"
                  className="bs-btn sm"
                  disabled={!newLinkLabel.trim() || mutateLinks.isPending}
                  onClick={async () => {
                    try {
                      await mutateLinks.mutateAsync({
                        action: "add",
                        label: newLinkLabel.trim(),
                        descriptor: newLinkDesc.trim() || null,
                      });
                      setNewLinkLabel("");
                      setNewLinkDesc("");
                    } catch {
                      // Error surfaced via mutateLinks.error.
                    }
                  }}
                >
                  + Add link
                </button>
                {segmentFilter && (
                  <button
                    type="button"
                    className="bs-btn ghost sm"
                    onClick={() => setSegmentFilter(null)}
                  >
                    Showing: {segmentFilter} · Clear filter
                  </button>
                )}
              </div>

              {/* Spin-Out Inline Card */}
              {spinOutTarget && (
                <div className="bs-bp-card" data-testid="spin-out-panel">
                  <div className="bs-rail-h">
                    <span>Spin out &ldquo;{spinOutTarget}&rdquo; into a focused sibling card</span>
                  </div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                    <input
                      className="bs-input"
                      style={{ flex: "1 1 200px" }}
                      aria-label="Spin-out card name"
                      maxLength={LIMITS.line}
                      placeholder="New sibling card name"
                      value={spinOutName}
                      onChange={(e) => setSpinOutName(e.target.value)}
                    />
                    {studio.playbooks?.[0]?.id ? (
                      <div
                        className="bs-tier-sub"
                        style={{
                          flex: "1 1 200px",
                          display: "flex",
                          alignItems: "center",
                          padding: "4px 8px",
                        }}
                      >
                        Attaching to Playbook: <b style={{ marginLeft: 4 }}>{studio.playbooks[0].name}</b>
                      </div>
                    ) : (
                      <input
                        className="bs-input"
                        style={{ flex: "1 1 200px" }}
                        aria-label="Spin-out playbook name"
                        maxLength={LIMITS.line}
                        placeholder="Playbook name"
                        value={spinOutPlaybookName}
                        onChange={(e) => setSpinOutPlaybookName(e.target.value)}
                      />
                    )}
                    <button
                      type="button"
                      className="bs-btn primary sm"
                      disabled={!spinOutName.trim() || spinOut.isPending}
                      onClick={async () => {
                        try {
                          const existingPbId = studio.playbooks?.[0]?.id ?? null;
                          const res = await spinOut.mutateAsync({
                            segment_label: spinOutTarget,
                            new_card_name: spinOutName.trim(),
                            new_card_narrative: thesis.narrative,
                            playbook_id: existingPbId,
                            playbook_name: existingPbId ? null : spinOutPlaybookName.trim() || null,
                            remove_from_source: true,
                          });
                          setSpinOutTarget(null);
                          if (res?.playbook_id) onOpenPlaybook?.(res.playbook_id);
                        } catch {
                          // Error surfaced via spinOut.error; keep panel open.
                        }
                      }}
                    >
                      {spinOut.isPending ? "Spinning out…" : "Confirm Spin-Out"}
                    </button>
                    <button
                      type="button"
                      className="bs-btn ghost sm"
                      onClick={() => setSpinOutTarget(null)}
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              )}

              {/* Multi-Select Bulk Bar */}
              {visibleCheckedIds.length > 0 && (
                <div className="bs-bulk-bar" data-testid="basket-bulk-bar">
                  <b>{visibleCheckedIds.length} selected</b>
                  {realLinks.length > 0 && (
                    <>
                      <select
                        className="bs-select"
                        aria-label="Bulk move link"
                        value={effectiveBulkMoveLink}
                        onChange={(e) => setBulkMoveLink(e.target.value)}
                      >
                        <option value="">Move to link…</option>
                        {realLinks.map((l) => (
                          <option key={l.label} value={l.label}>
                            {l.label}
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        className="bs-btn sm"
                        disabled={!effectiveBulkMoveLink || bulkTransition.isPending}
                        onClick={async () => {
                          try {
                            await bulkTransition.mutateAsync({
                              candidate_ids: visibleCheckedIds,
                              target_state: "voting",
                              segments: [effectiveBulkMoveLink],
                              route_etfs_to_etfs_rail: true,
                            });
                            setCheckedIds(new Set());
                          } catch {
                            // Error surfaced via bulkTransition.error.
                          }
                        }}
                      >
                        Move {visibleCheckedIds.length} to link
                      </button>
                    </>
                  )}
                  <button
                    type="button"
                    className="bs-btn sm"
                    disabled={bulkTransition.isPending}
                    onClick={async () => {
                      try {
                        await bulkTransition.mutateAsync({
                          candidate_ids: visibleCheckedIds,
                          target_state: "silent",
                          segments: [CONTEXT],
                          route_etfs_to_etfs_rail: true,
                        });
                        setCheckedIds(new Set());
                      } catch {
                        // Error surfaced via bulkTransition.error.
                      }
                    }}
                  >
                    Send to Context
                  </button>
                  <button
                    type="button"
                    className="bs-btn sm"
                    disabled={bulkTransition.isPending}
                    onClick={async () => {
                      try {
                        await bulkTransition.mutateAsync({
                          candidate_ids: visibleCheckedIds,
                          target_state: "silent",
                          segments: [BENCH],
                          route_etfs_to_etfs_rail: true,
                        });
                        setCheckedIds(new Set());
                      } catch {
                        // Error surfaced via bulkTransition.error.
                      }
                    }}
                  >
                    Send to Bench
                  </button>
                  <button
                    type="button"
                    className="bs-btn ghost sm"
                    onClick={() => setCheckedIds(new Set())}
                  >
                    Clear
                  </button>
                </div>
              )}

              {/* Dense Scored Basket Table */}
              <div className="bs-table-wrap">
                <table className="bs-table" data-testid="basket-table">
                  <thead>
                    <tr>
                      <th style={{ width: 28 }}>
                        <input
                          type="checkbox"
                          aria-label="Select all visible basket members"
                          checked={
                            filteredBasket.length > 0 &&
                            filteredBasket.every((c) => checkedIds.has(c.id))
                          }
                          onChange={(e) => {
                            if (e.target.checked) {
                              setCheckedIds(new Set(filteredBasket.map((c) => c.id)));
                            } else {
                              setCheckedIds(new Set());
                            }
                          }}
                        />
                      </th>
                      <th>Ticker</th>
                      <th>Name &amp; Links</th>
                      <th>Type</th>
                      <th>Cap</th>
                      <th>Runway</th>
                      <th>Dilution</th>
                      <th>Purity</th>
                      <th>Focus</th>
                      <th>Alerts</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredBasket.length === 0 ? (
                      <tr>
                        <td colSpan={10} className="bs-rail-empty">
                          No basket members in this view. Accept candidates from Inbox or add a security.
                        </td>
                      </tr>
                    ) : (
                      filteredBasket.map((c) => {
                        const sel = selectedCandidate?.id === c.id;
                        const alert = c.lifecycle_alert;
                        return (
                          <tr
                            key={c.id}
                            className={sel ? "sel" : undefined}
                            onClick={() => setSelectedCandidateId(c.id)}
                          >
                            <td onClick={(e) => e.stopPropagation()}>
                              <input
                                type="checkbox"
                                aria-label={`Select ${c.ticker ?? c.company_name}`}
                                checked={checkedIds.has(c.id)}
                                onChange={() => toggleChecked(c.id)}
                              />
                            </td>
                            <td className="bs-tk">
                              {c.ticker || "—"}
                              {c.signed_off && (
                                <span style={{ color: "var(--pos)", marginLeft: 4 }} title="Signed off">
                                  ✓
                                </span>
                              )}
                            </td>
                            <td>
                              <div className="bs-co">{c.company_name}</div>
                              <div className="bs-chips" style={{ marginTop: 2 }}>
                                {(c.segments ?? []).map((s) => (
                                  <span key={s} className="bs-chip link">
                                    {s}
                                  </span>
                                ))}
                              </div>
                            </td>
                            <td>{businessTypeLabel(c.business_type)}</td>
                            <td className="bs-num">
                              <CapText
                                value={c.market_cap_usd}
                                gap={capGap(c.market_cap_gap, c.market_cap_note)}
                              />
                              {c.cap_tier ? (
                                <span className="bs-tier-sub"> · {c.cap_tier}</span>
                              ) : null}
                            </td>
                            <td className="bs-num">
                              {c.cash_generative
                                ? "Cash-gen"
                                : c.runway_months != null
                                  ? `${Math.round(c.runway_months)} mo`
                                  : "—"}
                            </td>
                            <td
                              className="bs-num"
                              title={overhangText(c.dilution_overhang_pct, c.dilution_read).title}
                            >
                              {overhangText(c.dilution_overhang_pct, c.dilution_read).text}
                            </td>
                            <td>
                              {c.confirmed_purity_pct != null ? (
                                <span className="bs-chip purity-ok">
                                  {c.confirmed_purity_pct}%
                                </span>
                              ) : c.est_purity_pct != null ? (
                                <span className="bs-chip purity-est">
                                  ~est {c.est_purity_pct}%
                                </span>
                              ) : (
                                <span className="bs-tier-sub">—</span>
                              )}
                            </td>
                            <td>
                              <FocusDots value={c.conviction} />
                            </td>
                            <td onClick={(e) => e.stopPropagation()}>
                              {alert ? (
                                <div style={{ display: "inline-flex", gap: 4, alignItems: "center" }}>
                                  <span className="bs-chip danger" title={alert.detail ?? alert.event_kind}>
                                    ⚠ Lifecycle alert
                                  </span>
                                  <button
                                    type="button"
                                    className="bs-btn danger sm"
                                    disabled={transitionMut.isPending}
                                    onClick={() =>
                                      handleTransition(
                                        c.id,
                                        {
                                          target_state: "retired",
                                          reason: alert.event_kind,
                                          retired_source_ref: alert.source_ref ?? null,
                                        },
                                        makeUndoMeta(c),
                                      )
                                    }
                                  >
                                    Retire
                                  </button>
                                </div>
                              ) : c.mention_drop ? (
                                <span className="bs-chip warn">○ Mention dropped</span>
                              ) : null}
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {/* === TAB 3: EXPOSURE MATRIX === */}
          {tab === "exposure" && (
            <ExposureMatrix
              candidates={candidates}
              selectedCandidateId={selectedCandidate?.id ?? null}
              onSelectCandidate={(id) => setSelectedCandidateId(id)}
              onOpenPuritySprint={() => setPuritySprintOpen(true)}
              includeSilent={exposureIncludeSilent}
              onIncludeSilentChange={setExposureIncludeSilent}
            />
          )}

          {/* === TAB 4: TERMS & SPINE === */}
          {tab === "terms" && (
            <>
              <section className="bs-terms-sec" data-testid="terms-editor">
                <div className="bs-rail-h">
                  <span>Card-Wide Umbrella &amp; Per-Link Terms</span>
                  <div style={{ display: "flex", gap: 6 }}>
                    <button
                      type="button"
                      className="bs-btn sm"
                      title="Test terms against SEC EDGAR Full-Text Search (EFTS) to check hit counts and operating-filing ratios"
                      disabled={probeTerms.isPending || termDrafts.length === 0}
                      onClick={handleProbeTerms}
                    >
                      {probeTerms.isPending ? "Testing SEC Filings…" : "Test SEC Filings"}
                    </button>
                    <button
                      type="button"
                      className="bs-btn primary sm"
                      disabled={!termsDirty || replaceTerms.isPending}
                      onClick={handleSaveTerms}
                    >
                      {replaceTerms.isPending ? "Saving…" : "Save terms"}
                    </button>
                  </div>
                </div>

                {/* Bulk seed paste */}
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "flex-start" }}>
                  <textarea
                    className="bs-textarea"
                    style={{ flex: "1 1 260px", minHeight: 42 }}
                    aria-label="Bulk paste terms"
                    maxLength={LIMITS.narrative}
                    placeholder="Paste terms separated by comma or newline…"
                    value={bulkTermsRaw}
                    onChange={(e) => setBulkTermsRaw(e.target.value)}
                  />
                  <select
                    className="bs-select"
                    aria-label="New terms scope"
                    value={effectiveBulkTermScope}
                    onChange={(e) => setBulkTermScope(e.target.value)}
                  >
                    <option value="">Card-wide Umbrella</option>
                    {realLinks.map((l) => (
                      <option key={l.label} value={l.label}>
                        Link: {l.label}
                      </option>
                    ))}
                  </select>
                  <select
                    className="bs-select"
                    aria-label="New terms tier"
                    value={bulkTermTier}
                    onChange={(e) => setBulkTermTier(e.target.value as "signal" | "broad")}
                  >
                    <option value="signal">↑ signal</option>
                    <option value="broad">↓ broad</option>
                  </select>
                  <button type="button" className="bs-btn sm" onClick={handleBulkAddTerms}>
                    + Add terms
                  </button>
                </div>

                {/* Grouped term chips: Umbrella first, then each real link */}
                {[
                  { scope: null as string | null, heading: "Card-Wide Umbrella Terms" },
                  ...realLinks.map((l) => ({ scope: l.label, heading: `Link: ${l.label}` })),
                ].map((group) => {
                  const items = termDrafts
                    .map((t, idx) => ({ t, idx }))
                    .filter((x) => (x.t.scope_segment ?? null) === group.scope);
                  return (
                    <div key={group.heading} style={{ display: "flex", flexDirection: "column", gap: 5 }}>
                      <div className="bs-metric-k">
                        {group.heading} ({items.length})
                      </div>
                      <div className="bs-term-list">
                        {items.length === 0 ? (
                          <span className="bs-tier-sub">No terms attached yet.</span>
                        ) : (
                          items.map(({ t, idx }) => {
                            const liveProbe = probeMap[t.term.toLowerCase()];
                            const stored = termByMeta.get(t.term.toLowerCase());
                            const hits = liveProbe?.total_hits ?? stored?.last_probe_hits ?? null;
                            const opRatio =
                              liveProbe?.operating_ratio ?? stored?.last_probe_op_ratio ?? null;
                            const tickers =
                              liveProbe?.sample_tickers ?? stored?.last_probe_sample_tickers ?? [];
                            const capped = liveProbe
                              ? t.tier === "signal"
                                ? liveProbe.will_cap_signal
                                : liveProbe.will_cap_broad
                              : false;
                            return (
                              <div
                                key={`${group.heading}-${t.term}-${idx}`}
                                className={`bs-term-chip ${t.tier}${capped ? " capped" : ""}`}
                              >
                                <span>{t.term}</span>
                                <button
                                  type="button"
                                  className="bs-btn ghost sm"
                                  onClick={() => {
                                    setTermDrafts((prev) =>
                                      prev.map((x, j) =>
                                        j === idx
                                          ? { ...x, tier: x.tier === "signal" ? "broad" : "signal" }
                                          : x,
                                      ),
                                    );
                                    setTermsDirty(true);
                                  }}
                                >
                                  {t.tier === "signal" ? "↑ signal" : "↓ broad"}
                                </button>
                                {hits != null && (
                                  <span className="bs-term-probe">
                                    {hits} hits
                                    {opRatio != null ? ` · ${Math.round(opRatio * 100)}% op` : ""}
                                    {capped ? " · ⚠ cap" : ""}
                                    {tickers.length > 0 ? ` · ${tickers.slice(0, 4).join(", ")}` : ""}
                                  </span>
                                )}
                                <button
                                  type="button"
                                  className="bs-btn ghost sm"
                                  aria-label={`Remove term ${t.term}`}
                                  onClick={() => {
                                    setTermDrafts((prev) => prev.filter((_, j) => j !== idx));
                                    setTermsDirty(true);
                                  }}
                                >
                                  ✕
                                </button>
                              </div>
                            );
                          })
                        )}
                      </div>
                    </div>
                  );
                })}

                {(replaceTerms.isError || probeTerms.isError) && (
                  <div className="note err">
                    {errText(replaceTerms.error ?? probeTerms.error)}
                  </div>
                )}
              </section>

              {/* Inline Spine Editors (reused from Cockpit) */}
              <section className="bs-terms-sec">
                <div className="bs-rail-h">
                  <span>Catalyst Calendar ({(thesis.catalysts ?? []).length})</span>
                </div>
                {(thesis.catalysts ?? []).length > 0 && (
                  <ul style={{ margin: 0, paddingLeft: 16, fontSize: 12, color: "var(--txt-2)" }}>
                    {(thesis.catalysts ?? []).map((c) => (
                      <li key={c.id}>
                        <b>{c.label}</b>
                        {c.when_date || c.when_label ? ` · ${c.when_date ?? c.when_label}` : ""}
                        {c.kind ? ` (${c.kind})` : ""}
                      </li>
                    ))}
                  </ul>
                )}
                <CatalystEditor key={thesisId} thesisId={thesisId} catalysts={thesis.catalysts ?? []} />
              </section>

              <section className="bs-terms-sec">
                <div className="bs-rail-h">
                  <span>Kill Criteria ({(thesis.kill_criteria ?? []).length})</span>
                </div>
                {(thesis.kill_criteria ?? []).length > 0 && (
                  <ul style={{ margin: 0, paddingLeft: 16, fontSize: 12, color: "var(--txt-2)" }}>
                    {(thesis.kill_criteria ?? []).map((k, i) => (
                      <li key={i}>{k.text}</li>
                    ))}
                  </ul>
                )}
                <KillCriteriaEditor key={thesisId} thesisId={thesisId} kills={thesis.kill_criteria ?? []} />
              </section>
            </>
          )}
        </div>

        {/* Persistent Right-Hand Live Inspector Rail */}
        <CandidateInspectorRail
          thesisId={thesisId}
          asof={asof}
          candidate={selectedCandidate}
          realLinks={realLinks}
          onTransition={handleTransition}
          transitionPending={transitionMut.isPending}
          onSelectThesis={onSelectThesis}
        />
      </div>

      {/* Purity Sprint Modal */}
      {puritySprintOpen && (
        <PuritySprintModal
          thesisId={thesisId}
          asof={asof}
          candidates={candidates}
          onClose={() => setPuritySprintOpen(false)}
        />
      )}

      {/* Upgrade Existing Card to Blueprint Modal (fallback when onUpgradeBlueprint not provided) */}
      {upgradeOpen && (
        <BlueprintWizard
          key={thesisId}
          layout="modal"
          mode="upgrade"
          existingThesisId={thesisId}
          initialName={thesis.name}
          initialNarrative={thesis.narrative}
          initialAnchorTickers={basketList
            .filter((c) => c.state === "voting" && c.ticker)
            .slice(0, 8)
            .map((c) => c.ticker as string)}
          initialAnchorEtfs={basketList
            .filter((c) => c.instrument_kind === "etf" && c.ticker)
            .slice(0, 20)
            .map((c) => c.ticker as string)}
          initialSeedTerms={(studio.terms ?? []).slice(0, 50).map((t) => t.term)}
          onCreated={() => setUpgradeOpen(false)}
          onClose={() => setUpgradeOpen(false)}
        />
      )}

      {/* Load Past Run Confirmation Modal when Inbox has un-triaged candidates */}
      {loadConfirmOpen && chosenRunId && (
        <div
          className="bs-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="Load past run confirmation"
        >
          <div className="bs-modal bs-modal-sm">
            <div className="bs-modal-head">
              <h2>Load past discovery run</h2>
              <button
                type="button"
                className="bs-btn ghost sm"
                onClick={() => setLoadConfirmOpen(false)}
              >
                ✕ Close
              </button>
            </div>
            <p style={{ margin: 0, fontSize: 13, lineHeight: 1.5, color: "var(--txt-2)" }}>
              Your Inbox currently has <b>{inboxCandidates.length}</b> un-triaged candidates.
              Loading this saved run will replace those un-triaged Inbox items. Your active basket,
              Context / ETFs / Bench, Excluded, and Retired decisions will not be changed.
            </p>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, justifyContent: "flex-end" }}>
              <button
                type="button"
                className="bs-btn primary"
                disabled={loadRun.isPending}
                onClick={() => executeLoadRun(chosenRunId, "replace_inbox")}
              >
                {loadRun.isPending ? "Loading…" : "Replace Inbox"}
              </button>
              <button
                type="button"
                className="bs-btn"
                disabled={loadRun.isPending}
                onClick={() => executeLoadRun(chosenRunId, "merge")}
              >
                Merge into Inbox
              </button>
              <button
                type="button"
                className="bs-btn ghost"
                disabled={loadRun.isPending}
                onClick={() => setLoadConfirmOpen(false)}
              >
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
