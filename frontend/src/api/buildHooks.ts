import {
  keepPreviousData,
  QueryClient,
  QueryClientContext,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useContext, useEffect, useRef } from "react";

// Inert fallback client used only when optional read hooks (inbox counts / playbooks strip) are
// mounted outside a QueryClientProvider in isolated unit tests (e.g. Board / Cockpit suites).
const INERT_QC = new QueryClient({
  defaultOptions: { queries: { enabled: false, retry: false } },
});

import { api } from "./client";
import { invalidateDashboards } from "./hooks";
import { MONITOR_STALE_MS } from "./queryClient";
import type { components } from "./types.gen";

// --- Wire DTO aliases for Build Studio & Umbrella Playbooks -------------------------------------------------

export type BlueprintRequest = components["schemas"]["BlueprintRequest"];
export type BlueprintLinkOut = components["schemas"]["BlueprintLinkOut"];
export type BlueprintResponseOut = components["schemas"]["BlueprintResponseOut"];
export type ProbedTermOut = components["schemas"]["ProbedTermOut"];
export type TermProbeOut = components["schemas"]["TermProbeOut"];
export type TermProbeItemOut = components["schemas"]["TermProbeItemOut"];
export type SuggestedEtf = components["schemas"]["SuggestedEtf"];
export type DraftCatalyst = components["schemas"]["DraftCatalyst"];
export type WorkspaceOverlapCardOut = components["schemas"]["WorkspaceOverlapCardOut"];

export type CommitBlueprintRequest = components["schemas"]["CommitBlueprintRequest"];
export type CommitBlueprintLinkIn = components["schemas"]["CommitBlueprintLinkIn"];
export type CommitBlueprintTermIn = components["schemas"]["CommitBlueprintTermIn"];
export type CommitBlueprintCatalystIn = components["schemas"]["CommitBlueprintCatalystIn"];
export type CommitBlueprintCardOut = components["schemas"]["CommitBlueprintCardOut"];
export type CommitBlueprintOut = components["schemas"]["CommitBlueprintOut"];

export type InboxCountsOut = components["schemas"]["InboxCountsOut"];
export type BuildStudioOut = components["schemas"]["BuildStudioOut"];
export type ThesisTermOut = components["schemas"]["ThesisTermOut"];
export type TermWriteIn = components["schemas"]["TermWriteIn"];
export type ReplaceTermsRequest = components["schemas"]["ReplaceTermsRequest"];
export type ProbeTermsRequest = components["schemas"]["ProbeTermsRequest"];
export type ProbeTermsOut = components["schemas"]["ProbeTermsOut"];

export type CandidateOut = components["schemas"]["CandidateOut"];
export type CandidateState = CandidateOut["state"];
export type CandidateCountsOut = components["schemas"]["CandidateCountsOut"];
export type CardReadinessOut = components["schemas"]["CardReadinessOut"];
export type SampleFilingOut = components["schemas"]["SampleFilingOut"];
export type EtfWeightOut = components["schemas"]["EtfWeightOut"];
export type LifecycleAlertOut = components["schemas"]["LifecycleAlertOut"];
export type OtherCardRefOut = components["schemas"]["OtherCardRefOut"];

export type DiscoverRequest = components["schemas"]["DiscoverRequest"];
export type DraftJobOut = components["schemas"]["DraftJobOut"];

export type CandidateTransitionRequest = components["schemas"]["CandidateTransitionRequest"];
export type CandidateTransitionOut = components["schemas"]["CandidateTransitionOut"];
export type BulkTransitionRequest = components["schemas"]["BulkTransitionRequest"];
export type BulkTransitionOut = components["schemas"]["BulkTransitionOut"];
export type MarkSeenRequest = components["schemas"]["MarkSeenRequest"];
export type MarkSeenOut = components["schemas"]["MarkSeenOut"];
export type AddManualCandidateRequest = components["schemas"]["AddManualCandidateRequest"];

export type LinkMutationRequest = components["schemas"]["LinkMutationRequest"];
export type SpinOutRequest = components["schemas"]["SpinOutRequest"];
export type SpinOutResponseOut = components["schemas"]["SpinOutResponseOut"];
export type CandidatePurityExtractOut = components["schemas"]["CandidatePurityExtractOut"];
export type GardenerCheckOut = components["schemas"]["GardenerCheckOut"];
export type PromoteOnboardingRef = components["schemas"]["PromoteOnboardingRef"];

export type PlaybookSummaryOut = components["schemas"]["PlaybookSummaryOut"];
export type PlaybookListItemOut = components["schemas"]["PlaybookListItemOut"];
export type PlaybookDetailOut = components["schemas"]["PlaybookDetailOut"];
export type PlaybookCardSummaryOut = components["schemas"]["PlaybookCardSummaryOut"];
export type PlaybookUniverseCompanyOut = components["schemas"]["PlaybookUniverseCompanyOut"];
export type PlaybookEtfSleeveOut = components["schemas"]["PlaybookEtfSleeveOut"];
export type PlaybookCatalystOut = components["schemas"]["PlaybookCatalystOut"];
export type PlaybookCompanyCardBadgeOut = components["schemas"]["PlaybookCompanyCardBadgeOut"];
export type PlaybookCardIn = components["schemas"]["PlaybookCardIn"];
export type PlaybookCreateRequest = components["schemas"]["PlaybookCreateRequest"];
export type PlaybookUpdateRequest = components["schemas"]["PlaybookUpdateRequest"];
export type RatifyRevenueMix = components["schemas"]["RatifyRevenueMix"];

export type BuildSavedRunOut = components["schemas"]["BuildSavedRunOut"];
export type LoadRunMode = NonNullable<components["schemas"]["LoadSavedRunRequest"]["mode"]>;
export type LoadSavedRunOut = components["schemas"]["LoadSavedRunOut"];

// --- Shared cache invalidation ------------------------------------------------------------------------------

export function invalidateBuildThesis(qc: QueryClient, thesisId?: string | null) {
  if (thesisId) {
    qc.invalidateQueries({ queryKey: ["build-studio", thesisId] });
    qc.invalidateQueries({ queryKey: ["build-terms", thesisId] });
    qc.invalidateQueries({ queryKey: ["build-active-job", thesisId] });
    qc.invalidateQueries({ queryKey: ["build-runs", thesisId] });
    qc.invalidateQueries({ queryKey: ["thesis", thesisId] });
    qc.invalidateQueries({ queryKey: ["call", thesisId] });
    qc.invalidateQueries({ queryKey: ["workbench-scored", thesisId] });
    qc.invalidateQueries({ queryKey: ["display-signals", thesisId] });
  } else {
    qc.invalidateQueries({ queryKey: ["build-studio"] });
    qc.invalidateQueries({ queryKey: ["build-runs"] });
    qc.invalidateQueries({ queryKey: ["thesis"] });
    qc.invalidateQueries({ queryKey: ["call"] });
    qc.invalidateQueries({ queryKey: ["workbench-scored"] });
    qc.invalidateQueries({ queryKey: ["display-signals"] });
  }
  qc.invalidateQueries({ queryKey: ["build-inbox-counts"] });
  qc.invalidateQueries({ queryKey: ["theses"] });
  qc.invalidateQueries({ queryKey: ["playbooks"] });
  invalidateDashboards(qc);
}

// --- Blueprint & Inbox Counts -------------------------------------------------------------------------------

export function useGenerateBlueprint() {
  return useMutation({
    retry: false,
    mutationFn: async (body: BlueprintRequest) => {
      const { data, error } = await api.POST("/build/blueprint", { body });
      if (error) throw error;
      return data;
    },
  });
}

export function useCommitBlueprint() {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (body: CommitBlueprintRequest) => {
      const { data, error } = await api.POST("/build/commit-blueprint", { body });
      if (error) throw error;
      return data;
    },
    onSuccess: (res) => {
      for (const card of res?.cards ?? []) {
        invalidateBuildThesis(qc, card.thesis_id);
      }
      if (!res?.cards?.length) {
        invalidateBuildThesis(qc, null);
      }
    },
  });
}

export function useInboxCounts(enabled = true) {
  const ctxQc = useContext(QueryClientContext);
  return useQuery(
    {
      queryKey: ["build-inbox-counts"] as const,
      enabled: Boolean(ctxQc) && enabled,
      staleTime: 30_000,
      retry: false,
      queryFn: async () => {
        const { data, error } = await api.GET("/build/inbox-counts");
        if (error) throw error;
        return data;
      },
    },
    ctxQc ?? INERT_QC,
  );
}

// --- Build Studio Read --------------------------------------------------------------------------------------

export function useBuildStudio(thesisId: string, asof?: string | null) {
  return useQuery({
    queryKey: ["build-studio", thesisId, asof ?? null] as const,
    enabled: Boolean(thesisId),
    staleTime: 15_000,
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === thesisId ? prev : undefined),
    queryFn: async () => {
      const { data, error } = await api.GET("/build/theses/{thesis_id}/studio", {
        params: {
          path: { thesis_id: thesisId },
          query: asof ? { asof } : {},
        },
      });
      if (error) throw error;
      return data;
    },
  });
}

// --- Terms (card-wide + per-link) & Live EFTS Probe ---------------------------------------------------------

export function useBuildTerms(thesisId: string, enabled = true) {
  return useQuery({
    queryKey: ["build-terms", thesisId] as const,
    enabled: enabled && Boolean(thesisId),
    queryFn: async () => {
      const { data, error } = await api.GET("/build/theses/{thesis_id}/terms", {
        params: { path: { thesis_id: thesisId } },
      });
      if (error) throw error;
      return data;
    },
  });
}

export function useReplaceTerms(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (body: ReplaceTermsRequest) => {
      const { data, error } = await api.PUT("/build/theses/{thesis_id}/terms", {
        params: { path: { thesis_id: thesisId } },
        body,
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      invalidateBuildThesis(qc, thesisId);
    },
  });
}

export function useProbeTerms(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (body: ProbeTermsRequest) => {
      const { data, error } = await api.POST("/build/theses/{thesis_id}/terms/probe", {
        params: { path: { thesis_id: thesisId } },
        body,
      });
      if (error) throw error;
      return data;
    },
    onSuccess: (_data, vars) => {
      if (vars.persist) {
        qc.invalidateQueries({ queryKey: ["build-studio", thesisId] });
        qc.invalidateQueries({ queryKey: ["build-terms", thesisId] });
      }
    },
  });
}

// --- Durable Discovery Jobs ---------------------------------------------------------------------------------

export function useStartDiscovery(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (body?: Partial<DiscoverRequest>) => {
      const payload: DiscoverRequest = {
        scope_segment: body?.scope_segment ?? null,
        include_tail_sweep: body?.include_tail_sweep ?? true,
        force_fresh_sweep: body?.force_fresh_sweep ?? false,
      };
      const { data, error } = await api.POST("/build/theses/{thesis_id}/discover", {
        params: { path: { thesis_id: thesisId } },
        body: payload,
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["build-active-job", thesisId] });
      qc.invalidateQueries({ queryKey: ["build-studio", thesisId] });
    },
  });
}

export function useActiveDiscoveryJob(thesisId: string, enabled = true) {
  return useQuery({
    queryKey: ["build-active-job", thesisId] as const,
    enabled: enabled && Boolean(thesisId),
    retry: false,
    refetchInterval: (q) => {
      const s = q.state.data?.status;
      return s === "queued" || s === "running" ? 2000 : false;
    },
    queryFn: async () => {
      const { data, error } = await api.GET("/build/theses/{thesis_id}/jobs/active", {
        params: { path: { thesis_id: thesisId } },
      });
      if (error) throw error;
      return data;
    },
  });
}

export function useDiscoveryJob(thesisId: string, jobId: string | null) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["build-job", thesisId, jobId] as const,
    enabled: Boolean(thesisId) && Boolean(jobId),
    retry: false,
    refetchInterval: (query) => {
      const s = query.state.data?.status;
      return s === "queued" || s === "running" ? 2000 : false;
    },
    queryFn: async () => {
      const { data, error } = await api.GET("/build/theses/{thesis_id}/jobs/{job_id}", {
        params: { path: { thesis_id: thesisId, job_id: jobId as string } },
      });
      if (error) throw error;
      return data;
    },
  });

  const finishedRef = useRef<string | null>(null);
  const status = q.data?.status;
  useEffect(() => {
    if (!jobId || (status !== "done" && status !== "failed")) return;
    if (finishedRef.current === jobId) return;
    finishedRef.current = jobId;
    invalidateBuildThesis(qc, thesisId);
  }, [jobId, status, thesisId, qc]);

  return q;
}

// --- Saved Discovery Runs (list + load into Inbox) ----------------------------------------------------------

export function useBuildRuns(thesisId: string) {
  return useQuery({
    queryKey: ["build-runs", thesisId] as const,
    enabled: Boolean(thesisId),
    retry: false,
    staleTime: 30_000,
    queryFn: async (): Promise<BuildSavedRunOut[]> => {
      try {
        const { data, error } = await api.GET("/build/theses/{thesis_id}/runs", {
          params: { path: { thesis_id: thesisId }, query: { include_unreadable: true } },
        });
        if (error || !Array.isArray(data)) return [];
        return data;
      } catch {
        return [];
      }
    },
  });
}

export function useLoadBuildRun(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (vars: { runId: string; mode: LoadRunMode }): Promise<LoadSavedRunOut> => {
      const { data, error } = await api.POST("/build/theses/{thesis_id}/runs/{run_id}/load", {
        params: { path: { thesis_id: thesisId, run_id: vars.runId } },
        body: { mode: vars.mode },
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      invalidateBuildThesis(qc, thesisId);
    },
  });
}

// --- Candidate Transitions, Bulk, Mark Seen, Manual Add -----------------------------------------------------

export function useTransitionCandidate(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (vars: { candidateId: string; body: CandidateTransitionRequest }) => {
      const { data, error } = await api.POST(
        "/build/theses/{thesis_id}/candidates/{candidate_id}/transition",
        {
          params: { path: { thesis_id: thesisId, candidate_id: vars.candidateId } },
          body: vars.body,
        },
      );
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      invalidateBuildThesis(qc, thesisId);
    },
  });
}

export function useBulkTransitionCandidates(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (body: BulkTransitionRequest) => {
      const { data, error } = await api.POST(
        "/build/theses/{thesis_id}/candidates/bulk-transition",
        {
          params: { path: { thesis_id: thesisId } },
          body,
        },
      );
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      invalidateBuildThesis(qc, thesisId);
    },
  });
}

export function useMarkCandidatesSeen(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (body?: MarkSeenRequest) => {
      const { data, error } = await api.POST("/build/theses/{thesis_id}/candidates/mark-seen", {
        params: { path: { thesis_id: thesisId } },
        body: body ?? {},
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["build-studio", thesisId] });
      qc.invalidateQueries({ queryKey: ["build-inbox-counts"] });
      qc.invalidateQueries({ queryKey: ["playbooks"] });
    },
  });
}

export function useAddManualCandidate(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (body: AddManualCandidateRequest) => {
      const { data, error } = await api.POST("/build/theses/{thesis_id}/candidates/add-manual", {
        params: { path: { thesis_id: thesisId } },
        body,
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      invalidateBuildThesis(qc, thesisId);
    },
  });
}

// --- Link Mutations, Spin-Out, Purity Extract, Purity Ratify, Gardener --------------------------------------

export function useMutateLinks(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (body: LinkMutationRequest) => {
      const { data, error } = await api.POST("/build/theses/{thesis_id}/links", {
        params: { path: { thesis_id: thesisId } },
        body,
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      invalidateBuildThesis(qc, thesisId);
    },
  });
}

export function useSpinOutLink(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (body: SpinOutRequest) => {
      const { data, error } = await api.POST("/build/theses/{thesis_id}/spin-out", {
        params: { path: { thesis_id: thesisId } },
        body,
      });
      if (error) throw error;
      return data;
    },
    onSuccess: (res) => {
      invalidateBuildThesis(qc, thesisId);
      if (res?.new_thesis?.id) {
        invalidateBuildThesis(qc, res.new_thesis.id);
      }
    },
  });
}

export function useExtractCandidatePurity(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (candidateId: string) => {
      const { data, error } = await api.POST(
        "/build/theses/{thesis_id}/candidates/{candidate_id}/extract-purity",
        {
          params: { path: { thesis_id: thesisId, candidate_id: candidateId } },
        },
      );
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["build-studio", thesisId] });
    },
  });
}

export function useRatifyBuildPurity(thesisId?: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (body: RatifyRevenueMix) => {
      const { data, error } = await api.POST("/workbench/facts", { body });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      invalidateBuildThesis(qc, thesisId);
    },
  });
}

export function useRunGardenerCheck(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async () => {
      const { data, error } = await api.POST("/build/theses/{thesis_id}/gardener-check", {
        params: { path: { thesis_id: thesisId } },
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      invalidateBuildThesis(qc, thesisId);
    },
  });
}

// --- Umbrella Playbooks -------------------------------------------------------------------------------------

export function usePlaybooks(opts?: { includeArchived?: boolean; asof?: string | null; enabled?: boolean }) {
  const ctxQc = useContext(QueryClientContext);
  const include_archived = opts?.includeArchived ?? false;
  const asof = opts?.asof ?? null;
  const enabled = opts?.enabled ?? true;
  return useQuery(
    {
      queryKey: ["playbooks", "list", include_archived, asof] as const,
      enabled: Boolean(ctxQc) && enabled,
      staleTime: MONITOR_STALE_MS,
      placeholderData: keepPreviousData,
      retry: false,
      queryFn: async () => {
        const { data, error } = await api.GET("/playbooks", {
          params: {
            query: {
              include_archived,
              ...(asof ? { asof } : {}),
            },
          },
        });
        if (error) throw error;
        return data;
      },
    },
    ctxQc ?? INERT_QC,
  );
}

export function usePlaybookDetail(playbookId: string | null | undefined, asof?: string | null) {
  return useQuery({
    queryKey: ["playbooks", "detail", playbookId ?? null, asof ?? null] as const,
    enabled: Boolean(playbookId),
    staleTime: MONITOR_STALE_MS,
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const { data, error } = await api.GET("/playbooks/{playbook_id}", {
        params: {
          path: { playbook_id: playbookId as string },
          query: asof ? { asof } : {},
        },
      });
      if (error) throw error;
      return data;
    },
  });
}

export function useCreatePlaybook() {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (body: PlaybookCreateRequest) => {
      const { data, error } = await api.POST("/playbooks", { body });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["playbooks"] });
      qc.invalidateQueries({ queryKey: ["build-studio"] });
      invalidateDashboards(qc);
    },
  });
}

export function useUpdatePlaybook(playbookId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (body: PlaybookUpdateRequest) => {
      const { data, error } = await api.PUT("/playbooks/{playbook_id}", {
        params: { path: { playbook_id: playbookId } },
        body,
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["playbooks"] });
      qc.invalidateQueries({ queryKey: ["build-studio"] });
      invalidateDashboards(qc);
    },
  });
}

export function useArchivePlaybook() {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (vars: { playbookId: string; archived: boolean }) => {
      const path = vars.archived
        ? "/playbooks/{playbook_id}/archive"
        : "/playbooks/{playbook_id}/unarchive";
      const { data, error } = await api.POST(path, {
        params: { path: { playbook_id: vars.playbookId } },
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["playbooks"] });
      qc.invalidateQueries({ queryKey: ["build-studio"] });
      invalidateDashboards(qc);
    },
  });
}
