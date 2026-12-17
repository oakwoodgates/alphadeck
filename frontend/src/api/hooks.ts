import {
  keepPreviousData,
  type QueryClient,
  useMutation,
  useMutationState,
  useQueries,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { api } from "./client";
import { MONITOR_STALE_MS } from "./queryClient";
import type { components } from "./types.gen";

// Refresh every cross-card dashboard read after a write that can change what one shows. A PREFIX
// predicate on purpose: every dashboard hook keys as ["dashboard-<slug>", asof, ...], so a new
// dashboard is covered without touching this file. Invalidation refetches only the MOUNTED queries
// and marks the rest stale, so the next visit refetches instead of serving the 10-minute window.
export function invalidateDashboards(qc: QueryClient) {
  return qc.invalidateQueries({
    predicate: (q) => typeof q.queryKey[0] === "string" && q.queryKey[0].startsWith("dashboard-"),
  });
}

// Wire types — generated from the backend's OpenAPI (never hand-written; run `npm run gen:api`).
export type ThesisSummary = components["schemas"]["ThesisSummary"];
export type ThesisDetail = components["schemas"]["ThesisDetail"];
export type CallCardResponse = components["schemas"]["CallCardResponse"];
// the per-member call rows (M5 armed/watch tiers) — the Cockpit's per-name buckets + panel read these
export type MemberCallOut = components["schemas"]["MemberCallOut"];
export type TriggerRefOut = components["schemas"]["TriggerRefOut"];
export type WorkbenchScored = components["schemas"]["WorkbenchScored"];
export type ScoredMemberOut = components["schemas"]["ScoredMemberOut"];
export type ScoredFigureOut = components["schemas"]["ScoredFigureOut"];
export type Segment = components["schemas"]["Segment"];
export type ProvenanceOut = components["schemas"]["ProvenanceOut"];
export type PromoteThesisRequest = components["schemas"]["PromoteThesisRequest"];
// the on-promote ingest kick (PR-4): the promote response's additive `ingest` ref + its poll body
export type PromoteIngestRef = components["schemas"]["PromoteIngestRef"];
export type IngestJobStatusOut = components["schemas"]["IngestJobStatusOut"];
// X1 — the staged onboarding queue: the promote's additive `onboarding` ref (its cold names were queued, not
// ingested at once) + the queue readout (Admin, and the Workbench's per-thesis progress read)
export type PromoteOnboardingRef = components["schemas"]["PromoteOnboardingRef"];
export type OnboardingReadoutOut = components["schemas"]["OnboardingReadoutOut"];
export type OnboardingNameOut = components["schemas"]["OnboardingNameOut"];
export type SecurityMatchOut = components["schemas"]["SecurityMatchOut"];
export type BasketMember = components["schemas"]["BasketMember"];
// the operator's per-company context role on a basket membership (display metadata only — never a call input)
export type ContextRole = components["schemas"]["ContextRole"];
export type ExtractedFact = components["schemas"]["ExtractedFact"];
// the extract envelope (Retrieval Slice 1): candidates + the honest empty reason — the three empty
// states are distinct ("no-annual-filing" = genuinely nothing on EDGAR; "cover-not-located" = an
// annual filing exists but its cover couldn't be read: UNREAD, not empty)
export type ExtractionResult = components["schemas"]["ExtractionResult"];
export type LocatedPassage = components["schemas"]["LocatedPassage"];
export type FlagExplanationOut = components["schemas"]["FlagExplanationOut"];
// the ratify body is a discriminated union (one variant per fact type)
export type RatifyFactBody =
  | components["schemas"]["RatifyRevenueMix"]
  | components["schemas"]["RatifyShares"]
  | components["schemas"]["RatifyCashBurn"]
  | components["schemas"]["RatifyCatalyst"];
export type CatalystIn = components["schemas"]["CatalystIn"];
export type KillCriterionIn = components["schemas"]["KillCriterionIn"];
export type CatalystOut = components["schemas"]["Catalyst"];
export type KillCriterionOut = components["schemas"]["KillCriterion"];
export type ExclusionIn = components["schemas"]["ExclusionIn"];
export type ExcludedName = components["schemas"]["ExcludedName"];
// the narrative -> chain draft (S5): segments + each proposed name resolved to placed/ambiguous/absent
export type ChainDraftOut = components["schemas"]["ChainDraftOut"];
// the draft run's honesty report (the honest-discovery slice): EFTS coverage + capped terms + the tail-sweep
// tri-state + the narration fill — display-only RUN state the status strip renders, never persisted
export type DraftReportOut = components["schemas"]["DraftReportOut"];
// the draft SCOPE (DraftChainIn): "full" (the whole pipeline, the default) vs "seeds_only" (the fast lane —
// SIGNAL-seeds-only discovery, no tail-sweep); the report carries back which scope actually ran
export type DraftScope = components["schemas"]["DraftChainIn"]["scope"];
export type ResolvedPlacement = components["schemas"]["ResolvedPlacement"];
export type ResolvedSegment = components["schemas"]["ResolvedSegment"];
export type SecurityCandidate = components["schemas"]["SecurityCandidate"];
export type TermSetEntry = components["schemas"]["TermSetEntry"];
export type TermEdit = components["schemas"]["TermEdit"];
export type TierRecommendation = components["schemas"]["TierRecommendation"];
// the run-loader picker: one saved draft-run's summary (the detail endpoint returns a full ChainDraftOut)
export type SavedRunSummary = components["schemas"]["SavedRunSummary"];
export type TriageSessionPut = components["schemas"]["TriageSessionPut"];
export type TriageSessionEnvelope = components["schemas"]["TriageSessionEnvelope"];
// the per-security price pull's receipt (the finalize screen's decoupled price leg)
export type PriceIngestOut = components["schemas"]["PriceIngestOut"];
// the fund sleeve's N-PORT holdings + basket overlap (ETF Sleeve, Slice 2a) — response-only discovery
// context: three buckets that PARTITION every holding (held / available / unresolved — nothing dropped)
export type EtfHoldingOut = components["schemas"]["EtfHoldingOut"];
export type EtfHoldingsOut = components["schemas"]["EtfHoldingsOut"];

// F1 — the server's days (GET /clock): the current night (the app's default as-of), the action day, today.
export type ClockOut = components["schemas"]["ClockOut"];

/** The server's clock. The current night rolls at the nightly pass time (22:30 market time), so the read stays
 *  fresh for a minute, re-polls every five, and refetches when the tab regains focus (a laptop woken the next
 *  morning must not keep last night's date); it is one tiny read with no data behind it. App.tsx holds the app until
 *  it settles, so no page renders on a wrong date first; if it fails the app falls back to the browser's date with
 *  a quiet note (clock.tsx). */
export function useClock() {
  return useQuery({
    queryKey: ["clock"] as const,
    staleTime: 60 * 1000,
    refetchInterval: 5 * 60 * 1000,
    refetchOnWindowFocus: true,
    retry: 1,
    queryFn: async () => {
      const { data, error } = await api.GET("/clock");
      if (error) throw error;
      return data;
    },
  });
}

// --- the login door (docs/AUTH.md) ---------------------------------------------------------------------------
export type MeOut = components["schemas"]["MeOut"];

export const ME_KEY = ["auth", "me"] as const;

/** Who is signed in (GET /auth/me). Long-lived: the user does not change under a session; a sign-in writes it
 *  straight into the cache and a sign-out (or any 401) clears the whole cache. Never retried: a 401 is an answer. */
export function useMe(enabled = true) {
  return useQuery({
    queryKey: ME_KEY,
    enabled,
    staleTime: 60 * 60 * 1000,
    retry: false,
    queryFn: async () => {
      const { data, error } = await api.GET("/auth/me");
      if (error) throw error;
      return data;
    },
  });
}

/** Sign in. On success the user lands in the cache (no extra /auth/me read); the caller navigates. A bad pair
 *  (401) and a lockout (429) surface as the error's `detail`. */
export function useLogin() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: { email: string; password: string }) => {
      const { data, error } = await api.POST("/auth/login", { body });
      if (error) throw error;
      return data;
    },
    onSuccess: (me) => {
      qc.clear();
      qc.setQueryData(ME_KEY, me);
    },
  });
}

/** Sign out: revokes the session server-side, then the cache is dropped whole (the caller goes to /login). */
export function useLogout() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { error } = await api.POST("/auth/logout");
      if (error) throw error;
    },
    onSettled: async () => {
      await qc.cancelQueries();
      qc.clear();
    },
  });
}

/** Change my password (the current one + a new one of at least 12 characters); every OTHER session is signed out. */
export function useChangePassword() {
  return useMutation({
    mutationFn: async (body: { current: string; new: string }) => {
      const { error } = await api.POST("/auth/change-password", { body });
      if (error) throw error;
    },
  });
}

// --- the Settings page (/settings/:tab, docs/AUTH.md §Settings page) ---------------------------------------------

export type ProfileUpdate = components["schemas"]["ProfileUpdate"];
export type SlackWebhookOut = components["schemas"]["SlackWebhookOut"];
export type SlackTestOut = components["schemas"]["SlackTestOut"];

/** Change my display name + email. On success the reply IS the new /auth/me, written straight into its cache
 *  (the useLogin precedent, no refetch), so the header's name changes at once. */
export function useUpdateProfile() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: ProfileUpdate) => {
      const { data, error } = await api.PUT("/account/profile", { body });
      if (error) throw error;
      return data;
    },
    onSuccess: (me) => {
      qc.setQueryData(ME_KEY, me);
    },
  });
}

export const SLACK_WEBHOOK_KEY = ["account", "slack-webhook"] as const;

/** Whether I have a Slack webhook set (never the URL: the API does not return it). */
export function useSlackWebhook() {
  return useQuery({
    queryKey: SLACK_WEBHOOK_KEY,
    queryFn: async () => {
      const { data, error } = await api.GET("/account/notifications/slack-webhook");
      if (error) throw error;
      return data;
    },
  });
}

export function useSetSlackWebhook() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (url: string) => {
      const { error } = await api.PUT("/account/notifications/slack-webhook", { body: { url } });
      if (error) throw error;
    },
    onSettled: () => qc.invalidateQueries({ queryKey: SLACK_WEBHOOK_KEY }),
  });
}

export function useClearSlackWebhook() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { error } = await api.DELETE("/account/notifications/slack-webhook");
      if (error) throw error;
    },
    onSettled: () => qc.invalidateQueries({ queryKey: SLACK_WEBHOOK_KEY }),
  });
}

/** Send one test line to my saved webhook; the reply says whether Slack accepted it. */
export function useTestSlackWebhook() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { data, error } = await api.POST("/account/notifications/slack-webhook/test");
      if (error) throw error;
      return data;
    },
    onSettled: () => qc.invalidateQueries({ queryKey: SLACK_WEBHOOK_KEY }),
  });
}

// --- the Agents tab (/settings/agents, docs/AGENT_TOOLS.md §Hosted endpoint) -------------------------------------

export type AgentsOut = components["schemas"]["AgentsOut"];
export type TokenOut = components["schemas"]["TokenOut"];
export type TokenCreatedOut = components["schemas"]["TokenCreatedOut"];

export const AGENTS_KEY = ["account", "agents"] as const;
export const TOKENS_KEY = ["account", "tokens"] as const;

/** How an AI client reaches my workspace here: whether the install is hosted, and the connector URL if so. */
export function useAgents() {
  return useQuery({
    queryKey: AGENTS_KEY,
    queryFn: async () => {
      const { data, error } = await api.GET("/account/agents");
      if (error) throw error;
      return data;
    },
  });
}

/** My access tokens (never the token itself), live first, then revoked. */
export function useTokens() {
  return useQuery({
    queryKey: TOKENS_KEY,
    queryFn: async () => {
      const { data, error } = await api.GET("/account/tokens");
      if (error) throw error;
      return data;
    },
  });
}

/** Create a named token; the reply carries the token itself, ONCE. */
export function useCreateToken() {
  const qc = useQueryClient();
  return useMutation({
    gcTime: 0,
    mutationFn: async (name: string) => {
      const { data, error } = await api.POST("/account/tokens", { body: { name } });
      if (error) throw error;
      return data;
    },
    onSettled: () => qc.invalidateQueries({ queryKey: TOKENS_KEY }),
  });
}

/** Revoke one of my tokens (idempotent). */
export function useRevokeToken() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (tokenId: string) => {
      const { error } = await api.DELETE("/account/tokens/{token_id}", {
        params: { path: { token_id: tokenId } },
      });
      if (error) throw error;
    },
    onSettled: () => qc.invalidateQueries({ queryKey: TOKENS_KEY }),
  });
}

// --- the OAuth sign-in (docs/CONNECTORS.md): the consent page + Connected apps ------------------------------------

export type ConsentOut = components["schemas"]["ConsentOut"];
export type ConnectionOut = components["schemas"]["ConnectionOut"];

export const CONNECTIONS_KEY = ["account", "connections"] as const;

/** An app's pending sign-in request (GET /oauth/consent/{id}). Never retried: a 404 / 410 is an answer (the
 *  request expired or was answered), and the page says so. */
export function useConsent(consentId: string) {
  return useQuery({
    queryKey: ["oauth", "consent", consentId],
    retry: false,
    staleTime: Infinity,
    queryFn: async () => {
      const { data, error, response } = await api.GET("/oauth/consent/{consent_id}", {
        params: { path: { consent_id: consentId } },
      });
      if (error) throw Object.assign(new Error("consent"), { status: response.status, body: error });
      return data;
    },
  });
}

/** Allow or deny an app's sign-in request; the reply says where to send the browser. */
export function useDecideConsent(consentId: string) {
  return useMutation({
    mutationFn: async (decision: "allow" | "deny") => {
      const { data, error, response } = await api.POST("/oauth/consent/{consent_id}", {
        params: { path: { consent_id: consentId } },
        body: { decision },
      });
      if (error) throw Object.assign(new Error("decision"), { status: response.status, body: error });
      return data;
    },
  });
}

/** The apps connected to my account (never a token), live first, then disconnected. */
export function useConnections() {
  return useQuery({
    queryKey: CONNECTIONS_KEY,
    queryFn: async () => {
      const { data, error } = await api.GET("/account/connections");
      if (error) throw error;
      return data;
    },
  });
}

/** Disconnect one app (idempotent): every token it holds stops working. */
export function useDisconnect() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (grantId: string) => {
      const { error } = await api.DELETE("/account/connections/{grant_id}", {
        params: { path: { grant_id: grantId } },
      });
      if (error) throw error;
    },
    onSettled: () => qc.invalidateQueries({ queryKey: CONNECTIONS_KEY }),
  });
}

const selectAllTheses = <T,>(data: T) => data;
const selectActiveTheses = <T extends { archived?: boolean }>(data: T[]) =>
  data.filter((t) => !t.archived);

export function useTheses(includeArchived = false) {
  return useQuery({
    // One shared ["theses"] cache entry fetches include_archived=true once; default callers receive
    // the active-only slice via a stable `select` without a second round-trip on boot (SignedInApp ->
    // Board), and every mutation that invalidates ["theses"] still invalidates both views.
    queryKey: ["theses"] as const,
    staleTime: MONITOR_STALE_MS, // MONITOR read — a remount inside the window reuses the cache
    queryFn: async () => {
      const { data, error } = await api.GET("/theses", {
        params: { query: { include_archived: true } },
      });
      if (error) throw error;
      return data;
    },
    select: includeArchived ? selectAllTheses : selectActiveTheses,
  });
}

// Archive (never delete) / restore — the Board's hygiene control. The spine, calls log, and
// decision log all stay; an archived thesis just leaves the default list + the cron's walk.
export function useSetArchived() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ thesisId, archived }: { thesisId: string; archived: boolean }) => {
      const path = archived ? "/theses/{thesis_id}/archive" : "/theses/{thesis_id}/unarchive";
      const { data, error } = await api.POST(path, {
        params: { path: { thesis_id: thesisId } },
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["theses"] });
      invalidateDashboards(qc);
    },
  });
}

// The meta index card switch — beside archive on the Board. On, none of the card's names count toward
// the call (it stays Incubating); off, it is a normal card again. Reversible in one click (WB#1): the
// same control flips it back, and nothing is deleted. The call and the detail re-read on success.
export function useSetMetaIndex() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ thesisId, metaIndex }: { thesisId: string; metaIndex: boolean }) => {
      const { data, error } = await api.PUT("/theses/{thesis_id}/meta-index", {
        params: { path: { thesis_id: thesisId } },
        body: { meta_index: metaIndex },
      });
      if (error) throw error;
      return data;
    },
    onSuccess: (_data, { thesisId }) => {
      qc.invalidateQueries({ queryKey: ["theses"] });
      qc.invalidateQueries({ queryKey: ["call", thesisId] });
      qc.invalidateQueries({ queryKey: ["thesis", thesisId] });
      invalidateDashboards(qc);
    },
  });
}

export function useThesis(thesisId: string) {
  return useQuery({
    queryKey: ["thesis", thesisId],
    enabled: Boolean(thesisId),
    staleTime: MONITOR_STALE_MS, // MONITOR read; every spine writer invalidates ["thesis", id]
    queryFn: async () => {
      const { data, error } = await api.GET("/theses/{thesis_id}", {
        params: { path: { thesis_id: thesisId } },
      });
      if (error) throw error;
      return data;
    },
  });
}

// One thesis's call, recomputed at `asof` (the read path; never reads the calls log).
//
// The most expensive read in the app (MEASURED: 8–25 s on a 160–196-name basket), so it carries the
// whole PR-1a policy: staleTime (the Cockpit reuses the Board's card instead of recomputing it),
// retry:1 (the default 3 retries cost 4× the compute before the Board's "Calls that didn't compute"
// strip appears), and keepPreviousData so an as-of scrub keeps the previous cards up instead of
// blanking the board — rendered DIMMED and tagged, never passed off as the new date's answer.
function callQuery(thesisId: string, asof: string) {
  return {
    queryKey: ["call", thesisId, asof] as const,
    enabled: Boolean(thesisId) && Boolean(asof),
    staleTime: MONITOR_STALE_MS,
    retry: 1,
    placeholderData: (prev: CallCardResponse | undefined, prevQuery: { queryKey: readonly unknown[] } | undefined) =>
      prevQuery?.queryKey[1] === thesisId ? prev : undefined,
    queryFn: async () => {
      const { data, error } = await api.GET("/theses/{thesis_id}/call", {
        params: { path: { thesis_id: thesisId }, query: { asof } },
      });
      if (error) throw error;
      return data;
    },
  };
}

export function useCall(thesisId: string, asof: string) {
  return useQuery(callQuery(thesisId, asof));
}

/** How many Board `/call`s may be in flight at once (C3). */
export const CALL_CONCURRENCY = 1;

/** The Board's thesis shape this hook needs: an id and the basket size that orders the paint. */
type CallSubject = { id: string; basket_size?: number | null };

// The Board computes a call per thesis to place each card in its lifecycle column.
//
// PROGRESSIVE PAINT (C3), and ONLY that: the queries fire smallest-basket-first, at most
// CALL_CONCURRENCY at a time (now 1, tuned down from 3 on 2026-09-03). Under one uvicorn worker
// and one GIL, concurrent calls don't run in parallel — they land together at roughly the same
// time: MEASURED on prod (2026-09-03) with a cap of 3, the four armed theses' cards landed at
// 4.5 / 5.0 / 8.6 / 10.3 s, while the ungated storm landed them all together at ~7–8 s. A cap of 1
// turns the cold Board into a staircase — the small baskets paint in the first second, then each
// big thesis lands ~2 s apart — at a cost of at most ~10% on the total (concurrency was only ever
// worth 1.1× on this backend). This is a progressive-PAINT choice; it does not change what any
// call computes.
//
// The gate is a PURE FUNCTION of (subjects, asof, the query cache), computed in render before
// useQueries — no state, no effect, so there is no race and no render loop: a query settling
// re-renders this subscriber, the gate is recomputed from the cache, and the next slot opens.
// The `queries` array is NEVER reordered — only the gate consults the sorted order — so
// `results[i]` always pairs with `subjects[i]` (the Board relies on that alignment).
/** Batch cache-only Board calls response (`GET /theses/calls?cached_only=true`). */
export type BoardCallsResponse = components["schemas"]["BoardCallsResponse"];

export function useCalls(
  subjects: readonly CallSubject[],
  asof: string,
  opts?: { hydrateBatch?: boolean },
) {
  const qc = useQueryClient();

  // A subject is SETTLED once it holds data or has errored: it renders now and never occupies a
  // slot (a cached card costs no backend work; a retry-exhausted error must not block the queue).
  // Anything else is PENDING — either not started, or fetching with nothing to show yet.
  const settled = subjects.map((s) => {
    const state = qc.getQueryState(["call", s.id, asof]);
    return state?.data !== undefined || state?.status === "error";
  });

  // When `hydrateBatch` is enabled (the Board) and at least one thesis is unsettled, probe the
  // cache-only batch endpoint once before opening individual `/call` slots so warm cards paint
  // together in a single round-trip while cold misses / errors fall back to progressive paint.
  const hydrateBatch = Boolean(opts?.hydrateBatch);
  const hasUnsettled = settled.some((s) => !s);
  const subjectKey = subjects.map((s) => s.id).join(",");

  const batchQ = useQuery({
    queryKey: ["board-calls-batch", asof, subjectKey] as const,
    enabled: hydrateBatch && Boolean(asof) && subjects.length > 0 && hasUnsettled,
    staleTime: 0,
    gcTime: 0,
    retry: false,
    queryFn: async () => {
      const { data, error } = await api.GET("/theses/calls", {
        params: { query: { asof, cached_only: true } },
      });
      if (error || !data) throw error ?? new Error("Failed to read cached board calls");
      for (const card of data.calls) {
        qc.setQueryData(["call", card.thesis_id, asof], card);
      }
      return data;
    },
  });

  const waitingForBatch =
    hydrateBatch && Boolean(asof) && subjects.length > 0 && hasUnsettled && batchQ.isPending;

  // Launch order: smallest basket first, ties broken by the caller's order (a stable sort of
  // indices, so the ordering is deterministic across renders).
  const order = subjects
    .map((_s, i) => i)
    .sort((a, b) => (subjects[a].basket_size ?? 0) - (subjects[b].basket_size ?? 0) || a - b);

  const open = new Array<boolean>(subjects.length).fill(false);
  let slots = waitingForBatch ? 0 : CALL_CONCURRENCY;
  for (const i of order) {
    if (settled[i]) open[i] = true; // settled: enabled, but takes no slot
    else if (slots > 0) {
      open[i] = true;
      slots -= 1;
    }
  }

  return useQueries({
    queries: subjects.map((s, i) => {
      const q = callQuery(s.id, asof);
      return { ...q, enabled: q.enabled && open[i] };
    }),
  });
}

// --- display signals: read-only per-name indicators (docs/DISPLAY_SIGNALS.md) ---
export type DisplaySignalsResponse = components["schemas"]["DisplaySignalsResponse"];
export type MemberDisplaySignalsOut = components["schemas"]["MemberDisplaySignalsOut"];
export type DisplaySignal = components["schemas"]["DisplaySignal"];
export type DisplayHeadline = components["schemas"]["DisplayHeadline"];
export type DisplayMetric = components["schemas"]["DisplayMetric"];
export type DisplayEvent = components["schemas"]["DisplayEvent"];
export type DisplaySeries = components["schemas"]["DisplaySeries"];
export type DisplayBasis = components["schemas"]["DisplayBasis"];

// Per-name read-only indicators (SMA position/flips, …), re-derived at `asof` — quiet tape context
// beside the call, never an input to it. Compute-on-read: a refetch / as-of scrub writes nothing.
export function useDisplaySignals(thesisId: string, asof: string) {
  return useQuery({
    queryKey: ["display-signals", thesisId, asof] as const,
    enabled: Boolean(thesisId) && Boolean(asof),
    // the other compute-heavy read (MEASURED: 13–16 s on a 196-name basket) — same PR-1a policy as
    // the call: cache it for the window, retry once not three times, keep the previous columns up
    // (dimmed) through an as-of scrub instead of emptying the table
    staleTime: MONITOR_STALE_MS,
    retry: 1,
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === thesisId ? prev : undefined),
    queryFn: async () => {
      const { data, error } = await api.GET("/theses/{thesis_id}/display-signals", {
        params: { path: { thesis_id: thesisId }, query: { asof } },
      });
      if (error) throw error;
      return data;
    },
  });
}

// --- the shared "is this real?" DATA FLAGS (split plan S3) — compute-on-read, display-only ---
// Which numbers on a row rest on data the platform knows is wrong or cannot vouch for, why, and what clears
// it, plus each name's split rows. Never a call input, never stored, never a push alert (#7).
export type DataFlagsResponse = components["schemas"]["DataFlagsResponse"];
export type MemberDataFlagsOut = components["schemas"]["MemberDataFlagsOut"];
export type DataFlagOut = components["schemas"]["DataFlagOut"];
export type DataFlagSplitOut = components["schemas"]["DataFlagSplitOut"];
export type DataNoteOut = components["schemas"]["DataNoteOut"];

/** One thesis's flags at `asof` (the Cockpit table, the NamePanel, the Scoreboard drawer chart). The same
 *  policy as the display read: cached for the window, keep the previous marks up through a scrub. */
export function useThesisDataFlags(thesisId: string, asof: string) {
  return useQuery({
    queryKey: ["data-flags", thesisId, asof] as const,
    enabled: Boolean(thesisId) && Boolean(asof),
    staleTime: MONITOR_STALE_MS,
    retry: 1,
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === thesisId ? prev : undefined),
    queryFn: async () => {
      const { data, error } = await api.GET("/theses/{thesis_id}/data-flags", {
        params: { path: { thesis_id: thesisId }, query: { asof } },
      });
      if (error) throw error;
      return data;
    },
  });
}

/** Every flagged name across the active baskets at `asof` (the Admin list, the Board's ticker marks). */
export function useDataFlags(asof: string) {
  return useQuery({
    queryKey: ["data-flags", "all", asof] as const,
    enabled: Boolean(asof),
    staleTime: MONITOR_STALE_MS,
    retry: 1,
    queryFn: async () => {
      const { data, error } = await api.GET("/data-flags", { params: { query: { asof } } });
      if (error) throw error;
      return data;
    },
  });
}

// --- the Scoreboard (SCORE): the forward record scored — the calls log + the decision log ---
export type ScoreboardResponse = components["schemas"]["ScoreboardResponse"];
export type ScoreboardSummaryOut = components["schemas"]["ScoreboardSummaryOut"];
export type ScoreboardThesisOut = components["schemas"]["ScoreboardThesisOut"];
export type ScoreboardEpisodeOut = components["schemas"]["ScoreboardEpisodeOut"];
export type TransitionOut = components["schemas"]["TransitionOut"];
export type ScoreboardMetricOut = components["schemas"]["ScoreboardMetricOut"];
export type LateNightOut = components["schemas"]["LateNightOut"];
export type EpisodeOperatorOut = components["schemas"]["EpisodeOperatorOut"];
export type OperatorSpanOut = components["schemas"]["OperatorSpanOut"];

// the per-thesis slice of the /backtest run ledger (the name survives the Scoreboard's retired replay panel)
export type ScoreboardReplayThesisOut = components["schemas"]["ScoreboardReplayThesisOut"];

// the episode price-window (Slice 3, extended in Slice A, widened in Slice B): the drawer chart's
// on-demand OHLCV series (line draws close; OHLC/volume ride the wire for a later candlestick), each
// bar carrying sma50/sma200 context, plus the window's dated event families — insider_buys,
// insider_sells, corporate_events (every stored 8-K), activist_stakes (the 13D/G tape) — all capped
// at asof server-side on BOTH axes (no-lookahead)
export type ScoreboardPriceWindow = components["schemas"]["ScoreboardPriceWindowOut"];
export type PriceBar = components["schemas"]["PriceBar"];
export type InsiderBuyOut = components["schemas"]["InsiderBuyOut"];
export type InsiderSellOut = components["schemas"]["InsiderSellOut"];
export type CorporateEventOut = components["schemas"]["CorporateEventOut"];
export type ActivistStakeOut = components["schemas"]["ActivistStakeOut"];

// ONE aggregate GET (cross-thesis is the Scoreboard's nature — deliberately not a useCalls-style
// fan-out). Read-only on the server; archived theses ride by default (the record is not erased).
// `includeLate` (L1) picks the late-night READING (rows recorded after their night's next EDGAR open):
// null = the server's policy (the param is not sent at all), true = score them, false = set them aside.
// It is part of the key, so both readings cache side by side and flipping back is instant.
// `edition` (editions S4) picks WHICH edition is scored: null = the server's default edition (the param is
// not sent), 0 = the original record (the calls log), N >= 1 = the stored re-run Edition N. Part of the key,
// so switching editions back and forth is instant once each has loaded.
export function useScoreboard(
  asof: string,
  includeArchived = true,
  includeLate: boolean | null = null,
  edition: number | null = null,
) {
  return useQuery({
    queryKey: ["scoreboard", asof, includeArchived, includeLate, edition] as const,
    enabled: Boolean(asof),
    // the record changes at the nightly pass (the daily-run job invalidates ["scoreboard"]) and on a logged decision (now invalidated too)
    staleTime: MONITOR_STALE_MS,
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const { data, error } = await api.GET("/scoreboard", {
        params: {
          query: {
            asof,
            include_archived: includeArchived,
            ...(includeLate === null ? {} : { include_late: includeLate }),
            ...(edition === null ? {} : { edition }),
          },
        },
      });
      if (error) throw error;
      return data;
    },
  });
}

// Editions S4 — every edition the Scoreboard can show (Edition 0 = the original record first, then each
// stored re-run) and the server's default. Asof-independent: an edition is what it is. The ["scoreboard"]
// prefix keeps it under the daily pass's invalidation (S5 grows an edition nightly).
export type ScoreboardEditionOut = components["schemas"]["ScoreboardEditionOut"];
export type ScoreboardEditionsResponse = components["schemas"]["ScoreboardEditionsResponse"];
// Editions S7 — the quiet notice for seven days after the automatic cut published the newest edition
export type EditionCutNoticeOut = components["schemas"]["EditionCutNoticeOut"];

export function useScoreboardEditions() {
  return useQuery({
    queryKey: ["scoreboard", "editions"] as const,
    staleTime: MONITOR_STALE_MS,
    queryFn: async () => {
      const { data, error } = await api.GET("/scoreboard/editions");
      if (error) throw error;
      return data;
    },
  });
}

// Editions S6 — "what changed" from one edition to a later one, computed on read (asof-independent: the
// server compares through the earlier edition's last night). ENABLED only while the view is open, so the
// Scoreboard never pays for a comparison nobody asked for. The ["scoreboard"] prefix keeps it under the
// daily pass's invalidation (an edition that grows nightly moves the comparison).
export type ScoreboardEditionDiffResponse = components["schemas"]["ScoreboardEditionDiffResponse"];
export type EditionThesisDiffOut = components["schemas"]["EditionThesisDiffOut"];
export type EditionCompanyDiffOut = components["schemas"]["EditionCompanyDiffOut"];
export type EditionCompanyNightOut = components["schemas"]["EditionCompanyNightOut"];
export type EditionEpisodeDiffOut = components["schemas"]["EditionEpisodeDiffOut"];
export type EditionEpisodeSideOut = components["schemas"]["EditionEpisodeSideOut"];
export type EditionDiffCountsOut = components["schemas"]["EditionDiffCountsOut"];
export type EditionNightSpanOut = components["schemas"]["EditionNightSpanOut"];
export type EditionNightReadOut = components["schemas"]["EditionNightReadOut"];
export type EditionNightRunOut = components["schemas"]["EditionNightRunOut"];

export function useEditionDiff(from: number, to: number, enabled: boolean) {
  return useQuery({
    queryKey: ["scoreboard", "editions", "diff", from, to] as const,
    enabled,
    queryFn: async () => {
      const { data, error } = await api.GET("/scoreboard/editions/diff", {
        params: { query: { from, to } },
      });
      if (error) throw error;
      return data;
    },
  });
}

// One episode's asof-capped price window (Slice 3, extended in Slice A / R1) — the drawer chart's on-demand
// read. ENABLED only when the drawer is open for THIS episode AND there's a forward path to draw (the
// caller passes `enabled`; a no-forward-bar episode never fetches). Keyed by (thesis, security, start,
// asof): `start` is ADVISORY now (the FE sends the arm_date as a stable per-episode anchor) — the SERVER
// owns the effective relevance floor and returns the whole [floor, end] universe regardless (Slice A R1),
// so one cache entry per episode (expand changes the canvas size, not the window). asof caps the series
// (no-lookahead is enforced server-side too). Read-only; a refetch/asof-scrub writes nothing. `end` (the
// episode's exit_by) rides the query but not the key — the server caps at asof, so it can't vary the result.
// `edition` (editions S4): the edition whose drawer this is — null/absent = not sent (the server default);
// an edition >= 1 reads the overlays on the public clock. In the key so two editions never share a window.
export function useEpisodePriceWindow(
  args: {
    thesisId: string;
    securityId: string;
    start: string;
    end: string;
    asof: string;
    edition?: number | null;
  },
  enabled: boolean,
) {
  const { thesisId, securityId, start, end, asof } = args;
  const edition = args.edition ?? null;
  return useQuery({
    // the default read (no edition named) keeps its pre-editions key; a named edition extends it
    queryKey: [
      "episode-price-window",
      thesisId,
      securityId,
      start,
      asof,
      ...(edition === null ? [] : [edition]),
    ] as const,
    enabled: enabled && Boolean(thesisId) && Boolean(securityId) && Boolean(asof),
    queryFn: async () => {
      const { data, error } = await api.GET("/scoreboard/price-window", {
        params: {
          query: {
            thesis_id: thesisId,
            security_id: securityId,
            start,
            end,
            asof,
            ...(edition === null ? {} : { edition }),
          },
        },
      });
      if (error) throw error;
      return data;
    },
  });
}

// --- decision capture: the operator-decisions log (take / pass / close / void) ---
export type DecisionIn = components["schemas"]["DecisionIn"];
export type DecisionOut = components["schemas"]["DecisionOut"];

// The thesis's decision log, newest first (voided rows ride along flagged — grayed, never hidden).
export function useDecisions(thesisId: string, enabled = true) {
  return useQuery({
    queryKey: ["decisions", thesisId] as const,
    enabled: enabled && Boolean(thesisId),
    staleTime: MONITOR_STALE_MS, // MONITOR read; usePostDecision invalidates it on every append
    queryFn: async () => {
      const { data, error } = await api.GET("/theses/{thesis_id}/decisions", {
        params: { path: { thesis_id: thesisId } },
      });
      if (error) throw error;
      return data;
    },
  });
}

// Single-member company overlay read for dashboards (mirrors the Cockpit's NamePanel without
// computing display signals, scores, or data flags for the rest of a large basket). Prefixed with
// `dashboard-` so `invalidateDashboards` refreshes it automatically after any write.
export type MemberCardRefOut = components["schemas"]["MemberCardRefOut"];
export type MemberPanelResponse = components["schemas"]["MemberPanelResponse"];

export function useMemberPanel(
  thesisId: string | null,
  nameKey: string | null,
  asof: string,
) {
  return useQuery<MemberPanelResponse | null>({
    queryKey: ["dashboard-member-panel", thesisId, nameKey, asof] as const,
    enabled: Boolean(thesisId) && Boolean(nameKey) && Boolean(asof),
    staleTime: MONITOR_STALE_MS,
    retry: 1,
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const { data, error, response } = await api.GET("/theses/{thesis_id}/member-panel", {
        params: {
          path: { thesis_id: thesisId as string },
          query: { name: nameKey as string, asof },
        },
      });
      if (response?.status === 404) return null;
      if (error) throw error;
      return data ?? null;
    },
  });
}

// APPEND one decision (advisory only, #5 — this LOGS a fill/pass made elsewhere; nothing routes).
// A landed decision changes the derived position, so the CALL invalidates too (every asof, via the
// partial key match) and the card visibly flips — take → Managing; close → back to signals-driven.
export function usePostDecision(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: DecisionIn) => {
      const { data, error } = await api.POST("/theses/{thesis_id}/decisions", {
        params: { path: { thesis_id: thesisId } },
        body,
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["decisions", thesisId] });
      qc.invalidateQueries({ queryKey: ["call", thesisId] });
      // ThesisDetail carries the derived position too (its security_id drives the per-name panel's
      // "Position · this name" block) — refresh it so a logged take/close reflects immediately.
      qc.invalidateQueries({ queryKey: ["thesis", thesisId] });
      // a logged decision enters the Scoreboard's record and the dashboards that read decisions
      qc.invalidateQueries({ queryKey: ["scoreboard"] });
      invalidateDashboards(qc);
    },
  });
}

// The Workbench scored read: the value-chain segments + the four-meter scores per basket member,
// re-derived at `asof` (Option B — nothing persists; the UI always shows current numbers).
export function useWorkbenchScored(thesisId: string, asof: string) {
  return useQuery({
    queryKey: ["workbench-scored", thesisId, asof] as const,
    enabled: Boolean(thesisId) && Boolean(asof),
    // MONITOR read, and compute-heavy (MEASURED: ~3.3 s on 196 names) — same policy as the call and
    // display-signals. Every ratify / promote / price pull invalidates this key, so the window
    // never hides the operator's own write.
    staleTime: MONITOR_STALE_MS,
    retry: 1,
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === thesisId ? prev : undefined),
    queryFn: async () => {
      const { data, error } = await api.GET("/workbench/theses/{thesis_id}/scored", {
        params: { path: { thesis_id: thesisId }, query: { asof } },
      });
      if (error) throw error;
      return data;
    },
  });
}

// The authoring add-a-name typeahead (Slice 4b): a read-only discovery net over the current tenant's
// security master. Disabled until the operator types; the operator picks an exact row to place.
export function useResolveSecurities(query: string) {
  return useQuery({
    queryKey: ["workbench-securities", query] as const,
    enabled: query.trim().length > 0,
    queryFn: async () => {
      const { data, error } = await api.GET("/workbench/securities", {
        params: { query: { q: query, limit: 10 } },
      });
      if (error) throw error;
      return data;
    },
  });
}

// Surface an operator-supplied ETF ticker as a `fund` sleeve's master row (ETF Sleeve, Slice 1): the server
// resolves it (lookup-or-create) and marks it instrument_kind='etf', returning the SecurityMatchOut the FE
// adds to the basket as the sleeve member (the master row's instrument_kind is its marker). An EXPLICIT
// operator action (typing a ticker + click);
// retry:false (a one-shot resolve, re-click on failure). No scored-view invalidation here — the caller fires the
// existing ingest-prices (which re-derives the scored view) after adding the member. The dashboards ARE marked
// stale: the resolve can flip an EXISTING company's master row to a fund, which moves what a dashboard shows for
// it (the server stamps the company; this is the page's half). Unlike useResolveSecurities this
// needs NO prior master match (a thematic ETF absent from the master is the point).
async function postResolveEtf(ticker: string): Promise<SecurityMatchOut> {
  const { data, error } = await api.POST("/workbench/securities/resolve-etf", {
    body: { ticker },
  });
  if (error) throw error;
  return data;
}

export function useResolveEtf() {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: postResolveEtf,
    onSuccess: () => {
      invalidateDashboards(qc);
    },
  });
}

// Promote/save a structured thesis (the app's only mutation): create/update via full-replace upsert,
// then invalidate the Board list AND the scored read so the meters re-derive on the new structure.
// Scores are never sent — they re-derive on read. `identity_overrides` is optional at the call sites
// (defaulted here): only the explicit bind-anyway flow ever sends member ids — an override is a
// deliberate, per-promote choice, never ambient state a payload builder could accidentally carry.
export function usePromoteThesis() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (
      body: Omit<PromoteThesisRequest, "identity_overrides"> & { identity_overrides?: string[] },
    ) => {
      const { data, error } = await api.POST("/workbench/theses", {
        body: { ...body, identity_overrides: body.identity_overrides ?? [] },
      });
      if (error) throw error;
      return data;
    },
    onSuccess: (thesis) => {
      qc.invalidateQueries({ queryKey: ["theses"] });
      if (thesis?.id) {
        qc.invalidateQueries({ queryKey: ["thesis", thesis.id] });
        qc.invalidateQueries({ queryKey: ["workbench-scored", thesis.id] }); // re-score on edit
        // A basket edit changes WHICH names the call and the display members run over, so both
        // re-derive — without these the 10-minute MONITOR window would keep showing a card and a
        // tape computed over the OLD basket (PR-1a invalidation audit).
        qc.invalidateQueries({ queryKey: ["call", thesis.id] });
        qc.invalidateQueries({ queryKey: ["display-signals", thesis.id] });
      }
      invalidateDashboards(qc);
    },
  });
}

// Produce + persist the thesis's tiered discovery term set (the WRITER seam that discovery later READS): the
// keyword-gen LLM PROPOSES candidates, a deterministic guard tiers them, and the operator's SEEDS are the only
// SIGNAL. An EXPLICIT operator action (a mutation, fired by the "Produce term set" button — never on render).
// A re-run REGENERATES (preserves operator seeds, re-rolls the LLM broad terms) — not an append. On success
// invalidate the thesis so the stored `term_set` re-reads. This slice is PRODUCE + DISPLAY only; the edit UI
// (re-tier / add / remove a term by hand) is a later slice on the same object.
export function useProduceTerms(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { data, error } = await api.POST("/workbench/theses/{thesis_id}/terms", {
        params: { path: { thesis_id: thesisId } },
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["thesis", thesisId] });
    },
  });
}

// SAVE the operator's manually-edited term set — NO LLM (the writer seam with the LLM is `useProduceTerms`).
// The caller sends the FULL edited set ({term, tier}); the server re-stamps authorship by diffing the stored
// set (an untouched system_drafted term stays re-rollable). Returns the saved ThesisDetail — the caller adopts
// its RE-STAMPED term_set as the next working set (never an optimistic copy: the next edit must diff against
// the server's authorship, not a guessed one).
export function useEditTerms(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (terms: TermEdit[]) => {
      const { data, error } = await api.PUT("/workbench/theses/{thesis_id}/terms/edit", {
        params: { path: { thesis_id: thesisId } },
        body: { terms },
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["thesis", thesisId] });
    },
  });
}

// The tier RECOMMENDER (INVARIANT #10): the LLM recommends signal/broad + a one-line reason per term; the
// operator confirms via the EXISTING tier toggle. An explicit operator action (the "Recommend tiers" button) —
// DISPLAY-ONLY: the result is stashed in component state, never persisted, never invalidates the thesis
// (a recommendation changes nothing). retry:false — a Haiku one-shot, re-click on failure.
export function useRecommendTiers(thesisId: string) {
  return useMutation({
    retry: false,
    mutationFn: async () => {
      const { data, error } = await api.POST("/workbench/theses/{thesis_id}/recommend-tiers", {
        params: { path: { thesis_id: thesisId } },
      });
      if (error) throw error;
      return data; // TierRecommendation[]
    },
  });
}

// The extract query's OPTIONS, shared by the hook and the section runner — one key, one fetcher, one
// cache entry, however many observers (the row control, the FactsPanel, the section fan-out).
export function extractQueryOptions(securityId: string, thesisId?: string) {
  return {
    queryKey: ["workbench-extract", securityId, thesisId ?? null] as const,
    retry: false as const, // an explicit one-shot operator action — never auto-retry
    queryFn: async () => {
      // thesis_id is OPTIONAL + purity-only (SURFACE 1b): with it, the revenue_mix candidate carries a
      // GROUNDED purity ESTIMATE; without it (or when the seam declines) purity is today's located-only HUMAN.
      const { data, error } = await api.GET("/workbench/securities/{security_id}/extract", {
        params: {
          path: { security_id: securityId },
          query: thesisId ? { thesis_id: thesisId } : {},
        },
      });
      if (error) throw error;
      return data;
    },
  };
}

// Auto-extract candidate scoring facts from a security's latest 10-Q/10-K (hybrid-1). An EXPLICIT operator
// action: `enabled: false` so it NEVER fires on a render — the facts panel triggers it via `refetch()`.
export function useExtract(securityId: string, thesisId?: string) {
  return useQuery({ ...extractQueryOptions(securityId, thesisId), enabled: false });
}

// A fund sleeve's N-PORT holdings + basket overlap (ETF Sleeve, Slice 2a). `enabled: false` + fired by
// the drawer toggle's `refetch()` — the pull is a DELIBERATE operator click on the sleeve (the cost
// thread), never a render. Read-only server-side (response-only: no fact, no basket write); retry:false —
// an explicit one-shot, the drawer offers a retry. `asof` threads the Workbench's as-of so the filing
// picked is the one KNOWABLE then (#1); the response labels the holdings' report-period vintage.
export function useEtfHoldings(securityId: string, thesisId?: string, asof?: string) {
  return useQuery({
    queryKey: ["etf-holdings", securityId, thesisId ?? null, asof ?? null] as const,
    enabled: false,
    retry: false,
    queryFn: async () => {
      const { data, error } = await api.GET("/workbench/securities/{security_id}/etf-holdings", {
        params: {
          path: { security_id: securityId },
          query: {
            ...(thesisId ? { thesis_id: thesisId } : {}),
            ...(asof ? { asof } : {}),
          },
        },
      });
      if (error) throw error;
      return data;
    },
  });
}

async function postIngestPrices(securityId: string): Promise<PriceIngestOut> {
  const { data, error } = await api.POST("/workbench/securities/{security_id}/ingest-prices", {
    params: { path: { security_id: securityId } },
  });
  if (error) throw error;
  return data;
}

// Pull EOD bars for ONE security — the DECOUPLED price leg (writes fact_price_eod; incremental +
// cache-first server-side). An explicit per-name action (retry:false); success re-derives the scored
// view so the cap / "needs shares" label updates.
export function useIngestPrices() {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: postIngestPrices,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["workbench-scored"] });
      // New bars are an input to BOTH the call's price detectors and every price-based display
      // member (SMA, trailing returns, RVOL, relative strength), so a price pull must not leave a
      // 10-minute-stale card or tape behind it (PR-1a invalidation audit).
      qc.invalidateQueries({ queryKey: ["call"] });
      qc.invalidateQueries({ queryKey: ["display-signals"] });
      invalidateDashboards(qc);
    },
  });
}

/** The leaf values the re-tag accepts (the generated BusinessType union, sans null). */
export type BusinessTypeLeaf = NonNullable<
  components["schemas"]["SetBusinessTypeRequest"]["business_type"]
>;

async function postBusinessType(input: {
  securityId: string;
  businessType: BusinessTypeLeaf | null;
}) {
  const { data, error } = await api.POST("/workbench/securities/{security_id}/business-type", {
    params: { path: { security_id: input.securityId } },
    body: { business_type: input.businessType },
  });
  if (error) throw error;
  return data;
}

// Re-tag ONE security's BUSINESS TYPE (Business-Type M1) — the operator overruling the SIC maps for
// one name (#10); `businessType: null` CLEARS the re-tag (the visible revert, WB #1). Master-level
// identity (durable across theses; the server stores it only when it differs from the derived leaf),
// so success re-derives the scored surface everywhere it joins.
export function useSetBusinessType() {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: postBusinessType,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["workbench-scored"] });
      // The display `sector_rs` member GROUPS by business supersector, so a re-tag moves the
      // rotation strip. NOT the call: business type is display identity, never a call input.
      qc.invalidateQueries({ queryKey: ["display-signals"] });
      invalidateDashboards(qc);
    },
  });
}

// The narrative -> chain drafter (S5, the SECOND LLM seam) — now a KICK-OFF + POLL job (the draft takes minutes;
// held open as one request it 504'd at the proxy while the backend kept billing). `useStartDraft` POSTs and gets
// a job_id back (202); `useDraftJobStatus` polls for the result. Response-only: the job returns a draft and
// persists nothing; the operator ratifies + promotes.

// Kick off the draft job. retry:false — an expensive Opus pass must NEVER auto-retry (the server 409s a parallel
// run); the operator re-clicks on failure. `scope` is the optional fast lane (draft-scope PR-2): an OMITTED
// scope posts NO body — byte-identical to the pre-scope kick-off (the backend defaults an absent body to
// "full") — so the full-draft path's wire shape never moved; only an explicit scope rides as the body.
export function useStartDraft(thesisId: string) {
  return useMutation({
    retry: false,
    mutationFn: async (vars?: { scope?: DraftScope }) => {
      const scope = vars?.scope;
      const { data, error } = await api.POST("/workbench/theses/{thesis_id}/draft-chain", {
        params: { path: { thesis_id: thesisId } },
        ...(scope ? { body: { scope } } : {}),
      });
      if (error) throw error;
      return data; // DraftJobRef { job_id, status: "running" }
    },
  });
}

// Poll a kicked-off draft job. Enabled only once a job_id exists; polls every 2.5s WHILE the job is "running"
// and STOPS on a terminal status (done|failed). retry:false — a 404 (unknown/expired/restart-wiped job) is a
// terminal, visible failure (never an infinite spinner), not something to retry.
export function useDraftJobStatus(thesisId: string, jobId: string | null) {
  return useQuery({
    queryKey: ["workbench-draft-job", thesisId, jobId] as const,
    enabled: !!jobId,
    retry: false,
    refetchInterval: (query) => (query.state.data?.status === "running" ? 2500 : false),
    queryFn: async () => {
      const { data, error } = await api.GET(
        "/workbench/theses/{thesis_id}/draft-chain/jobs/{job_id}",
        { params: { path: { thesis_id: thesisId, job_id: jobId as string } } },
      );
      if (error) throw error;
      return data; // DraftJobStatus { job_id, status, result, error }
    },
  });
}

// A BACKGROUND JOB writes facts server-side, so nothing in the client's cache knows the data moved.
// When its poll reaches the terminal `done`, invalidate what the job could have changed — ONCE per
// job (a ref keyed on job_id: the poll keeps re-rendering, and an invalidate storm would re-fire the
// very reads PR-1a exists to stop). A `failed` job wrote nothing worth re-reading; the poll's own
// error surface stays the operator's signal.
function useInvalidateOnJobDone(
  jobId: string | null,
  status: string | undefined,
  keys: readonly unknown[][],
  options: { dashboards?: boolean } = {},
) {
  const qc = useQueryClient();
  const latestKeys = useRef(keys);
  latestKeys.current = keys;
  const withDashboards = useRef(options.dashboards === true);
  withDashboards.current = options.dashboards === true;
  const firedFor = useRef<string | null>(null);
  useEffect(() => {
    if (!jobId || status !== "done" || firedFor.current === jobId) return;
    firedFor.current = jobId;
    for (const queryKey of latestKeys.current) qc.invalidateQueries({ queryKey });
    if (withDashboards.current) invalidateDashboards(qc);
  }, [jobId, status, qc]);
}

// Poll an on-promote new-member ingest job (PR-4): enabled only once a job_id exists; polls every 2.5s
// while the job is queued/running and STOPS on a terminal status (done|failed). retry:false — a 404
// (unknown/expired/restart-wiped job) is a terminal, VISIBLE failure line (the nightly cron remains the
// backstop that ingests everything), never an infinite spinner.
export function useIngestJobStatus(thesisId: string, jobId: string | null) {
  const q = useQuery({
    queryKey: ["workbench-ingest-job", thesisId, jobId] as const,
    enabled: !!jobId,
    retry: false,
    refetchInterval: (query) => {
      const s = query.state.data?.status;
      return s === "queued" || s === "running" ? 2500 : false;
    },
    queryFn: async () => {
      const { data, error } = await api.GET("/workbench/theses/{thesis_id}/ingest/jobs/{job_id}", {
        params: { path: { thesis_id: thesisId, job_id: jobId as string } },
      });
      if (error) throw error;
      return data; // IngestJobStatusOut { job_id, status, result, error }
    },
  });
  // The job ingested Form 4 + EOD for the newly-promoted members: THIS thesis's card, tape, and
  // scored view all read those facts (PR-1a invalidation audit).
  useInvalidateOnJobDone(jobId, q.data?.status, [
    ["call", thesisId],
    ["display-signals", thesisId],
    ["workbench-scored", thesisId],
  ], { dashboards: true });
  return q;
}

// X1 — the staged onboarding queue SCOPED to one thesis's members: what the Workbench polls after a promote
// whose cold names were QUEUED (`PromoteOut.onboarding`). Polls every 15s while a name is still waiting
// (queued / in progress) and stops once none is; each time more names finish loading, this thesis's card,
// tape and scored view re-read (their facts just landed). retry:false — an error is a visible line.
export function useThesisOnboarding(thesisId: string, enabled: boolean) {
  const q = useQuery({
    queryKey: ["workbench-onboarding", thesisId] as const,
    enabled: enabled && !!thesisId,
    retry: false,
    refetchInterval: (query) => {
      const c = query.state.data?.counts;
      return c && (c.queued ?? 0) + (c.in_progress ?? 0) > 0 ? 15_000 : false;
    },
    queryFn: async () => {
      const { data, error } = await api.GET("/workbench/theses/{thesis_id}/onboarding", {
        params: { path: { thesis_id: thesisId } },
      });
      if (error) throw error;
      return data;
    },
  });
  const qc = useQueryClient();
  const done = q.data?.counts?.done;
  const seen = useRef<{ thesisId: string; done: number } | null>(null);
  useEffect(() => {
    if (done === undefined) return;
    if (seen.current?.thesisId === thesisId && done > seen.current.done) {
      for (const queryKey of [
        ["call", thesisId],
        ["display-signals", thesisId],
        ["workbench-scored", thesisId],
      ]) {
        qc.invalidateQueries({ queryKey });
      }
      invalidateDashboards(qc);
    }
    seen.current = { thesisId, done };
  }, [done, thesisId, qc]);
  return q;
}

// --- Run loader (the saved-draft-run picker, a dev/test cost-saver) ---
// List a thesis's saved draft runs, newest-first. GATED backend-side by ALPHADECK_RUN_LOADER_ENABLED: when the
// loader is disabled the endpoint 404s -> this query `isError`, and the picker self-hides (the single flag drives
// both). retry:false so a disabled endpoint isn't hammered; enabled only once a thesis id exists.
export function useThesisRuns(thesisId: string) {
  return useQuery({
    queryKey: ["workbench-runs", thesisId] as const,
    enabled: Boolean(thesisId),
    retry: false,
    queryFn: async () => {
      const { data, error } = await api.GET("/workbench/theses/{thesis_id}/runs", {
        params: { path: { thesis_id: thesisId } },
      });
      if (error) throw error;
      return data; // SavedRunSummary[]
    },
  });
}

// Load ONE saved run on demand (the operator picked it): a GET-by-id as a MUTATION so the picker can
// `mutateAsync(runId)` and hand the returned ChainDraftOut straight to the editor's applyDraft — no refetch
// dance, no fire-on-render. retry:false — a stale/unknown run surfaces as a visible failure the operator retries.
export function useLoadThesisRun(thesisId: string) {
  return useMutation({
    retry: false,
    mutationFn: async (runId: string) => {
      const { data, error } = await api.GET("/workbench/theses/{thesis_id}/runs/{run_id}", {
        params: { path: { thesis_id: thesisId, run_id: runId } },
      });
      if (error) throw error;
      return data; // ChainDraftOut — the same shape the draft endpoint returns
    },
  });
}

// --- Triage session (the resumable prune) — GET restore / PUT autosave / DELETE start-over ---
// The editor's whole working state, one opaque blob per thesis. The FE owns the `state` shape (triageSession.ts);
// the backend is a dumb store. See workbench/triage_store.py.

// Restore this thesis's saved prune session. Enabled only in edit mode (the caller passes `enabled`), retry:false
// so a load fault surfaces as `isError` (the editor shows a retry, NEVER seeds fresh — a transient error must not
// look like "no session"). `session` is the envelope, or null for genuinely-absent (→ seed fresh).
export function useTriageSession(thesisId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["triage-session", thesisId] as const,
    enabled: enabled && Boolean(thesisId),
    retry: false,
    queryFn: async () => {
      const { data, error, response } = await api.GET(
        "/workbench/theses/{thesis_id}/triage-session",
        { params: { path: { thesis_id: thesisId } } },
      );
      // A 404 can NEVER mask a real saved session — an existing session is 200 {session:…} and "none yet" is
      // 200 {session:null}. A 404 means route-missing (a backend/frontend deploy skew) or thesis-not-in-tenant
      // (then you couldn't be editing it). So treat 404 as "no session" → mount fresh, NOT a hard block. Only
      // 5xx/network (which CAN hide an existing prune) stay `isError` → the retry gate (fix #1).
      if (response.status === 404) return { session: null };
      if (error) throw error;
      return data; // TriageSessionGet { session: TriageSessionEnvelope | null }
    },
  });
}

// Autosave (debounced by the caller). retry:2 — a transient blip retries quietly; a sustained failure surfaces
// as `isError` (the loud "Not saved" indicator + manual retry).
export function usePutTriageSession(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: 2,
    mutationFn: async (body: TriageSessionPut) => {
      const { data, error } = await api.PUT("/workbench/theses/{thesis_id}/triage-session", {
        params: { path: { thesis_id: thesisId } },
        body,
      });
      if (error) throw error;
      return data; // TriageSessionEnvelope
    },
    // Keep the RESTORE cache in sync with every autosave. Without this, the ["triage-session", id] query holds
    // whatever the FIRST GET returned (often {session:null}, before any prune existed) and re-opening the editor
    // restores THAT stale value — the prune appears gone even though the server has it. Writing the fresh envelope
    // into the cache makes a re-open (SPA nav or edit-toggle, no full reload) restore the latest saved state.
    onSuccess: (envelope) =>
      qc.setQueryData(["triage-session", thesisId], { session: envelope }),
  });
}

// Discard the saved session (the operator's explicit "start over"). Set the restore cache to null (not just
// invalidate) so a same-mount remount seeds fresh immediately — no race with a refetch re-reading the session.
export function useDeleteTriageSession(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async () => {
      const { error } = await api.DELETE("/workbench/theses/{thesis_id}/triage-session", {
        params: { path: { thesis_id: thesisId } },
      });
      if (error) throw error;
    },
    onSuccess: () => qc.setQueryData(["triage-session", thesisId], { session: null }),
  });
}

// The FLAG-explanation drafter (M4b — the ONE LLM seam): a plain-English read of a FLAG candidate, grounded
// in its located passage, shown ALONGSIDE the raw text. Same explicit pattern as useExtract (`enabled: false`
// — fired by the "Explain" button via refetch(), never on a render; cached in-session per candidate). The
// explanation is a DISPLAY aid only: it carries no value and never rides the ratify body. Fail-open — the
// endpoint never 5xxs, returning {grounded:false} when the LLM is unavailable, so the panel works as today.
export function useExplainFlag(candidate: ExtractedFact) {
  return useQuery({
    queryKey: ["flag-explain", candidate.source_ref, candidate.fact_type] as const,
    enabled: false,
    queryFn: async () => {
      const { data, error } = await api.POST("/workbench/facts/explain", { body: candidate });
      if (error) throw error;
      return data;
    },
  });
}

// Ratify a confirmed scoring fact (hybrid-2a) — the operator's FINAL values written via ingest_*. On success
// invalidate the scored read so the meter re-derives (Option B; nothing persists in the UI).
export function useRatifyFact() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: RatifyFactBody) => {
      const { data, error } = await api.POST("/workbench/facts", { body });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["workbench-scored"] }); // the meter re-derives
      // a ratified fact can move the CALL too (a catalyst conviction turns Key-1; a shares fact
      // completes a cap) — refresh every observed call read (partial key: all theses, all asofs)
      qc.invalidateQueries({ queryKey: ["call"] });
      // NOT display-signals (PR-1a invalidation audit): the only display member that reads a share
      // count is `etf_flow`, and it reads `fact_fund_shares` (the ETF sample table) — never the
      // `fact_shares_outstanding` this ratify writes. A ratified fact reaches no display member.
      invalidateDashboards(qc); // the cross-card dashboards (a ratified fact can move a cap or a call)
    },
  });
}

// --- spine-list authoring: the catalyst SURFACE + kill criteria (sole-writer endpoints) ---

export function usePutCatalysts(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: CatalystIn[]) => {
      const { data, error } = await api.PUT("/theses/{thesis_id}/catalysts", {
        params: { path: { thesis_id: thesisId } },
        body,
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["thesis", thesisId] }); // the calendar re-reads
      qc.invalidateQueries({ queryKey: ["call", thesisId] }); // the catalyst surface rides the card
      qc.invalidateQueries({ queryKey: ["build-studio", thesisId] });
      qc.invalidateQueries({ queryKey: ["playbooks"] });
      invalidateDashboards(qc);
    },
  });
}

// --- V2 W6d: make a calendar row COUNT toward the call (the counting route) ---
// One PUT per statement: switch on / change / switch off. The server answers the saved ThesisDetail, which replaces
// the cached one; the card's call read is invalidated so it re-renders. The body is exactly CatalystCountingIn
// (the server refuses any other key).
export type CatalystCountingIn = components["schemas"]["CatalystCountingIn"];
export type CatalystCountingOut = components["schemas"]["CatalystCountingOut"];

export function useCatalystCounting(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { entryId: string; body: CatalystCountingIn }) => {
      const { data, error } = await api.PUT("/theses/{thesis_id}/catalysts/{entry_id}/counting", {
        params: { path: { thesis_id: thesisId, entry_id: v.entryId } },
        body: v.body,
      });
      if (error) throw error;
      return data;
    },
    onSuccess: (data) => {
      qc.setQueryData(["thesis", thesisId], data); // the server's answer IS the saved card
      qc.invalidateQueries({ queryKey: ["call", thesisId] }); // the call re-reads
      invalidateDashboards(qc);
    },
  });
}
// --- end V2 W6d ---

// --- the SPAC Radar (slices 1+2): the tape read + the reversible act-ons ---

export type RadarSpacOut = components["schemas"]["RadarSpacOut"];
export type SpacEventOut = components["schemas"]["SpacEventOut"];
export type SpacMatchOut = components["schemas"]["SpacMatchOut"];
export type SpacAttachOut = components["schemas"]["SpacAttachOut"];
export type RadarInboxRequest = components["schemas"]["RadarInboxRequest"];
export type RadarInboxOut = components["schemas"]["RadarInboxOut"];
export type RadarIposOut = components["schemas"]["RadarIposOut"];
export type IpoEventOut = components["schemas"]["IpoEventOut"];
export type IpoMatchOut = components["schemas"]["IpoMatchOut"];
export type RadarLifecycleOut = components["schemas"]["RadarLifecycleOut"];
export type RadarLifecycleAlertOut = components["schemas"]["RadarLifecycleAlertOut"];

// The blank-check transition tape: latest version per filing + read-time deal state + per-thesis
// term matches. Pull-only (#7 — the radar never notifies); the cron feeds it nightly.
export function useRadarSpac(days = 90) {
  return useQuery({
    queryKey: ["radar-spac", days] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/radar/spac", { params: { query: { days } } });
      if (error) throw error;
      return data;
    },
  });
}

// attach ⇄ detach: the one-click add and its visible inverse (#1); the click IS the operator's
// decision on the radar's recommendation (#10). Invalidates the tape (in_basket_of), the thesis
// spine, and the scored view so the new member appears everywhere it should.
export function useSpacAttach() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { thesis_id: string; cik: string; detach?: boolean }) => {
      const path = v.detach ? "/radar/spac/detach" : "/radar/spac/attach";
      const { data, error } = await api.POST(path, {
        body: { thesis_id: v.thesis_id, cik: v.cik },
      });
      if (error) throw error;
      return data;
    },
    onSuccess: (_d, v) => {
      qc.invalidateQueries({ queryKey: ["radar-spac"] });
      qc.invalidateQueries({ queryKey: ["theses"] });
      qc.invalidateQueries({ queryKey: ["thesis", v.thesis_id] });
      qc.invalidateQueries({ queryKey: ["workbench-scored"] });
      // attach/detach CHANGES BASKET MEMBERSHIP — the same reason usePromoteThesis invalidates
      // these: the card and the tape are computed over the basket (PR-1a invalidation audit).
      qc.invalidateQueries({ queryKey: ["call", v.thesis_id] });
      qc.invalidateQueries({ queryKey: ["display-signals", v.thesis_id] });
      invalidateDashboards(qc);
    },
  });
}

// --- the fund launch radar (docs/FUND_RADAR.md): display only, never a call input ---

export type RadarFundsOut = components["schemas"]["RadarFundsOut"];
export type FundLaunchesOut = components["schemas"]["FundLaunchesOut"];
export type FundFilingOut = components["schemas"]["FundFilingOut"];
export type FundOut = components["schemas"]["FundOut"];
export type FundMatchOut = components["schemas"]["FundMatchOut"];
export type FundAttachOut = components["schemas"]["FundAttachOut"];

// The fund tape: one row per FILING, newest first. matchedOnly trims the rows only; the counts always
// cover the whole window (the "show all (N unmatched)" toggle reads them).
export function useRadarFunds(opts: { days?: number; includePrivate?: boolean; matchedOnly?: boolean }) {
  const days = opts.days ?? 90;
  const include_private = opts.includePrivate ?? false;
  const matched_only = opts.matchedOnly ?? true;
  return useQuery({
    queryKey: ["radar-funds", days, include_private, matched_only] as const,
    staleTime: MONITOR_STALE_MS,
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const { data, error } = await api.GET("/radar/funds", {
        params: { query: { days, include_private, matched_only } },
      });
      if (error) throw error;
      return data;
    },
  });
}

// One card's fund launches as of a night (the Cockpit's quiet line). Its own query so it never slows the
// card; invalidated by attach/detach (in_etfs).
export function useFundLaunches(thesisId: string, asof: string, days = 90) {
  return useQuery({
    queryKey: ["fund-launches", thesisId, asof, days] as const,
    enabled: Boolean(thesisId) && Boolean(asof),
    staleTime: MONITOR_STALE_MS,
    retry: 1,
    queryFn: async () => {
      const { data, error } = await api.GET("/theses/{thesis_id}/fund-launches", {
        params: { path: { thesis_id: thesisId }, query: { asof, days } },
      });
      if (error) throw error;
      return data;
    },
  });
}

// add to ETFs ⇄ remove: the operator's click on the radar's recommendation (#10), reversible (#1).
// The server files the fund in the card's ETFs link (a silent link: it never counts toward the call) and, on an
// add, starts the fund's data load the way a promote does (V2 W7b): the answer's `ingest` (loading now) or
// `onboarding` (queued). The caller pulls no prices (the price pull is the steward's).
export function useFundAttach() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { thesis_id: string; symbol: string; detach?: boolean }) => {
      const path = v.detach ? "/radar/funds/detach" : "/radar/funds/attach";
      const { data, error } = await api.POST(path, {
        body: { thesis_id: v.thesis_id, symbol: v.symbol },
      });
      if (error) throw error;
      return data;
    },
    onSuccess: (_d, v) => {
      qc.invalidateQueries({ queryKey: ["radar-funds"] });
      qc.invalidateQueries({ queryKey: ["fund-launches", v.thesis_id] });
      qc.invalidateQueries({ queryKey: ["theses"] });
      qc.invalidateQueries({ queryKey: ["thesis", v.thesis_id] });
      qc.invalidateQueries({ queryKey: ["workbench-scored"] });
      qc.invalidateQueries({ queryKey: ["call", v.thesis_id] });
      qc.invalidateQueries({ queryKey: ["display-signals", v.thesis_id] });
      invalidateDashboards(qc);
    },
  });
}

// --- Radar V2: Send to Build Studio Inbox (reversible), New IPOs, and Lifecycle Alerts ---

export function useRadarSendToInbox() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: RadarInboxRequest & { remove?: boolean }) => {
      const { remove, ...body } = v;
      const path = remove ? "/radar/remove-from-inbox" : "/radar/send-to-inbox";
      const { data, error } = await api.POST(path, { body });
      if (error) throw error;
      return data;
    },
    onSuccess: (_d, v) => {
      qc.invalidateQueries({ queryKey: ["radar-spac"] });
      qc.invalidateQueries({ queryKey: ["radar-funds"] });
      qc.invalidateQueries({ queryKey: ["fund-launches", v.thesis_id] });
      qc.invalidateQueries({ queryKey: ["radar-ipos"] });
      qc.invalidateQueries({ queryKey: ["build-studio", v.thesis_id] });
      qc.invalidateQueries({ queryKey: ["build-inbox-counts"] });
    },
  });
}

export function useRadarIpos(opts: { days?: number; matchedOnly?: boolean } = {}) {
  const days = opts.days ?? 90;
  const matched_only = opts.matchedOnly ?? true;
  return useQuery({
    queryKey: ["radar-ipos", days, matched_only] as const,
    staleTime: MONITOR_STALE_MS,
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const { data, error } = await api.GET("/radar/ipos", {
        params: { query: { days, matched_only } },
      });
      if (error) throw error;
      return data;
    },
  });
}

export function useRadarLifecycle(days = 90) {
  return useQuery({
    queryKey: ["radar-lifecycle", days] as const,
    staleTime: MONITOR_STALE_MS,
    queryFn: async () => {
      const { data, error } = await api.GET("/radar/lifecycle", {
        params: { query: { days } },
      });
      if (error) throw error;
      return data;
    },
  });
}

// "+ vote catalyst" — prefill ONE display-calendar entry (read-modify-PUT through the sole writer;
// NEVER an auto fact_catalyst: that arms Key-1 and stays the ratify path's). Idempotent by label.
export function useSpacCatalyst() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { thesisId: string; label: string }) => {
      const detail = await api.GET("/theses/{thesis_id}", {
        params: { path: { thesis_id: v.thesisId } },
      });
      if (detail.error) throw detail.error;
      const current: CatalystIn[] = (detail.data?.catalysts ?? []).map((c) => ({
        id: c.id, // V2 W6b: keep each row's identity (a counting entry is keyed by it)
        label: c.label,
        kind: c.kind ?? null,
        when_date: c.when_date ?? null,
        when_label: c.when_label ?? null,
      }));
      if (current.some((c) => c.label === v.label)) return { already: true };
      const { error } = await api.PUT("/theses/{thesis_id}/catalysts", {
        params: { path: { thesis_id: v.thesisId } },
        body: [...current, { label: v.label, kind: "spac", when_date: null, when_label: "TBD" }],
      });
      if (error) throw error;
      return { already: false };
    },
    onSuccess: (_d, v) => {
      qc.invalidateQueries({ queryKey: ["thesis", v.thesisId] });
      qc.invalidateQueries({ queryKey: ["call", v.thesisId] });
      invalidateDashboards(qc);
    },
  });
}

// #7: the durable exclusion set — Save persists the editor's pruning (session decisions ∪ the
// carried-forward prior NOs) so a re-draft never re-surfaces a rejected name as fresh work.
export function usePutExclusions(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: ExclusionIn[]) => {
      const { data, error } = await api.PUT("/theses/{thesis_id}/exclusions", {
        params: { path: { thesis_id: thesisId } },
        body,
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["thesis", thesisId] });
      invalidateDashboards(qc);
    },
  });
}

export function usePutKillCriteria(thesisId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: KillCriterionIn[]) => {
      const { data, error } = await api.PUT("/theses/{thesis_id}/kill-criteria", {
        params: { path: { thesis_id: thesisId } },
        body,
      });
      if (error) throw error;
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["thesis", thesisId] });
      qc.invalidateQueries({ queryKey: ["call", thesisId] }); // the counter-case re-derives
      qc.invalidateQueries({ queryKey: ["build-studio", thesisId] });
      invalidateDashboards(qc);
    },
  });
}

// --- Admin (ops surface, Slice 1): freshness/health READS + the explicit "Run daily now" trigger ---
export type AdminStatusOut = components["schemas"]["AdminStatusOut"];
export type AdminRunOut = components["schemas"]["AdminRunOut"];
// the standing "Nightly issues" block (what about the nightly pass is true now) and the quiet count of companies
// SEC has no fundamentals for, outside it
export type AdminNightlyIssuesOut = components["schemas"]["AdminNightlyIssuesOut"];
export type AdminNoSecFactsOut = components["schemas"]["AdminNoSecFactsOut"];
// One stale FEED row on the freshness panel (a price tape, or an ETF sleeve's fund-shares samples —
// `kind` says which, because the two are repaired differently).
export type AdminStaleTapeOut = components["schemas"]["AdminStaleTapeOut"];
// T4 — one split-basis defect (a stored price tape mixing two split bases: island / cliff / flap)
export type AdminSplitDefectOut = components["schemas"]["AdminSplitDefectOut"];
// T4 — a SETTLED flap: the stored history flipped basis and back, but every night's view reads one basis
export type AdminSplitSettledOut = components["schemas"]["AdminSplitSettledOut"];
// one (thesis, night) recorded ONLY late — covered on Admin, set aside on the Scoreboard (L1)
export type AdminLateOnlyNightOut = components["schemas"]["AdminLateOnlyNightOut"];
// MISSING CLOSES (2026-10-23) — the night's quiet line + the loud still-missing closes; one company row each
export type AdminMissingClosesOut = components["schemas"]["AdminMissingClosesOut"];
export type AdminMissingCloseOut = components["schemas"]["AdminMissingCloseOut"];
export type AdminArrivedCloseOut = components["schemas"]["AdminArrivedCloseOut"];
// S28 — the company-list refresh's line and the conflicts it left unapplied
export type AdminMasterRefreshOut = components["schemas"]["AdminMasterRefreshOut"];
export type AdminMasterConflictOut = components["schemas"]["AdminMasterConflictOut"];
export type AdminConflictHolderOut = components["schemas"]["AdminConflictHolderOut"];
// S28 PR 2 — the steward's acknowledgment of a conflict and the steward's rename (each with its inverse)
export type AdminConflictAckOut = components["schemas"]["AdminConflictAckOut"];
export type AdminTickerChangeOut = components["schemas"]["AdminTickerChangeOut"];
export type AdminRunsOut = components["schemas"]["AdminRunsOut"];
export type AdminRunJobRef = components["schemas"]["AdminRunJobRef"];
export type AdminRunJobStatus = components["schemas"]["AdminRunJobStatus"];

// The freshness + cron-health summary. POLLS at 60s — a READ only: the operator-initiated invariant
// governs the run TRIGGER, never reads, and the refresh keeps the dead-man's readout honest while the
// tab sits open (a stale "current" would defeat the page's whole point).
export function useAdminStatus() {
  return useQuery({
    queryKey: ["admin-status"] as const,
    refetchInterval: 60_000,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/status");
      if (error) throw error;
      return data;
    },
  });
}

// The Issues tab (GET /admin/issues): what is open now, the issue log's last days, the quiet facts. READ-only.
// Polls at 120 s, slower than the status read (60 s): the tab's label carries a quiet count of what is open, so the
// read runs on every Admin tab, and nothing on it is owed.
export type AdminIssuesOut = components["schemas"]["AdminIssuesOut"];
export type AdminIssueOut = components["schemas"]["AdminIssueOut"];
export type AdminIssueFactOut = components["schemas"]["AdminIssueFactOut"];
export function useAdminIssues(days = 7) {
  return useQuery({
    queryKey: ["admin-issues", days] as const,
    refetchInterval: 120_000,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/issues", { params: { query: { days } } });
      if (error) throw error;
      return data;
    },
  });
}

// The run history — parsed run-of-record artifacts, newest first (a pure file read server-side).
export function useAdminRuns(limit = 20) {
  return useQuery({
    queryKey: ["admin-runs", limit] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/runs", { params: { query: { limit } } });
      if (error) throw error;
      return data;
    },
  });
}

// Kick off the full daily pass (live EDGAR ingest + call-of-record + run log). retry:false — an
// expensive multi-minute live pull must NEVER auto-retry (the server 409s a parallel run); the
// operator re-clicks. Fired ONLY by the explicit button — never on mount/render (the invariant).
export function useStartDailyRun() {
  return useMutation({
    retry: false,
    mutationFn: async () => {
      const { data, error } = await api.POST("/admin/run-daily");
      if (error) throw error;
      return data; // AdminRunJobRef { job_id, status: "running" }
    },
  });
}

// Poll a kicked-off daily run every 5s WHILE it is "running"; stops on a terminal status. retry:false —
// a 404 (expired/restart-wiped registry) is a terminal, VISIBLE "lost from view" (the run itself may
// still finish server-side; the run history is the durable authority), never an infinite spinner.
export function useDailyRunJob(jobId: string | null) {
  const q = useQuery({
    queryKey: ["admin-run-job", jobId] as const,
    enabled: !!jobId,
    retry: false,
    refetchInterval: (query) => (query.state.data?.status === "running" ? 5000 : false),
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/run-daily/jobs/{job_id}", {
        params: { path: { job_id: jobId as string } },
      });
      if (error) throw error;
      return data; // AdminRunJobStatus { job_id, status, result, error }
    },
  });
  // The daily pass ingests live facts and appends each thesis's call-of-record — it moves EVERY
  // monitor read at once, across all theses and as-ofs (partial keys). Without this the operator
  // would sit in front of a 10-minute-stale Board after watching the run finish (PR-1a audit).
  useInvalidateOnJobDone(jobId, q.data?.status, [
    ["theses"],
    ["call"],
    ["display-signals"],
    ["scoreboard"],
  ], { dashboards: true });
  return q;
}

// --- Price feed repairs (T2 + Q8): the operator's ratification of the nightly tape monitor ---
// The panel itself rides /admin/status (`price_repairs`); these are its WRITES — each fired ONLY by an
// explicit click, each with a visible inverse (Adopt/Set ⇄ Undo, Acknowledge ⇄ Revoke). retry:false — a
// repair is a decision, never auto-retried; a 409 (nothing to change / the master moved) is shown, not
// re-sent. Every success refreshes the status read so the click shows at once.
export type AdminPriceRepairsOut = components["schemas"]["AdminPriceRepairsOut"];
export type AdminRenamedRowOut = components["schemas"]["AdminRenamedRowOut"];
export type AdminUnpriceableRowOut = components["schemas"]["AdminUnpriceableRowOut"];
export type AdminPriceSymbolChangeOut = components["schemas"]["AdminPriceSymbolChangeOut"];
export type AdminPriceFeedAckOut = components["schemas"]["AdminPriceFeedAckOut"];
export type AdminProbeCandidateOut = components["schemas"]["AdminProbeCandidateOut"];
export type AdminDeregistrationOut = components["schemas"]["AdminDeregistrationOut"];
export type AdminDeregistrationEventOut = components["schemas"]["AdminDeregistrationEventOut"];

function useAdminRepair<TVars, TData>(fn: (vars: TVars) => Promise<TData>) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: fn,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["admin-status"] });
      // a symbol, CIK, acknowledgement or limited-history change moves what a dashboard shows
      invalidateDashboards(qc);
    },
  });
}

// ADOPT a renamed name's probed successor, or a never-priced name's probed candidate (sets price_symbol, basis
// operator:adopt; Undo restores it). `confirmClass` (W4-3) = the steward checked the price basis of a candidate whose
// class mark differs from the member's: sent as `confirm_class: true`, and only then, so every other Adopt keeps the
// body it always sent.
export function useAdoptPriceSymbol() {
  return useAdminRepair(async (vars: { securityId: string; symbol: string; confirmClass?: boolean }) => {
    const { data, error } = await api.POST("/admin/price-feed/{security_id}/adopt", {
      params: { path: { security_id: vars.securityId } },
      body: vars.confirmClass ? { symbol: vars.symbol, confirm_class: true } : { symbol: vars.symbol },
    });
    if (error) throw error;
    return data;
  });
}

// SET a typed vendor symbol on an unpriceable name (validated server-side by ONE vendor fetch).
export function useSetPriceSymbol() {
  return useAdminRepair(async (vars: { securityId: string; symbol: string }) => {
    const { data, error } = await api.POST("/admin/price-feed/{security_id}/set-symbol", {
      params: { path: { security_id: vars.securityId } },
      body: { symbol: vars.symbol },
    });
    if (error) throw error;
    return data;
  });
}

// UNDO an Adopt / a Set — the exact restore of the prior master values.
export function useUndoPriceSymbolChange() {
  return useAdminRepair(async (vars: { changeId: string }) => {
    const { data, error } = await api.POST("/admin/price-feed/changes/{change_id}/undo", {
      params: { path: { change_id: vars.changeId } },
    });
    if (error) throw error;
    return data;
  });
}

// ACKNOWLEDGE an unpriceable name ("keep it, unpriced" — quiet from the next pass; Revoke undoes it).
export function useAcknowledgeUnpriceable() {
  return useAdminRepair(async (vars: { securityId: string; reason?: string }) => {
    const reason = vars.reason?.trim();
    const { data, error } = await api.POST("/admin/price-feed/{security_id}/acknowledge", {
      params: { path: { security_id: vars.securityId } },
      body: reason ? { reason } : {},
    });
    if (error) throw error;
    return data;
  });
}

// REVOKE an acknowledgment — the name is a loud unpriceable row again from the next pass.
export function useRevokeAcknowledgment() {
  return useAdminRepair(async (vars: { ackId: string }) => {
    const { data, error } = await api.POST("/admin/price-feed/acks/{ack_id}/revoke", {
      params: { path: { ack_id: vars.ackId } },
    });
    if (error) throw error;
    return data;
  });
}

// --- Company list conflicts (S28 PR 2): the steward's actions on the card's rows, each by the conflict's key ---
// ACKNOWLEDGE a conflict ("seen, keep as is", a reason required): a flag, never a fix; Revoke undoes it.
export function useAcknowledgeConflict() {
  return useAdminRepair(async (vars: { key: string; reason: string }) => {
    const { data, error } = await api.POST("/admin/company-list/conflicts/acknowledge", {
      body: { key: vars.key, reason: vars.reason.trim() },
    });
    if (error) throw error;
    return data;
  });
}

// REVOKE a conflict's acknowledgment: it counts as owed again while it touches a live basket.
export function useRevokeConflictAck() {
  return useAdminRepair(async (vars: { ackId: string }) => {
    const { data, error } = await api.POST("/admin/company-list/conflicts/acks/{ack_id}/revoke", {
      params: { path: { ack_id: vars.ackId } },
    });
    if (error) throw error;
    return data;
  });
}

// APPLY the refresh's own unapplied rename (only where the card offers it; the steward confirms first).
export function useApplyConflictRename() {
  return useAdminRepair(async (vars: { key: string }) => {
    const { data, error } = await api.POST("/admin/company-list/conflicts/rename", {
      body: { key: vars.key },
    });
    if (error) throw error;
    return data;
  });
}

// UNDO a steward rename: the row's prior ticker, name, exchange, flag and price symbol come back exactly.
export function useUndoConflictRename() {
  return useAdminRepair(async (vars: { changeId: string }) => {
    const { data, error } = await api.POST("/admin/company-list/conflicts/renames/{change_id}/undo", {
      params: { path: { change_id: vars.changeId } },
    });
    if (error) throw error;
    return data;
  });
}

// --- Known feed limitations (0056): "the vendor serves no history for this symbol" ---
export type AdminFeedLimitationOut = components["schemas"]["AdminFeedLimitationOut"];

// MARK a name's price feed as a known limitation (the reason is REQUIRED; the server evidences it with ONE
// vendor pull and refuses a feed that has a history). The panel fires it as "Mark again" on an undone mark.
export function useMarkLimitedHistory() {
  return useAdminRepair(async (vars: { securityId: string; reason: string }) => {
    const { data, error } = await api.POST("/admin/price-feed/{security_id}/limited-history", {
      params: { path: { security_id: vars.securityId } },
      body: { reason: vars.reason },
    });
    if (error) throw error;
    return data;
  });
}

// UNDO a feed-limitation mark — the inverse row; the mark stays listed, undone, with "Mark again".
export function useUndoLimitedHistory() {
  return useAdminRepair(async (vars: { markId: string }) => {
    const { data, error } = await api.POST("/admin/price-feed/limitations/{mark_id}/revoke", {
      params: { path: { mark_id: vars.markId } },
    });
    if (error) throw error;
    return data;
  });
}

// --- Successor CIK (T7): a member whose company now files under a NEW CIK ---
export type AdminSuccessorRowOut = components["schemas"]["AdminSuccessorRowOut"];
export type AdminSuccessorCandidateOut = components["schemas"]["AdminSuccessorCandidateOut"];
export type AdminCikChangeOut = components["schemas"]["AdminCikChangeOut"];
export type AdminFilingRefOut = components["schemas"]["AdminFilingRefOut"];

// ADOPT the detector's recommended successor CIK (re-points security_master.cik in place; Undo restores it).
export function useAdoptSuccessorCik() {
  return useAdminRepair(async (vars: { securityId: string; cik: string }) => {
    const { data, error } = await api.POST("/admin/price-feed/{security_id}/adopt-cik", {
      params: { path: { security_id: vars.securityId } },
      body: { cik: vars.cik },
    });
    if (error) throw error;
    return data;
  });
}

// UNDO a successor-CIK Adopt — the exact restore of the prior CIK, name and identity.
export function useUndoCikChange() {
  return useAdminRepair(async (vars: { changeId: string }) => {
    const { data, error } = await api.POST("/admin/price-feed/cik-changes/{change_id}/undo", {
      params: { path: { change_id: vars.changeId } },
    });
    if (error) throw error;
    return data;
  });
}

// --- Predecessor link (S31): a successor issuer whose earlier filings sit under its predecessor's CIK ---
export type AdminPredecessorRowOut = components["schemas"]["AdminPredecessorRowOut"];
export type AdminPredecessorCandidateOut = components["schemas"]["AdminPredecessorCandidateOut"];
export type AdminPredecessorLinkOut = components["schemas"]["AdminPredecessorLinkOut"];

// LINK the predecessor's CIK (the pass's recommendation, or a typed CIK when it recommended none). Appends a link
// row; no master column changes. Undo (below) appends its inverse.
export function useLinkPredecessor() {
  return useAdminRepair(async (vars: { securityId: string; cik: string }) => {
    const { data, error } = await api.POST("/admin/price-feed/{security_id}/link-predecessor", {
      params: { path: { security_id: vars.securityId } },
      body: { cik: vars.cik },
    });
    if (error) throw error;
    return data;
  });
}

// UNDO a predecessor link — appends the undo row; the predecessor's filings leave every reader.
export function useUndoPredecessorLink() {
  return useAdminRepair(async (vars: { linkId: string }) => {
    const { data, error } = await api.POST("/admin/price-feed/predecessor-links/{link_id}/undo", {
      params: { path: { link_id: vars.linkId } },
    });
    if (error) throw error;
    return data;
  });
}

// S31 relevance — the steward's "No link needed" on a predecessor-link row (a flag, never a fix) and its Revoke.
export type AdminPredecessorAckOut = components["schemas"]["AdminPredecessorAckOut"];

export function useNoPredecessor() {
  return useAdminRepair(async (vars: { securityId: string; reason: string }) => {
    const { data, error } = await api.POST("/admin/price-feed/{security_id}/no-predecessor", {
      params: { path: { security_id: vars.securityId } },
      body: { reason: vars.reason },
    });
    if (error) throw error;
    return data;
  });
}

export function useRevokeNoPredecessor() {
  return useAdminRepair(async (vars: { ackId: string }) => {
    const { data, error } = await api.POST("/admin/price-feed/predecessor-acks/{ack_id}/revoke", {
      params: { path: { ack_id: vars.ackId } },
    });
    if (error) throw error;
    return data;
  });
}

// --- Insider amendments (R8-A): the operator's ratification of the stored Form 4/As ---
// Its own read (the amendment tables, live — not the run artifact) and its WRITES, each fired ONLY by an
// explicit click with a visible inverse (Ratify / Keep / Link ⇄ Undo). retry:false — a decision is never
// auto-retried; a 409 (nothing to ratify / a decision already stands) is shown, not re-sent. Every success
// refreshes this read and the status (its run history shows the page the pass emitted).
export type AdminInsiderAmendmentsOut = components["schemas"]["AdminInsiderAmendmentsOut"];
export type AdminInsiderAmendmentOut = components["schemas"]["AdminInsiderAmendmentOut"];
export type AdminInsiderTxnOut = components["schemas"]["AdminInsiderTxnOut"];
export type AdminInsiderOriginalOut = components["schemas"]["AdminInsiderOriginalOut"];
// the plain-English card (2026-10-24): each Table I group summed, each button's effect, the system's pick
export type AdminInsiderTradeGroupOut = components["schemas"]["AdminInsiderTradeGroupOut"];
export type AdminInsiderActionOut = components["schemas"]["AdminInsiderActionOut"];
export type AdminInsiderPickOut = components["schemas"]["AdminInsiderPickOut"];

export function useInsiderAmendments() {
  return useQuery({
    queryKey: ["admin-insider-amendments"] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/insider-amendments");
      if (error) throw error;
      return data;
    },
  });
}

function useAmendmentDecision<TVars, TData>(fn: (vars: TVars) => Promise<TData>) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: fn,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["admin-insider-amendments"] });
      qc.invalidateQueries({ queryKey: ["admin-status"] });
      invalidateDashboards(qc);
    },
  });
}

type AmendmentRef = { securityId: string; accession: string; reason?: string };

const reasonBody = (reason?: string) => (reason?.trim() ? { reason: reason.trim() } : {});

// RATIFY a pending amendment (a void keeps suppressing; a restatement replaces the original's rows).
export function useApplyAmendment() {
  return useAmendmentDecision(async (vars: AmendmentRef) => {
    const { data, error } = await api.POST("/admin/insider-amendments/{security_id}/{accession}/apply", {
      params: { path: { security_id: vars.securityId, accession: vars.accession } },
      body: reasonBody(vars.reason),
    });
    if (error) throw error;
    return data;
  });
}

// KEEP THE ORIGINAL — the amendment changes nothing (lifts a pending void; overrules a correction).
export function useKeepOriginal() {
  return useAmendmentDecision(async (vars: AmendmentRef) => {
    const { data, error } = await api.POST("/admin/insider-amendments/{security_id}/{accession}/keep", {
      params: { path: { security_id: vars.securityId, accession: vars.accession } },
      body: reasonBody(vars.reason),
    });
    if (error) throw error;
    return data;
  });
}

// ADD TO THE ORIGINAL (R8-B): every original row stands and the amendment's rows are added beside them.
export function useAddToOriginal() {
  return useAmendmentDecision(async (vars: AmendmentRef) => {
    const { data, error } = await api.POST("/admin/insider-amendments/{security_id}/{accession}/add", {
      params: { path: { security_id: vars.securityId, accession: vars.accession } },
      body: reasonBody(vars.reason),
    });
    if (error) throw error;
    return data;
  });
}

// LINK an ambiguous amendment to one of its candidate originals.
export function useLinkAmendment() {
  return useAmendmentDecision(async (vars: AmendmentRef & { target: string }) => {
    const { data, error } = await api.POST("/admin/insider-amendments/{security_id}/{accession}/link", {
      params: { path: { security_id: vars.securityId, accession: vars.accession } },
      body: { target_accession: vars.target, ...reasonBody(vars.reason) },
    });
    if (error) throw error;
    return data;
  });
}

// UNDO THE SYSTEM'S PICK (rule 2b): revokes the system's link and its verdict — the amendment is ambiguous again.
export function useUndoSystemPick() {
  return useAmendmentDecision(async (vars: AmendmentRef) => {
    const { data, error } = await api.POST("/admin/insider-amendments/{security_id}/{accession}/undo-pick", {
      params: { path: { security_id: vars.securityId, accession: vars.accession } },
      body: reasonBody(vars.reason),
    });
    if (error) throw error;
    return data;
  });
}

// UNDO a standing decision (appends a revoke naming it).
export function useRevokeAmendmentDecision() {
  return useAmendmentDecision(async (vars: { decisionId: string }) => {
    const { data, error } = await api.POST("/admin/insider-amendments/decisions/{decision_id}/revoke", {
      params: { path: { decision_id: vars.decisionId } },
      body: {},
    });
    if (error) throw error;
    return data;
  });
}

// --- Held insider rows (bad dates step 3): the steward's queue for Form 4 rows whose trade date cannot be true ---
// Its own read (the hold tables, live) and its WRITES, each fired ONLY by an explicit click with a visible inverse
// (Use / Set a date / Dismiss ⇄ Undo). retry:false — a decision is never auto-retried. Every write, success OR
// failure, refreshes this read and the status: a 409 means the server's state moved, so the row is re-read to
// where the server has it (never an optimistic update the server can contradict).
export type AdminInsiderHoldsOut = components["schemas"]["AdminInsiderHoldsOut"];
export type AdminInsiderHoldOut = components["schemas"]["AdminInsiderHoldOut"];
export type AdminHoldDecisionOut = components["schemas"]["AdminHoldDecisionOut"];

export function useInsiderHolds() {
  return useQuery({
    queryKey: ["admin-insider-holds"] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/insider-holds");
      if (error) throw error;
      return data;
    },
  });
}

function useHoldDecision<TVars, TData>(fn: (vars: TVars) => Promise<TData>) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: fn,
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["admin-insider-holds"] });
      qc.invalidateQueries({ queryKey: ["admin-status"] });
    },
    onSuccess: () => invalidateDashboards(qc),
  });
}

// RATIFY a date (omit `ratifiedDate` to ratify the API's suggested date).
export function useApproveHold() {
  return useHoldDecision(async (vars: { holdId: string; ratifiedDate?: string; reason?: string }) => {
    const { data, error } = await api.POST("/admin/insider-holds/{hold_id}/approve", {
      params: { path: { hold_id: vars.holdId } },
      body: {
        ...(vars.ratifiedDate ? { ratified_date: vars.ratifiedDate } : {}),
        ...reasonBody(vars.reason),
      },
    });
    if (error) throw error;
    return data;
  });
}

// DISMISS as not a trade (a reason is required — the server 422s an empty one).
export function useDismissHold() {
  return useHoldDecision(async (vars: { holdId: string; reason: string }) => {
    const { data, error } = await api.POST("/admin/insider-holds/{hold_id}/dismiss", {
      params: { path: { hold_id: vars.holdId } },
      body: { reason: vars.reason.trim() },
    });
    if (error) throw error;
    return data;
  });
}

// UNDO a standing decision (`holdId` only routes an error to its row; the route takes the decision id).
export function useRevokeHoldDecision() {
  return useHoldDecision(async (vars: { decisionId: string; holdId: string }) => {
    const { data, error } = await api.POST("/admin/insider-holds/decisions/{decision_id}/revoke", {
      params: { path: { decision_id: vars.decisionId } },
      body: {},
    });
    if (error) throw error;
    return data;
  });
}

// --- Shared facts (V2 W4b): the steward's company page — a company's share count and cash/burn ---
// One read per company (the two values, their evidence, versions, candidates and decisions) and the six writes. Each
// write is fired ONLY by an explicit click with a visible way back on the page (Approve / Correct / Dismiss ⇄ Undo,
// Pin ⇄ Unpin), retry:false — a decision is never auto-retried. Every write answers the company's NEW values, which
// replace the cached read at once; a refusal (404 / 409 / 422) re-reads the company instead, so the page shows where
// the server has it, never an optimistic guess. A write can change every meter, so the scored reads and the
// dashboards refresh too, and so does the queue (PR 3) and the status card.
export type CompanyValuesOut = components["schemas"]["CompanyValuesOut"];
export type PlatformValueOut = components["schemas"]["PlatformValueOut"];
export type PlatformCandidateOut = components["schemas"]["PlatformCandidateOut"];
export type PlatformDecisionOut = components["schemas"]["PlatformDecisionOut"];
// --- the user's read of the shared values, and the flag (V2 W5e) -------------------------------------------------
// A company's share count and cash/burn are PLATFORM values: shared, set by the platform or approved by the steward.
// A plain user reads them with a state (GET /platform-values/...) and never writes them; one that looks wrong is
// FLAGGED to the steward (POST /value-flags), which changes nothing but tells the steward.

export type UserValueOut = components["schemas"]["UserValueOut"];
export type UserCompanyValuesOut = components["schemas"]["UserCompanyValuesOut"];
export type UserThesisValuesOut = components["schemas"]["UserThesisValuesOut"];
export type MyFlagOut = components["schemas"]["MyFlagOut"];
export type ValueFlagIn = components["schemas"]["ValueFlagIn"];
export type ValueFlagOut = components["schemas"]["ValueFlagOut"];
export type ValueFlagListOut = components["schemas"]["ValueFlagListOut"];

/** The prefix of every user read of the shared values (company and thesis): one key to refresh or clear. */
export const PLATFORM_VALUES_KEY = "platform-values";
/** The prefix of the user's own flag list. */
export const VALUE_FLAGS_KEY = "value-flags";

/** One company's two shared values as the signed-in user reads them (state, who set it, the filing, their own flag).
 *  CURRENT: there is no as-of. Not `useCompanyValues`, which is the steward's admin read. */
export function useUserCompanyValues(securityId: string | undefined) {
  return useQuery({
    queryKey: [PLATFORM_VALUES_KEY, "company", securityId ?? ""] as const,
    enabled: !!securityId,
    queryFn: async () => {
      const { data, error } = await api.GET("/platform-values/{security_id}", {
        params: { path: { security_id: securityId as string } },
      });
      if (error) throw error;
      return data;
    },
  });
}

/** Both values of every company on one of the user's cards, in basket order (one read for the whole card). */
export function useUserThesisValues(thesisId: string | undefined) {
  return useQuery({
    queryKey: [PLATFORM_VALUES_KEY, "thesis", thesisId ?? ""] as const,
    enabled: !!thesisId,
    queryFn: async () => {
      const { data, error } = await api.GET("/platform-values/theses/{thesis_id}", {
        params: { path: { thesis_id: thesisId as string } },
      });
      if (error) throw error;
      return data;
    },
  });
}

/** The user's own flags, open first then the newest closed, paged (limit 1-100, offset 0-100,000). */
export function useMyFlags(limit = 50, offset = 0) {
  return useQuery({
    queryKey: [VALUE_FLAGS_KEY, limit, offset] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/value-flags", { params: { query: { limit, offset } } });
      if (error) throw error;
      return data;
    },
  });
}

// A flag changes no value; it changes what the user's own read says (`my_flag`) and their flag list. A refusal (409:
// the state moved) re-reads too, so the screen shows where the server is. The error body is thrown as it came: its
// `detail` is the server's sentence (403, 404, 409, 429) and the screen shows it.
function useFlagInvalidation() {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: [PLATFORM_VALUES_KEY] });
    qc.invalidateQueries({ queryKey: [VALUE_FLAGS_KEY] });
  };
}

/** Raise a flag on one value of a company on one of the user's cards (never for the steward: 403). */
export function useRaiseFlag() {
  const refresh = useFlagInvalidation();
  return useMutation({
    retry: false,
    mutationFn: async (body: ValueFlagIn) => {
      const { data, error } = await api.POST("/value-flags", { body });
      if (error) throw error;
      return data;
    },
    onSettled: refresh,
  });
}

/** Withdraw the user's own open flag (the inverse of raising it; the allowance unit is not given back). */
export function useWithdrawFlag() {
  const refresh = useFlagInvalidation();
  return useMutation({
    retry: false,
    mutationFn: async (vars: { flagId: string }) => {
      const { data, error } = await api.POST("/value-flags/{flag_id}/withdraw", {
        params: { path: { flag_id: vars.flagId } },
      });
      if (error) throw error;
      return data;
    },
    onSettled: refresh,
  });
}

export type PlatformVersionOut = components["schemas"]["PlatformVersionOut"];
export type PlatformAppliedValueOut = components["schemas"]["PlatformAppliedValueOut"];
export type PlatformCorrectIn =
  | components["schemas"]["PlatformCorrectSharesIn"]
  | components["schemas"]["PlatformCorrectCashBurnIn"];
export type PlatformFactType = "shares_outstanding" | "cash_burn";

const companyValuesKey = (securityId: string) => ["admin-platform-values", securityId] as const;

export function useCompanyValues(securityId: string | undefined) {
  return useQuery({
    queryKey: companyValuesKey(securityId ?? "") as readonly unknown[],
    enabled: !!securityId,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/platform-values/{security_id}", {
        params: { path: { security_id: securityId as string } },
      });
      if (error) throw error;
      return data;
    },
  });
}

export type PlatformQueueOut = components["schemas"]["PlatformQueueOut"];
export type PlatformQueueItemOut = components["schemas"]["PlatformQueueItemOut"];
export type PlatformQueueValueOut = components["schemas"]["PlatformQueueValueOut"];
export type PlatformAgedValueOut = components["schemas"]["PlatformAgedValueOut"];
export type PlatformSupersededFindingOut = components["schemas"]["PlatformSupersededFindingOut"];
export type PlatformQueueFlagCountOut = components["schemas"]["PlatformQueueFlagCountOut"];
export type PlatformQueueSectionCountsOut = components["schemas"]["PlatformQueueSectionCountsOut"];
export type PlatformQueueFlagCountsOut = components["schemas"]["PlatformQueueFlagCountsOut"];
export type PlatformQueuePen = "after" | "only" | "exclude";
export type PlatformQueueSizeCountsOut = components["schemas"]["PlatformQueueSizeCountsOut"];
export type PlatformQueueSection =
  | "all"
  | "facts"
  | "user_flags"
  | "audit_findings"
  | "superseded_findings"
  | "cash_burn"
  | "shares_outstanding";
export type PlatformQueueSort = "cards" | "ticker" | "name" | "waiting" | "size";
/** The size groups (display only): nano, micro and small caps plus every unknown cap; mid and large; or all. */
export type PlatformQueueSizeGroup = "all" | "small_caps" | "rest";
export type PlatformQueueOrder = "asc" | "desc";
export const PLATFORM_QUEUE_PAGE = 50;

// The steward's queue (the Shared facts card on Admin): the companies with a share count, cash/burn or user flag
// awaiting a decision, in the server's order, fifty to a page. A READ only, steward-only (the card is mounted for a
// steward alone, so a plain user fires no request). `pen`: "exclude" the companies that sit only in a Discovered pen,
// "only" those, "after" all with the pen-only ones last. `section` slices into one queue card ("all", "facts" = all but
// cash and burn, each company once, "user_flags", "audit_findings", "superseded_findings" = audit findings on a share
// count since replaced, never owed, "cash_burn", "shares_outstanding"), `flag` filters
// a value section by an extractor flag slug (or "newer-filing"), and `sort`/`order` select server-side column sorting
// ("size" = the approximate market cap, smallest first). `enabled` lets the quiet pen-only list wait until it is
// opened. `limit` is the card's page size (the server takes up to 200) and `sizeGroup` the size fold (the Cash & burn
// tab); both come LAST and are part of the key, and the head read and useAdminOwed both leave them at the default, so
// they keep sharing one cache entry (one request). The company page's writes invalidate ["admin-platform-queue"], so
// every slice refreshes together.
export function usePlatformQueue(
  offset: number,
  pen: PlatformQueuePen,
  enabled = true,
  section: PlatformQueueSection = "all",
  flag: string | null = null,
  sort: PlatformQueueSort = "cards",
  order: PlatformQueueOrder | null = null,
  limit: number = PLATFORM_QUEUE_PAGE,
  sizeGroup: PlatformQueueSizeGroup = "all",
) {
  return useQuery({
    queryKey: ["admin-platform-queue", offset, pen, section, flag ?? null, sort, order ?? null, limit, sizeGroup] as const,
    enabled,
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/platform-values/queue", {
        params: {
          query: {
            limit,
            offset,
            pen,
            section,
            ...(flag ? { flag } : {}),
            sort,
            ...(order ? { order } : {}),
            ...(sizeGroup !== "all" ? { size_group: sizeGroup } : {}),
          },
        },
      });
      if (error) throw error;
      return data;
    },
  });
}

export type VendorShareCheckOut = components["schemas"]["VendorShareCheckOut"];
export type VendorComparisonOut = components["schemas"]["VendorComparisonOut"];
export type VendorFilingSearchOut = components["schemas"]["VendorFilingSearchOut"];
export type VendorDisagreesOut = components["schemas"]["VendorDisagreesOut"];
export type VendorDisagreeItemOut = components["schemas"]["VendorDisagreeItemOut"];

// "Massive.com disagrees" (its own card on Admin Facts & flags): the companies whose share count shown differs from
// Massive.com's latest stored reading, largest gap first, with the header counts. A READ only, steward-only, and
// its OWN request: the queue never waits for it. The server computes it on each read from stored rows (it asks the
// vendor nothing and writes nothing), so a company leaves the list once its value is fixed: the company page's
// writes invalidate ["admin-vendor-disagrees"] with the queue.
export function useVendorDisagrees(offset: number, limit: number) {
  return useQuery({
    queryKey: ["admin-vendor-disagrees", offset, limit] as const,
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/platform-values/vendor-disagrees", {
        params: { query: { limit, offset } },
      });
      if (error) throw error;
      return data;
    },
  });
}

export type ReplacedStewardValuesOut = components["schemas"]["ReplacedStewardValuesOut"];
export type ReplacedStewardValueOut = components["schemas"]["ReplacedStewardValueOut"];

// "Replaced by a newer filing" (its own quiet card on Admin Facts & flags): the values the steward set that the
// machine has since replaced from a newer filing, newest first. A READ only, steward-only, its own request; the
// company page's writes invalidate ["admin-replaced-values"], so a company leaves once its value is set again.
export function useReplacedStewardValues(offset: number, limit: number) {
  return useQuery({
    queryKey: ["admin-replaced-values", offset, limit] as const,
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/platform-values/replaced", {
        params: { query: { limit, offset } },
      });
      if (error) throw error;
      return data;
    },
  });
}

export type ShareAuditOut = components["schemas"]["ShareAuditOut"];
export type ShareAuditRowOut = components["schemas"]["ShareAuditRowOut"];
export type ShareAuditRaiseOut = components["schemas"]["ShareAuditRaiseOut"];
export type ShareAuditRowsOut = components["schemas"]["ShareAuditRowsOut"];
export type ShareAuditList = "needs_reader" | "unaudited";

// The share-count audit's stored run (GET /admin/share-audit; the cron step `share_audit` writes it nightly): when it
// last ran, its counts, and the must-see / needs-a-reader / could-not-be-checked lists. A READ only. Its key sits UNDER
// "admin-platform-queue" on purpose: every steward write that refreshes the queue (a decision, a finding closed or
// reopened, Raise as findings) refreshes this read too, so a row leaves the must-see list the moment a finding lands.
export const SHARE_AUDIT_KEY = ["admin-platform-queue", "share-audit"] as const;

export function useShareAudit() {
  return useQuery({
    queryKey: SHARE_AUDIT_KEY,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/share-audit");
      if (error) throw error;
      return data;
    },
  });
}

// One quiet list of the stored run (Needs a reader, Could not be checked), asked for only when its fold opens
// (`enabled`), paged by the server. Under the share-audit key, so it refreshes with it.
export function useShareAuditRows(list: ShareAuditList, offset: number, limit: number, enabled: boolean) {
  return useQuery({
    queryKey: [...SHARE_AUDIT_KEY, "rows", list, offset, limit] as const,
    enabled,
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/share-audit/rows", {
        params: { query: { list, offset, limit } },
      });
      if (error) throw error;
      return data;
    },
  });
}

// "Raise as findings": one audit finding per listed must-see value, under the signed-in steward, from the stored run
// (the server never re-runs the audit). It refreshes the queue (and so the share-audit read under its key) and the
// status read either way: a refusal (409, the nightly window) changes nothing, a partial run raised some.
export function useRaiseAuditFindings() {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async () => {
      const { data, error } = await api.POST("/admin/share-audit/raise");
      if (error) throw error;
      return data;
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["admin-platform-queue"] });
      qc.invalidateQueries({ queryKey: ["admin-status"] });
    },
  });
}

export type PlatformCoverageOut = components["schemas"]["PlatformCoverageOut"];
export type PlatformCoverageItemOut = components["schemas"]["PlatformCoverageItemOut"];
export type PlatformCoverageValueOut = components["schemas"]["PlatformCoverageValueOut"];
export type PlatformCoverageStateCountsOut = components["schemas"]["PlatformCoverageStateCountsOut"];
export type PlatformCoverageState = "no_value" | "from_filing" | "awaiting_steward" | "verified" | "pending";
export type PlatformCoverageValue = "any" | "shares_outstanding" | "cash_burn";
export type PlatformCoverageSort = "cards" | "ticker" | "name" | "shares_age" | "cash_burn_age" | "open_flags";
export const PLATFORM_COVERAGE_PAGE = 50;

// Fact Coverage (the quiet card under Shared facts on Admin): every company on at least one live card with the
// state of its share count and of its cash and burn, in the server's order, fifty to a page. A READ only,
// steward-only. `state` keeps the companies with a value in that state ("pending" = a newer candidate waits beside
// the value shown) and `value` says which value the filter reads. The company page's writes invalidate
// ["admin-platform-coverage"] with the queue, so a decision shows here too. `enabled` lets the card wait until it
// is opened. `limit` is the card's page size (up to 200), last and part of the key.
export function usePlatformCoverage(
  offset: number,
  state: PlatformCoverageState | null = null,
  value: PlatformCoverageValue = "any",
  sort: PlatformCoverageSort = "cards",
  order: PlatformQueueOrder | null = null,
  enabled = true,
  limit: number = PLATFORM_COVERAGE_PAGE,
) {
  return useQuery({
    queryKey: ["admin-platform-coverage", offset, state ?? null, value, sort, order ?? null, limit] as const,
    enabled,
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/platform-values/coverage", {
        params: {
          query: {
            limit,
            offset,
            ...(state ? { state, value } : {}),
            sort,
            ...(order ? { order } : {}),
          },
        },
      });
      if (error) throw error;
      return data;
    },
  });
}

// Every steward write on a company (the six decisions, Extract now, a flag's close or reopen) carries this mutation
// key, so the Admin queue can tell a row it saw leave because the steward acted on that company ("decided just
// now") from one that only moved off the page (useRecentCompanyWrites, admin/heldRows.ts).
const STEWARD_WRITE_KEY = ["admin-platform-write"] as const;

/** The steward's writes on a company still in the mutation cache, in flight or done (a failed one is left out):
 *  which company and when each was submitted (epoch ms). A read of the mutation cache only; it asks the server
 *  nothing. */
export function useRecentCompanyWrites(): { securityId: string; at: number }[] {
  const writes = useMutationState({
    filters: { mutationKey: STEWARD_WRITE_KEY },
    select: (m) => ({
      securityId: (m.state.variables as { securityId?: unknown } | undefined)?.securityId,
      at: m.state.submittedAt,
      status: m.state.status,
    }),
  });
  return writes
    .filter((w) => typeof w.securityId === "string" && (w.status === "pending" || w.status === "success"))
    .map((w) => ({ securityId: w.securityId as string, at: w.at }));
}

function usePlatformAction<TVars extends { securityId: string }, TOut = CompanyValuesOut>(
  fn: (vars: TVars) => Promise<TOut | undefined>,
  companyOf: (out: TOut) => CompanyValuesOut = (out) => out as unknown as CompanyValuesOut,
) {
  const qc = useQueryClient();
  return useMutation({
    mutationKey: STEWARD_WRITE_KEY,
    retry: false,
    mutationFn: fn,
    onSuccess: (data, vars) => {
      if (data) qc.setQueryData(companyValuesKey(vars.securityId), companyOf(data));
      qc.invalidateQueries({ queryKey: ["admin-platform-queue"] });
      qc.invalidateQueries({ queryKey: ["admin-platform-coverage"] });
      qc.invalidateQueries({ queryKey: ["admin-vendor-disagrees"] });
      qc.invalidateQueries({ queryKey: ["admin-replaced-values"] });
      qc.invalidateQueries({ queryKey: ["admin-status"] });
      qc.invalidateQueries({ queryKey: ["workbench-scored"] });
      // the user's read of the same value (the steward sees it in the Workbench block too)
      qc.invalidateQueries({ queryKey: [PLATFORM_VALUES_KEY] });
      invalidateDashboards(qc);
    },
    // a 409 means the server's state moved: re-read the company to where the server has it
    onError: (_e, vars) => {
      qc.invalidateQueries({ queryKey: companyValuesKey(vars.securityId) });
    },
  });
}

type ActionVars = { securityId: string; factType: PlatformFactType };
const noteBody = (note?: string) => (note?.trim() ? { note: note.trim() } : {});

// APPROVE a flagged candidate: its own stored value becomes the company's value.
// APPROVE: the steward's note is required (the server refuses one under its floor with its own sentence).
export function useApproveCandidate() {
  return usePlatformAction(async (vars: ActionVars & { candidateId: string; note: string }) => {
    const { data, error } = await api.POST("/admin/platform-values/candidates/{candidate_id}/approve", {
      params: { path: { candidate_id: vars.candidateId } },
      body: { note: vars.note.trim() },
    });
    if (error) throw error;
    return data;
  });
}

// CORRECT: the steward's own value, typed (the body's `fact_type` picks the shares or the cash/burn shape).
export function useCorrectValue() {
  return usePlatformAction(async (vars: { securityId: string; body: PlatformCorrectIn }) => {
    const { data, error } = await api.POST("/admin/platform-values/{security_id}/correct", {
      params: { path: { security_id: vars.securityId } },
      body: vars.body,
    });
    if (error) throw error;
    return data;
  });
}

// DISMISS a candidate (a reason is required — the server 422s a blank one).
export function useDismissCandidate() {
  return usePlatformAction(async (vars: ActionVars & { candidateId: string; reason: string }) => {
    const { data, error } = await api.POST("/admin/platform-values/candidates/{candidate_id}/dismiss", {
      params: { path: { candidate_id: vars.candidateId } },
      body: { reason: vars.reason.trim() },
    });
    if (error) throw error;
    return data;
  });
}

// UNDO a standing decision. An undo cannot itself be undone (the server says so); the way back is to decide again.
export function useUndoDecision() {
  return usePlatformAction(async (vars: ActionVars & { decisionId: string; reason?: string }) => {
    const { data, error } = await api.POST("/admin/platform-values/decisions/{decision_id}/undo", {
      params: { path: { decision_id: vars.decisionId } },
      body: reasonBody(vars.reason),
    });
    if (error) throw error;
    return data;
  });
}

// PIN: new filings for this value wait for the steward instead of being applied. UNPIN is its way back.
export function usePinValue() {
  return usePlatformAction(async (vars: ActionVars & { note?: string }) => {
    const { data, error } = await api.POST("/admin/platform-values/{security_id}/pin", {
      params: { path: { security_id: vars.securityId } },
      body: { fact_type: vars.factType, ...noteBody(vars.note) },
    });
    if (error) throw error;
    return data;
  });
}

export function useUnpinValue() {
  return usePlatformAction(async (vars: ActionVars & { note?: string }) => {
    const { data, error } = await api.POST("/admin/platform-values/{security_id}/unpin", {
      params: { path: { security_id: vars.securityId } },
      body: { fact_type: vars.factType, ...noteBody(vars.note) },
    });
    if (error) throw error;
    return data;
  });
}

// EXTRACT NOW (W4d): read the company's latest SEC filings through background extraction's own per-company step
// (the server records one attempt). Fired ONLY by a click, retry:false (each click costs SEC requests). It is not a
// steward decision, so it has no Undo: a value it applies is the machine's, the same one the nightly would apply, and
// the way back is Correct (Pin keeps later filings waiting); a flagged value waits for Approve / Dismiss. The answer
// carries what happened per value type (`attempt`) and the company's new values (`company`), which replace the
// cached read; the same refreshes as every steward write.
export type PlatformExtractOut = components["schemas"]["PlatformExtractOut"];
export type PlatformExtractAttemptOut = components["schemas"]["PlatformExtractAttemptOut"];
export type PlatformExtractValueOut = components["schemas"]["PlatformExtractValueOut"];
export type PlatformExtractionAttemptOut = components["schemas"]["PlatformExtractionAttemptOut"];

export function useExtractNow() {
  return usePlatformAction(
    async (vars: { securityId: string }) => {
      const { data, error } = await api.POST("/admin/platform-values/{security_id}/extract", {
        params: { path: { security_id: vars.securityId } },
      });
      if (error) throw error;
      return data;
    },
    (out: PlatformExtractOut) => out.company,
  );
}

// --- User flags on a platform value (W5f): the steward closes a flag and reopens one it closed ---
// CLOSE: `fixed` names the steward's own standing approve or correct (`decisionId`), `kept` needs a note the user
// reads (the server refuses a blank one). REOPEN is its inverse: a NEW open flag naming the closed one. Both answer
// the company's new state (CompanyValuesOut), which REPLACES the cached company read; the paged older closed flags
// (their own reads) and the queue (its open-flag count), the status and the user-side value reads are re-read. A 409
// means the server's state moved: the company is re-read to where the server has it. retry:false: never auto-retried.
export type PlatformUserFlagOut = components["schemas"]["PlatformUserFlagOut"];
export type PlatformUserFlagsOut = components["schemas"]["PlatformUserFlagsOut"];

function useFlagAction<TVars extends { securityId: string }>(fn: (vars: TVars) => Promise<CompanyValuesOut | undefined>) {
  const qc = useQueryClient();
  return useMutation({
    mutationKey: STEWARD_WRITE_KEY,
    retry: false,
    mutationFn: fn,
    onSuccess: (data, vars) => {
      // the older closed pages are stale (a close or reopen moves flags between the lists): drop them first, then
      // put the answer where the company read lives
      qc.invalidateQueries({ queryKey: [...companyValuesKey(vars.securityId), "closed-flags"] });
      if (data) qc.setQueryData(companyValuesKey(vars.securityId), data);
      qc.invalidateQueries({ queryKey: ["admin-platform-queue"] });
      qc.invalidateQueries({ queryKey: ["admin-platform-coverage"] });
      qc.invalidateQueries({ queryKey: ["admin-vendor-disagrees"] });
      qc.invalidateQueries({ queryKey: ["admin-status"] });
      qc.invalidateQueries({ queryKey: [PLATFORM_VALUES_KEY] });
    },
    onError: (_e, vars) => {
      qc.invalidateQueries({ queryKey: companyValuesKey(vars.securityId) });
    },
  });
}

export function useCloseFlag() {
  return useFlagAction(
    async (vars: {
      securityId: string;
      flagId: string;
      outcome: "fixed" | "kept";
      note?: string;
      decisionId?: string;
    }) => {
      const { data, error } = await api.POST("/admin/platform-values/flags/{flag_id}/close", {
        params: { path: { flag_id: vars.flagId } },
        body: {
          outcome: vars.outcome,
          ...noteBody(vars.note),
          ...(vars.decisionId ? { decision_id: vars.decisionId } : {}),
        },
      });
      if (error) throw error;
      return data;
    },
  );
}

export function useReopenFlag() {
  return useFlagAction(async (vars: { securityId: string; flagId: string }) => {
    const { data, error } = await api.POST("/admin/platform-values/flags/{flag_id}/reopen", {
      params: { path: { flag_id: vars.flagId } },
    });
    if (error) throw error;
    return data;
  });
}

// The closed flags past the first page, for "Show older": `extraPages` more pages of `limit` each, read through the
// company read's `flags_offset` / `flags_limit` (page 0 is the company read itself). Rows come back newest closed
// first, page after page; a page the server could not answer sets `isError`/`error` and the rest still show.
// `origin` "audit" pages the company's audit findings instead (`findings_offset` / `findings_limit`).
export function useClosedFlagPages(
  securityId: string,
  extraPages: number,
  limit: number,
  origin: "user" | "audit" = "user",
) {
  const pages = Array.from({ length: Math.max(0, extraPages) }, (_, i) => (i + 1) * limit);
  const results = useQueries({
    queries: pages.map((offset) => ({
      queryKey: [...companyValuesKey(securityId), "closed-flags", origin, offset, limit] as readonly unknown[],
      queryFn: async () => {
        const query =
          origin === "audit"
            ? { findings_offset: offset, findings_limit: limit }
            : { flags_offset: offset, flags_limit: limit };
        const { data, error } = await api.GET("/admin/platform-values/{security_id}", {
          params: { path: { security_id: securityId }, query },
        });
        if (error) throw error;
        return (origin === "audit" ? data?.findings?.closed : data?.flags?.closed) ?? [];
      },
    })),
  });
  const rows: PlatformUserFlagOut[] = results.flatMap((r) => r.data ?? []);
  const failed = results.find((r) => r.isError);
  return {
    rows,
    isFetching: results.some((r) => r.isFetching),
    isError: failed != null,
    error: failed?.error ?? null,
  };
}

// --- Splits (split plan S1): the operator's ratification of the split list ---
// Its own read (the split list, live) and its WRITES, each fired ONLY by an explicit click with a visible
// inverse (Confirm ⇄ Revoke, Reject / Revoke ⇄ Restore). Every write names the version it acts on, so a stale
// card is refused (409) rather than applied. retry:false — a decision is never auto-retried. Every success
// refreshes this read and the status (its "N splits need review" count).
export type AdminSplitListOut = components["schemas"]["AdminSplitListOut"];
export type AdminSplitListEntryOut = components["schemas"]["AdminSplitListEntryOut"];
// D3 — the steward's own cited values for a needs-review split (the write's body), and the stored tape's step at a
// first session beside the entered factor (the read the form shows)
export type AdminSplitConfirmValuesIn = components["schemas"]["AdminSplitConfirmValuesIn"];
export type AdminSplitTapeStepOut = components["schemas"]["AdminSplitTapeStepOut"];
// F2-2 — a split no source lists, added by the steward from a filing or a jump (the write's body)
export type AdminSplitAddIn = components["schemas"]["AdminSplitAddIn"];
// S5 — a split-shaped price jump the split-night hold released that no source listed (the operator's
// "is this real?"); read with the list, no write of its own
export type AdminSplitJumpOut = components["schemas"]["AdminSplitJumpOut"];
// F1-5 — an SEC filing about a split the list could not place, and the run it was read from (read with the list;
// its writes are the steward's Dismiss and Undo below)
export type AdminSplitUnplacedOut = components["schemas"]["AdminSplitUnplacedOut"];
export type AdminSplitUnplacedRunOut = components["schemas"]["AdminSplitUnplacedRunOut"];

export function useSplitList() {
  return useQuery({
    queryKey: ["admin-splits"] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/splits");
      if (error) throw error;
      return data;
    },
  });
}

// X1 — the staged onboarding queue (Admin "Onboarding"): counts per status, the pending names with their
// per-leg checkpoint, the latest done ones, the latest job run, whether the queue STALLED. Same cadence as the
// status read.
export function useOnboarding() {
  return useQuery({
    queryKey: ["admin-onboarding"] as const,
    refetchInterval: 60_000,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/onboarding");
      if (error) throw error;
      return data;
    },
  });
}

// RETRY a failed onboarding name (back to queued, attempts reset, its checkpoint kept). The response IS the
// refreshed queue, so it replaces the cached read directly.
export function useRetryOnboarding() {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: async (securityId: string) => {
      const { data, error } = await api.POST("/admin/onboarding/{security_id}/retry", {
        params: { path: { security_id: securityId } },
      });
      if (error) throw error;
      return data;
    },
    onSuccess: (data) => {
      qc.setQueryData(["admin-onboarding"], data);
    },
  });
}

// --- The Admin "Users" tab (docs/AUTH.md, "The Users tab") ---------------------------------------------------
// Accounts and workspaces, and the four account writes. A steward's browser SESSION only (the server refuses every
// token). The read is fetched on mount and after each write, never on a timer: it carries users' emails.
export type AdminUsersOut = components["schemas"]["AdminUsersOut"];
export type AdminUserOut = components["schemas"]["AdminUserOut"];
export type AdminWorkspaceOut = components["schemas"]["AdminWorkspaceOut"];
export type AdminUserCreateIn = components["schemas"]["AdminUserCreateIn"];
export type AdminUserCreatedOut = components["schemas"]["AdminUserCreatedOut"];
export type AdminWorkspaceCapsIn = components["schemas"]["AdminWorkspaceCapsIn"];
export type AdminTotalsOut = components["schemas"]["AdminTotalsOut"];
export type AdminUserTokenOut = components["schemas"]["AdminUserTokenOut"];
export type AdminUserAppOut = components["schemas"]["AdminUserAppOut"];
export type AdminUsageDayOut = components["schemas"]["AdminUsageDayOut"];

export function useAdminUsers() {
  return useQuery({
    queryKey: ["admin-users"] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/users");
      if (error) throw error;
      return data;
    },
  });
}

// Steward decisions per week (the quiet card under Owed on the Admin Overview): per queue, the decisions made and
// undone in each of the last twelve ISO weeks, counted from the queues' append-only decision rows. A READ only,
// steward-only; what a queue owes now is not in it (the Owed card reads that from each card's own query).
export type QueueDecisionsOut = components["schemas"]["QueueDecisionsOut"];
export type QueueDecisionsRowOut = components["schemas"]["QueueDecisionsRowOut"];

export function useQueueDecisions() {
  return useQuery({
    queryKey: ["admin-queue-decisions"] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/queue-decisions");
      if (error) throw error;
      return data;
    },
  });
}

function useAdminUsersAction<TVars, TData>(fn: (vars: TVars) => Promise<TData>, gcTime?: number) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    gcTime,
    mutationFn: fn,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["admin-users"] });
    },
  });
}

// CREATE an account. The reply carries the generated password ONCE: `gcTime: 0` keeps it out of the mutation
// cache once the form lets go of it, and the caller holds it in component state only (never browser storage).
export function useCreateAdminUser() {
  return useAdminUsersAction(async (body: AdminUserCreateIn) => {
    const { data, error } = await api.POST("/admin/users", { body });
    if (error) throw error;
    return data;
  }, 0);
}

// DISABLE an account, or ENABLE it again (each the other's inverse; no row is deleted).
export function useSetAdminUserDisabled() {
  return useAdminUsersAction(async (vars: { userId: string; disabled: boolean }) => {
    const params = { path: { user_id: vars.userId } };
    const { data, error } = vars.disabled
      ? await api.POST("/admin/users/{user_id}/disable", { params })
      : await api.POST("/admin/users/{user_id}/enable", { params });
    if (error) throw error;
    return data;
  });
}

// SET an account's role (setting the other role is the inverse).
export function useSetAdminUserRole() {
  return useAdminUsersAction(async (vars: { userId: string; role: AdminUserOut["role"] }) => {
    const { data, error } = await api.POST("/admin/users/{user_id}/role", {
      params: { path: { user_id: vars.userId } },
      body: { role: vars.role },
    });
    if (error) throw error;
    return data;
  });
}

// SET one workspace's caps (a given value replaces that cap; `clear` alone removes all three).
export function useSetWorkspaceCaps() {
  return useAdminUsersAction(async (vars: { workspaceId: string; body: AdminWorkspaceCapsIn }) => {
    const { data, error } = await api.POST("/admin/workspaces/{workspace_id}/caps", {
      params: { path: { workspace_id: vars.workspaceId } },
      body: vars.body,
    });
    if (error) throw error;
    return data;
  });
}

function useSplitAction<TVars, TData>(fn: (vars: TVars) => Promise<TData>) {
  const qc = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: fn,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["admin-splits"] });
      qc.invalidateQueries({ queryKey: ["admin-status"] });
      // S3 — a confirm / reject settles a "split needs review" flag: the marks re-read
      qc.invalidateQueries({ queryKey: ["data-flags"] });
      invalidateDashboards(qc);
    },
  });
}

// CONFIRM a split that needs review with one source's values (its ratio and first session).
export function useConfirmSplit() {
  return useSplitAction(async (vars: { versionId: string; source: "sec" | "polygon" }) => {
    const { data, error } = await api.POST("/admin/splits/{version_id}/confirm", {
      params: { path: { version_id: vars.versionId } },
      body: { source: vars.source },
    });
    if (error) throw error;
    return data;
  });
}

// CONFIRM a split that needs review with the steward's OWN cited values (D3): old -> new shares, the first session at
// the new price and the https document that states them. The server re-reads the stored tape's step at that
// session and answers 409 outside the tolerance (or with no bar to read) unless `override_tape`; its sentence is
// the error the form shows. A write only on the steward's click, never retried; undone by Revoke.
export function useConfirmSplitValues() {
  return useSplitAction(async (vars: { versionId: string; body: AdminSplitConfirmValuesIn }) => {
    const { data, error } = await api.POST("/admin/splits/{version_id}/confirm-values", {
      params: { path: { version_id: vars.versionId } },
      body: vars.body,
    });
    if (error) throw error;
    return data;
  });
}

// The stored tape's STEP at a first session (each bar as first served), beside the factor of the ratio entered
// (both sides or neither) — the same check confirm-values and add make, read while the steward types. A read: never
// stored, fired only once a first session is entered (`args` null = the form has none yet). The target is a split
// version already on the list (`{ versionId }`: confirm with other values) or a security with no split listed at that
// session yet (`{ securityId }`: Add this split...); both answer the same shape.
export type SplitTapeTarget = { versionId: string } | { securityId: string };

export function useSplitTapeStep(
  target: SplitTapeTarget,
  args: { firstSession: string; ratioFrom?: string; ratioTo?: string } | null,
) {
  return useQuery({
    queryKey: ["admin-split-tape-step", target, args] as const,
    enabled: args !== null,
    retry: false,
    queryFn: async () => {
      const query = {
        first_session: args?.firstSession ?? "",
        ratio_from: args?.ratioFrom,
        ratio_to: args?.ratioTo,
      };
      const { data, error } =
        "securityId" in target
          ? await api.GET("/admin/splits/securities/{security_id}/tape-step", {
              params: { path: { security_id: target.securityId }, query },
            })
          : await api.GET("/admin/splits/{version_id}/tape-step", {
              params: { path: { version_id: target.versionId }, query },
            });
      if (error) throw error;
      return data;
    },
  });
}

// ADD a split no source lists (F2-2), from exactly one signal on the panel: a split filing not placed (`from_accession`)
// or a split-shaped jump nobody dismissed (`from_jump`, its step date). The steward's ratio, first session and the
// https document that states them; the server re-reads the stored tape at that session and answers 409 outside the
// tolerance unless `override_tape`, and 409 for a duplicate (a split already keyed on that session, or a live one of the
// same ratio within 45 days) — its sentence is the error the form shows. A write only on the steward's click, never
// retried; undone by Revoke (Reject while announced).
export function useAddSplit() {
  return useSplitAction(async (body: AdminSplitAddIn) => {
    const { data, error } = await api.POST("/admin/splits", { body });
    if (error) throw error;
    return data;
  });
}

// REJECT a split that needs review (or an announced one) — kept on the list, grayed.
export function useRejectSplit() {
  return useSplitAction(async (vars: { versionId: string }) => {
    const { data, error } = await api.POST("/admin/splits/{version_id}/reject", {
      params: { path: { version_id: vars.versionId } },
    });
    if (error) throw error;
    return data;
  });
}

// REVOKE a confirmed split, auto-confirmed or not — kept on the list, grayed.
export function useRevokeSplit() {
  return useSplitAction(async (vars: { versionId: string }) => {
    const { data, error } = await api.POST("/admin/splits/{version_id}/revoke", {
      params: { path: { version_id: vars.versionId } },
    });
    if (error) throw error;
    return data;
  });
}

// RESTORE a rejected or revoked split to exactly the state before.
export function useRestoreSplit() {
  return useSplitAction(async (vars: { versionId: string }) => {
    const { data, error } = await api.POST("/admin/splits/{version_id}/restore", {
      params: { path: { version_id: vars.versionId } },
    });
    if (error) throw error;
    return data;
  });
}

// DISMISS an "is this real?" card (2026-10-24): the operator says the split-shaped jump was a real move. Display
// only — the split-night hold never reads it. Inverse: useUndoJumpDismissal.
export function useDismissJump() {
  return useSplitAction(async (vars: { securityId: string; stepDate: string; reason?: string }) => {
    const { data, error } = await api.POST("/admin/splits/jumps/{security_id}/{step_date}/dismiss", {
      params: { path: { security_id: vars.securityId, step_date: vars.stepDate } },
      body: vars.reason?.trim() ? { reason: vars.reason.trim() } : {},
    });
    if (error) throw error;
    return data;
  });
}

// UNDO a jump's dismissal — the card is back on the "is this real?" list.
export function useUndoJumpDismissal() {
  return useSplitAction(async (vars: { dismissalId: string }) => {
    const { data, error } = await api.POST("/admin/splits/jumps/dismissals/{dismissal_id}/undo", {
      params: { path: { dismissal_id: vars.dismissalId } },
      body: {},
    });
    if (error) throw error;
    return data;
  });
}

// DISMISS an unplaced split filing (F1-5): the steward says it is not a split to list. Display only — no split, hold
// or call reads it. The reason is optional (the server stores its own when none is sent). Inverse:
// useUndoUnplacedDismissal.
export function useDismissUnplaced() {
  return useSplitAction(async (vars: { securityId: string; accession: string; reason?: string }) => {
    const { data, error } = await api.POST("/admin/splits/unplaced/{security_id}/{accession}/dismiss", {
      params: { path: { security_id: vars.securityId, accession: vars.accession } },
      body: vars.reason?.trim() ? { reason: vars.reason.trim() } : {},
    });
    if (error) throw error;
    return data;
  });
}

// UNDO a filing's dismissal — it is back on the unplaced list.
export function useUndoUnplacedDismissal() {
  return useSplitAction(async (vars: { dismissalId: string }) => {
    const { data, error } = await api.POST("/admin/splits/unplaced/dismissals/{dismissal_id}/undo", {
      params: { path: { dismissal_id: vars.dismissalId } },
      body: {},
    });
    if (error) throw error;
    return data;
  });
}

// --- Backups (Slice 4): the operator DB-snapshot button — create + list (NEVER restore) ---
export type BackupOut = components["schemas"]["BackupOut"];
export type BackupsOut = components["schemas"]["BackupsOut"];
export type BackupJobRef = components["schemas"]["BackupJobRef"];
export type BackupJobStatus = components["schemas"]["BackupJobStatus"];
export type BackupCreateIn = components["schemas"]["BackupCreateIn"];

// The DB-snapshot list — newest-first (a pure file read server-side). NO polling: a list refetched on a
// successful create (like useAdminRuns), never on a timer — the trigger is what stays operator-initiated.
export function useBackups() {
  return useQuery({
    queryKey: ["admin-backups"] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/backups");
      if (error) throw error;
      return data;
    },
  });
}

// Kick off a pg_dump snapshot (optional label -> a named dump, kept 90 days or while among the newest
// 20 labeled). retry:false — an expensive
// op must NEVER auto-retry (the server 409s a parallel run); the operator re-clicks. Fired ONLY by the
// explicit button — never on mount/render (the operator-initiated invariant).
export function useCreateBackup() {
  return useMutation({
    retry: false,
    mutationFn: async (vars?: { label?: string }) => {
      const label = vars?.label?.trim();
      const { data, error } = await api.POST("/admin/backup", label ? { body: { label } } : {});
      if (error) throw error;
      return data; // BackupJobRef { job_id, status: "running" }
    },
  });
}

// Poll a kicked-off snapshot every 5s WHILE it is "running"; stops on a terminal status. retry:false — a
// 404 (expired/restart-wiped registry) is a terminal, VISIBLE "lost from view" (the .sql on disk is the
// durable authority), never an infinite spinner (the useDailyRunJob idiom exactly).
export function useBackupJob(jobId: string | null) {
  return useQuery({
    queryKey: ["admin-backup-job", jobId] as const,
    enabled: !!jobId,
    retry: false,
    refetchInterval: (query) => (query.state.data?.status === "running" ? 5000 : false),
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/backup/jobs/{job_id}", {
        params: { path: { job_id: jobId as string } },
      });
      if (error) throw error;
      return data; // BackupJobStatus { job_id, status, result, error }
    },
  });
}

// --- /backtest (B6) — the research surface ----------------------------------------------------------
// ARTIFACT-served, so asof-INDEPENDENT (a run is what it is; no asof in the key), exactly like the
// Scoreboard's replay panel. `available:false` means this stack has no backtest store — the normal state
// on prod — and the page says one quiet line rather than rendering an empty shell.
export type BacktestRunsResponse = components["schemas"]["BacktestRunsResponse"];
export type BacktestRunSummaryOut = components["schemas"]["BacktestRunSummaryOut"];
export type BacktestRunResponse = components["schemas"]["BacktestRunResponse"];
export type BacktestSweepResponse = components["schemas"]["BacktestSweepResponse"];
// The artifact's own models, published straight onto the wire rather than re-declared (see
// `BacktestRunResponse` backend-side) — so the page reads the manifest and the pooled report with real
// types instead of casting its way through an untyped blob.
export type BacktestManifest = components["schemas"]["BacktestManifest"];
export type BacktestLedgerOut = components["schemas"]["BacktestLedgerOut"];
export type PooledReport = components["schemas"]["PooledReport"];
export type PooledMetric = components["schemas"]["MetricWithNulls"];
export type PooledSlice = components["schemas"]["Slice"];
export type PooledStat = components["schemas"]["Stat"];
export type FiringDiagnostics = components["schemas"]["FiringDiagnostics"];

export function useBacktestRuns() {
  return useQuery({
    queryKey: ["backtest-runs"] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/backtest/runs");
      if (error) throw error;
      return data;
    },
  });
}

export function useBacktestRun(runId: string | null) {
  return useQuery({
    queryKey: ["backtest-run", runId] as const,
    enabled: Boolean(runId),
    queryFn: async () => {
      const { data, error } = await api.GET("/backtest/runs/{run_id}", {
        params: { path: { run_id: runId as string } },
      });
      if (error) throw error;
      return data;
    },
  });
}

export type BacktestSweepRefOut = components["schemas"]["BacktestSweepRefOut"];

/** Every KEPT curve as a header — what the curve switcher is built from. `sweep.json` is latest-only,
 *  so before this a six-dial pass's other five curves were unreachable from the page. */
export function useBacktestSweeps() {
  return useQuery({
    queryKey: ["backtest-sweeps"] as const,
    queryFn: async () => {
      const { data, error } = await api.GET("/backtest/sweeps");
      if (error) throw error;
      return data;
    },
  });
}

/** One curve: the latest when nothing is selected (unchanged, so an old link still resolves), or the
 *  named one from a pass's kept copies. The selection takes THREE parts because one pass may carry the
 *  same dial read pooled AND read on one family, and those are two measurements. */
export function useBacktestSweep(
  sel: { pass_id: string; dial: string; metric_slice: string } | null = null,
) {
  return useQuery({
    queryKey: ["backtest-sweep", sel?.pass_id ?? null, sel?.dial ?? null, sel?.metric_slice ?? null],
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const { data, error } = await api.GET("/backtest/sweep", {
        params: { query: sel ?? {} },
      });
      if (error) throw error;
      return data;
    },
  });
}

// --- the record's start (W8c) ---------------------------------------------------------------------------------
/** The first night on the signed-in workspace's record (GET /record/start): a YYYY-MM-DD date, or `null` before
 *  its first nightly call. A newer workspace's record starts with that call, so a history dashboard says so on an empty page
 *  (the shared `RecordStartNote`). The value changes at most once (when the first night is recorded), so it
 *  keeps the monitor reads' stale time; sign-out clears it with the rest of the cache. */
export const RECORD_START_KEY = ["record-start"] as const;

export function useRecordStart() {
  return useQuery({
    queryKey: RECORD_START_KEY,
    staleTime: MONITOR_STALE_MS,
    queryFn: async () => {
      const { data, error } = await api.GET("/record/start");
      if (error) throw error;
      return data.first_night;
    },
  });
}

// --- insider history flags --------------------------------------------------------------------------------------
// The steward's data flag on a company whose stored insider history, before a cutoff, mixes in other securities of
// the same issuer (one SEC filer, several listed stocks). Set and Undo each APPEND a row (the server refuses a
// second set while one stands); each write answers the whole list, which replaces this read. Display only: the
// data flags, the filings rows and Ticker Lookup re-read; no call does.
export type AdminInsiderHistoryFlagOut = components["schemas"]["AdminInsiderHistoryFlagOut"];
export type AdminInsiderHistoryFlagsOut = components["schemas"]["AdminInsiderHistoryFlagsOut"];

export const INSIDER_HISTORY_FLAGS_KEY = ["admin-insider-history-flags"] as const;

export function useInsiderHistoryFlags() {
  return useQuery({
    queryKey: INSIDER_HISTORY_FLAGS_KEY,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/insider-history-flags");
      if (error) throw error;
      return data;
    },
  });
}

function useInsiderHistoryWrite<TVars>(fn: (vars: TVars) => Promise<AdminInsiderHistoryFlagsOut>) {
  const qc = useQueryClient();
  return useMutation({
    retry: false, // a 409 (one already stands, or it is already undone) is shown, never re-sent
    mutationFn: fn,
    onSuccess: (data) => {
      qc.setQueryData(INSIDER_HISTORY_FLAGS_KEY, data);
      qc.invalidateQueries({ queryKey: ["data-flags"] });
      return invalidateDashboards(qc);
    },
  });
}

// SET the flag: a ticker, the cutoff (insider rows dated before it are in doubt) and the steward's note.
export function useSetInsiderHistoryFlag() {
  return useInsiderHistoryWrite(async (vars: { ticker: string; cutoff: string; note: string }) => {
    const { data, error } = await api.POST("/admin/insider-history-flags", {
      body: { ticker: vars.ticker.trim(), cutoff: vars.cutoff, note: vars.note.trim() },
    });
    if (error) throw error;
    return data;
  });
}

// UNDO a standing flag: appends the undo row; every read is as before the set.
export function useUndoInsiderHistoryFlag() {
  return useInsiderHistoryWrite(async (vars: { flagId: string }) => {
    const { data, error } = await api.POST("/admin/insider-history-flags/{flag_id}/undo", {
      params: { path: { flag_id: vars.flagId } },
    });
    if (error) throw error;
    return data;
  });
}

// --- stale companies ----------------------------------------------------------------------------------------------
// The Stale companies tab (docs/STALE_COMPANIES.md): why a company's share count is old or missing,
// the machine's proposed reason (a Form 15 or Form 25 on file; it changes nothing) and the steward's keep / withhold /
// successor, each with Reopen. Every write answers the whole tab, which replaces this read; the share-count queue,
// the company page and the users' reads re-read (a withheld count and any market cap from it leave every live user
// view: docs/STALE_COMPANIES.md).
export type StaleCompaniesOut = components["schemas"]["StaleCompaniesOut"];
export type StaleCompanyOut = components["schemas"]["StaleCompanyOut"];
export type StaleRowOut = components["schemas"]["StaleRowOut"];
export type StaleDecideIn = components["schemas"]["StaleDecideIn"];

export const STALE_COMPANIES_KEY = ["admin-stale-companies"] as const;

export function useStaleCompanies() {
  return useQuery({
    queryKey: STALE_COMPANIES_KEY,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/stale-companies");
      if (error) throw error;
      return data;
    },
  });
}

function useStaleWrite<TVars>(fn: (vars: TVars) => Promise<StaleCompaniesOut>) {
  const qc = useQueryClient();
  return useMutation({
    retry: false, // a 409 (a decision stands, or the count moved) is shown, never re-sent
    mutationFn: fn,
    onSuccess: (data) => {
      qc.setQueryData(STALE_COMPANIES_KEY, data);
      qc.invalidateQueries({ queryKey: ["admin-platform-queue"] });
      qc.invalidateQueries({ queryKey: ["admin-platform-values"] });
      qc.invalidateQueries({ queryKey: ["admin-platform-coverage"] });
      qc.invalidateQueries({ queryKey: [PLATFORM_VALUES_KEY] });
      return invalidateDashboards(qc);
    },
    onError: () => qc.invalidateQueries({ queryKey: STALE_COMPANIES_KEY }),
  });
}

// RECORD a reason, or DECIDE (keep / withhold / successor) on the count picked now.
export function useDecideStaleCompany() {
  return useStaleWrite(async (vars: { securityId: string; body: StaleDecideIn }) => {
    const { data, error } = await api.POST("/admin/stale-companies/{security_id}/decide", {
      params: { path: { security_id: vars.securityId } },
      body: vars.body,
    });
    if (error) throw error;
    return data;
  });
}

// REOPEN the company's standing row: the row before it, when one still stands, stands again; a reopened decision
// returns the company to the share-count queue, and a withheld count is no longer withheld.
export function useReopenStaleCompany() {
  return useStaleWrite(async (vars: { decisionId: string }) => {
    const { data, error } = await api.POST("/admin/stale-companies/decisions/{decision_id}/reopen", {
      params: { path: { decision_id: vars.decisionId } },
      body: {},
    });
    if (error) throw error;
    return data;
  });
}

// --- model routing ------------------------------------------------------------------------------------------------
// The Model routing tab (docs/DATA_FLOW.md, "Switching a seam's provider or model"): which provider and model each
// LLM seam runs on, the steward's route in force and its history. Every write appends a row and answers the whole
// tab, which replaces this read. No route calls a model.
export type LlmRoutesOut = components["schemas"]["LlmRoutesOut"];
export type LlmSeamOut = components["schemas"]["LlmSeamOut"];
export type LlmRouteRowOut = components["schemas"]["LlmRouteRowOut"];
export type LlmRouteIn = components["schemas"]["LlmRouteIn"];

export const LLM_ROUTES_KEY = ["admin-llm-routes"] as const;

export function useLlmRoutes() {
  return useQuery({
    queryKey: LLM_ROUTES_KEY,
    queryFn: async () => {
      const { data, error } = await api.GET("/admin/llm/routes");
      if (error) throw error;
      return data;
    },
  });
}

function useLlmRouteWrite<TVars>(fn: (vars: TVars) => Promise<LlmRoutesOut>) {
  const qc = useQueryClient();
  return useMutation({
    retry: false, // a refused route (422) is shown, never re-sent
    mutationFn: fn,
    onSuccess: (data) => {
      qc.setQueryData(LLM_ROUTES_KEY, data);
    },
    onError: () => qc.invalidateQueries({ queryKey: LLM_ROUTES_KEY }),
  });
}

// ROUTE a seam to a provider and model (and optionally a ceiling): appends a row.
export function useSetLlmRoute() {
  return useLlmRouteWrite(async (vars: { seam: string; body: LlmRouteIn }) => {
    const { data, error } = await api.PUT("/admin/llm/routes/{seam}", {
      params: { path: { seam: vars.seam } },
      body: vars.body,
    });
    if (error) throw error;
    return data;
  });
}

// CHECK a model id with its provider (one GET of its models listing, never a model call): the setting given, or with
// none what the seam runs on now. Writes nothing, so the tab's read is left alone; each caller keeps its own answer.
export type LlmCheckOut = components["schemas"]["LlmCheckOut"];

export function useCheckLlmRoute() {
  return useMutation({
    retry: false, // one request per click; a check is never re-sent by itself
    mutationFn: async (vars: { seam: string; modelSetting?: string | null }) => {
      const { data, error } = await api.POST("/admin/llm/routes/{seam}/check", {
        params: { path: { seam: vars.seam } },
        body: { model_setting: vars.modelSetting ?? null },
      });
      if (error) throw error;
      return data;
    },
  });
}

// USE THE DEFAULT again: appends a clearing row; it deletes nothing.
export function useClearLlmRoute() {
  return useLlmRouteWrite(async (vars: { seam: string }) => {
    const { data, error } = await api.DELETE("/admin/llm/routes/{seam}", {
      params: { path: { seam: vars.seam } },
    });
    if (error) throw error;
    return data;
  });
}
