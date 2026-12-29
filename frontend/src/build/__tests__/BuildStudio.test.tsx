import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type {
  BlueprintResponseOut,
  BuildSavedRunOut,
  BuildStudioOut,
  CandidateOut,
} from "../../api/buildHooks";

const h = vi.hoisted(() => ({
  studioData: undefined as BuildStudioOut | undefined,
  savedRunsData: [] as BuildSavedRunOut[],
  loadRunMutateAsync: vi.fn(),
  transitionMutate: vi.fn(),
  bulkTransitionMutate: vi.fn(),
  bulkTransitionMutateAsync: vi.fn(),
  markSeenMutate: vi.fn(),
  addManualMutateAsync: vi.fn(),
  addManualData: undefined as unknown,
  mutateLinksMutate: vi.fn(),
  mutateLinksMutateAsync: vi.fn(),
  spinOutMutateAsync: vi.fn(),
  startDiscoveryMutateAsync: vi.fn(),
  gardenerMutateAsync: vi.fn(),
  replaceTermsMutateAsync: vi.fn(),
  probeTermsMutateAsync: vi.fn(),
  extractPurityMutateAsync: vi.fn(),
  ratifyPurityMutateAsync: vi.fn(),
  generateBlueprintMutateAsync: vi.fn(),
  commitBlueprintMutateAsync: vi.fn(),
  apiPost: vi.fn(),
}));

vi.mock("../../api/client", () => ({
  api: {
    POST: h.apiPost,
  },
}));

vi.mock("../../api/buildHooks", () => ({
  useBuildStudio: () => ({ data: h.studioData, isLoading: false, isError: false, error: null }),
  useBuildRuns: () => ({ data: h.savedRunsData, isLoading: false, isError: false, error: null }),
  useLoadBuildRun: () => ({
    mutateAsync: h.loadRunMutateAsync,
    isPending: false,
    isError: false,
    error: null,
  }),
  useDiscoveryJob: () => ({ data: null }),
  useStartDiscovery: () => ({
    mutateAsync: h.startDiscoveryMutateAsync,
    isPending: false,
    isError: false,
    error: null,
  }),
  useTransitionCandidate: () => ({
    mutate: h.transitionMutate,
    isPending: false,
    isError: false,
    error: null,
  }),
  useBulkTransitionCandidates: () => ({
    mutate: h.bulkTransitionMutate,
    mutateAsync: h.bulkTransitionMutateAsync,
    isPending: false,
    isError: false,
    error: null,
  }),
  useMarkCandidatesSeen: () => ({
    mutate: h.markSeenMutate,
    isPending: false,
  }),
  useAddManualCandidate: () => ({
    mutateAsync: h.addManualMutateAsync,
    data: h.addManualData,
    isPending: false,
    isError: false,
    error: null,
  }),
  useMutateLinks: () => ({
    mutate: h.mutateLinksMutate,
    mutateAsync: h.mutateLinksMutateAsync,
    isPending: false,
    isError: false,
    error: null,
  }),
  useSpinOutLink: () => ({
    mutateAsync: h.spinOutMutateAsync,
    isPending: false,
    isError: false,
    error: null,
  }),
  useRunGardenerCheck: () => ({
    mutateAsync: h.gardenerMutateAsync,
    isPending: false,
    isError: false,
    error: null,
  }),
  useReplaceTerms: () => ({
    mutateAsync: h.replaceTermsMutateAsync,
    isPending: false,
    isError: false,
    error: null,
  }),
  useProbeTerms: () => ({
    mutateAsync: h.probeTermsMutateAsync,
    isPending: false,
    isError: false,
    error: null,
  }),
  useExtractCandidatePurity: () => ({
    mutateAsync: h.extractPurityMutateAsync,
    reset: vi.fn(),
    isPending: false,
    isError: false,
    error: null,
  }),
  useRatifyBuildPurity: () => ({
    mutateAsync: h.ratifyPurityMutateAsync,
    reset: vi.fn(),
    isPending: false,
    isError: false,
    error: null,
  }),
  useGenerateBlueprint: () => ({
    mutateAsync: h.generateBlueprintMutateAsync,
    isPending: false,
    isError: false,
    error: null,
  }),
  useCommitBlueprint: () => ({
    mutateAsync: h.commitBlueprintMutateAsync,
    isPending: false,
    isError: false,
    error: null,
  }),
}));

vi.mock("../../api/hooks", () => ({
  useResolveSecurities: () => ({ data: [], isFetching: false }),
  usePutCatalysts: () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null }),
  usePutKillCriteria: () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null }),
  useUserCompanyValues: () => ({ data: undefined, isLoading: false, error: null }),
  useRaiseFlag: () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null }),
  useWithdrawFlag: () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null }),
}));

import { BlueprintWizard } from "../BlueprintWizard";
import { BuildStudio } from "../BuildStudio";
import { PuritySprintModal } from "../PuritySprintModal";

function makeCandidate(over: Partial<CandidateOut>): CandidateOut {
  return {
    id: "cand-1",
    thesis_id: "thesis-1",
    security_id: "sec-1",
    ticker: "CCJ",
    company_name: "Cameco Corp",
    state: "inbox",
    triage_tier: 1,
    proposed_segments: ["Fuel & Enrichment"],
    discovery_sources: ["efts", "corpus_fts"],
    matched_terms: ["uranium enrichment"],
    grounded: true,
    filing_hit_count: 6,
    operating_hits: 5,
    non_operating_hits: 1,
    latest_filing_date: "2026-03-01",
    latest_form: "10-K",
    sample_filings: [
      {
        form: "10-K",
        filed: "2026-03-01",
        accession: "0001-26-0001",
        url: "https://www.sec.gov/Archives/edgar/data/1/10k.htm",
      },
    ],
    quote: "Uranium fuel supply represents our core operating segment.",
    badges: [],
    etf_weights: [],
    gardener_badge: null,
    mention_drop: null,
    fit_summary: "Core uranium producer with conversion capacity.",
    off_thesis: false,
    off_thesis_reason: "",
    est_purity_pct: 78,
    est_purity_segment: "Uranium",
    est_purity_source_url: "https://www.sec.gov/Archives/edgar/data/1/10k.htm#seg",
    est_purity_basis: "Uranium segment $2.1B of $2.7B total revenue.",
    decision_reason: null,
    retired_source_url: null,
    lifecycle_alert: null,
    seen_by_user: false,
    first_seen_at: "2026-05-01T00:00:00Z",
    updated_at: "2026-05-01T00:00:00Z",
    segments: [],
    context_role: null,
    conviction: null,
    signed_off: false,
    authored_by: "system_drafted",
    cik: "0001009001",
    edgar_url: "https://www.sec.gov/edgar/browse/?CIK=0001009001",
    sector: "Metal Mining",
    exchange: "NYSE",
    origin: "Canada",
    foreign_filer_form: "40-F",
    business_type: "miner",
    business_supersector: "materials",
    instrument_kind: "equity",
    price_symbol: "CCJ",
    listing_status: "active",
    latest_price: 52.4,
    latest_price_date: "2026-05-10",
    adv_20d_usd: 180_000_000,
    shares_outstanding: 435_000_000,
    market_cap_usd: 22_800_000_000,
    cap_tier: "large",
    cash_usd: 500_000_000,
    quarterly_burn_usd: -80_000_000,
    runway_months: null,
    runway_pips: 4,
    cash_generative: true,
    dilution_overhang_pct: 2.1,
    dilution_pips: 1,
    confirmed_purity_pct: null,
    confirmed_purity_segment: null,
    confirmed_purity_pips: null,
    confirmed_purity_source_url: null,
    other_cards: [],
    ...over,
  };
}

function makeStudio(): BuildStudioOut {
  const tier1 = makeCandidate({ id: "c-t1", ticker: "CCJ", state: "inbox", triage_tier: 1 });
  const tier2 = makeCandidate({
    id: "c-t2",
    security_id: "sec-2",
    ticker: "OKLO",
    company_name: "Oklo Inc",
    state: "inbox",
    triage_tier: 2,
    badges: ["SPAC DA"],
    est_purity_pct: null,
    est_purity_segment: null,
    est_purity_basis: null,
    foreign_filer_form: "20-F",
    fit_summary: "Advanced fission developer via de-SPAC.",
  });
  const tier3Etf = makeCandidate({
    id: "c-t3",
    security_id: "sec-3",
    ticker: "URA",
    company_name: "Global X Uranium ETF",
    state: "inbox",
    triage_tier: 3,
    instrument_kind: "etf",
    fit_summary: "Thematic uranium fund.",
  });
  const excluded = makeCandidate({
    id: "c-ex",
    security_id: "sec-4",
    ticker: "NOISE",
    company_name: "Noise Corp",
    state: "excluded",
    triage_tier: 3,
  });
  const retired = makeCandidate({
    id: "c-ret",
    security_id: "sec-5",
    ticker: "DELST",
    company_name: "Delisted Power",
    state: "retired",
    triage_tier: 1,
  });
  const votingUnconfirmed = makeCandidate({
    id: "c-v1",
    security_id: "sec-6",
    ticker: "LEU",
    company_name: "Centrus Energy",
    state: "voting",
    segments: ["Fuel & Enrichment"],
    est_purity_pct: 84,
    est_purity_segment: "LEU",
    confirmed_purity_pct: null,
    market_cap_usd: 1_200_000_000,
    adv_20d_usd: 25_000_000,
    lifecycle_alert: {
      event_kind: "delisting_form25",
      form: "25",
      filed: "2026-05-05",
      detail: "Form 25 filed",
      source_ref: "https://www.sec.gov/Archives/edgar/data/6/f25.htm",
    },
  });

  return {
    asof: "2026-05-10",
    thesis: {
      id: "thesis-1",
      name: "Nuclear SMR Build-Out",
      narrative: "Grid power demand drives uranium and SMR build-out.",
      ticker: null,
      segments: [
        { label: "Fuel & Enrichment", descriptor: "Uranium miners and HALEU enrichers" },
        { label: "SMR Developers", descriptor: "Small modular reactor designers" },
        { label: "Context", descriptor: "Watched for context" },
        { label: "ETFs", descriptor: "Thematic funds" },
        { label: "Bench", descriptor: "Speculative bench" },
      ],
      basket: [],
      catalysts: [],
      kill_criteria: [],
      exclusions: [],
      term_set: [],
      archived: false,
      meta_index: false,
      created_at: "2026-01-01T00:00:00Z",
    },
    terms: [
      {
        id: "term-1",
        term: "HALEU",
        tier: "signal",
        scope_segment: "Fuel & Enrichment",
        authored_by: "operator",
        source: "blueprint",
        last_probe_hits: 19,
        last_probe_op_ratio: 0.89,
        last_probe_sample_tickers: ["LEU", "CCJ"],
        last_probe_at: "2026-05-09T00:00:00Z",
      },
    ],
    candidates: [tier1, tier2, tier3Etf, excluded, retired, votingUnconfirmed],
    counts: {
      inbox: 3,
      inbox_unseen: 2,
      tier1: 1,
      tier2: 1,
      tier3: 1,
      voting: 1,
      silent: 0,
      excluded: 1,
      retired: 1,
      unresolved: 0,
      lifecycle_alerts: 1,
    },
    readiness: {
      voting_count: 1,
      silent_count: 0,
      etf_count: 0,
      priced_count: 1,
      values_count: 1,
      purity_confirmed_count: 0,
      purity_estimated_count: 1,
      catalysts_count: 0,
      kill_criteria_count: 0,
      onboarding_pending_count: 0,
    },
    playbooks: [
      {
        id: "pb-1",
        name: "AI Power Playbook",
        narrative: "Grid + nuclear rotation",
        card_count: 3,
        position: 0,
        role_note: "Bottleneck",
        archived: false,
      },
    ],
    active_job: null,
  };
}

describe("BuildStudio — 3-tier Inbox, keyboard triage, purity, and basket", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    h.studioData = makeStudio();
    h.savedRunsData = [];
    h.loadRunMutateAsync.mockResolvedValue({
      run_id: "run-1",
      format: "v1",
      mode: "replace_inbox",
      row_count: 16,
      loaded_count: 14,
      cleared_inbox_count: 3,
      skipped_decided_count: 2,
      left_out: { damaged: 0, unresolved: 0, not_listed: 0, repeated: 0 },
    });
    h.ratifyPurityMutateAsync.mockResolvedValue({});
    h.bulkTransitionMutateAsync.mockResolvedValue({ updated: [], skipped: [] });
    h.apiPost.mockResolvedValue({ data: { job_id: "j-1" }, error: undefined });
  });

  it("says when the Gardener check did not finish and what it left out", async () => {
    const user = userEvent.setup();
    const sentence = "AAAA: SEC's filing list is not stored yet, so filings were not checked.";
    h.gardenerMutateAsync.mockResolvedValueOnce({ finished: false, not_checked: [sentence], summary: "gardener" });
    render(<BuildStudio thesisId="thesis-1" asof="2026-05-10" />);
    await user.click(screen.getByRole("button", { name: "Check Gardener" }));
    const strip = await screen.findByTestId("gardener-result");
    expect(strip).toHaveTextContent("Gardener check did not finish");
    expect(strip).toHaveClass("warn");
    expect(strip).toHaveTextContent(sentence);

    h.gardenerMutateAsync.mockResolvedValueOnce({ finished: true, not_checked: [], summary: "gardener" });
    await user.click(screen.getByRole("button", { name: "Check Gardener" }));
    await waitFor(() => expect(screen.getByTestId("gardener-result")).not.toHaveClass("warn"));
    expect(screen.getByTestId("gardener-result")).not.toHaveTextContent("did not finish");
  });

  it("says why an added company's data is not loading", async () => {
    const user = userEvent.setup();
    h.addManualData = {
      onboarding: { queued: 1, new_members: 1, reason: "the load could not be started", not_started: true },
    };
    try {
      render(<BuildStudio thesisId="thesis-1" asof="2026-05-10" />);
      const strip = screen.getByTestId("load-wait");
      expect(strip).toHaveTextContent("1 new name: the load could not be started");
      await user.click(within(strip).getByRole("button", { name: "Dismiss" }));
      expect(screen.queryByTestId("load-wait")).not.toBeInTheDocument();
    } finally {
      h.addManualData = undefined;
    }
  });

  it("renders 3-tier Inbox funnel with Tier 1/2 open, Tier 3 & Excluded/Retired collapsed, and bulk controls", async () => {
    const user = userEvent.setup();
    render(<BuildStudio thesisId="thesis-1" asof="2026-05-10" />);

    // Tier 1 & Tier 2 visible by default
    expect(screen.getByTestId("cand-row-CCJ")).toBeInTheDocument();
    expect(screen.getByTestId("cand-row-OKLO")).toBeInTheDocument();
    expect(screen.getByText("SPAC DA")).toBeInTheDocument();

    // Tier 3, Excluded, Retired collapsed by default (WB#2: counts visible, rows hidden until expanded)
    expect(screen.queryByTestId("cand-row-URA")).not.toBeInTheDocument();
    expect(screen.queryByTestId("cand-row-NOISE")).not.toBeInTheDocument();
    expect(screen.queryByTestId("cand-row-DELST")).not.toBeInTheDocument();

    // 1-click Accept all Tier 1A
    await user.click(screen.getByRole("button", { name: /Accept all Tier 1A \(1\)/i }));
    expect(h.bulkTransitionMutate).toHaveBeenCalledWith({
      candidate_ids: ["c-t1"],
      target_state: "voting",
      route_etfs_to_etfs_rail: true,
    });

    // Tier 3A (ETFs & Funds) offers Move all to ETFs & expands cleanly
    await user.click(screen.getByRole("button", { name: /Move all to ETFs \(1\)/i }));
    expect(h.bulkTransitionMutate).toHaveBeenCalledWith({
      candidate_ids: ["c-t3"],
      target_state: "silent",
      segments: ["ETFs"],
      route_etfs_to_etfs_rail: true,
    });

    await user.click(screen.getByRole("button", { name: /Tier 3A — ETFs & Funds/i }));
    expect(screen.getByTestId("cand-row-URA")).toBeInTheDocument();

    // Expand Excluded drawer and Restore in 1 click (WB#1 & WB#2)
    await user.click(screen.getByRole("button", { name: /Excluded \(1\)/i }));
    const noiseRow = screen.getByTestId("cand-row-NOISE");
    await user.click(within(noiseRow).getByRole("button", { name: /Restore/i }));
    expect(h.transitionMutate).toHaveBeenCalledWith({
      candidateId: "c-ex",
      body: { target_state: "inbox" },
    });

    // Active Basket Alerts also surface directly in Inbox with 1-click Retire
    const alertsBox = screen.getByTestId("inbox-basket-alerts");
    expect(within(alertsBox).getByText("LEU")).toBeInTheDocument();
    await user.click(within(alertsBox).getByRole("button", { name: /^Retire$/i }));
    expect(h.transitionMutate).toHaveBeenLastCalledWith({
      candidateId: "c-v1",
      body: expect.objectContaining({ target_state: "retired", reason: "delisting_form25" }),
    });
  });

  it("supports j/k navigation, a/x keyboard triage, and z undo (WB#1) without hijacking inputs", () => {
    render(<BuildStudio thesisId="thesis-1" asof="2026-05-10" />);

    const rail = screen.getByTestId("inspector-rail");
    expect(within(rail).getByText("CCJ")).toBeInTheDocument();

    // Press j -> advances to OKLO
    fireEvent.keyDown(window, { key: "j" });
    expect(within(rail).getByText("OKLO")).toBeInTheDocument();

    // Press x -> excludes OKLO
    fireEvent.keyDown(window, { key: "x" });
    expect(h.transitionMutate).toHaveBeenLastCalledWith({
      candidateId: "c-t2",
      body: { target_state: "excluded" },
    });

    // Press z -> undoes back to inbox, restoring full candidate metadata (WB#1)
    fireEvent.keyDown(window, { key: "z" });
    expect(h.transitionMutate).toHaveBeenLastCalledWith({
      candidateId: "c-t2",
      body: {
        target_state: "inbox",
        segments: [],
        signed_off: false,
        conviction: null,
        context_role: null,
        thesis_fit: "Advanced fission developer via de-SPAC.",
      },
    });

    // Typing inside textarea must NOT trigger shortcuts
    const prevCalls = h.transitionMutate.mock.calls.length;
    const fitBox = within(rail).getByLabelText("Thesis fit summary");
    fireEvent.keyDown(fitBox, { key: "a" });
    expect(h.transitionMutate.mock.calls.length).toBe(prevCalls);
  });

  it("displays ~est purity with 1-click confirm and allows manual 20-F purity entry", async () => {
    const user = userEvent.setup();
    render(<BuildStudio thesisId="thesis-1" asof="2026-05-10" />);

    // CCJ has ~est 78% (unconfirmed)
    expect(screen.getByTestId("inspector-est-purity")).toHaveTextContent("~est 78% (unconfirmed)");
    await user.click(screen.getByRole("button", { name: /Confirm ~est 78%/i }));

    await waitFor(() => expect(h.ratifyPurityMutateAsync).toHaveBeenCalledTimes(1));
    expect(h.ratifyPurityMutateAsync).toHaveBeenCalledWith(
      expect.objectContaining({
        fact_type: "revenue_mix",
        security_id: "sec-1",
        segment_label: "Uranium",
        mix_pct: 78,
        estimate: 78,
      }),
    );

    // Select OKLO (20-F foreign filer with no ~est) and submit manual purity fallback
    await user.click(screen.getByTestId("cand-row-OKLO"));
    await user.type(screen.getByLabelText("Manual purity segment"), "Microreactors");
    await user.type(screen.getByLabelText("Manual purity percent"), "100");
    await user.click(screen.getByRole("button", { name: /Save \/ Override purity/i }));

    await waitFor(() => expect(h.ratifyPurityMutateAsync).toHaveBeenCalledTimes(2));
    expect(h.ratifyPurityMutateAsync).toHaveBeenLastCalledWith(
      expect.objectContaining({
        fact_type: "revenue_mix",
        security_id: "sec-2",
        segment_label: "Microreactors",
        mix_pct: 100,
        source: "20-f-manual",
      }),
    );
  });

  it("renders Chain & Basket with lifecycle alert 1-click Retire and Exposure Matrix + Purity Sprint", async () => {
    const user = userEvent.setup();
    render(<BuildStudio thesisId="thesis-1" asof="2026-05-10" />);

    await user.click(screen.getByRole("tab", { name: /Chain & Basket/i }));
    expect(screen.getByTestId("value-chain-strip")).toBeInTheDocument();
    expect(screen.getAllByText(/Thin link \(<2\)/i).length).toBeGreaterThan(0);
    expect(screen.getByText(/⚠ Lifecycle alert/i)).toBeInTheDocument();

    const table = screen.getByTestId("basket-table");
    await user.click(within(table).getByRole("button", { name: /^Retire$/i }));
    expect(h.transitionMutate).toHaveBeenCalledWith({
      candidateId: "c-v1",
      body: expect.objectContaining({ target_state: "retired", reason: "delisting_form25" }),
    });

    // Exposure matrix
    await user.click(screen.getByRole("tab", { name: /Exposure/i }));
    expect(screen.getByTestId("exposure-matrix")).toBeInTheDocument();
    await user.click(screen.getByTestId("exp-dot-LEU"));
    expect(within(screen.getByTestId("inspector-rail")).getByText("Centrus Energy")).toBeInTheDocument();

    // Purity Sprint modal opens from readiness bar
    await user.click(screen.getByRole("button", { name: /Purity Sprint \(1\)/i }));
    expect(screen.getByRole("dialog", { name: /Purity Sprint/i })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Confirm \(Enter\)/i }));
    await waitFor(() => expect(h.ratifyPurityMutateAsync).toHaveBeenCalled());
  });

  it("Tier 1A: an unscreened row sits in an open Not LLM-screened sub-drawer and Accept all skips it (#9)", async () => {
    const user = userEvent.setup();
    const base = makeStudio();
    const unscreened = makeCandidate({
      id: "c-1a-ung",
      security_id: "sec-1a-ung",
      ticker: "UNSC",
      company_name: "Unscreened Strong Co",
      state: "inbox",
      triage_tier: 1,
      sub_tier: "1a",
      grounded: false,
      fit_summary: "",
    });
    h.studioData = { ...base, candidates: [...base.candidates, unscreened] };
    render(<BuildStudio thesisId="thesis-1" asof="2026-05-10" />);

    const tier1a = screen.getByTestId("inbox-tier-1a");
    // the header still counts every row (no count changes); the bulk action counts the screened rows only
    expect(within(tier1a).getByRole("button", { name: /Tier 1A — Core Pure-Plays \(2\)/ })).toBeInTheDocument();
    const sub = within(tier1a).getByTestId("inbox-tier-1a-ungrounded");
    expect(within(sub).getByTestId("cand-row-UNSC")).toBeInTheDocument(); // open by default: nothing tucked away
    await user.click(within(tier1a).getByRole("button", { name: /Accept all Tier 1A \(1\)/i }));
    expect(h.bulkTransitionMutate).toHaveBeenCalledWith({
      candidate_ids: ["c-t1"],
      target_state: "voting",
      route_etfs_to_etfs_rail: true,
    });
    // still individually actionable (WB#2)
    expect(within(within(sub).getByTestId("cand-row-UNSC")).getByRole("button", { name: /Accept/ })).toBeEnabled();
  });

  it("Tier 1B: Accept all and Context all skip an unscreened row, which stays visible in its sub-drawer (#9)", async () => {
    const user = userEvent.setup();
    const base = makeStudio();
    const screened = makeCandidate({
      id: "c-1b-ok",
      security_id: "sec-1b-ok",
      ticker: "BIGS",
      company_name: "Big Screened Co",
      state: "inbox",
      triage_tier: 1,
      sub_tier: "1b",
      grounded: true,
      fit_summary: "Fits.",
    });
    const unscreened = makeCandidate({
      id: "c-1b-ung",
      security_id: "sec-1b-ung",
      ticker: "BIGU",
      company_name: "Big Unscreened Co",
      state: "inbox",
      triage_tier: 1,
      sub_tier: "1b",
      grounded: false,
      fit_summary: "",
    });
    h.studioData = { ...base, candidates: [...base.candidates, screened, unscreened] };
    render(<BuildStudio thesisId="thesis-1" asof="2026-05-10" />);

    const tier1b = screen.getByTestId("inbox-tier-1b");
    expect(within(tier1b).getByRole("button", { name: /Tier 1B — Large-Cap \/ Context Proxies \(2\)/ })).toBeInTheDocument();
    const sub = within(tier1b).getByTestId("inbox-tier-1b-ungrounded");
    expect(within(sub).getByTestId("cand-row-BIGU")).toBeInTheDocument();
    await user.click(within(tier1b).getByRole("button", { name: /Accept all \(1\)/i }));
    expect(h.bulkTransitionMutate).toHaveBeenLastCalledWith({
      candidate_ids: ["c-1b-ok"],
      target_state: "voting",
      route_etfs_to_etfs_rail: true,
    });
    await user.click(within(tier1b).getByRole("button", { name: /Context all \(1\)/i }));
    expect(h.bulkTransitionMutate).toHaveBeenLastCalledWith({
      candidate_ids: ["c-1b-ok"],
      target_state: "silent",
      segments: ["Context"],
      route_etfs_to_etfs_rail: true,
    });
  });

  it("separates Tier 2A grounded winners from a collapsed Not LLM-screened sub-drawer for grounded:false overflow", async () => {
    const user = userEvent.setup();
    const base = makeStudio();
    const overflowCand = makeCandidate({
      id: "c-t2-ovf",
      security_id: "sec-ovf",
      ticker: "OVFL",
      company_name: "Overflow Power Corp",
      state: "inbox",
      triage_tier: 2,
      sub_tier: "2a",
      grounded: false,
      fit_summary: "Overflow past grounding cap.",
    });
    h.studioData = {
      ...base,
      candidates: [...base.candidates, overflowCand],
    };

    render(<BuildStudio thesisId="thesis-1" asof="2026-05-10" />);

    const tier2a = screen.getByTestId("inbox-tier-2a");
    // Grounded Tier 2A candidate is visible right at top; ungrounded overflow is hidden inside collapsed sub-drawer
    expect(within(tier2a).getByTestId("cand-row-OKLO")).toBeInTheDocument();
    expect(within(tier2a).queryByTestId("cand-row-OVFL")).not.toBeInTheDocument();

    const subDrawer = screen.getByTestId("inbox-tier-2a-ungrounded");
    expect(within(subDrawer).getByRole("button", { name: /Not LLM-screened \(1\)/i })).toBeInTheDocument();

    // Main Tier 2A Accept all ONLY acts on grounded rows (never bulk-accepts unscreened overflow)
    await user.click(within(tier2a).getByRole("button", { name: /Accept all \(1\)/i }));
    expect(h.bulkTransitionMutate).toHaveBeenCalledWith({
      candidate_ids: ["c-t2"],
      target_state: "voting",
      route_etfs_to_etfs_rail: true,
    });

    // Sub-drawer's Exclude all unscreened acts ONLY on ungrounded overflow rows
    await user.click(within(subDrawer).getByRole("button", { name: /Exclude all unscreened/i }));
    expect(h.bulkTransitionMutate).toHaveBeenLastCalledWith({
      candidate_ids: ["c-t2-ovf"],
      target_state: "excluded",
      reason: "tier2a_unscreened",
      route_etfs_to_etfs_rail: false,
    });

    // Expanding the sub-drawer reveals the overflow candidate row
    await user.click(within(subDrawer).getByRole("button", { name: /Not LLM-screened \(1\)/i }));
    expect(within(subDrawer).getByTestId("cand-row-OVFL")).toBeInTheDocument();
  });

  it("Load a past run picker self-hides when empty, loads directly when inbox===0, and confirms when inbox>0", async () => {
    const user = userEvent.setup();
    const { rerender } = render(<BuildStudio thesisId="thesis-1" asof="2026-05-10" />);

    // Self-hides when no saved runs exist
    expect(screen.queryByTestId("past-runs-picker")).not.toBeInTheDocument();

    // Now provide saved runs with inbox === 0 -> loads directly without confirmation modal
    h.savedRunsData = [
      {
        run_id: "20261028T040000Z-bad",
        written_at: null,
        job_id: null,
        format: "unreadable",
        candidate_count: 0,
        term_count: 0,
        scope_segment: null,
      },
      {
        run_id: "2026-10-26T01-11-00Z",
        written_at: "2026-10-26T01:11:00Z",
        job_id: "j-old",
        format: "v1",
        candidate_count: 248,
        term_count: 18,
        scope_segment: null,
      },
      {
        run_id: "2026-10-27T04-00-00Z",
        written_at: "2026-10-27T04:00:00Z",
        job_id: "j-older",
        format: "v2",
        candidate_count: 95,
        term_count: 12,
        scope_segment: "Fuel & Enrichment",
      },
    ];
    const emptyInboxStudio = makeStudio();
    emptyInboxStudio.candidates = emptyInboxStudio.candidates.filter((c) => c.state !== "inbox");
    emptyInboxStudio.counts.inbox = 0;
    emptyInboxStudio.counts.inbox_unseen = 0;
    h.studioData = emptyInboxStudio;

    rerender(<BuildStudio thesisId="thesis-1" asof="2026-05-10" />);

    const select = screen.getByLabelText("Saved discovery runs");
    // a damaged file is listed and cannot be chosen: the newest readable run stays the default
    const damaged = screen.getByRole("option", { name: "20261028T040000Z-bad · could not be read" });
    expect(damaged).toBeDisabled();
    expect(select).toHaveValue("2026-10-26T01-11-00Z");
    expect(select).toHaveTextContent("2026-10-26 01:11 UTC · 248 names · 18 terms · v1");
    expect(select).toHaveTextContent(
      "2026-10-27 04:00 UTC · 95 names · 12 terms · v2 · Fuel & Enrichment",
    );

    await user.click(screen.getByRole("button", { name: /Load run/i }));
    expect(screen.queryByRole("dialog", { name: /Load past run confirmation/i })).not.toBeInTheDocument();
    await waitFor(() =>
      expect(h.loadRunMutateAsync).toHaveBeenCalledWith({
        runId: "2026-10-26T01-11-00Z",
        mode: "replace_inbox",
      }),
    );
    expect(await screen.findByTestId("load-run-result")).toHaveTextContent(
      "Loaded 14 of 16 names from past run (v1 · replaced inbox · 2 decided kept)",
    );
    // nothing was left out, so nothing is said about it
    expect(screen.getByTestId("load-run-result")).not.toHaveTextContent(/left out/i);

    // rows left out are counted by reason; a reason with none is not named
    h.loadRunMutateAsync.mockResolvedValue({
      run_id: "run-1",
      format: "v2",
      mode: "replace_inbox",
      row_count: 40,
      loaded_count: 14,
      cleared_inbox_count: 0,
      skipped_decided_count: 2,
      left_out: { damaged: 1, unresolved: 20, not_listed: 3, repeated: 0 },
    });
    await user.click(screen.getByRole("button", { name: /Load run/i }));
    await waitFor(() =>
      expect(screen.getByTestId("load-run-result")).toHaveTextContent(
        "Loaded 14 of 40 names from past run (v2 · replaced inbox · 2 decided kept) · 24 left out: " +
          "20 never matched to a company, 3 not in the company list, 1 that could not be read",
      ),
    );

    // Now with inbox > 0 -> opens confirmation modal with Replace Inbox / Merge into Inbox / Cancel
    h.loadRunMutateAsync.mockClear();
    h.studioData = makeStudio();
    rerender(<BuildStudio thesisId="thesis-1" asof="2026-05-10" />);

    await user.click(screen.getByRole("button", { name: /Load run/i }));
    const dlg = screen.getByRole("dialog", { name: /Load past run confirmation/i });
    expect(dlg).toHaveTextContent(/Your Inbox currently has 3 un-triaged candidates/i);

    // Cancel closes modal without calling API
    await user.click(within(dlg).getByRole("button", { name: /^Cancel$/i }));
    expect(screen.queryByRole("dialog", { name: /Load past run confirmation/i })).not.toBeInTheDocument();
    expect(h.loadRunMutateAsync).not.toHaveBeenCalled();

    // Merge into Inbox calls mode: "merge"
    await user.click(screen.getByRole("button", { name: /Load run/i }));
    await user.click(
      within(screen.getByRole("dialog", { name: /Load past run confirmation/i })).getByRole(
        "button",
        { name: /Merge into Inbox/i },
      ),
    );
    await waitFor(() =>
      expect(h.loadRunMutateAsync).toHaveBeenCalledWith({
        runId: "2026-10-26T01-11-00Z",
        mode: "merge",
      }),
    );

    // Replace Inbox calls mode: "replace_inbox"
    h.loadRunMutateAsync.mockClear();
    await user.click(screen.getByRole("button", { name: /Load run/i }));
    await user.click(
      within(screen.getByRole("dialog", { name: /Load past run confirmation/i })).getByRole(
        "button",
        { name: /Replace Inbox/i },
      ),
    );
    await waitFor(() =>
      expect(h.loadRunMutateAsync).toHaveBeenCalledWith({
        runId: "2026-10-26T01-11-00Z",
        mode: "replace_inbox",
      }),
    );
  });
});

describe("BlueprintWizard — single-card vs Playbook commit", () => {
  const sampleBlueprint: BlueprintResponseOut = {
    narrative: "AI data centers drive nuclear build-out.",
    web_research_status: "ran",
    llm_available: true,
    workspace_overlaps: [
      {
        thesis_id: "existing-1",
        thesis_name: "Grid Equipment",
        matched_tickers: ["CCJ"],
        matched_terms: ["uranium"],
      },
    ],
    links: [
      {
        label: "Uranium Fuel",
        descriptor: "Miners and enrichers",
        role: "bottleneck",
        why_capital_rotates: "Supply deficit drives pricing power first.",
        terms: [
          {
            term: "HALEU",
            recommended_tier: "signal",
            reason: "Specific enrichment bottleneck",
            source: "blueprint",
            probe: {
              total_hits: 18,
              in_master_count: 12,
              operating_hits: 16,
              non_operating_hits: 2,
              operating_ratio: 0.89,
              will_cap_signal: false,
              will_cap_broad: false,
              sample_tickers: ["LEU", "CCJ"],
            },
          },
        ],
      },
      {
        label: "SMR Reactors",
        descriptor: "Next-gen nuclear reactor designers",
        role: "direct",
        why_capital_rotates: "High-torque beneficiaries once fuel is secured.",
        terms: [
          {
            term: "small modular reactor",
            recommended_tier: "signal",
            reason: "Core business term",
            source: "blueprint",
            probe: {
              total_hits: 42,
              in_master_count: 25,
              operating_hits: 38,
              non_operating_hits: 4,
              operating_ratio: 0.9,
              will_cap_signal: false,
              will_cap_broad: false,
              sample_tickers: ["SMR", "OKLO"],
            },
          },
        ],
      },
    ],
    umbrella_terms: [
      {
        term: "overly long zero hit phrase",
        recommended_tier: "signal",
        reason: "Dead phrase",
        source: "blueprint",
        probe: {
          total_hits: 0,
          in_master_count: 0,
          operating_hits: 0,
          non_operating_hits: 0,
          operating_ratio: 0,
          will_cap_signal: false,
          will_cap_broad: false,
          sample_tickers: [],
        },
      },
    ],
    reverse_seeded_terms: [],
    suggested_etfs: [{ ticker: "URA", reason: "Uranium benchmark ETF" }],
    draft_catalysts: [{ description: "NRC SMR design approval", date_hint: "2026 Q4", counting: false }],
    draft_kill_criteria: ["Multi-year reactor licensing freeze"],
  };

  beforeEach(() => {
    vi.clearAllMocks();
    h.generateBlueprintMutateAsync.mockResolvedValue(sampleBlueprint);
    h.apiPost.mockResolvedValue({ data: { job_id: "job-1" }, error: undefined });
  });

  it("a cut-off blueprint is kept but says so, and cut notes are listed (#9)", async () => {
    const user = userEvent.setup();
    h.generateBlueprintMutateAsync.mockResolvedValueOnce({
      ...sampleBlueprint,
      truncated: true,
      web_research_status: "truncated",
      cut_notes: ["Link A: 2 term(s) past the 12-term probe limit were kept but not probed against SEC filings: x, y."],
    });
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BlueprintWizard mode="create" onCreated={vi.fn()} onClose={vi.fn()} />
      </QueryClientProvider>,
    );
    await user.type(screen.getByLabelText("Blueprint thesis name"), "Cut");
    await user.type(screen.getByLabelText("Blueprint thesis narrative"), "A narrative.");
    await user.click(screen.getByRole("button", { name: /Generate Blueprint/i }));
    expect(await screen.findByTestId("blueprint-truncated")).toHaveTextContent(
      /cut off at the token limit; some links or terms may be missing/i,
    );
    expect(screen.getByText(/web research cut off at the token limit/i)).toBeInTheDocument();
    expect(screen.getByDisplayValue("Uranium Fuel")).toBeInTheDocument(); // the partial is kept
    expect(screen.getByTestId("blueprint-cut-notes")).toHaveTextContent(/kept but not probed/);
  });

  it("refuses a link named for a built-in one, says so, and takes it once renamed", async () => {
    const user = userEvent.setup();
    h.commitBlueprintMutateAsync.mockResolvedValue({ mode: "single_card", cards: [] });
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BlueprintWizard mode="create" onCreated={vi.fn()} onClose={vi.fn()} />
      </QueryClientProvider>,
    );
    await user.type(screen.getByLabelText("Blueprint thesis name"), "Fuel");
    await user.type(screen.getByLabelText("Blueprint thesis narrative"), "A narrative.");
    await user.click(screen.getByRole("button", { name: /Generate Blueprint/i }));
    const label = await screen.findByLabelText("Link label 1");
    const said = /Context, ETFs and Bench are built-in links/i;
    expect(screen.queryByText(said)).not.toBeInTheDocument();
    const playbook = () => screen.getByRole("radio", { name: /Split into a Playbook/i });
    expect(playbook()).toBeEnabled();

    for (const name of ["context", "ETFS", " Bench "]) {
      await user.clear(label);
      await user.type(label, name);
      expect(screen.getByText(said)).toBeInTheDocument();
      expect(playbook()).toBeDisabled(); // one savable link is left
    }
    await user.click(screen.getByRole("button", { name: /Create & Start Discovery/i }));
    await waitFor(() => expect(h.commitBlueprintMutateAsync).toHaveBeenCalledTimes(1));
    const sent = () => h.commitBlueprintMutateAsync.mock.lastCall?.[0].links.map((l: { label: string }) => l.label);
    expect(sent()).toEqual(["SMR Reactors"]);

    await user.clear(label);
    await user.type(label, "Benchmarks");
    expect(screen.queryByText(said)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Create & Start Discovery/i }));
    await waitFor(() => expect(sent()).toEqual(["Benchmarks", "SMR Reactors"]));
  });

  it("says a blank or repeated link is not saved, and saves it once renamed", async () => {
    const user = userEvent.setup();
    h.commitBlueprintMutateAsync.mockResolvedValue({ mode: "single_card", cards: [] });
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BlueprintWizard mode="create" onCreated={vi.fn()} />
      </QueryClientProvider>,
    );
    await user.type(screen.getByLabelText("Blueprint thesis name"), "Fuel");
    await user.type(screen.getByLabelText("Blueprint thesis narrative"), "A narrative.");
    await user.click(screen.getByRole("button", { name: /Generate Blueprint/i }));
    const label = await screen.findByLabelText("Link label 2");
    const repeat = /An earlier link has this name/i;
    const blank = /This link has no name/i;

    await user.clear(label);
    expect(screen.getByText(blank)).toBeInTheDocument();
    await user.type(label, " uranium FUEL");
    expect(screen.queryByText(blank)).not.toBeInTheDocument();
    expect(screen.getByText(repeat)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Create & Start Discovery/i }));
    const sent = () => h.commitBlueprintMutateAsync.mock.lastCall?.[0].links.map((l: { label: string }) => l.label);
    await waitFor(() => expect(sent()).toEqual(["Uranium Fuel"]));

    // an unchecked link is out on purpose: it says nothing, and no longer makes the other a repeat
    await user.click(screen.getByLabelText("Include link Uranium Fuel"));
    expect(screen.queryByText(repeat)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Create & Start Discovery/i }));
    await waitFor(() => expect(sent()).toEqual(["uranium FUEL"]));
  });

  it("sends the typed anchors up to the server's limits and names the ones past them", async () => {
    const user = userEvent.setup();
    h.commitBlueprintMutateAsync.mockResolvedValue({ mode: "single_card", cards: [] });
    const made = (prefix: string, n: number) => Array.from({ length: n }, (_, i) => `${prefix}${i + 1}`);
    const tickers = made("ZT", 52);
    const etfs = made("ZF", 30);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BlueprintWizard
          mode="create"
          onCreated={vi.fn()}
          initialName="Fuel"
          initialNarrative="A narrative."
          initialAnchorTickers={[...tickers, "zt1"]}
          initialAnchorEtfs={etfs}
        />
      </QueryClientProvider>,
    );
    expect(screen.getByText(/first 30 anchor tickers/)).toHaveTextContent(
      /not read: ZT31, .*ZT50\. A save takes 50 anchor tickers\. Not added to the card: ZT51, ZT52\.$/,
    );
    expect(screen.getByText(/first 20 anchor ETFs/)).toHaveTextContent(/not read: ZF21, .*ZF30\. ?$/);
    await user.click(screen.getByRole("button", { name: /Generate Blueprint/i }));
    await screen.findByLabelText("Link label 1");
    const drafted = h.generateBlueprintMutateAsync.mock.lastCall?.[0];
    expect(drafted.anchor_tickers).toEqual(tickers.slice(0, 30));
    expect(drafted.anchor_etfs).toEqual(etfs.slice(0, 20));

    // the suggested ETF is the one past the save's limit, never a typed one
    expect(screen.getByText(/A save takes 50 anchor tickers/)).toHaveTextContent(/Not added to the card: ZT51, ZT52\.$/);
    expect(screen.getByText(/A save takes 30 ETFs/)).toHaveTextContent(/Not added to the card: URA\.$/);
    await user.click(screen.getByRole("button", { name: /Create & Start Discovery/i }));
    await waitFor(() => expect(h.commitBlueprintMutateAsync).toHaveBeenCalledTimes(1));
    const saved = h.commitBlueprintMutateAsync.mock.lastCall?.[0];
    expect(saved.anchor_tickers).toEqual(tickers.slice(0, 50));
    expect(saved.anchor_etfs).toEqual(etfs);
  });

  it("sends the seed terms up to the server's limit and names the ones past it, panel open or hidden", async () => {
    const user = userEvent.setup();
    const seeds = Array.from({ length: 52 }, (_, i) => `made up term ${i + 1}`);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BlueprintWizard
          mode="create"
          onCreated={vi.fn()}
          initialName="Fuel"
          initialNarrative="A narrative."
          initialSeedTerms={["Made Up Term 1", ...seeds.slice(1), "MADE UP TERM 2"]}
        />
      </QueryClientProvider>,
    );
    const past = () => screen.getByText(/takes 50 seed terms/);
    expect(past()).toHaveTextContent(/Not used: made up term 51, made up term 52\.$/);
    await user.click(screen.getByRole("button", { name: /Hide optional seeds/i }));
    expect(past()).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Generate Blueprint/i }));
    await screen.findByLabelText("Link label 1");
    expect(h.generateBlueprintMutateAsync.mock.lastCall?.[0].seed_terms).toEqual([
      "Made Up Term 1",
      ...seeds.slice(1, 50),
    ]);
  });

  it("Quick Create commits one bare card through commit-blueprint, never the old promote", async () => {
    const user = userEvent.setup();
    const onCreated = vi.fn();
    h.commitBlueprintMutateAsync.mockResolvedValueOnce({
      mode: "single_card",
      playbook_id: null,
      playbook_name: null,
      cards: [{ thesis_id: "quick-1", name: "Bare Card", terms_count: 0, anchors_added: 0 }],
    });
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BlueprintWizard mode="create" onCreated={onCreated} onClose={vi.fn()} />
      </QueryClientProvider>,
    );
    await user.type(screen.getByLabelText("Blueprint thesis name"), "  Bare Card ");
    await user.type(screen.getByLabelText("Blueprint thesis narrative"), "A narrative.");
    await user.click(screen.getByRole("button", { name: /Quick Create/i }));
    await waitFor(() => expect(h.commitBlueprintMutateAsync).toHaveBeenCalledTimes(1));
    expect(h.commitBlueprintMutateAsync).toHaveBeenCalledWith({
      mode: "single_card",
      name: "Bare Card",
      narrative: "A narrative.",
      links: [],
      umbrella_terms: [],
      anchor_tickers: [],
      anchor_etfs: [],
      draft_catalysts: [],
      draft_kill_criteria: [],
    });
    expect(onCreated).toHaveBeenCalledWith({ primaryThesisId: "quick-1", playbookId: null });
  });

  it("names the typed anchors a save could not add before it opens the card", async () => {
    const user = userEvent.setup();
    const onCreated = vi.fn();
    h.commitBlueprintMutateAsync.mockResolvedValueOnce({
      mode: "single_card",
      playbook_id: null,
      playbook_name: null,
      cards: [
        { thesis_id: "new-t2", name: "Widgets", terms_count: 1, anchors_added: 0, anchors_not_added: ["ZZQX"] },
      ],
    });
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BlueprintWizard mode="create" onCreated={onCreated} />
      </QueryClientProvider>,
    );
    await user.type(screen.getByLabelText("Blueprint thesis name"), "Widgets");
    await user.type(screen.getByLabelText("Blueprint thesis narrative"), "Widgets are scarce.");
    await user.click(screen.getByRole("button", { name: /Generate Blueprint/i }));
    await user.click(await screen.findByRole("button", { name: /Create & Start Discovery/i }));

    expect(await screen.findByTestId("anchors-not-added")).toHaveTextContent(
      "Not in the company list, so not on the card: ZZQX",
    );
    expect(onCreated).not.toHaveBeenCalled();
    // the card is saved: there is no second save to press
    expect(screen.queryByRole("button", { name: /Create & Start Discovery/i })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Continue to the card/i }));
    expect(onCreated).toHaveBeenCalledWith({ primaryThesisId: "new-t2", playbookId: null });
  });

  it("commits blueprint as a single card or splits into a Playbook of N sibling cards", async () => {
    const user = userEvent.setup();
    const onCreated = vi.fn();

    h.commitBlueprintMutateAsync.mockResolvedValueOnce({
      mode: "single_card",
      playbook_id: null,
      playbook_name: null,
      cards: [{ thesis_id: "new-t1", name: "Nuclear Build-Out", terms_count: 2, anchors_added: 0 }],
    });

    const qc1 = new QueryClient();
    const { container, unmount } = render(
      <QueryClientProvider client={qc1}>
        <BlueprintWizard mode="create" onCreated={onCreated} onClose={vi.fn()} />
      </QueryClientProvider>,
    );

    // Default layout="page": full-page main landmark (no modal backdrop/dialog) with 2-step indicator
    expect(container.querySelector(".bs-modal-backdrop")).toBeNull();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("main", { name: /Thesis Blueprint Wizard/i })).toBeInTheDocument();
    expect(screen.getByText(/1\. Narrative & Seeds/i)).toBeInTheDocument();
    expect(screen.getByText(/2\. Blueprint & SEC Probes/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /← Back/i })).toBeInTheDocument();

    await user.type(screen.getByLabelText("Blueprint thesis name"), "Nuclear Build-Out");
    await user.type(
      screen.getByLabelText("Blueprint thesis narrative"),
      "AI data centers drive nuclear build-out.",
    );
    await user.click(screen.getByRole("button", { name: /Generate Blueprint/i }));

    // Step 2: overlap notice + probed term stats + non-counting catalysts visible
    expect(await screen.findByTestId("bp-overlap-notice")).toHaveTextContent("Grid Equipment");
    expect(screen.getByText(/18 hits · 89% op · LEU, CCJ/i)).toBeInTheDocument();
    expect(screen.getByText("non-counting")).toBeInTheDocument();
    // 0-hit probed term is auto-unchecked while >0-hit term stays checked
    expect(screen.getByLabelText("Include term overly long zero hit phrase")).not.toBeChecked();
    expect(screen.getByLabelText("Include term HALEU")).toBeChecked();

    // Commit as single_card (default)
    await user.click(screen.getByRole("button", { name: /Create & Start Discovery/i }));
    await waitFor(() => expect(h.commitBlueprintMutateAsync).toHaveBeenCalledTimes(1));
    expect(h.commitBlueprintMutateAsync).toHaveBeenCalledWith(
      expect.objectContaining({
        mode: "single_card",
        name: "Nuclear Build-Out",
      }),
    );
    expect(onCreated).toHaveBeenCalledWith({ primaryThesisId: "new-t1", playbookId: null });
    unmount();

    // Now test Playbook split mode
    const onCreatedPb = vi.fn();
    h.commitBlueprintMutateAsync.mockResolvedValueOnce({
      mode: "playbook",
      playbook_id: "pb-new",
      playbook_name: "Nuclear Rotation",
      cards: [
        { thesis_id: "sib-1", name: "Uranium Fuel", terms_count: 1, anchors_added: 0 },
        { thesis_id: "sib-2", name: "SMR Reactors", terms_count: 1, anchors_added: 0 },
      ],
    });

    const qc2 = new QueryClient();
    render(
      <QueryClientProvider client={qc2}>
        <BlueprintWizard mode="create" onCreated={onCreatedPb} />
      </QueryClientProvider>,
    );
    await user.type(screen.getByLabelText("Blueprint thesis name"), "Nuclear Build-Out");
    await user.type(
      screen.getByLabelText("Blueprint thesis narrative"),
      "AI data centers drive nuclear build-out.",
    );
    await user.click(screen.getByRole("button", { name: /Generate Blueprint/i }));
    await screen.findByTestId("bp-overlap-notice");

    await user.click(screen.getByRole("radio", { name: /Split into a Playbook of 2 sibling cards/i }));
    const pbNameInput = screen.getByLabelText("Playbook name");
    await user.clear(pbNameInput);
    await user.type(pbNameInput, "Nuclear Rotation");
    await user.click(screen.getByRole("button", { name: /Create & Start Discovery/i }));

    await waitFor(() =>
      expect(h.commitBlueprintMutateAsync).toHaveBeenLastCalledWith(
        expect.objectContaining({
          mode: "playbook",
          playbook_name: "Nuclear Rotation",
        }),
      ),
    );
    expect(onCreatedPb).toHaveBeenCalledWith({ primaryThesisId: "sib-1", playbookId: "pb-new" });
  }, 15_000);
});

describe("PuritySprintModal — reactive queue advancement", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    h.ratifyPurityMutateAsync.mockResolvedValue({ id: "fact-1" });
  });

  it("advances from A to B (without skipping B) when confirming A drops it from the reactive queue", async () => {
    const user = userEvent.setup();
    const candA = makeCandidate({
      id: "cand-a",
      security_id: "sec-a",
      ticker: "AAA",
      company_name: "Alpha Corp",
      state: "voting",
      est_purity_pct: 70,
      est_purity_segment: "Core A",
      confirmed_purity_pct: null,
    });
    const candB = makeCandidate({
      id: "cand-b",
      security_id: "sec-b",
      ticker: "BBB",
      company_name: "Beta Corp",
      state: "voting",
      est_purity_pct: 80,
      est_purity_segment: "Core B",
      confirmed_purity_pct: null,
    });
    const candC = makeCandidate({
      id: "cand-c",
      security_id: "sec-c",
      ticker: "CCC",
      company_name: "Gamma Corp",
      state: "voting",
      est_purity_pct: 90,
      est_purity_segment: "Core C",
      confirmed_purity_pct: null,
    });

    const { rerender } = render(
      <PuritySprintModal
        thesisId="thesis-1"
        asof="2026-05-10"
        candidates={[candA, candB, candC]}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByText("AAA")).toBeInTheDocument();
    expect(screen.getByText(/1 of 3 unconfirmed/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Confirm \(Enter\)/i }));
    await waitFor(() => expect(h.ratifyPurityMutateAsync).toHaveBeenCalledTimes(1));

    // Simulate query invalidation dropping A from unconfirmed queue
    rerender(
      <PuritySprintModal
        thesisId="thesis-1"
        asof="2026-05-10"
        candidates={[
          { ...candA, confirmed_purity_pct: 70 },
          candB,
          candC,
        ]}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByText("BBB")).toBeInTheDocument();
    expect(screen.queryByText("CCC")).not.toBeInTheDocument();
    expect(screen.getByText(/1 of 2 unconfirmed/i)).toBeInTheDocument();
  });

  it("renders quiet Last discovery strip when clean and loud warning strip on capped/empty/failed gaps", () => {
    const base = makeStudio([makeCandidate({ id: "c1", state: "inbox", sub_tier: "1a" })]);
    h.studioData = {
      ...base,
      latest_job: {
        job_id: "job-clean",
        thesis_id: "thesis-1",
        job_kind: "discovery",
        status: "done",
        stage: "done",
        progress_json: {},
        result_json: {
          efts_pages_ok: 24,
          efts_pages_attempted: 24,
          grounded_count: 80,
          tail_sweep_status: "ran",
          capped_terms: [],
          empty_terms: [],
          efts_failed_terms: [],
        },
        error: null,
        created_at: "2026-05-10T00:00:00Z",
        updated_at: "2026-05-10T00:01:00Z",
        finished_at: "2026-05-10T00:01:00Z",
      },
    };
    const { rerender } = render(
      <QueryClientProvider client={new QueryClient()}>
        <BuildStudio thesisId="thesis-1" asof="2026-05-10" />
      </QueryClientProvider>,
    );
    const cleanStrip = screen.getByTestId("discovery-honesty-strip");
    expect(cleanStrip.className).toContain("quiet");
    expect(cleanStrip).toHaveTextContent(/Last discovery/i);
    expect(cleanStrip).toHaveTextContent(/24\/24 EFTS pages/i);

    h.studioData = {
      ...base,
      latest_job: {
        job_id: "job-gap",
        thesis_id: "thesis-1",
        job_kind: "discovery",
        status: "done",
        stage: "done",
        progress_json: {},
        result_json: {
          efts_pages_ok: 18,
          efts_pages_attempted: 20,
          grounded_count: 120,
          tail_sweep_status: "failed",
          capped_terms: ["service center"],
          empty_terms: ["dead phrase"],
          efts_failed_terms: ["flaky term"],
        },
        error: null,
        created_at: "2026-05-10T00:00:00Z",
        updated_at: "2026-05-10T00:01:00Z",
        finished_at: "2026-05-10T00:01:00Z",
      },
    };
    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <BuildStudio thesisId="thesis-1" asof="2026-05-10" />
      </QueryClientProvider>,
    );
    const warnStrip = screen.getByTestId("discovery-honesty-strip");
    expect(warnStrip.className).toContain("warn");
    expect(warnStrip).toHaveTextContent(/Discovery gaps/i);
    expect(warnStrip).toHaveTextContent(/service center/i);
    expect(warnStrip).toHaveTextContent(/dead phrase/i);
    expect(warnStrip).toHaveTextContent(/flaky term/i);
    expect(warnStrip).toHaveTextContent(/Tail-sweep failed/i);
  });

  it("a tail-sweep line the parser could not read is a gap: the strip goes loud and counts it (#9)", () => {
    const base = makeStudio([makeCandidate({ id: "c1", state: "inbox", sub_tier: "1a" })]);
    h.studioData = {
      ...base,
      latest_job: {
        job_id: "job-unparsed",
        thesis_id: "thesis-1",
        job_kind: "discovery",
        status: "done",
        stage: "done",
        progress_json: {},
        result_json: {
          efts_pages_ok: 24,
          efts_pages_attempted: 24,
          grounded_count: 80,
          tail_sweep_status: "ran",
          capped_terms: [],
          empty_terms: [],
          efts_failed_terms: [],
          tail_unparsed_count: 2,
          tail_unparsed_lines: ["- odd line one", "- odd line two"],
        },
        error: null,
        created_at: "2026-05-10T00:00:00Z",
        updated_at: "2026-05-10T00:01:00Z",
        finished_at: "2026-05-10T00:01:00Z",
      },
    };
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BuildStudio thesisId="thesis-1" asof="2026-05-10" />
      </QueryClientProvider>,
    );
    const strip = screen.getByTestId("discovery-honesty-strip");
    expect(strip.className).toContain("warn");
    expect(strip).toHaveTextContent(/2 tail-sweep lines not read/i);
    expect(strip).toHaveTextContent(/kept under Unresolved/i);
  });

  it.each([
    ["a truncated tail-sweep", { tail_sweep_status: "truncated" }, /Tail-sweep cut off at the token limit/i],
    ["a busy tail-sweep", { tail_sweep_status: "busy" }, /another discovery for this card was sweeping/i],
    [
      "a short grounding pass",
      { grounding_attempted: 85 },
      /80 of 85 LLM-screened.*5 names not screened/i,
    ],
    [
      "a failed net",
      { failed_nets: ["business-text search (1 of 3 queries)", "SPAC radar"] },
      /Search failed: business-text search \(1 of 3 queries\), SPAC radar/i,
    ],
    [
      "an attached ETF not read",
      { etf_unread: ["ZZQE: no N-PORT holdings filing found"] },
      /1 attached ETF not read, or read from what may be an older filing \(ZZQE: no N-PORT holdings filing found\)/i,
    ],
    [
      "a failed ticker lookup",
      { etf_lookup_failed: ["ZZQE: the ticker lookup failed for 3 holdings"] },
      /no ticker looked up \(ZZQE: the ticker lookup failed for 3 holdings; kept under Unresolved\)/i,
    ],
    [
      "company details not read",
      { enrich_attempted: 40, enrich_fetched: 39, enrich_unread: ["AAAW"] },
      /company details read for 39 of 40 names.*1 name whose company details could not be read/i,
    ],
    [
      "names past the company-details limit",
      { enrich_attempted: 200, enrich_fetched: 200, enrich_skipped: ["AAAW: past the 200-name limit", "BBBW: no SEC number"] },
      /2 names whose company details were not looked up/i,
    ],
    ["a corpus hit with no id", { corpus_no_id_count: 2 }, /2 business-text hits with no company id/i],
    ["a nameless fund holding", { etf_nameless_count: 1 }, /1 fund holding with no name/i],
    [
      "a tail-sweep company in no row (an older saved run)",
      { tail_left_out_count: 12, tail_left_out_lines: ["Zeta Gadgets (ZZGQ) — widgets"] },
      /12 tail-sweep lines naming a company outside the list, left out \(Zeta Gadgets \(ZZGQ\) — widgets; and 11 more\)/i,
    ],
    [
      "business text not read",
      { business_text_unread: 1 },
      /Stored business text could not be read for 1 name \(screened without it\)/i,
    ],
    [
      "names past the screening limit",
      { grounded_count: 250, grounding_attempted: 250, grounding_skipped_count: 12 },
      /250 of 250 LLM-screened.*12 names past the screening limit, not screened \(kept under Not LLM-screened\)/i,
    ],
    ["a run that was not saved", { run_not_saved: true }, /This run was not saved, so it will not be under past runs/i],
  ])("%s is a gap: the strip goes loud (#9)", (label, patch, text) => {
    const base = makeStudio([makeCandidate({ id: "c1", state: "inbox", sub_tier: "1a" })]);
    h.studioData = {
      ...base,
      latest_job: {
        job_id: `job-${label}`,
        thesis_id: "thesis-1",
        job_kind: "discovery",
        status: "done",
        stage: "done",
        progress_json: {},
        result_json: {
          efts_pages_ok: 24,
          efts_pages_attempted: 24,
          grounded_count: 80,
          tail_sweep_status: "ran",
          capped_terms: [],
          empty_terms: [],
          efts_failed_terms: [],
          ...patch,
        },
        error: null,
        created_at: "2026-05-10T00:00:00Z",
        updated_at: "2026-05-10T00:01:00Z",
        finished_at: "2026-05-10T00:01:00Z",
      },
    };
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BuildStudio thesisId="thesis-1" asof="2026-05-10" />
      </QueryClientProvider>,
    );
    const strip = screen.getByTestId("discovery-honesty-strip");
    expect(strip.className).toContain("warn");
    expect(strip).toHaveTextContent(text);
  });

  it("names with no master row and sweep lines with no bullet are counted on the quiet line, never loud (#9, WB#3)", () => {
    const base = makeStudio([makeCandidate({ id: "c1", state: "inbox", sub_tier: "1a" })]);
    h.studioData = {
      ...base,
      latest_job: {
        job_id: "job-unbound",
        thesis_id: "thesis-1",
        job_kind: "discovery",
        status: "done",
        stage: "done",
        progress_json: {},
        result_json: {
          efts_pages_ok: 24,
          efts_pages_attempted: 24,
          grounded_count: 80,
          tail_sweep_status: "ran",
          capped_terms: [],
          empty_terms: [],
          efts_failed_terms: [],
          efts_unbound_count: 37,
          spac_unbound_count: 0,
          fund_unbound_count: 2,
          fund_no_symbol_count: 1,
          tail_unbulleted_count: 3,
          tail_unbulleted_lines: ["Zeta Gadgets (ZZGQ) — widgets"],
        },
        error: null,
        created_at: "2026-05-10T00:00:00Z",
        updated_at: "2026-05-10T00:01:00Z",
        finished_at: "2026-05-10T00:01:00Z",
      },
    };
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BuildStudio thesisId="thesis-1" asof="2026-05-10" />
      </QueryClientProvider>,
    );
    const strip = screen.getByTestId("discovery-honesty-strip");
    expect(strip.className).toContain("quiet");
    expect(strip).toHaveTextContent(
      /39 not in the company master, left out \(filing search 37, fund radar 2\)/i,
    );
    expect(strip).toHaveTextContent(/3 tail-sweep lines outside the list format, each kept as a row/i);
    expect(strip).toHaveTextContent(/1 matching fund launch with no symbol yet, left out/i);
    expect(strip).not.toHaveTextContent(/gaps/i);
    expect(screen.getByTitle("Zeta Gadgets (ZZGQ) — widgets")).toBeInTheDocument();
  });
});
