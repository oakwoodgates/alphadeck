import { act, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const exportSpy = vi.hoisted(() => vi.fn());

const mockState = vi.hoisted(() => ({
  theses: [] as { id: string; name: string; ticker: null; basket_size: number; narrative: string }[],
  thesisById: {} as Record<string, unknown>,
  scoredData: undefined as unknown,
  sessionData: { session: null } as unknown,
  deleteSession: {
    mutate: vi.fn(),
    reset: vi.fn(),
    isPending: false,
    isError: false,
    error: null as unknown,
  },
  promote: {
    mutate: vi.fn(),
    mutateAsync: vi.fn(),
    reset: vi.fn(),
    isPending: false,
    isError: false,
    isSuccess: false,
    error: null as unknown,
  },
  putExclusions: {
    mutateAsync: vi.fn(async () => ({})),
    isPending: false,
    isError: false,
    error: null as unknown,
  },
  startDraft: vi.fn(),
  jobData: undefined as unknown,
  resolve: {
    data: [] as unknown[] | undefined,
    isFetching: false,
    isError: false,
    error: null as unknown,
  },
  extract: {
    data: undefined as unknown,
    error: null as unknown,
    isFetching: false,
    refetch: vi.fn(),
  },
  ratify: {
    mutate: vi.fn(),
    isPending: false,
    isError: false,
    isSuccess: false,
    error: null as unknown,
  },
}));

vi.mock("../../api/hooks", () => ({
  useTheses: () => ({ data: mockState.theses }),
  useThesis: (id: string) => ({ data: mockState.thesisById[id] }),
  useWorkbenchScored: () => ({ data: mockState.scoredData, isLoading: false, error: null }),
  useUserCompanyValues: () => ({ data: undefined, isLoading: false, error: null }),
  useUserThesisValues: () => ({ data: undefined, isLoading: false, error: null }),
  useRaiseFlag: () => ({ mutate: vi.fn(), reset: vi.fn(), isPending: false, isError: false, error: null }),
  useWithdrawFlag: () => ({ mutate: vi.fn(), reset: vi.fn(), isPending: false, isError: false, error: null }),
  useSetBusinessType: () => ({ mutate: vi.fn(), isPending: false }),
  usePromoteThesis: () => mockState.promote,
  useTriageSession: () => ({
    data: mockState.sessionData,
    isSuccess: true,
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
  usePutTriageSession: () => ({
    mutate: vi.fn(),
    isPending: false,
    isError: false,
    isSuccess: false,
    error: null,
  }),
  useDeleteTriageSession: () => mockState.deleteSession,
  useResolveSecurities: () => mockState.resolve,
  useResolveEtf: () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null }),
  useSectionData: () => ({ run: vi.fn(), running: false, report: null, reset: vi.fn() }),
  useIngestPrices: () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null }),
  useAutoConfirmShares: () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null }),
  useEtfHoldings: () => ({ data: undefined, error: null, isFetching: false, refetch: vi.fn() }),
  useExtract: () => mockState.extract,
  useRatifyFact: () => mockState.ratify,
  useExplainFlag: () => ({ data: undefined, error: null, isFetching: false, refetch: vi.fn() }),
  useStartDraft: () => ({ mutateAsync: mockState.startDraft, isPending: false }),
  useDraftJobStatus: () => ({ data: mockState.jobData, isError: false }),
  useProduceTerms: () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null }),
  useEditTerms: () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null }),
  usePutExclusions: () => mockState.putExclusions,
  useRecommendTiers: () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null }),
  useThesisRuns: () => ({ data: [], isError: false }),
  useLoadThesisRun: () => ({ mutateAsync: vi.fn(), isPending: false, isError: false, error: null }),
}));

vi.mock("../../util/exportNames", async (importOriginal) => {
  const mod = await importOriginal<typeof import("../../util/exportNames")>();
  return { ...mod, exportKeptNames: exportSpy };
});

import type { BasketMember, Segment, ThesisDetail } from "../../api/hooks";
import { AddName } from "../AddName";
import { ChainEditor } from "../ChainEditor";
import { FactsPanel } from "../FactsPanel";
import { meterValueLabel, RUNWAY_NOT_APPLICABLE_REF } from "../format";
import { clearedRestore, deserialize, SCHEMA_VERSION, serialize } from "../triageSession";
import { DISCOVERED, useChainDraft } from "../useChainDraft";
import { Workbench } from "../Workbench";

const fig = (pips: number | null, value: number | null, provenance: { source: string; ref: string; url: null; detail: Record<string, unknown> }[] = []) => ({
  pips,
  value,
  provenance,
});

const mkMember = (over: Partial<BasketMember> & { ticker: string }): BasketMember => ({
  role: "core",
  security_id: `sid-${over.ticker.toLowerCase()}`,
  segment: null,
  thesis_fit: null,
  conviction: null,
  surfaced_terms: [],
  authored_by: "system_drafted",
  signed_off: false,
  ...over,
});

const mkScoredMember = (
  sid: string,
  ticker: string,
  segment: string | null,
  confirmed = false,
) => ({
  security_id: sid,
  ticker,
  name: `${ticker} Corp`,
  sector: null,
  exchange: null,
  category: null,
  origin: null,
  foreign_filer_form: null,
  price_symbol: null,
  business_type: null,
  business_supersector: null,
  business_type_override: null,
  royalty: false,
  instrument_kind: "equity",
  segment,
  purity: confirmed ? fig(4, 90) : fig(null, null),
  runway: fig(null, null),
  catalysts: fig(0, 0),
  dilution: fig(null, null),
  market_cap: fig(null, null),
  fit: confirmed ? "pure-play" : "unrated",
  unconfirmed_estimates: 0,
  thin_price_history: false,
});

const mkThesis = (
  id: string,
  name: string,
  segments: Segment[] = [],
  basket: BasketMember[] = [],
  exclusions: { security_id: string; ticker?: string | null; reason?: string | null }[] = [],
): ThesisDetail =>
  ({
    id,
    name,
    narrative: `${name} narrative`,
    ticker: null,
    segments,
    basket,
    evidence: [],
    catalysts: [],
    kill_criteria: [],
    position: null,
    term_set: [],
    exclusions,
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
  }) as any;

const daysAgo = (days: number) => new Date(Date.now() - days * 24 * 60 * 60 * 1000).toISOString();

const staleEnvelope = (thesisId: string, updatedAt: string) => ({
  session: {
    thesis_id: thesisId,
    schema_version: SCHEMA_VERSION,
    updated_at: updatedAt,
    state: {
      hook: {
        draft: {
          segments: [{ label: "Alpha", descriptor: null }],
          basket: [mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "Alpha" })],
        },
        excluded: [],
        reasons: {},
        reasonsDirty: false,
      },
      editor: {},
    },
  },
});

const incompatibleEnvelope = (thesisId: string) => ({
  session: {
    thesis_id: thesisId,
    schema_version: 999,
    updated_at: daysAgo(1),
    state: {},
  },
});

beforeEach(() => {
  exportSpy.mockReset();
  mockState.theses = [];
  mockState.thesisById = {};
  mockState.scoredData = undefined;
  mockState.sessionData = { session: null };
  mockState.deleteSession = {
    mutate: vi.fn(),
    reset: vi.fn(),
    isPending: false,
    isError: false,
    error: null,
  };
  mockState.promote = {
    mutate: vi.fn(),
    mutateAsync: vi.fn(),
    reset: vi.fn(),
    isPending: false,
    isError: false,
    isSuccess: false,
    error: null,
  };
  mockState.putExclusions = {
    mutateAsync: vi.fn(async () => ({})),
    isPending: false,
    isError: false,
    error: null,
  };
  mockState.startDraft = vi.fn();
  mockState.jobData = undefined;
  mockState.resolve = { data: [], isFetching: false, isError: false, error: null };
  mockState.extract = { data: undefined, error: null, isFetching: false, refetch: vi.fn() };
  mockState.ratify = {
    mutate: vi.fn(),
    isPending: false,
    isError: false,
    isSuccess: false,
    error: null,
  };
});

describe("1. format.ts — missing runway data renders '—' instead of 'cash-generative last quarter'", () => {
  it("returns '—' when runway pips are null and not marked n/a", () => {
    expect(meterValueLabel("runway", fig(null, null))).toBe("—");
  });

  it("still returns 'cash-generative last quarter' when pips are scored with null months", () => {
    expect(meterValueLabel("runway", fig(4, null))).toBe("cash-generative last quarter");
  });

  it("still returns 'n/a' when runway is marked not-applicable", () => {
    expect(
      meterValueLabel(
        "runway",
        fig(null, null, [{ source: "computed", ref: RUNWAY_NOT_APPLICABLE_REF, url: null, detail: {} }]),
      ),
    ).toBe("n/a");
  });
});

describe("2. useChainDraft.ts — fileOutOfSilent routes unknown segments to Discovered and ensures Discovered segment", () => {
  it("reroutes unknown non-null segment on addMember to Discovered and creates the pen", () => {
    const t = mkThesis("t-1", "Synthetic One", [{ label: "Alpha", descriptor: null }]);
    const { result } = renderHook(() => useChainDraft(t));

    act(() =>
      result.current.addMember(
        mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "UnknownLink" }),
      ),
    );

    expect(result.current.draft.basket.map((m) => m.segment)).toEqual([DISCOVERED]);
    expect(result.current.draft.segments.map((s) => s.label)).toEqual([
      "Alpha",
      DISCOVERED,
      "Context",
      "ETFs",
      "Bench",
    ]);
  });

  it("adds Discovered segment when placement already carries segment='Discovered' and pen is absent", () => {
    const t = mkThesis("t-1", "Synthetic One", [{ label: "Alpha", descriptor: null }]);
    const { result } = renderHook(() => useChainDraft(t));

    act(() =>
      result.current.addMember(
        mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: DISCOVERED }),
      ),
    );

    expect(result.current.draft.basket.map((m) => m.segment)).toEqual([DISCOVERED]);
    expect(result.current.draft.segments.map((s) => s.label)).toContain(DISCOVERED);
  });

  it("collapses multiple unknown/reserved segments in addMemberRows to a single Discovered row while keeping valid links", () => {
    const t = mkThesis("t-1", "Synthetic One", [{ label: "Alpha", descriptor: null }]);
    const { result } = renderHook(() => useChainDraft(t));

    act(() =>
      result.current.addMemberRows([
        mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "Alpha" }),
        mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "StaleOne" }),
        mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "StaleTwo" }),
        mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "Context" }),
      ]),
    );

    expect(result.current.draft.basket.map((m) => m.segment)).toEqual(["Alpha", DISCOVERED]);
    expect(result.current.draft.segments.map((s) => s.label)).toEqual([
      "Alpha",
      DISCOVERED,
      "Context",
      "ETFs",
      "Bench",
    ]);
  });
});

describe("3. Workbench.tsx — state resets across onDone, re-entering edit mode, switchThesis, startCreate, startEditNarrative", () => {
  const setupTwoTheses = () => {
    const tA = mkThesis(
      "t-alpha",
      "Alpha Theme",
      [{ label: "Alpha", descriptor: null }],
      [mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "Alpha" })],
    );
    const tB = mkThesis(
      "t-beta",
      "Beta Theme",
      [{ label: "Beta", descriptor: null }],
      [mkMember({ ticker: "TST2", security_id: "sid-tst2", segment: "Beta" })],
    );
    mockState.theses = [
      { id: "t-alpha", name: "Alpha Theme", ticker: null, basket_size: 1, narrative: "Alpha narrative" },
      { id: "t-beta", name: "Beta Theme", ticker: null, basket_size: 1, narrative: "Beta narrative" },
    ];
    mockState.thesisById = { "t-alpha": tA, "t-beta": tB };
    mockState.scoredData = {
      thesis_id: "t-alpha",
      asof: "2026-06-08",
      segments: [{ label: "Alpha", descriptor: null }],
      members: [mkScoredMember("sid-tst1", "TST1", "Alpha", true)],
    };
  };

  it("resets staleSessionChoice and dismissedIncompatible on exit and re-entry of ChainEditor", async () => {
    const user = userEvent.setup();
    setupTwoTheses();
    mockState.sessionData = staleEnvelope("t-alpha", daysAgo(15));
    render(<Workbench asof="2026-06-08" />);

    await user.click(screen.getByRole("button", { name: /edit the basket/i }));
    expect(screen.getByText(/Autosaved working session from/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Resume" }));
    expect(await screen.findByRole("button", { name: "Save chain" })).toBeInTheDocument();

    // Exit editor -> re-enter editor -> stale session gate must reappear
    await user.click(screen.getByRole("button", { name: /Done|Discard/ }));
    await user.click(screen.getByRole("button", { name: /edit the basket/i }));
    expect(screen.getByText(/Autosaved working session from/)).toBeInTheDocument();
  });

  it("resets dismissedIncompatible when exiting and re-entering edit mode", async () => {
    const user = userEvent.setup();
    setupTwoTheses();
    mockState.sessionData = incompatibleEnvelope("t-alpha");
    render(<Workbench asof="2026-06-08" />);

    await user.click(screen.getByRole("button", { name: /edit the basket/i }));
    expect(screen.getByText(/written by an older version/i)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Keep editing fresh" }));
    expect(await screen.findByRole("button", { name: "Save chain" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Done|Discard/ }));
    await user.click(screen.getByRole("button", { name: /edit the basket/i }));
    expect(screen.getByText(/written by an older version/i)).toBeInTheDocument();
  });

  it("resets thesis narrative edit form and refusedName when switching theses", async () => {
    const user = userEvent.setup();
    setupTwoTheses();
    render(<Workbench asof="2026-06-08" />);

    // Open narrative edit form on Alpha Theme
    await user.click(screen.getByRole("button", { name: /edit narrative/i }));
    expect(screen.getByLabelText("thesis name")).toHaveValue("Alpha Theme");

    // Switch to Beta Theme -> form closes immediately
    await user.selectOptions(screen.getByLabelText("switch thesis"), "t-beta");
    expect(screen.queryByLabelText("thesis name")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Beta Theme" })).toBeInTheDocument();
  });

  it("resets cleared one-shot when entering startCreate or startEditNarrative", async () => {
    const user = userEvent.setup();
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    setupTwoTheses();
    mockState.deleteSession.mutate.mockImplementation((_v?: unknown, opts?: { onSuccess?: () => void }) => {
      opts?.onSuccess?.();
    });
    render(<Workbench asof="2026-06-08" />);

    await user.click(screen.getByRole("button", { name: /edit the basket/i }));
    await user.click(screen.getByRole("button", { name: "Clear" }));
    // Cleared state now active -> blank canvas ("No names yet")
    expect(await screen.findByText(/No names yet/)).toBeInTheDocument();

    // Clicking "+ New thesis" resets `cleared`
    await user.click(screen.getByRole("button", { name: "+ New thesis" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    // Re-entering editor now shows the real saved basket (TST1), not the cleared empty canvas
    await user.click(screen.getByRole("button", { name: /edit the basket/i }));
    expect(await screen.findByLabelText("include TST1")).toBeInTheDocument();
    confirmSpy.mockRestore();
  });
});

describe("4. Workbench.tsx — cross-thesis stale scoredQ.data guard", () => {
  it("never renders Thesis A's scored members or segments after switching to Thesis B", async () => {
    const user = userEvent.setup();
    const tA = mkThesis(
      "t-alpha",
      "Alpha Theme",
      [{ label: "AlphaLink", descriptor: null }],
      [mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "AlphaLink" })],
    );
    const tB = mkThesis(
      "t-beta",
      "Beta Theme",
      [{ label: "BetaLink", descriptor: null }],
      [mkMember({ ticker: "TST2", security_id: "sid-tst2", segment: "BetaLink" })],
    );
    mockState.theses = [
      { id: "t-alpha", name: "Alpha Theme", ticker: null, basket_size: 1, narrative: "a" },
      { id: "t-beta", name: "Beta Theme", ticker: null, basket_size: 1, narrative: "b" },
    ];
    mockState.thesisById = { "t-alpha": tA, "t-beta": tB };
    mockState.scoredData = {
      thesis_id: "t-alpha",
      asof: "2026-06-08",
      segments: [{ label: "AlphaLink", descriptor: null }],
      members: [mkScoredMember("sid-tst1", "TST1", "AlphaLink", true)],
    };

    const { rerender } = render(<Workbench asof="2026-06-08" />);
    expect(screen.getAllByText("AlphaLink").length).toBeGreaterThan(0);
    expect(screen.getAllByText("TST1").length).toBeGreaterThan(0);

    // Switch to Thesis B while scoredQ.data still holds Thesis A's payload
    await user.selectOptions(screen.getByLabelText("switch thesis"), "t-beta");
    expect(screen.queryByText("AlphaLink")).not.toBeInTheDocument();
    expect(screen.queryByText("TST1")).not.toBeInTheDocument();

    // Once Thesis B's scored data arrives, Thesis B renders normally
    mockState.scoredData = {
      thesis_id: "t-beta",
      asof: "2026-06-08",
      segments: [{ label: "BetaLink", descriptor: null }],
      members: [mkScoredMember("sid-tst2", "TST2", "BetaLink", false)],
    };
    rerender(<Workbench asof="2026-06-08" />);
    expect(screen.getAllByText("BetaLink").length).toBeGreaterThan(0);
    expect(screen.getAllByText("TST2").length).toBeGreaterThan(0);
  });
});

describe("5. Workbench.tsx — inline link rename avoids Enter->blur double-submit and reverts duplicate label", () => {
  const setupRenameThesis = () => {
    const segs = [
      { label: "Alpha", descriptor: null },
      { label: "Beta", descriptor: null },
    ];
    const t = mkThesis("t-ren", "Rename Theme", segs, [
      mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "Alpha" }),
      mkMember({ ticker: "TST2", security_id: "sid-tst2", segment: "Beta" }),
    ]);
    mockState.theses = [{ id: "t-ren", name: "Rename Theme", ticker: null, basket_size: 2, narrative: "n" }];
    mockState.thesisById = { "t-ren": t };
    mockState.scoredData = {
      thesis_id: "t-ren",
      asof: "2026-06-08",
      segments: segs,
      members: [
        mkScoredMember("sid-tst1", "TST1", "Alpha"),
        mkScoredMember("sid-tst2", "TST2", "Beta"),
      ],
    };
  };

  it("submits only once on Enter followed by Tab/blur", async () => {
    const user = userEvent.setup();
    setupRenameThesis();
    render(<Workbench asof="2026-06-08" />);
    await user.click(screen.getByRole("button", { name: /edit links/i }));

    const input = screen.getByLabelText("rename Alpha");
    await user.clear(input);
    await user.type(input, "Gamma{Enter}");
    await user.tab();

    expect(mockState.promote.mutate).toHaveBeenCalledTimes(1);
  });

  it("reverts a duplicate link label in the DOM and does not promote", async () => {
    const user = userEvent.setup();
    setupRenameThesis();
    render(<Workbench asof="2026-06-08" />);
    await user.click(screen.getByRole("button", { name: /edit links/i }));

    const input = screen.getByLabelText("rename Alpha") as HTMLInputElement;
    await user.clear(input);
    await user.type(input, "Beta{Enter}");

    expect(mockState.promote.mutate).not.toHaveBeenCalled();
    expect(input.value).toBe("Alpha");
  });
});

describe("6. Workbench.tsx — multi-membership distinct counts, export dedup, and unique .bchip keys", () => {
  it("deduplicates basket count, fundamentals count, export rows, and avoids duplicate React keys", async () => {
    const user = userEvent.setup();
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    const segs = [
      { label: "Alpha", descriptor: null },
      { label: "Beta", descriptor: null },
    ];
    const t = mkThesis("t-multi", "Multi Theme", segs, [
      mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "Alpha" }),
      mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "Beta" }),
      mkMember({ ticker: "TST2", security_id: "sid-tst2", segment: "Beta" }),
    ]);
    mockState.theses = [{ id: "t-multi", name: "Multi Theme", ticker: null, basket_size: 2, narrative: "n" }];
    mockState.thesisById = { "t-multi": t };
    mockState.scoredData = {
      thesis_id: "t-multi",
      asof: "2026-06-08",
      segments: segs,
      members: [
        mkScoredMember("sid-tst1", "TST1", "Alpha", true),
        mkScoredMember("sid-tst1", "TST1", "Beta", true),
        mkScoredMember("sid-tst2", "TST2", "Beta", false),
      ],
    };

    const { container } = render(<Workbench asof="2026-06-08" />);

    // No duplicate key warning from React
    const dupKeyWarnings = errorSpy.mock.calls.filter((args) =>
      args.some((a) => typeof a === "string" && a.includes("same key")),
    );
    expect(dupKeyWarnings).toHaveLength(0);
    errorSpy.mockRestore();

    // Distinct basket-wide fundamentals coverage: 1 of 2 (not 2 of 3)
    expect(screen.getByText(/data confirmed on 1 of 2 basket-wide/)).toBeInTheDocument();

    // Distinct Basket section count: 2 names across 2 links (not 3 names)
    const basketHeading = [...container.querySelectorAll(".sect-h")].find((el) =>
      el.textContent?.startsWith("Basket"),
    );
    expect(basketHeading?.textContent).toContain("2 names across 2 links");

    // Distinct Export button count & deduplicated rows
    const exportBtn = screen.getByRole("button", { name: "export 2 shortlist names" });
    expect(exportBtn).toHaveTextContent("Export (2)");
    await user.click(exportBtn);
    expect(exportSpy).toHaveBeenCalledWith({
      thesisName: "Multi Theme",
      stage: "shortlist",
      asof: "2026-06-08",
      rows: [
        { ticker: "TST1", name: "TST1 Corp" },
        { ticker: "TST2", name: "TST2 Corp" },
      ],
    });
  });
});

describe("7. Workbench.tsx — deleteSession error toast, pending disable, and onSuccess-gated transition", () => {
  const setupSessionThesis = (env: unknown) => {
    const t = mkThesis(
      "t-sess",
      "Session Theme",
      [{ label: "Alpha", descriptor: null }],
      [mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "Alpha" })],
    );
    mockState.theses = [{ id: "t-sess", name: "Session Theme", ticker: null, basket_size: 1, narrative: "n" }];
    mockState.thesisById = { "t-sess": t };
    mockState.scoredData = {
      thesis_id: "t-sess",
      asof: "2026-06-08",
      segments: [{ label: "Alpha", descriptor: null }],
      members: [mkScoredMember("sid-tst1", "TST1", "Alpha")],
    };
    mockState.sessionData = env;
  };

  it("gates 'Start from the saved Basket' on onSuccess, disables while pending, and surfaces deleteSession errors", async () => {
    const user = userEvent.setup();
    setupSessionThesis(staleEnvelope("t-sess", daysAgo(15)));

    // Mutate does NOT call onSuccess (simulating in-flight / failed delete)
    const { rerender } = render(<Workbench asof="2026-06-08" />);
    await user.click(screen.getByRole("button", { name: /edit the basket/i }));

    await user.click(screen.getByRole("button", { name: "Start from the saved Basket" }));
    expect(mockState.deleteSession.mutate).toHaveBeenCalledTimes(1);
    // Must NOT optimistically mount ChainEditor before onSuccess
    expect(screen.queryByRole("button", { name: "Save chain" })).not.toBeInTheDocument();

    // Pending disables the button
    mockState.deleteSession.isPending = true;
    rerender(<Workbench asof="2026-06-08" />);
    expect(screen.getByRole("button", { name: "Start from the saved Basket" })).toBeDisabled();

    // Error surfaces ErrorToast
    mockState.deleteSession.isPending = false;
    mockState.deleteSession.isError = true;
    mockState.deleteSession.error = { detail: "delete failed" };
    rerender(<Workbench asof="2026-06-08" />);
    expect(screen.getByText(/Couldn't discard saved session — delete failed/i)).toBeInTheDocument();
  });

  it("gates 'Discard saved session' on onSuccess and disables while pending", async () => {
    const user = userEvent.setup();
    setupSessionThesis(incompatibleEnvelope("t-sess"));

    const { rerender } = render(<Workbench asof="2026-06-08" />);
    await user.click(screen.getByRole("button", { name: /edit the basket/i }));

    await user.click(screen.getByRole("button", { name: "Discard saved session" }));
    expect(mockState.deleteSession.mutate).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: "Save chain" })).not.toBeInTheDocument();

    mockState.deleteSession.isPending = true;
    rerender(<Workbench asof="2026-06-08" />);
    expect(screen.getByRole("button", { name: "Discard saved session" })).toBeDisabled();
  });
});

describe("8. ChainEditor.tsx — invisible filter traps", () => {
  it("keeps the find/filter bar visible when nameCount drops to 1 while a filter is active", async () => {
    const user = userEvent.setup();
    const t = mkThesis(
      "t-f1",
      "Filter Trap Theme",
      [{ label: "Alpha", descriptor: null }],
      [mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "Alpha" })],
    );
    const verifyItem = {
      name: "Second Corp",
      ticker: "TST2",
      prose: "fits",
      segment: "Alpha",
      status: "verify",
      security_id: "sid-tst2",
      candidates: [],
      matched_terms: ["alpha-term"],
      discovery_source: "edgar",
      origin: "US",
      off_thesis: false,
      royalty: false,
    };
    mockState.startDraft.mockResolvedValue({ job_id: "j-f1", status: "running" });
    mockState.jobData = {
      job_id: "j-f1",
      status: "done",
      result: {
        thesis_id: "t-f1",
        segments: [{ label: "Alpha", descriptor: null }],
        placements: [verifyItem],
      },
      error: null,
    };

    render(<ChainEditor asof="2026-06-08" thesis={t} onDone={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: /Draft from narrative/ }));
    await user.click(await screen.findByRole("checkbox", { name: "add TST2" }));

    // Now nameCount === 2, activate a filter (country = foreign -> hides both)
    await user.selectOptions(screen.getByLabelText("filter by country"), "foreign");
    expect(screen.getAllByRole("button", { name: "clear filters" }).length).toBeGreaterThan(0);

    // Switch filter to US (TST2 visible), then send TST2 back so nameCount drops to 1 while fCountry="us" is still active
    await user.selectOptions(screen.getByLabelText("filter by country"), "us");
    await user.click(screen.getByRole("button", { name: "send TST2 back to review" }));

    // nameCount is now 1 (only TST1, which has unknown country and is hidden by fCountry="us"),
    // yet the filter bar + clear filters remain visible so the operator isn't trapped!
    expect(screen.getByLabelText("filter by country")).toBeInTheDocument();
    await user.click(screen.getAllByRole("button", { name: "clear filters" })[0]);
    expect(screen.getByLabelText("include TST1")).toBeInTheDocument();
  });

  it("clears effective segment filter when the filtered segment is removed", async () => {
    const user = userEvent.setup();
    const t = mkThesis(
      "t-f2",
      "Segment Filter Theme",
      [
        { label: "Alpha", descriptor: null },
        { label: "Beta", descriptor: null },
      ],
      [
        mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "Alpha" }),
        mkMember({ ticker: "TST2", security_id: "sid-tst2", segment: "Beta" }),
      ],
    );

    render(<ChainEditor asof="2026-06-08" thesis={t} onDone={vi.fn()} />);
    await user.selectOptions(screen.getByLabelText("filter by segment"), "Alpha");
    expect(screen.getByLabelText("include TST1")).toBeInTheDocument();
    expect(screen.queryByLabelText("include TST2")).not.toBeInTheDocument();

    // Remove the "Alpha" link -> effective segment filter resets to "", both names become visible
    await user.click(screen.getByRole("button", { name: "remove Alpha" }));
    expect(screen.getByLabelText("filter by segment")).toHaveValue("");
    expect(screen.getByLabelText("include TST1")).toBeInTheDocument();
    expect(screen.getByLabelText("include TST2")).toBeInTheDocument();
  });

  it("clears effective discovery-term filter when the filtered term vanishes from termOptions", async () => {
    const user = userEvent.setup();
    const t = mkThesis(
      "t-f3",
      "Term Filter Theme",
      [{ label: "Alpha", descriptor: null }],
      [
        mkMember({
          ticker: "TST1",
          security_id: "sid-tst1",
          segment: "Alpha",
          surfaced_terms: ["common-seed"],
        }),
      ],
    );
    const verifyItem = {
      name: "Second Corp",
      ticker: "TST2",
      prose: "fits",
      segment: "Alpha",
      status: "verify",
      security_id: "sid-tst2",
      candidates: [],
      matched_terms: ["vanish-term"],
      discovery_source: "edgar",
      off_thesis: false,
      royalty: false,
    };
    mockState.startDraft.mockResolvedValue({ job_id: "j-f3", status: "running" });
    mockState.jobData = {
      job_id: "j-f3",
      status: "done",
      result: {
        thesis_id: "t-f3",
        segments: [{ label: "Alpha", descriptor: null }],
        placements: [verifyItem],
      },
      error: null,
    };

    render(<ChainEditor asof="2026-06-08" thesis={t} onDone={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: /Draft from narrative/ }));
    await user.click(await screen.findByRole("checkbox", { name: "add TST2" }));

    // Filter by "vanish-term" -> only TST2 visible
    await user.selectOptions(screen.getByLabelText("filter by discovery term"), "vanish-term");
    expect(screen.queryByLabelText("include TST1")).not.toBeInTheDocument();
    expect(screen.getByLabelText("include TST2")).toBeInTheDocument();

    // Send TST2 back to review -> "vanish-term" vanishes from basket's termOptions -> TST1 is no longer trapped!
    await user.click(screen.getByRole("button", { name: "send TST2 back to review" }));
    expect(screen.getByLabelText("include TST1")).toBeInTheDocument();
  });
});

describe("9. ChainEditor.tsx — onSave double-submit guard and restored To-Review exclusion withdrawal", () => {
  it("disables Save chain while putExclusions.isPending is true", () => {
    const t = mkThesis("t-s1", "Save Pending Theme", [], [mkMember({ ticker: "TST1", security_id: "sid-tst1" })]);
    mockState.putExclusions.isPending = true;
    render(<ChainEditor asof="2026-06-08" thesis={t} onDone={vi.fn()} />);
    const btn = screen.getByRole("button", { name: "Saving…" });
    expect(btn).toBeDisabled();
  });

  it("withdraws a restored To-Review keeper's prior exclusion on Save while preserving unseen exclusions", async () => {
    const user = userEvent.setup();
    const KEEPER_UUID = "11111111-1111-1111-1111-111111111111";
    const UNSEEN_UUID = "22222222-2222-2222-2222-222222222222";
    const t = mkThesis(
      "t-s2",
      "Restore Keeper Theme",
      [{ label: "Alpha", descriptor: null }],
      [mkMember({ ticker: "TST1", security_id: "sid-tst1", segment: "Alpha" })],
      [
        { security_id: KEEPER_UUID, ticker: "KPR1", reason: "prior skip" },
        { security_id: UNSEEN_UUID, ticker: "GONE", reason: "unseen prior" },
      ],
    );
    mockState.startDraft.mockResolvedValue({ job_id: "j-s2", status: "running" });
    mockState.jobData = {
      job_id: "j-s2",
      status: "done",
      result: {
        thesis_id: "t-s2",
        segments: [{ label: "Alpha", descriptor: null }],
        placements: [
          {
            name: "Keeper One Corp",
            ticker: "KPR1",
            prose: "keeper fit",
            segment: "Alpha",
            status: "verify",
            security_id: KEEPER_UUID,
            candidates: [],
            matched_terms: ["seed-a"],
            discovery_source: "edgar",
            off_thesis: false,
            royalty: false,
          },
        ],
      },
      error: null,
    };

    render(<ChainEditor asof="2026-06-08" thesis={t} onDone={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: /Draft from narrative/ }));

    // Keeper arrives pre-grayed (`set aside`) because it was in thesis.exclusions
    expect(await screen.findByText("set aside")).toBeInTheDocument();
    // Operator clicks ✕ to restore the keeper
    await user.click(screen.getByRole("button", { name: "restore KPR1" }));
    expect(screen.queryByText("set aside")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Save chain" }));
    await waitFor(() => expect(mockState.putExclusions.mutateAsync).toHaveBeenCalledTimes(1));

    const sent = mockState.putExclusions.mutateAsync.mock.calls[0][0] as { security_id: string }[];
    expect(sent.map((e) => e.security_id)).not.toContain(KEEPER_UUID);
    expect(sent.map((e) => e.security_id)).toContain(UNSEEN_UUID);
  });
});

describe("10. ChainEditor.tsx & triageSession.ts — empty fail-open draft no-clobber and businessType/royalty identity", () => {
  it("preserves existing buckets and identity on an empty fail-open draft, and populates/merges businessType + royalty", async () => {
    const user = userEvent.setup();
    const t = mkThesis("t-d1", "Draft Identity Theme", [], []);
    mockState.startDraft.mockResolvedValue({ job_id: "j-1", status: "running" });
    mockState.jobData = {
      job_id: "j-1",
      status: "done",
      result: {
        thesis_id: "t-d1",
        segments: [{ label: "Alpha", descriptor: null }],
        placements: [
          {
            name: "Synthetic Royalty Corp",
            ticker: "SYN1",
            prose: "royalty fit",
            segment: "Alpha",
            status: "placed",
            security_id: "sid-syn1",
            candidates: [],
            matched_terms: ["seed-a"],
            discovery_source: "edgar",
            sector: "Metal Mining",
            business_type: "miner",
            royalty: true,
            exchange: "NYSE",
            origin: "Canada",
            off_thesis: false,
          },
          {
            name: "Verify Synth Corp",
            ticker: "SYN2",
            prose: "verify fit",
            segment: "Alpha",
            status: "verify",
            security_id: "sid-syn2",
            candidates: [],
            matched_terms: ["broad-a"],
            discovery_source: "edgar",
            off_thesis: false,
            royalty: false,
          },
        ],
      },
      error: null,
    };

    render(<ChainEditor asof="2026-06-08" thesis={t} onDone={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: /Draft from narrative/ }));

    // Freshly drafted (unsaved, no scoredById) row displays businessType + royalty chip from identity map
    const syn1Row = (await screen.findByLabelText("include SYN1")).closest(".nmrow") as HTMLElement;
    expect(within(syn1Row).getByText("◈").closest(".idchip")).toHaveTextContent("miner");
    expect(screen.getByText("Verify Synth Corp")).toBeInTheDocument();

    // Subsequent empty fail-open draft must NOT clobber placed names, verify bucket, or identity chips
    mockState.startDraft.mockResolvedValue({ job_id: "j-2", status: "running" });
    mockState.jobData = {
      job_id: "j-2",
      status: "done",
      result: { thesis_id: "t-d1", segments: [], placements: [] },
      error: null,
    };
    await user.click(screen.getByRole("button", { name: /Draft from narrative/ }));

    expect(await screen.findByText(/drafter returned nothing/)).toBeInTheDocument();
    expect(screen.getByLabelText("include SYN1")).toBeInTheDocument();
    expect(within(screen.getByLabelText("include SYN1").closest(".nmrow") as HTMLElement).getByText("◈")).toBeInTheDocument();
    expect(screen.getByText("Verify Synth Corp")).toBeInTheDocument();

    // Subsequent non-empty draft for a different company merges `identity` instead of wiping SYN1's identity
    mockState.startDraft.mockResolvedValue({ job_id: "j-3", status: "running" });
    mockState.jobData = {
      job_id: "j-3",
      status: "done",
      result: {
        thesis_id: "t-d1",
        segments: [{ label: "Alpha", descriptor: null }],
        placements: [
          {
            name: "Third Synth Corp",
            ticker: "SYN3",
            prose: "third fit",
            segment: "Alpha",
            status: "placed",
            security_id: "sid-syn3",
            candidates: [],
            matched_terms: ["seed-b"],
            discovery_source: "edgar",
            sector: "Semiconductors",
            business_type: "semiconductors",
            royalty: false,
            off_thesis: false,
          },
        ],
      },
      error: null,
    };
    await user.click(screen.getByRole("button", { name: /Draft from narrative/ }));
    await screen.findByLabelText("include SYN3");
    // SYN1's identity (miner + ◈) survived the merge
    expect(within(screen.getByLabelText("include SYN1").closest(".nmrow") as HTMLElement).getByText("◈")).toBeInTheDocument();
  });

  it("round-trips businessType and royalty on identity through triageSession serialize/deserialize", () => {
    const seeded = clearedRestore([]);
    seeded.editor.identity = {
      "sid-syn1": { sector: "Metal Mining", businessType: "miner", royalty: true, origin: "Canada" },
    };
    const raw = JSON.parse(JSON.stringify(serialize(seeded.hook, seeded.editor)));
    const restored = deserialize({ schema_version: SCHEMA_VERSION, state: raw });
    expect(restored.status).toBe("ok");
    if (restored.status === "ok") {
      expect(restored.editor.identity["sid-syn1"]).toEqual({
        sector: "Metal Mining",
        businessType: "miner",
        royalty: true,
        origin: "Canada",
      });
    }
  });
});

describe("11. FactsPanel.tsx — RatifyRow key remounts across thesisId and onFile value changes", () => {
  const candidate = (val: number, seg: string) => ({
    fact_type: "revenue_mix",
    tier: "human",
    source: "10-k-segment",
    source_ref: "https://sec.gov/exmp-10k#seg",
    event_date: "2025-12-31",
    note: `LLM-PROPOSED purity: [on-thesis segment: ${seg}].`,
    value: val,
    estimate_source: "llm_proposed",
    flags: [],
    located_passages: [],
  });

  it("re-seeds RatifyRow when thesisId changes for the same securityId", () => {
    mockState.extract.data = { facts: [candidate(25, "AlphaSeg")], empty_reason: null };
    const { rerender } = render(<FactsPanel securityId="sid-exmp" thesisId="t-alpha" />);
    expect(screen.getByLabelText("purity percent")).toHaveValue(25);
    expect(screen.getByLabelText("segment")).toHaveValue("AlphaSeg");

    mockState.extract.data = { facts: [candidate(80, "BetaSeg")], empty_reason: null };
    rerender(<FactsPanel securityId="sid-exmp" thesisId="t-beta" />);
    expect(screen.getByLabelText("purity percent")).toHaveValue(80);
    expect(screen.getByLabelText("segment")).toHaveValue("BetaSeg");
  });

  it("re-seeds RatifyRow when onFile mix_pct or segment_label changes while remaining on-file", () => {
    mockState.extract.data = { facts: [candidate(25, "AlphaSeg")], empty_reason: null };
    const { rerender } = render(
      <FactsPanel
        securityId="sid-exmp"
        thesisId="t-alpha"
        onFile={{ revenue_mix: { mix_pct: 40, segment_label: "OldSeg", note: "asof 1" } }}
      />,
    );
    expect(screen.getByLabelText("purity percent")).toHaveValue(40);
    expect(screen.getByLabelText("segment")).toHaveValue("OldSeg");

    rerender(
      <FactsPanel
        securityId="sid-exmp"
        thesisId="t-alpha"
        onFile={{ revenue_mix: { mix_pct: 65, segment_label: "NewSeg", note: "asof 2" } }}
      />,
    );
    expect(screen.getByLabelText("purity percent")).toHaveValue(65);
    expect(screen.getByLabelText("segment")).toHaveValue("NewSeg");
  });
});

describe("12. AddName.tsx — search API error is surfaced instead of 'No match'", () => {
  it("renders error note and hides 'No match' when useResolveSecurities fails", async () => {
    const user = userEvent.setup();
    mockState.resolve = {
      data: undefined,
      isFetching: false,
      isError: true,
      error: { detail: "master offline" },
    };
    render(<AddName existingKeys={new Set()} onAdd={vi.fn()} />);

    await user.type(screen.getByLabelText("search securities"), "EXMP");
    expect(screen.getByText(/Couldn't search — master offline\./)).toBeInTheDocument();
    expect(screen.queryByText(/No match/)).not.toBeInTheDocument();
  });

  it("still renders 'No match' when search succeeds with zero matches", async () => {
    const user = userEvent.setup();
    mockState.resolve = { data: [], isFetching: false, isError: false, error: null };
    render(<AddName existingKeys={new Set()} onAdd={vi.fn()} />);

    await user.type(screen.getByLabelText("search securities"), "EXMP");
    expect(screen.getByText(/No match/)).toBeInTheDocument();
    expect(screen.queryByText(/Couldn't search/)).not.toBeInTheDocument();
  });
});
