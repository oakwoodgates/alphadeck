import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { AppHeader } from "../AppHeader";
import { emitUnauthorized } from "../api/authEvents";
import { useBuildStudio, type CandidateOut } from "../api/buildHooks";
import { api } from "../api/client";
import {
  useCall,
  useCreateToken,
  useLogout,
  usePutCatalysts,
  usePutKillCriteria,
  useRadarSendToInbox,
  useThesisOnboarding,
  type BacktestRunSummaryOut,
  type BasketMember,
  type CallCardResponse,
  type DataFlagSplitOut,
  type ScoreboardEpisodeOut,
} from "../api/hooks";
import { MeProvider } from "../auth/me";
import { RunPicker } from "../backtest/RunPicker";
import { SweepCurve } from "../backtest/SweepCurve";
import { Board } from "../board/Board";
import { BlueprintWizard } from "../build/BlueprintWizard";
import { BuildStudio } from "../build/BuildStudio";
import { CandidateInspectorRail } from "../build/CandidateInspectorRail";
import { PuritySprintModal } from "../build/PuritySprintModal";
import { CatalystCountingRow } from "../cockpit/CatalystCounting";
import { Cockpit } from "../cockpit/Cockpit";
import { DecisionActions } from "../components/DecisionActions";
import { Drawer } from "../components/Drawer";
import { Radar } from "../radar/Radar";
import { EpisodeRow } from "../scoreboard/EpisodeRow";
import { EpisodeScorecard } from "../scoreboard/EpisodeScorecard";
import { buildMemberOverlayEvents, buildOverlayEvents } from "../scoreboard/overlay";
import { PriceSparkline } from "../scoreboard/PriceSparkline";
import { Scoreboard } from "../scoreboard/Scoreboard";
import { AgentsTab } from "../settings/agents/AgentsTab";
import { PasswordForm } from "../settings/profile/PasswordForm";
import { downloadText } from "../util/exportNames";

const lwMock = vi.hoisted(() => {
  const series = { setData: vi.fn(), setMarkers: vi.fn(), priceToCoordinate: vi.fn(() => 60) };
  const histSeries = { setData: vi.fn(), applyOptions: vi.fn() };
  const priceScale = { applyOptions: vi.fn() };
  const timeScale = {
    width: vi.fn(() => 260),
    height: vi.fn(() => 24),
    setVisibleRange: vi.fn(),
    getVisibleRange: vi.fn(() => ({ from: "2026-06-01", to: "2026-06-15" })),
    options: vi.fn(() => ({ barSpacing: 6 })),
    fitContent: vi.fn(),
    timeToCoordinate: vi.fn(),
    subscribeVisibleTimeRangeChange: vi.fn(),
    unsubscribeVisibleTimeRangeChange: vi.fn(),
  };
  const chart = {
    addLineSeries: vi.fn(() => series),
    addHistogramSeries: vi.fn(() => histSeries),
    priceScale: vi.fn(() => priceScale),
    timeScale: vi.fn(() => timeScale),
    applyOptions: vi.fn(),
    remove: vi.fn(),
  };
  return { series, histSeries, priceScale, timeScale, chart, createChart: vi.fn(() => chart) };
});

vi.mock("lightweight-charts", () => ({
  createChart: lwMock.createChart,
  ColorType: { Solid: "solid" },
}));

function makeQc() {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
}

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function makeCandidate(over: Partial<CandidateOut> = {}): CandidateOut {
  return {
    id: "cand-1",
    thesis_id: "thesis-a",
    security_id: "sec-1",
    ticker: "TST1",
    company_name: "Test Corp One",
    state: "voting",
    triage_tier: 1,
    sub_tier: "1a",
    segments: ["Link Alpha"],
    proposed_segments: ["Link Alpha"],
    signed_off: false,
    seen_by_user: true,
    filing_hit_count: 3,
    operating_hits: 2,
    matched_terms: ["alpha widget"],
    matched_signal_terms: ["alpha widget"],
    matched_broad_terms: [],
    discovery_sources: ["efts"],
    sample_filings: [],
    etf_weights: [],
    other_cards: [],
    instrument_kind: "equity",
    off_thesis: false,
    grounded: true,
    est_purity_pct: 72,
    est_purity_segment: "Alpha Segment",
    est_purity_basis: "Synthetic filing basis",
    est_purity_source_url: "https://example.test/filing-1",
    confirmed_purity_pct: null,
    confirmed_purity_segment: null,
    confirmed_purity_source_url: null,
    market_cap_usd: 1_500_000_000,
    adv_20d_usd: 12_000_000,
    ...over,
  } as CandidateOut;
}

function makeCard(over: Partial<CallCardResponse> = {}): CallCardResponse {
  return {
    thesis_id: "thesis-a",
    asof: "2026-06-05",
    state: "armed",
    verdict: "act",
    entry_grade: "core",
    conviction_grade: "core",
    armed_security_id: "sec-1",
    armed_members: [
      {
        security_id: "sec-1",
        ticker: "TST1",
        entry_window_closing: false,
      },
    ],
    watch_members: [],
    triggers: [],
    risk_signals: [],
    key_conviction: { turned: true, triggers: [] },
    key_confirmation: { turned: true, triggers: [] },
    counter_case: [],
    vetoed: false,
    veto_reasons: [],
    ...over,
  } as unknown as CallCardResponse;
}

function makeEpisode(over: Partial<ScoreboardEpisodeOut> = {}): ScoreboardEpisodeOut {
  return {
    thesis_id: "thesis-a",
    security_id: "sec-1",
    ticker: "TST1",
    company_name: "Test Corp One",
    is_headline: true,
    theme_armed: false,
    arm_date: "2026-06-02",
    warm_date: "2026-06-01",
    dearm_date: "2026-06-10",
    close_reason: "window_end",
    status: "closed",
    matured: true,
    censored_start: false,
    triggers_at_arm: [],
    risk_events: [],
    transitions: [],
    exit_by: "2026-06-15",
    entry_close: 10,
    exit_close: 12,
    exit_date: "2026-06-10",
    peak_date: "2026-06-08",
    forward_return: 0.2,
    peak_return: 0.25,
    trough_return: -0.05,
    intraday_high_return: 0.28,
    intraday_low_return: -0.08,
    exit_vs_peak_days: 2,
    path: [10, 12],
    truncated: false,
    tape_behind_market: false,
    insufficient_prices: false,
    operator: null,
    ...over,
  } as unknown as ScoreboardEpisodeOut;
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

// ============================================================================
// GROUP A: API Hooks & Caching
// ============================================================================

describe("Group A — API hooks & caching fixes", () => {
  it("scopes placeholderData to same-thesis asof changes in useCall and useBuildStudio", async () => {
    const qc = makeQc();
    const dCallA2 = deferred<{ data: CallCardResponse; error: undefined }>();
    const dCallB = deferred<{ data: CallCardResponse; error: undefined }>();
    const dStudioA2 = deferred<{ data: { thesis: { id: string } }; error: undefined }>();
    const dStudioB = deferred<{ data: { thesis: { id: string } }; error: undefined }>();

    vi.spyOn(api, "GET").mockImplementation((path: string, init?: unknown) => {
      const p = (init as { params?: { path?: { thesis_id?: string }; query?: { asof?: string } } })?.params;
      const tid = p?.path?.thesis_id;
      const asof = p?.query?.asof;
      if (path === "/theses/{thesis_id}/call") {
        if (tid === "thesis-a" && asof === "2026-06-01") {
          return Promise.resolve({ data: makeCard({ thesis_id: "thesis-a", asof: "2026-06-01" }), error: undefined }) as never;
        }
        if (tid === "thesis-a" && asof === "2026-06-02") return dCallA2.promise as never;
        if (tid === "thesis-b") return dCallB.promise as never;
      }
      if (path === "/build/theses/{thesis_id}/studio") {
        if (tid === "thesis-a" && asof === "2026-06-01") {
          return Promise.resolve({ data: { thesis: { id: "thesis-a" } }, error: undefined }) as never;
        }
        if (tid === "thesis-a" && asof === "2026-06-02") return dStudioA2.promise as never;
        if (tid === "thesis-b") return dStudioB.promise as never;
      }
      return Promise.resolve({ data: undefined, error: { detail: "unexpected" } }) as never;
    });

    function Probe({ thesisId, asof }: { thesisId: string; asof: string }) {
      const c = useCall(thesisId, asof);
      const s = useBuildStudio(thesisId, asof);
      return (
        <div>
          <span data-testid="call-id">{c.data?.thesis_id ?? "empty"}</span>
          <span data-testid="call-ph">{String(c.isPlaceholderData)}</span>
          <span data-testid="studio-id">{s.data?.thesis?.id ?? "empty"}</span>
          <span data-testid="studio-ph">{String(s.isPlaceholderData)}</span>
        </div>
      );
    }

    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <Probe thesisId="thesis-a" asof="2026-06-01" />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByTestId("call-id")).toHaveTextContent("thesis-a"));
    await waitFor(() => expect(screen.getByTestId("studio-id")).toHaveTextContent("thesis-a"));

    // Same thesis, new asof -> keeps previous data as placeholder
    rerender(
      <QueryClientProvider client={qc}>
        <Probe thesisId="thesis-a" asof="2026-06-02" />
      </QueryClientProvider>,
    );
    expect(screen.getByTestId("call-id")).toHaveTextContent("thesis-a");
    expect(screen.getByTestId("call-ph")).toHaveTextContent("true");
    expect(screen.getByTestId("studio-id")).toHaveTextContent("thesis-a");
    expect(screen.getByTestId("studio-ph")).toHaveTextContent("true");

    // Different thesis -> NEVER leaks thesis-a's data as placeholder
    rerender(
      <QueryClientProvider client={qc}>
        <Probe thesisId="thesis-b" asof="2026-06-02" />
      </QueryClientProvider>,
    );
    expect(screen.getByTestId("call-id")).toHaveTextContent("empty");
    expect(screen.getByTestId("call-ph")).toHaveTextContent("false");
    expect(screen.getByTestId("studio-id")).toHaveTextContent("empty");
    expect(screen.getByTestId("studio-ph")).toHaveTextContent("false");
  });

  it("invalidates build-studio/playbooks on catalyst & kill saves and build-inbox-counts on radar send", async () => {
    const qc = makeQc();
    const invSpy = vi.spyOn(qc, "invalidateQueries");
    vi.spyOn(api, "PUT").mockResolvedValue({ data: [], error: undefined } as never);
    vi.spyOn(api, "POST").mockResolvedValue({ data: {}, error: undefined } as never);

    function Harness() {
      const putCat = usePutCatalysts("thesis-a");
      const putKill = usePutKillCriteria("thesis-a");
      const sendInbox = useRadarSendToInbox();
      return (
        <div>
          <button type="button" onClick={() => putCat.mutate([{ label: "Synthetic event" }])}>
            cat
          </button>
          <button type="button" onClick={() => putKill.mutate([{ text: "Synthetic kill" }])}>
            kill
          </button>
          <button
            type="button"
            onClick={() =>
              sendInbox.mutate({
                thesis_id: "thesis-a",
                source: "spac",
                cik: "0001",
                company_name: "ACME Shell",
                accession: "acc-1",
                form: "8-K",
                filed: "2026-06-01",
              } as never)
            }
          >
            radar
          </button>
        </div>
      );
    }

    const user = userEvent.setup();
    render(
      <QueryClientProvider client={qc}>
        <Harness />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "cat" }));
    await waitFor(() =>
      expect(invSpy).toHaveBeenCalledWith({ queryKey: ["build-studio", "thesis-a"] }),
    );
    expect(invSpy).toHaveBeenCalledWith({ queryKey: ["playbooks"] });

    invSpy.mockClear();
    await user.click(screen.getByRole("button", { name: "kill" }));
    await waitFor(() =>
      expect(invSpy).toHaveBeenCalledWith({ queryKey: ["build-studio", "thesis-a"] }),
    );

    invSpy.mockClear();
    await user.click(screen.getByRole("button", { name: "radar" }));
    await waitFor(() =>
      expect(invSpy).toHaveBeenCalledWith({ queryKey: ["build-inbox-counts"] }),
    );
    expect(invSpy).not.toHaveBeenCalledWith({ queryKey: ["inbox-counts"] });
  });

  it("useThesisOnboarding avoids spurious invalidations on initial fetch and across thesisId switches", async () => {
    const qc = makeQc();
    const invSpy = vi.spyOn(qc, "invalidateQueries");
    let countA = 3;
    const countB = 9;

    vi.spyOn(api, "GET").mockImplementation((_path: string, init?: unknown) => {
      const tid = (init as { params?: { path?: { thesis_id?: string } } })?.params?.path?.thesis_id;
      const done = tid === "thesis-a" ? countA : countB;
      return Promise.resolve({
        data: { counts: { done, queued: 0, in_progress: 0 } },
        error: undefined,
      }) as never;
    });

    function Probe({ thesisId }: { thesisId: string }) {
      const q = useThesisOnboarding(thesisId, true);
      return (
        <div>
          <span data-testid="done">{q.data?.counts?.done ?? "loading"}</span>
          <button type="button" onClick={() => void q.refetch()}>
            refetch
          </button>
        </div>
      );
    }

    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <Probe thesisId="thesis-a" />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByTestId("done")).toHaveTextContent("3"));
    expect(invSpy).not.toHaveBeenCalled();

    // Real increment on same thesis triggers invalidation
    countA = 4;
    fireEvent.click(screen.getByRole("button", { name: "refetch" }));
    await waitFor(() => expect(screen.getByTestId("done")).toHaveTextContent("4"));
    expect(invSpy).toHaveBeenCalledWith({ queryKey: ["call", "thesis-a"] });

    // Switch to thesis-b with a higher initial done count -> no spurious invalidation
    invSpy.mockClear();
    rerender(
      <QueryClientProvider client={qc}>
        <Probe thesisId="thesis-b" />
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.getByTestId("done")).toHaveTextContent("9"));
    expect(invSpy).not.toHaveBeenCalled();
  });

  it("useLogout cancels in-flight queries before clearing cache, and useCreateToken uses gcTime 0", async () => {
    const qc = makeQc();
    const order: string[] = [];
    vi.spyOn(qc, "cancelQueries").mockImplementation(async () => {
      order.push("cancel");
    });
    vi.spyOn(qc, "clear").mockImplementation(() => {
      order.push("clear");
    });
    vi.spyOn(api, "POST").mockResolvedValue({
      data: { id: "tok-1", name: "synthetic", token: "secret-once" },
      error: undefined,
    } as never);

    function Harness() {
      const logout = useLogout();
      const createToken = useCreateToken();
      return (
        <div>
          <button type="button" onClick={() => logout.mutate()}>
            logout
          </button>
          <button type="button" onClick={() => createToken.mutate("synthetic")}>
            token
          </button>
        </div>
      );
    }

    const user = userEvent.setup();
    render(
      <QueryClientProvider client={qc}>
        <Harness />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "logout" }));
    await waitFor(() => expect(order).toEqual(["cancel", "clear"]));

    await user.click(screen.getByRole("button", { name: "token" }));
    await waitFor(() => {
      const all = qc.getMutationCache().getAll();
      const tokenMut = all.find((m) => m.options.gcTime === 0);
      expect(tokenMut).toBeDefined();
    });
  });
});

// ============================================================================
// GROUP B: App Shell, Drawer/Header, DecisionActions, Radar, Settings, Export
// ============================================================================

describe("Group B — App shell, Drawer/Header, DecisionActions, Radar, Settings & Export", () => {
  it("preserves /login?next=... when a concurrent 401 fires on /login", () => {
    const qc = makeQc();
    function Where() {
      const loc = useLocation();
      return <span data-testid="loc">{loc.pathname + loc.search}</span>;
    }

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/login?next=%2Foauth%2Fconsent%2Fabc"]}>
          <App />
          <Where />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.getByTestId("loc")).toHaveTextContent("/login?next=%2Foauth%2Fconsent%2Fabc");
    act(() => emitUnauthorized());
    expect(screen.getByTestId("loc")).toHaveTextContent("/login?next=%2Foauth%2Fconsent%2Fabc");
  });

  it("closes Dashboards menu before a nonModal Drawer on Escape", async () => {
    const qc = makeQc();
    const onClose = vi.fn();
    const user = userEvent.setup();

    render(
      <QueryClientProvider client={qc}>
        <MeProvider
          value={{
            id: "u1",
            email: "dev@example.test",
            display_name: "Dev User",
            role: "user",
            workspace_id: "ws-1",
          }}
        >
          <MemoryRouter initialEntries={["/"]}>
            <AppHeader current="home" />
            <Drawer open nonModal title="Synthetic Drawer" onClose={onClose}>
              <div>Drawer body</div>
            </Drawer>
          </MemoryRouter>
        </MeProvider>
      </QueryClientProvider>,
    );

    const trigger = screen.getByRole("button", { name: /Dashboards/i });
    await user.click(trigger);
    expect(screen.getByRole("menu", { name: "Dashboards" })).toBeInTheDocument();

    // First Escape closes the menu only; nonModal Drawer stays open
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("menu", { name: "Dashboards" })).toBeNull();
    expect(onClose).not.toHaveBeenCalled();

    // Second Escape closes the nonModal Drawer
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("DecisionActions syncs armed_security_id, resets errors on open, and surfaces failed undo errors", async () => {
    const qc = makeQc();
    vi.spyOn(api, "GET").mockResolvedValue({
      data: [
        {
          id: "dec-1",
          action: "take",
          decision_date: "2026-06-04",
          voided: false,
        },
      ],
      error: undefined,
    } as never);
    vi.spyOn(api, "POST").mockResolvedValue({
      data: undefined,
      error: { detail: "cannot void synthetic row" },
    } as never);

    const basketMembers = [
      { security_id: "sec-1", ticker: "TST1" },
      { security_id: "sec-2", ticker: "TST2" },
    ];
    const user = userEvent.setup();

    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <DecisionActions
          thesisId="thesis-a"
          card={makeCard({ armed_security_id: "sec-1" })}
          basketMembers={basketMembers}
        />
      </QueryClientProvider>,
    );

    // Failed undo (form closed) surfaces error
    const undoBtn = await screen.findByRole("button", { name: /void this take/i });
    await user.click(undoBtn);
    expect(await screen.findByText(/cannot void synthetic row/i)).toBeInTheDocument();

    // Update armed_security_id while form is closed, then open form: resets error & picks sec-2
    rerender(
      <QueryClientProvider client={qc}>
        <DecisionActions
          thesisId="thesis-a"
          card={makeCard({ armed_security_id: "sec-2" })}
          basketMembers={basketMembers}
        />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: /Act — log the fill/i }));
    expect(screen.queryByText(/cannot void synthetic row/i)).toBeNull();
    expect((screen.getByLabelText("decision name") as HTMLSelectElement).value).toBe("sec-2");
  });

  it("SPAC Radar keeps Signal matches only toggle visible when active even if matchedCount drops to 0", async () => {
    const qc = makeQc();
    vi.spyOn(api, "GET").mockImplementation((path: string) => {
      if (path === "/playbooks") {
        return Promise.resolve({
          data: [
            { id: "pb-empty", name: "Empty Playbook", cards: [{ thesis_id: "thesis-other" }] },
          ],
          error: undefined,
        }) as never;
      }
      if (path === "/radar/lifecycle") {
        return Promise.resolve({ data: { alerts: [] }, error: undefined }) as never;
      }
      if (path === "/radar/spac") {
        return Promise.resolve({
          data: {
            shells_known: 2,
            window_days: 90,
            events: [
              {
                accession: "acc-1",
                cik: "0001",
                ticker: "EXMP",
                company_name: "Example Acquisition Corp",
                form: "8-K",
                filed: "2026-06-01",
                deal_state: "announced",
                matches: [
                  {
                    thesis_id: "thesis-a",
                    thesis_name: "Demo Thesis A",
                    signal_terms: ["alpha"],
                    broad_terms: [],
                  },
                ],
              },
            ],
          },
          error: undefined,
        }) as never;
      }
      return Promise.resolve({ data: {}, error: undefined }) as never;
    });

    const user = userEvent.setup();
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/radar"]}>
          <Radar />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const toggle = await screen.findByLabelText(/Signal matches only/i);
    await user.click(toggle);
    expect(toggle).toBeChecked();

    // Filter to Empty Playbook -> matchedCount becomes 0, yet toggle stays visible so user can uncheck it
    await user.click(screen.getByRole("button", { name: "Empty Playbook" }));
    expect(screen.getByLabelText(/Signal matches only/i)).toBeInTheDocument();
  });

  it("AgentsTab CopyButton reports Copy failed on clipboard rejection, and PasswordForm clears stale success on local error", async () => {
    const qc = makeQc();
    vi.spyOn(api, "GET").mockImplementation((path: string) => {
      if (path === "/account/agents") {
        return Promise.resolve({
          data: { hosted: true, connector_url: "https://example.test/mcp", steward: false, oauth: false },
          error: undefined,
        }) as never;
      }
      if (path === "/account/tokens") return Promise.resolve({ data: { tokens: [] }, error: undefined }) as never;
      if (path === "/account/connections") return Promise.resolve({ data: { connections: [] }, error: undefined }) as never;
      return Promise.resolve({ data: {}, error: undefined }) as never;
    });
    vi.spyOn(api, "POST").mockResolvedValue({ data: {}, error: undefined } as never);

    const writeText = vi.fn().mockRejectedValue(new Error("denied"));
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    render(
      <QueryClientProvider client={qc}>
        <AgentsTab />
        <PasswordForm />
      </QueryClientProvider>,
    );

    const copyBtn = await screen.findByRole("button", { name: "Copy" });
    fireEvent.click(copyBtn);
    expect(await screen.findByRole("button", { name: "Copy failed" })).toBeInTheDocument();

    // PasswordForm: first succeed, then fail local validation -> success banner must disappear
    const cur = screen.getByLabelText("Current password");
    const next = screen.getByLabelText("New password");
    const again = screen.getByLabelText("New password again");
    fireEvent.change(cur, { target: { value: "old-valid-password-1" } });
    fireEvent.change(next, { target: { value: "new-valid-password-2" } });
    fireEvent.change(again, { target: { value: "new-valid-password-2" } });
    fireEvent.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByText(/Password changed/i)).toBeInTheDocument();

    fireEvent.change(cur, { target: { value: "new-valid-password-2" } });
    fireEvent.change(next, { target: { value: "short" } });
    fireEvent.change(again, { target: { value: "short" } });
    fireEvent.click(screen.getByRole("button", { name: "Change password" }));
    expect(screen.getByRole("alert")).toHaveTextContent(/at least 12 characters/i);
    expect(screen.queryByText(/Password changed/i)).toBeNull();
  });

  it("downloadText defers URL.revokeObjectURL by 1000ms", () => {
    vi.useFakeTimers();
    const createObjectURL = vi.fn(() => "blob:syn");
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", { createObjectURL, revokeObjectURL });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);

    downloadText("synthetic.txt", "###Test,NYSE:TST1");
    expect(revokeObjectURL).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1000);
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:syn");
  });
});

// ============================================================================
// GROUP C: Cockpit, Board & Scoreboard
// ============================================================================

describe("Group C — Cockpit, Board & Scoreboard fixes", () => {
  it("CatalystCounting deduplicates multi-segment security_id preferring voting over silent and keeps null-sid rows distinct", async () => {
    const qc = makeQc();
    const members: BasketMember[] = [
      { security_id: "sec-1", ticker: "TST1", segment: "Bench" } as BasketMember,
      { security_id: "sec-1", ticker: "TST1", segment: "Core Link" } as BasketMember,
      { security_id: null, ticker: "UNR1", segment: "Core Link" } as unknown as BasketMember,
      { security_id: null, ticker: "UNR2", segment: "Core Link" } as unknown as BasketMember,
    ];
    const user = userEvent.setup();
    render(
      <QueryClientProvider client={qc}>
        <CatalystCountingRow
          thesisId="thesis-a"
          entryId="cat-1"
          label="Synthetic Catalyst"
          counting={undefined}
          members={members}
          metaIndex={false}
        />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: /Counts toward the call/i }));
    const tst1Boxes = screen.getAllByLabelText("TST1");
    expect(tst1Boxes).toHaveLength(1);
    expect(tst1Boxes[0]).not.toBeDisabled();
    expect(screen.getByLabelText("UNR1")).toBeDisabled();
    expect(screen.getByLabelText("UNR2")).toBeDisabled();
  });

  it("Cockpit Thesis Pulse defers scrollIntoView until after switching lens from business type to call state", async () => {
    const qc = makeQc();
    const scrollIntoView = vi.fn();
    Element.prototype.scrollIntoView = scrollIntoView;

    vi.spyOn(api, "GET").mockImplementation((path: string) => {
      if (path === "/theses/{thesis_id}") {
        return Promise.resolve({
          data: {
            id: "thesis-a",
            name: "Demo Thesis A",
            narrative: "Synthetic narrative",
            segments: [],
            catalysts: [],
            kill_criteria: [],
            evidence: [],
            basket: [{ security_id: "sec-1", ticker: "TST1", segment: "Core" }],
          },
          error: undefined,
        }) as never;
      }
      if (path === "/theses/{thesis_id}/call") {
        return Promise.resolve({ data: makeCard(), error: undefined }) as never;
      }
      if (path === "/workbench/theses/{thesis_id}/scored") {
        return Promise.resolve({ data: { members: [] }, error: undefined }) as never;
      }
      if (path === "/theses/{thesis_id}/display-signals") {
        return Promise.resolve({ data: { members: [] }, error: undefined }) as never;
      }
      if (path === "/theses/{thesis_id}/data-flags") {
        return Promise.resolve({ data: { members: [] }, error: undefined }) as never;
      }
      if (path === "/platform-values/theses/{thesis_id}") {
        return Promise.resolve({ data: { members: [] }, error: undefined }) as never;
      }
      if (path === "/theses/{thesis_id}/fund-launches") {
        return Promise.resolve({ data: { counts: { filings: 0 }, filings: [] }, error: undefined }) as never;
      }
      if (path === "/theses/{thesis_id}/decisions") {
        return Promise.resolve({ data: [], error: undefined }) as never;
      }
      return Promise.resolve({ data: {}, error: undefined }) as never;
    });

    const user = userEvent.setup();
    render(
      <QueryClientProvider client={qc}>
        <Cockpit
          thesisId="thesis-a"
          asof="2026-06-05"
          onAsofChange={vi.fn()}
          selectedName={null}
          onSelectName={vi.fn()}
          railOpen={true}
          onRailChange={vi.fn()}
        />
      </QueryClientProvider>,
    );

    const pulseBtn = await screen.findByRole("button", { name: /1 armed/i });
    await user.click(screen.getByRole("button", { name: "business type" }));
    scrollIntoView.mockClear();
    await user.click(pulseBtn);

    await waitFor(() => expect(scrollIntoView).toHaveBeenCalled());
  });

  it("Board surfaces setMetaIndex errors in role=alert", async () => {
    const qc = makeQc();
    vi.spyOn(api, "GET").mockImplementation((path: string) => {
      if (path === "/theses") {
        return Promise.resolve({
          data: [
            { id: "thesis-a", name: "Demo Thesis A", ticker: "TST1", basket_size: 1, archived: false, meta_index: false },
          ],
          error: undefined,
        }) as never;
      }
      if (path === "/theses/calls") {
        return Promise.resolve({ data: { calls: [makeCard()] }, error: undefined }) as never;
      }
      if (path === "/data-flags") return Promise.resolve({ data: { members: [] }, error: undefined }) as never;
      if (path === "/playbooks") return Promise.resolve({ data: [], error: undefined }) as never;
      if (path === "/build/inbox-counts") return Promise.resolve({ data: { unseen_counts: {} }, error: undefined }) as never;
      return Promise.resolve({ data: {}, error: undefined }) as never;
    });
    vi.spyOn(api, "PUT").mockResolvedValue({
      data: undefined,
      error: { detail: "Meta index update refused" },
    } as never);

    const user = userEvent.setup();
    render(
      <QueryClientProvider client={qc}>
        <Board asof="2026-06-05" onSelect={vi.fn()} />
      </QueryClientProvider>,
    );

    const metaBtn = await screen.findByRole("button", { name: /mark Demo Thesis A as a meta index card/i });
    await user.click(metaBtn);
    expect(await screen.findByRole("alert")).toHaveTextContent("Meta index update refused");
  });

  it("EpisodeScorecard flags all 5 previously broken cells (last, off52w, rvol8, adv, market cap)", async () => {
    const qc = makeQc();
    vi.spyOn(api, "GET").mockImplementation((path: string) => {
      if (path === "/scoreboard/price-window") {
        return Promise.resolve({
          data: { bars: [], insider_buys: [], insider_sells: [], corporate_events: [], activist_stakes: [] },
          error: undefined,
        }) as never;
      }
      if (path === "/theses/{thesis_id}/member-panel") {
        return Promise.resolve({
          data: {
            thesis_id: "thesis-a",
            member: { security_id: "sec-1", ticker: "TST1" },
            scored: {
              security_id: "sec-1",
              market_cap: { value: 2_000_000_000 },
              sector: "Tech",
            },
            display: {
              security_id: "sec-1",
              signals: [
                {
                  kind: "sma_position",
                  metrics: [{ key: "close", value: 12.5 }],
                  basis: { window_end: "2026-06-05" },
                },
                { kind: "range_52w", metrics: [{ key: "pct_off_52w_high", value: -10 }], basis: {} },
                { kind: "rvol", metrics: [{ key: "rvol", value: 2.4 }], basis: {} },
                { kind: "volume_regime", metrics: [{ key: "adv_20d", value: 5_000_000 }], basis: {} },
              ],
            },
            data_flags: {
              security_id: "sec-1",
              ticker: "TST1",
              flags: [
                {
                  kind: "mixed_scale_history",
                  label: "bad tape",
                  level: "known_wrong",
                  reason: "Synthetic known-wrong flag",
                  clears: "confirm split",
                  columns: ["ret_1d", "ret_1y", "rvol8", "ret_30d", "mktcap"],
                  dates: [],
                  evidence: [],
                  call_affected: false,
                },
              ],
              splits: [],
              notes: [],
            },
          },
          error: undefined,
        }) as never;
      }
      return Promise.resolve({ data: {}, error: undefined }) as never;
    });

    const { container } = render(
      <QueryClientProvider client={qc}>
        <EpisodeScorecard ep={makeEpisode()} thesisName="Demo Thesis A" asof="2026-06-05" />
      </QueryClientProvider>,
    );

    await waitFor(() => {
      const flagged = container.querySelectorAll(".flag-wrong");
      // Last, 1D, 1Y, 30D, Off 52w, RVOL 8d, ADV 20d, and market cap should all carry .flag-wrong
      expect(flagged.length).toBeGreaterThanOrEqual(5);
    });
    const cells = [...container.querySelectorAll(".cd-tcell, .cell")];
    const hasWrong = (label: string) => {
      const c = cells.find((el) => el.querySelector(".k")?.textContent === label);
      return Boolean(c?.querySelector(".flag-wrong"));
    };
    expect(hasWrong("Last")).toBe(true);
    expect(hasWrong("Off 52w")).toBe(true);
    expect(hasWrong("RVOL 8d")).toBe(true);
    expect(hasWrong("ADV 20d")).toBe(true);
    expect(hasWrong("market cap")).toBe(true);
  });

  it("overlay skips pre-window splits in both buildOverlayEvents and buildMemberOverlayEvents", () => {
    const bars = [
      { d: "2026-06-01", close: 10 },
      { d: "2026-06-02", close: 11 },
      { d: "2026-06-03", close: 12 },
    ];
    const ancientSplit = {
      key_date: "2024-01-15",
      effective_date: "2024-01-15",
      label: "1-for-5 reverse split",
      factor: 5,
      direction: "reverse",
      status: "confirmed",
    } as DataFlagSplitOut;
    const inWindowSplit = {
      ...ancientSplit,
      key_date: "2026-06-02",
      effective_date: "2026-06-02",
    } as DataFlagSplitOut;

    const epEvents = buildOverlayEvents(makeEpisode(), [], bars, undefined, {
      splits: [ancientSplit, inWindowSplit],
    });
    expect(epEvents.filter((e) => e.family === "split").map((e) => e.date)).toEqual(["2026-06-02"]);

    const memberEvents = buildMemberOverlayEvents({
      bars,
      splits: [ancientSplit, inWindowSplit],
    });
    expect(memberEvents.filter((e) => e.family === "split").map((e) => e.date)).toEqual(["2026-06-02"]);
  });

  it("PriceSparkline hides chips outside [0, plotW] and clamps edge chips against timeScale.width()", () => {
    lwMock.timeScale.width.mockReturnValue(260);
    const bars = [
      { d: "2026-06-01", close: 10, open: null, high: null, low: null, volume: null, sma50: null, sma200: null },
      { d: "2026-06-02", close: 11, open: null, high: null, low: null, volume: null, sma50: null, sma200: null },
      { d: "2026-06-03", close: 12, open: null, high: null, low: null, volume: null, sma50: null, sma200: null },
      { d: "2026-06-05", close: 13, open: null, high: null, low: null, volume: null, sma50: null, sma200: null },
    ];
    const ep = makeEpisode({ warm_date: "2026-06-01", arm_date: "2026-06-03", dearm_date: null, exit_by: null });
    const events = buildOverlayEvents(ep, [
      { d: "2026-06-02", insider_name: "Edge Buyer", insider_role: "CEO", shares: 100, usd: 1100, aff_10b5_1: false, disclosed: "2026-06-02", ingested: "2026-06-02", character: "open_market" },
    ], bars);

    lwMock.timeScale.timeToCoordinate.mockImplementation((t: string) => {
      if (t === "2026-06-01") return -15; // off left
      if (t === "2026-06-02") return 255; // near right edge of 260px plot -> clamp to 249
      if (t === "2026-06-03") return 280; // beyond plotW (on right price axis) -> hidden
      return 100;
    });

    render(
      <PriceSparkline
        ep={ep}
        bars={bars as never}
        events={events}
        activeN={null}
        onActivate={vi.fn()}
      />,
    );

    const visibleChip = screen.getByRole("button", { name: /Edge Buyer/ });
    expect(visibleChip).toHaveStyle({ left: "249px" });
    expect(screen.getAllByRole("button")).toHaveLength(1);
  });

  it("EpisodeRow guards Enter on child ↗ button, SpanRow supports Enter, and Scoreboard clears Timing-only sort on Summary switch", async () => {
    const onSelect = vi.fn();
    const onOpenScorecard = vi.fn();

    const { unmount } = render(
      <table>
        <tbody>
          <EpisodeRow
            ep={makeEpisode()}
            thesisId="thesis-a"
            onSelect={onSelect}
            onOpenScorecard={onOpenScorecard}
          />
        </tbody>
      </table>,
    );

    const jumpBtn = screen.getByRole("button", { name: /open TST1 in the cockpit/i });
    fireEvent.keyDown(jumpBtn, { key: "Enter" });
    expect(onOpenScorecard).not.toHaveBeenCalled();
    unmount();

    // Scoreboard: SpanRow Enter + Timing sort reset on Summary switch
    const qc = makeQc();
    vi.spyOn(api, "GET").mockImplementation((path: string) => {
      if (path === "/scoreboard/editions") {
        return Promise.resolve({ data: { editions: [], notice: null }, error: undefined }) as never;
      }
      if (path === "/scoreboard") {
        return Promise.resolve({
          data: {
            summary: {
              banner: "Synthetic record",
              today: "2026-06-15",
              record_edge: "2026-06-14",
              stale: false,
              days_behind: 0,
              reconstructed_nights: [],
              late_nights: [],
              late_policy: "excluded",
              n_episodes: 2,
              n_open: 0,
              n_matured: 2,
              n_censored: 0,
              n_ingest_flagged: 0,
              n_takes: 1,
              n_passes: 0,
              n_overrides: 1,
              n_voided: 0,
              metrics: [],
              min_n: 5,
            },
            theses: [
              {
                thesis_id: "thesis-a",
                name: "Demo Thesis A",
                archived: false,
                episodes: [
                  makeEpisode({ security_id: "sec-1", ticker: "TST1", arm_date: "2026-06-01", trough_return: -0.02 }),
                  makeEpisode({ security_id: "sec-2", ticker: "TST2", arm_date: "2026-06-02", trough_return: -0.35 }),
                ],
                operator_spans: [
                  {
                    take_id: "span-1",
                    security_id: "sec-3",
                    ticker: "EXMP",
                    take_date: "2026-06-03",
                    override: true,
                    thesis_level: false,
                    operator_return: 0.1,
                    running: true,
                  },
                ],
              },
            ],
          },
          error: undefined,
        }) as never;
      }
      return Promise.resolve({ data: {}, error: undefined }) as never;
    });

    const sbSelect = vi.fn();
    const user = userEvent.setup();
    render(
      <QueryClientProvider client={qc}>
        <Scoreboard asof="2026-06-15" onSelect={sbSelect} />
      </QueryClientProvider>,
    );

    const spanCell = await screen.findByText("EXMP");
    const spanRow = spanCell.closest("tr") as HTMLTableRowElement;
    expect(spanRow).toHaveAttribute("tabIndex", "0");
    fireEvent.keyDown(spanRow, { key: "Enter" });
    expect(sbSelect).toHaveBeenCalledWith("thesis-a", "EXMP");

    // Switch to Timing, sort by Worst (timing-only), then switch back to Summary -> sort clears
    await user.click(screen.getByRole("button", { name: "Timing" }));
    await user.click(screen.getByRole("button", { name: /^Worst$/ }));
    await user.click(screen.getByRole("button", { name: "Summary" }));
    const tickerCells = screen
      .getAllByText(/TST[12]$/)
      .map((el) => el.textContent?.replace("↗", "").trim());
    expect(tickerCells).toEqual(["TST1", "TST2"]);
  });
});

// ============================================================================
// GROUP D: Build Studio & Backtest
// ============================================================================

describe("Group D — Build Studio & Backtest fixes", () => {
  it("BuildStudio hides stale checkedIds across segment filters, disables Discover for link while active job runs, and skips silent rows in Exposure j/k", async () => {
    const qc = makeQc();
    const cand1 = makeCandidate({ id: "c1", ticker: "TST1", state: "voting", segments: ["Link Alpha"] });
    const cand2 = makeCandidate({ id: "c2", ticker: "TST2", state: "voting", segments: ["Link Beta"] });
    const silentCand = makeCandidate({ id: "c3", ticker: "EXMP", state: "silent", segments: ["Context"] });

    vi.spyOn(api, "GET").mockImplementation((path: string) => {
      if (path === "/build/theses/{thesis_id}/studio") {
        return Promise.resolve({
          data: {
            thesis: {
              id: "thesis-a",
              name: "Demo Thesis A",
              narrative: "Synthetic",
              segments: [
                { label: "Link Alpha", descriptor: "A" },
                { label: "Link Beta", descriptor: "B" },
              ],
              catalysts: [],
              kill_criteria: [],
            },
            candidates: [cand1, cand2, silentCand],
            terms: [],
            playbooks: [],
            active_job: { job_id: "job-1", status: "running", stage: "efts" },
            readiness: {
              voting_count: 2,
              silent_count: 1,
              etf_count: 0,
              priced_count: 2,
              values_count: 2,
              purity_confirmed_count: 0,
              purity_estimated_count: 2,
              catalysts_count: 0,
              kill_criteria_count: 0,
              onboarding_pending_count: 0,
            },
            counts: { inbox: 0, inbox_unseen: 0, voting: 2, silent: 1 },
          },
          error: undefined,
        }) as never;
      }
      if (path === "/build/theses/{thesis_id}/runs") return Promise.resolve({ data: [], error: undefined }) as never;
      if (path === "/build/theses/{thesis_id}/jobs/{job_id}") {
        return Promise.resolve({ data: { job_id: "job-1", status: "running", stage: "efts" }, error: undefined }) as never;
      }
      return Promise.resolve({ data: {}, error: undefined }) as never;
    });

    const user = userEvent.setup();
    render(
      <QueryClientProvider client={qc}>
        <BuildStudio thesisId="thesis-a" asof="2026-06-05" />
      </QueryClientProvider>,
    );

    await user.click(await screen.findByRole("tab", { name: /Chain & Basket/i }));

    // Discover for link buttons are disabled while active job is running
    for (const btn of screen.getAllByRole("button", { name: "Discover for link" })) {
      expect(btn).toBeDisabled();
    }

    // Check TST1 (Link Alpha), then filter to Link Beta -> bulk bar disappears (0 visible checked)
    await user.click(screen.getByLabelText("Select TST1"));
    expect(screen.getByTestId("basket-bulk-bar")).toHaveTextContent("1 selected");
    await user.click(screen.getByRole("button", { name: "Link Beta" }));
    expect(screen.queryByTestId("basket-bulk-bar")).toBeNull();

    // Exposure tab: includeSilent is false by default -> j/k only navigates voting (TST1 -> TST2, never EXMP)
    await user.click(screen.getByRole("tab", { name: "Exposure" }));
    await user.click(within(screen.getByTestId("exposure-matrix")).getByTestId("exp-dot-TST1"));
    fireEvent.keyDown(window, { key: "j" });
    expect(screen.getByTestId("inspector-rail")).toHaveTextContent("TST2");
    fireEvent.keyDown(window, { key: "j" });
    expect(screen.getByTestId("inspector-rail")).toHaveTextContent("TST2");
  });

  it("CandidateInspectorRail ignores stale async extractPurity resolution after switching candidate", async () => {
    const qc = makeQc();
    const d = deferred<{ data: unknown; error: undefined }>();
    vi.spyOn(api, "POST").mockReturnValue(d.promise as never);

    const candA = makeCandidate({ id: "c1", ticker: "TST1", est_purity_pct: 50, est_purity_segment: "Seg A" });
    const candB = makeCandidate({ id: "c2", ticker: "TST2", est_purity_pct: 90, est_purity_segment: "Seg B" });

    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <CandidateInspectorRail
          thesisId="thesis-a"
          asof="2026-06-05"
          candidate={candA}
          realLinks={[]}
          onTransition={vi.fn()}
        />
      </QueryClientProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: /Extract from filings/i }));

    // Switch to candidate B before candA's extract resolves
    rerender(
      <QueryClientProvider client={qc}>
        <CandidateInspectorRail
          thesisId="thesis-a"
          asof="2026-06-05"
          candidate={candB}
          realLinks={[]}
          onTransition={vi.fn()}
        />
      </QueryClientProvider>,
    );

    await act(async () => {
      d.resolve({
        data: {
          extraction: { facts: [{ fact_type: "revenue_mix", value: 12 }] },
          candidate: { ...candA, est_purity_pct: 12, est_purity_segment: "Stale Seg A" },
        },
        error: undefined,
      });
    });

    expect((screen.getByLabelText("Manual purity percent") as HTMLInputElement).value).toBe("90");
    expect((screen.getByLabelText("Manual purity segment") as HTMLInputElement).value).toBe("Seg B");
  });

  it("PuritySprintModal advances immediately on confirm (preventing rapid double-submit) and removes Tab trap", async () => {
    const qc = makeQc();
    const postSpy = vi.spyOn(api, "POST").mockResolvedValue({ data: { id: "fact-1" }, error: undefined } as never);
    const candA = makeCandidate({ id: "c1", security_id: "sec-1", ticker: "TST1", est_purity_pct: 70, est_purity_segment: "Seg A" });
    const candB = makeCandidate({ id: "c2", security_id: "sec-2", ticker: "TST2", est_purity_pct: 80, est_purity_segment: "Seg B" });

    const user = userEvent.setup();
    render(
      <QueryClientProvider client={qc}>
        <PuritySprintModal
          thesisId="thesis-a"
          asof="2026-06-05"
          candidates={[candA, candB]}
          onClose={vi.fn()}
        />
      </QueryClientProvider>,
    );

    // Tab on Skip button does NOT skip
    const skipBtn = screen.getByRole("button", { name: "Skip" });
    fireEvent.keyDown(skipBtn, { key: "Tab" });
    expect(screen.getByText("TST1")).toBeInTheDocument();

    // Confirm candA without parent updating props -> candA leaves queue immediately, candB appears
    await user.click(screen.getByRole("button", { name: /Confirm \(Enter\)/i }));
    await waitFor(() => expect(screen.getByText("TST2")).toBeInTheDocument());
    expect(postSpy).toHaveBeenCalledTimes(1);
  });

  it("BlueprintWizard falls back radio to single_card when links drop below 2 and resets drafts on Back -> Re-generate", async () => {
    const qc = makeQc();
    vi.spyOn(api, "POST").mockImplementation((path: string) => {
      if (path === "/build/blueprint") {
        return Promise.resolve({
          data: {
            llm_available: true,
            web_research_status: "ran",
            links: [
              { label: "Link 1", descriptor: "D1", role: "direct", terms: [] },
              { label: "Link 2", descriptor: "D2", role: "bottleneck", terms: [] },
            ],
            umbrella_terms: [],
            reverse_seeded_terms: [],
            suggested_etfs: [],
            draft_catalysts: [],
            draft_kill_criteria: [],
            workspace_overlaps: [],
          },
          error: undefined,
        }) as never;
      }
      if (path === "/build/commit-blueprint") {
        return Promise.resolve({ data: undefined, error: { detail: "commit failed" } }) as never;
      }
      return Promise.resolve({ data: {}, error: undefined }) as never;
    });

    const user = userEvent.setup();
    render(
      <QueryClientProvider client={qc}>
        <BlueprintWizard mode="create" onCreated={vi.fn()} />
      </QueryClientProvider>,
    );

    await user.type(screen.getByLabelText("Blueprint thesis name"), "Synthetic Theme");
    await user.type(screen.getByLabelText("Blueprint thesis narrative"), "Synthetic narrative");
    await user.click(screen.getByRole("button", { name: /Generate Blueprint/i }));

    const singleRadio = (await screen.findByDisplayValue("single_card")) as HTMLInputElement;
    const pbRadio = screen.getByDisplayValue("playbook") as HTMLInputElement;
    await user.click(pbRadio);
    expect(pbRadio.checked).toBe(true);

    // Uncheck Link 2 -> includedLinks < 2 -> single_card radio is checked (not stuck on disabled playbook)
    await user.click(screen.getByLabelText("Include link Link 2"));
    expect(pbRadio).toBeDisabled();
    expect(pbRadio.checked).toBe(false);
    expect(singleRadio.checked).toBe(true);

    // Trigger commit error + type draft term, go Back, Re-generate -> error & draft term cleared
    const addTermInputs = screen.getAllByPlaceholderText("+ add term");
    await user.type(addTermInputs[0], "stale draft term");
    await user.click(screen.getByRole("button", { name: /Create & Start Discovery/i }));
    expect(await screen.findByText(/commit failed/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /← Back/i }));
    await user.click(screen.getByRole("button", { name: /Generate Blueprint/i }));
    await screen.findByDisplayValue("single_card");
    expect(screen.queryByText(/commit failed/i)).toBeNull();
    expect((screen.getAllByPlaceholderText("+ add term")[0] as HTMLInputElement).value).toBe("");
  });

  it("RunPicker opens standalone pass for null pass_id and allows collapsing the selected pass; SweepCurve handles SHARED rows & historical hint", () => {
    const standaloneRun = {
      run_id: "r-standalone",
      pass_id: null,
      hypothesis: null,
      config_short: "aaaa1111",
      config_hash: "a".repeat(64),
      clock: "public",
      window_start: "2026-01-01",
      window_end: "2026-06-01",
      n_episodes: 3,
      dials_moved: [],
      dial_values: {},
    } as unknown as BacktestRunSummaryOut;

    render(<RunPicker runs={[standaloneRun]} selected="r-standalone" onSelect={vi.fn()} />);
    const head = screen.getByRole("button", { name: /\(standalone runs\)/i });
    expect(head).toHaveAttribute("aria-expanded", "true");
    // Clicking the selected pass header collapses it
    fireEvent.click(head);
    expect(head).toHaveAttribute("aria-expanded", "false");

    const errSpy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    render(
      <SweepCurve
        open
        isHistorical
        sweep={{
          dial_names: ["dial_x"],
          window_start: "2026-01-01",
          window_end: "2026-06-01",
          subwindows: 2,
          mirror_hash: "c".repeat(64),
          baseline_config_short: "shared01",
          points: [
            { run_ids: ["r1"], config_short: "shared01", dials: { dial_x: 10 }, metric: 0.05, runs_shared: true },
            { run_ids: ["r1"], config_short: "shared01", dials: { dial_x: 20 }, metric: 0.05, runs_shared: true },
          ],
          plateau: [0, 1],
        }}
      />,
    );
    expect(screen.getByText(/kept pass curve/i)).toBeInTheDocument();
    expect(errSpy).not.toHaveBeenCalledWith(expect.stringContaining("same key"), expect.anything());
  });
});
